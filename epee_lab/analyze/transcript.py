"""Lessons and tactics videos from their captions instead of the video.

Most lesson/tactics videos are talk: their captions (free from monid.ai, provider "sft", $0, about
50/hour and 200/day per workspace) summarized by a Gemini text model give the same summary/topics as
watching the video, without spending the free tier's 8 h/day of YouTube video. Videos without
captions stay in the queue for normal video analysis.
"""
from __future__ import annotations

import json
import time

import httpx

from .. import config, costs, db, vocab
from . import gemini as G

MONID_RUN = "https://api.monid.ai/v1/run"
MIN_CHARS = 300          # shorter captions (music only, a few words) say too little: watch the video


class MonidLimit(Exception):
    """Free monid quota used up for now."""


def fetch(video: str) -> dict | None:
    """Captions of a public YouTube video ({"language", "text"}), or None when it has none."""
    r = httpx.post(MONID_RUN, timeout=90, headers={"Authorization": f"Bearer {config.MONID_API_KEY}"},
                   json={"provider": "sft", "endpoint": "/free/youtube/transcript", "maxCost": 0,
                         "input": {"body": {"video": video}}})
    if r.status_code == 429:
        raise MonidLimit(r.text[:200])
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if d.get("errorCode") in ("RATE_LIMITED", "FREE_LOOKUPS_USED"):
        raise MonidLimit(d.get("message", ""))
    if r.status_code == 402 or d.get("errorCode") == "WALLET_INSUFFICIENT_FUNDS":
        raise MonidLimit("monid asks for payment: stopping (free tier only)")
    out = d.get("output") if d.get("status") == "COMPLETED" else None
    if not isinstance(out, dict) or not out.get("text"):
        return None
    return {"language": out.get("language"), "text": out["text"]}


PROMPT = """あなたはフェンシング（エペ）の指導者です。次の YouTube 動画の「タイトル・説明文・字幕（自動字幕の場合は誤認識を含む）」から、
この動画の内容を JSON だけで返してください。
- summary_ja: 日本語で 3〜6 文の要約（何を、どう練習・説明しているか。重要なポイント）。外国語でも日本語で。
- topics: 該当するテーマを次から複数選択: {topics}
- kind: lesson（練習・レッスン・ドリル） / tactics（戦術解説・試合分析） / match（実際の試合映像が中心） / other
- is_epee_men: エペの内容なら true（男女混合の指導も true）。他種目中心なら false。
- key_points_ja: 練習で使える要点を箇条書き（最大5）。
- 字幕・説明文から確認できない内容は書かない。字幕の誤認識は文脈から補ってよいが、推測で内容を足さない。

タイトル: {title}
説明文: {desc}
字幕（{lang}）:
{text}
"""


def _summarize(v, tr: dict) -> dict:
    from google.genai import types
    client = G._client()
    prompt = PROMPT.format(topics=", ".join(vocab.LESSON_TOPICS), title=v["title"], desc=(v["description"] or "")[:1500],
                           lang=tr.get("language") or "?", text=tr["text"][:60000])
    cfg = types.GenerateContentConfig(response_mime_type="application/json", response_schema=G._schema_lesson(),
                                      temperature=0.2)
    now = time.time()
    for model in [m for m in config.GEMINI_POOL_LESSON if G._blocked_until(m) <= now]:
        try:
            resp = client.models.generate_content(model=model, contents=prompt, config=cfg)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                if "per day" in msg.lower() or "PerDay" in msg:
                    db.set_setting(f"quota_block:{model}", str(time.time() + G._retry_delay(msg)))
                    continue
                time.sleep(30)
                continue
            raise
        um = resp.usage_metadata
        costs.record("gemini", model, (um.prompt_token_count or 0) if um else 0, (um.candidates_token_count or 0) if um else 0,
                     units=0, note="transcript:" + v["url"])
        return json.loads(resp.text)
    raise MonidLimit("Gemini text models at their daily quota")


def run(max_videos: int = 45) -> dict:
    """Summarize pending lesson/tactics videos from their captions (oldest priority first)."""
    st = {"summarized": 0, "no_captions": 0, "errors": 0, "stopped": None}
    if not config.MONID_API_KEY or not config.GEMINI_API_KEY:
        st["stopped"] = "MONID_API_KEY / GEMINI_API_KEY not set"
        return st
    con = db.get()
    rows = con.execute(
        "SELECT j.id job_id, j.payload, v.* FROM jobs j JOIN videos v ON v.id=json_extract(j.payload,'$.video_id') "
        "WHERE j.kind='analyze_video' AND j.status='pending' AND v.kind IN ('lesson','tactics') "
        "AND v.status IN ('ok','embed_blocked') AND json_extract(j.payload,'$.captions_checked') IS NULL "
        "ORDER BY j.priority, j.id LIMIT ?", (max_videos,)).fetchall()
    for v in rows:
        try:
            tr = fetch(v["platform_id"])
            if not tr or len(tr["text"]) < MIN_CHARS:
                # remember, so the next run does not spend a call on it again; the video analysis takes it
                p = json.loads(v["payload"] or "{}")
                p["captions_checked"] = 1
                con.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(p), v["job_id"]))
                con.commit()
                st["no_captions"] += 1
                continue
            data = _summarize(v, tr)
            if data.get("kind") == "match":
                # mostly bouts after all: the video analysis (touches, fencers) is what it needs
                p = json.loads(v["payload"] or "{}")
                p["captions_checked"] = 1
                con.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(p), v["job_id"]))
                con.commit()
                continue
            data["summary_ja"] = data["summary_ja"].rstrip() + "\n（字幕から要約）"
            G.store_lesson(con, v["id"], data)
            G.refresh_fts(con, [v["id"]])
            con.execute("UPDATE jobs SET status='done', last_error='summarized from captions', updated_at=datetime('now') "
                        "WHERE id=?", (v["job_id"],))
            con.commit()
            st["summarized"] += 1
        except MonidLimit as e:
            st["stopped"] = str(e)[:150]
            break
        except Exception as e:  # noqa: BLE001
            con.rollback()
            st["errors"] += 1
            print(f"captions {v['id']}: {type(e).__name__}: {str(e)[:150]}", flush=True)
    return st
