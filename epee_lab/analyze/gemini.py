"""AI video analysis with Gemini, using public YouTube URLs directly (no downloads).

Safety rails:
  * Nothing runs without an approved batch (cost estimate shown first) — request_batch → approve_batch.
  * Every call passes costs.guard() against the monthly budget; usage is logged to api_usage.
  * The prompt forbids guessing; unknowns are returned as "unknown" and are NOT stored.
  * Results are stored with source='ai', the model's confidence and an evidence string.
"""
from __future__ import annotations

import json
import re
import logging
import time

from .. import config, costs, db, jobs, vocab
from ..classify.rules import match_fencer, refresh_fts

CHUNK_S = 45 * 60          # analyze long videos in 45-minute windows
MAX_VIDEO_S = 4 * 3600     # skip absurdly long streams unless an admin forces it
THINKING_BUDGET = 2048     # cap reasoning tokens (billed as output) for predictable cost

TRAIT_ENUMS = {
    "hand": ["L", "R", "unknown"],
    "grip": ["french", "belgian", "pistol", "other", "unknown"],
    "pommeling": ["yes", "no", "unknown"],
    "style": ["attacker", "defender", "counter", "mixed", "unknown"],
    "distance": ["long", "medium", "close", "variable", "unknown"],
}

# bout-level height comparison → per-side trait 'height_rel' (vocab.TRAITS)
TALLER = {"left_much": ("much_taller", "much_shorter"), "left_slight": ("taller", "shorter"), "similar": ("similar", "similar"),
          "right_slight": ("shorter", "taller"), "right_much": ("much_shorter", "much_taller"), "unknown": None}

MATCH_PROMPT = """あなたはフェンシング（男子エペ）の分析専門家です。この動画（区間: {window}）を見て、JSONだけを返してください。

厳守事項:
- 推測・捏造をしない。画面表示（スコアボード・字幕・テロップ）や実況音声、映像で確認できないことは "unknown" または null にする。
- 選手名は画面表示か実況で確認できた場合のみ。確認できた根拠を evidence に書く。国名はIOC 3文字コード。
- 時刻は動画の先頭からの秒数（区間内でも動画全体の秒数）。
- 試合(bout)は1つの対戦単位。開始=最初の「アレ/Allez」付近、終了=最後の得点後。リプレイ・インタビューは含めない。
- left/right は区間内で最初に映った時点の画面上の左右。
- エペ以外の種目、女子の試合しか映っていない場合は is_epee_men=false とし bouts は空にする。
- 特徴（利き手・グリップ・ポメリング・タイプ・距離管理）は映像で十分に確認できた場合のみ値を入れ、confidence(0-1)を付ける。
- グリップ: french=フレンチ（まっすぐな柄）、belgian=ベルギアン（指を通す突起のあるピストルグリップ）、pistol=ピストルグリップだが種類を判別できない／ベルギアン以外（ビスコンティ・ドイツ型など）。
- taller: 2人が並んで構えた場面で比べた身長差。left_much/right_much=明らかに高い（目安10cm以上）、left_slight/right_slight=やや高い（目安5〜10cm）、similar=ほぼ同じ。カメラの角度や遠近で判断できないときは unknown。taller_conf(0-1)を付ける。
- touches は得点（ランプ点灯で得点となった場面）のみ。action は次から選ぶ: {actions}
- target は次から選ぶ: {targets}
- 説明文は日本語で簡潔に。
"""

LESSON_PROMPT = """あなたはフェンシング（エペ）の指導者です。このレッスン/解説動画を見て JSON だけを返してください。
- summary_ja: 日本語で 3〜6 文の要約（何を、どう練習・説明しているか。重要なポイント）。外国語でも日本語で。
- topics: 該当するテーマを次から複数選択: {topics}
- kind: lesson（練習・レッスン・ドリル） / tactics（戦術解説・試合分析） / match（実際の試合映像が中心） / other
- is_epee_men: エペの内容なら true（男女混合の指導も true）。他種目中心なら false。
- key_points_ja: 練習で使える要点を箇条書き（最大5）。
- 確認できない内容は書かない。
"""


def _schema_match():
    fencer = {
        "type": "object",
        "properties": {
            "side": {"type": "string", "enum": ["left", "right"]},
            "name": {"type": "string", "nullable": True},
            "country": {"type": "string", "nullable": True},
            "name_evidence": {"type": "string", "nullable": True},
            **{k: {"type": "string", "enum": v} for k, v in TRAIT_ENUMS.items()},
            **{f"{k}_conf": {"type": "number"} for k in TRAIT_ENUMS},
            "favorite_actions": {"type": "array", "items": {"type": "string", "enum": list(vocab.ACTIONS)}},
            "attack_build_ja": {"type": "string", "nullable": True},
            "adaptation_ja": {"type": "string", "nullable": True},
            "evidence_ja": {"type": "string", "nullable": True},
        },
        "required": ["side", *TRAIT_ENUMS.keys()],
    }
    touch = {
        "type": "object",
        "properties": {
            "t": {"type": "integer"},
            "scorer": {"type": "string", "enum": ["left", "right", "double", "none"]},
            "action": {"type": "string", "enum": list(vocab.ACTIONS)},
            "target": {"type": "string", "enum": list(vocab.TARGETS)},
            "score_after": {"type": "string", "nullable": True},
            "description_ja": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["t", "scorer", "action", "target", "confidence"],
    }
    bout = {
        "type": "object",
        "properties": {
            "t_start": {"type": "integer"}, "t_end": {"type": "integer"},
            "round": {"type": "string", "nullable": True},
            "score_left": {"type": "integer", "nullable": True}, "score_right": {"type": "integer", "nullable": True},
            "confidence": {"type": "number"},
            "taller": {"type": "string", "enum": list(TALLER)},
            "taller_conf": {"type": "number"},
            "fencers": {"type": "array", "items": fencer},
            "touches": {"type": "array", "items": touch},
        },
        "required": ["t_start", "t_end", "confidence", "fencers"],
    }
    return {
        "type": "object",
        "properties": {
            "is_epee_men": {"type": "boolean", "nullable": True},
            "summary_ja": {"type": "string"},
            "bouts": {"type": "array", "items": bout},
        },
        "required": ["is_epee_men", "summary_ja", "bouts"],
    }


def _schema_lesson():
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["lesson", "tactics", "match", "other"]},
            "is_epee_men": {"type": "boolean", "nullable": True},
            "summary_ja": {"type": "string"},
            "key_points_ja": {"type": "array", "items": {"type": "string"}},
            "topics": {"type": "array", "items": {"type": "string", "enum": list(vocab.LESSON_TOPICS)}},
        },
        "required": ["kind", "summary_ja", "topics"],
    }


def _client():
    from google import genai
    if not config.GEMINI_API_KEY:
        raise jobs.Hold("GEMINI_API_KEY が未設定です（.env）")
    from google.genai import types
    # Gemini sometimes never answers: without a limit one request hung the whole daily run for 5 h
    return genai.Client(api_key=config.GEMINI_API_KEY, http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS))


REQUEST_TIMEOUT_MS = 10 * 60 * 1000   # a 2-hour window at low resolution answers in a few minutes


class VideoInaccessible(Exception):
    """Gemini cannot read this YouTube video (age/region/owner restriction). Permanent: do not retry."""


log = logging.getLogger(__name__)
_last_call = [0.0]
_last_seconds = [0.0]
_last_model = [""]
# busy (503) models rest before they are asked again: each failed request also counts against the free
# 20 requests/model/day (12/23: 7 answers out of 40). model → (rest until, failures in a row)
_resting: dict[str, tuple[float, int]] = {}
REST_FIRST_S, REST_MAX_S = 300, 2400


def _blocked_until(model: str) -> float:
    v = db.setting(f"quota_block:{model}")
    return float(v) if v else 0.0


def _retry_delay(msg: str) -> int:
    m = re.search(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", msg)
    if not m or not any(m.groups()):
        return 6 * 3600
    h, mi, se = (float(x or 0) for x in m.groups())
    return int(h * 3600 + mi * 60 + se) + 60


def _call(url: str, prompt: str, schema: dict, start: int | None, end: int | None, resolution: str, job_id: int,
          video_s: float = 0, pool: list[str] | None = None):
    """Try each model of the pool in order, skipping models whose daily quota is exhausted."""
    pool = pool or [config.GEMINI_VIDEO_MODEL]
    now = time.time()
    usable = [m for m in pool if _blocked_until(m) <= now]
    if not usable:
        wait = int(min(_blocked_until(m) for m in pool) - now) + 30
        raise jobs.Retry(f"all models in pool at daily quota ({','.join(pool)})", max(wait, 300))
    wake = min(_resting.get(m, (0.0, 0))[0] for m in usable)
    if wake > now:   # every model left is busy: wait instead of spending requests
        time.sleep(wake - now)
        now = wake
    usable = [m for m in usable if _resting.get(m, (0.0, 0))[0] <= now]
    last_exc = None
    for model in usable:
        try:
            out = _call_model(model, url, prompt, schema, start, end, resolution, job_id, video_s)
            _resting.pop(model, None)
            return out
        except _DailyQuota as e:
            db.set_setting(f"quota_block:{model}", str(time.time() + e.delay))
            last_exc = e
            continue
        except _Overloaded as e:
            # busy model: try the next one rather than spending this model's daily requests on retries
            fails = _resting.get(model, (0.0, 0))[1] + 1
            rest = min(REST_FIRST_S * 2 ** (fails - 1), REST_MAX_S)
            _resting[model] = (time.time() + rest, fails)
            log.warning("gemini %s busy (%d in a row), resting %d min: %s", model, fails, rest // 60, e)
            last_exc = e
            continue
    if isinstance(last_exc, _Overloaded):
        raise jobs.Retry(f"gemini overloaded: {last_exc}", 1800)
    raise jobs.Retry(f"daily quota reached: {last_exc}", 1800)


class _Overloaded(Exception):
    """503: the model is busy right now (not a quota problem)."""


class _DailyQuota(Exception):
    def __init__(self, msg: str, delay: int):
        super().__init__(msg)
        self.delay = delay


def _call_model(model: str, url: str, prompt: str, schema: dict, start: int | None, end: int | None, resolution: str,
                job_id: int, video_s: float):
    from google.genai import types
    client = _client()
    part = types.Part(file_data=types.FileData(file_uri=url, mime_type="video/*"))
    if start is not None:
        part.video_metadata = types.VideoMetadata(start_offset=f"{start}s", end_offset=f"{end}s")
    cfg = types.GenerateContentConfig(
        response_mime_type="application/json", response_schema=schema, temperature=0.1,
        media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW if resolution == "low" else None,
        thinking_config=types.ThinkingConfig(thinking_budget=THINKING_BUDGET),
    )
    gap = 60.0 / max(config.GEMINI_RPM, 0.1)
    wait = gap - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    for attempt in range(3):
        try:
            resp = client.models.generate_content(model=model, contents=[types.Content(parts=[part, types.Part(text=prompt)])], config=cfg)
            break
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            low = msg.lower()
            is_quota = "429" in msg or "RESOURCE_EXHAUSTED" in msg
            # quota 429s mention "plan and billing details" — they are waits, not key/project problems
            # a pool model this key cannot use (retired, or no free-tier quota): skip it for the day
            if not is_quota and ("NOT_FOUND" in msg or "404" in msg) and "models/" in msg:
                raise _DailyQuota(f"{model} unavailable", 24 * 3600)
            if not is_quota and any(k in low for k in ("api key", "api_key", "billing", "consumer", "project", "service_disabled")):
                raise jobs.Hold(f"Gemini API key/project problem: {msg[:160]}")
            # key/project 403s were caught just above (they name the key or project); any other 403 is this one
            # video being private/restricted. Retrying such videos every run cost several of the 20 free
            # requests a model gets per day.
            if "PERMISSION_DENIED" in msg or ("400" in msg and "video" in low and "INVALID_ARGUMENT" in msg):
                raise VideoInaccessible(msg[:200])
            if "timed out" in low or "timeout" in low:
                raise _Overloaded(f"{model}: no answer in {REQUEST_TIMEOUT_MS // 60000} min")
            # every request counts against the free tier's small per-model daily request quota,
            # failed ones included: do not hammer a busy model
            if ("503" in msg or "UNAVAILABLE" in msg) and not is_quota:
                raise _Overloaded(f"{model}: {msg[:100]}")
            if is_quota:
                if "per day" in low or "PerDay" in msg:
                    log.warning("gemini %s daily quota: %s", model, " ".join(re.findall(r"Quota exceeded for metric: [^,]+, limit: [0-9]+[^*]{0,120}", msg)) or msg[:1500])
                    raise _DailyQuota(f"{model} daily quota", _retry_delay(msg))
                if attempt == 2:
                    raise jobs.Retry(f"gemini rate limited: {msg[:120]}", 1800)
                time.sleep(20 * (attempt + 1))
                continue
            raise
    _last_call[0] = time.time()
    um = resp.usage_metadata
    tin = (um.prompt_token_count or 0) if um else 0
    tout = ((um.candidates_token_count or 0) + (getattr(um, "thoughts_token_count", 0) or 0)) if um else 0
    real_s = max(0.0, (tin - 2500) / config.VIDEO_TOKENS_PER_SEC[resolution])
    costs.record("gemini", model, tin, tout, units=round(video_s or real_s), job_id=job_id, note=url)
    _last_seconds[0] = real_s
    _last_model[0] = model
    return json.loads(resp.text)


def _overlaps(a: tuple, b: tuple) -> bool:
    (s1, e1), (s2, e2) = a, b
    if s1 is None or s2 is None:
        return False
    e1 = e1 if e1 is not None else s1 + 60
    e2 = e2 if e2 is not None else s2 + 60
    inter = min(e1, e2) - max(s1, s2)
    return inter > 0.5 * max(1, min(e1 - s1, e2 - s2)) or abs(s1 - s2) <= 20


def _store_match(con, vid: int, data: dict, occupied: list | None = None) -> int:
    """occupied: (t_start, t_end) of bouts already present (verified/manual or stored from an
    overlapping window); an AI bout covering the same segment is skipped instead of duplicated."""
    n = 0
    occupied = occupied if occupied is not None else []
    for b in data.get("bouts", []):
        ts = [t["t"] for t in b.get("touches", []) if isinstance(t.get("t"), int)]
        if ts and (b.get("t_end") or 0) < max(ts):
            b["t_end"] = max(ts) + 5
        if ts and (b.get("t_start") or 0) > min(ts):
            b["t_start"] = max(0, min(ts) - 30)
        seg = (b.get("t_start"), b.get("t_end"))
        if any(_overlaps(seg, o) for o in occupied):
            continue
        occupied.append(seg)
        fs = {f["side"]: f for f in b.get("fencers", [])}
        L, R = fs.get("left", {}), fs.get("right", {})

        def resolve(f):
            if not f.get("name"):
                return None, None
            raw = f["name"] + (f" ({f['country']})" if f.get("country") else "")
            fid, _ = match_fencer(raw, con)
            return fid, raw
        fa, fa_raw = resolve(L)
        fb, fb_raw = resolve(R)
        bid = con.execute(
            "INSERT INTO bouts(video_id,competition_id,round,fencer_a_id,fencer_b_id,fencer_a_raw,fencer_b_raw,a_side,t_start,t_end,score_a,score_b,source,confidence,evidence) "
            "VALUES(?,(SELECT competition_id FROM videos WHERE id=?),?,?,?,?,?,'L',?,?,?,?,'ai',?,?)",
            (vid, vid, b.get("round"), fa, fb, fa_raw, fb_raw, b["t_start"], b["t_end"], b.get("score_left"), b.get("score_right"),
             b.get("confidence"), "; ".join(x for x in (L.get("name_evidence"), R.get("name_evidence")) if x) or None)).lastrowid
        n += 1
        for side, f, fid in (("A", L, fa), ("B", R, fb)):
            for k in TRAIT_ENUMS:
                val = f.get(k)
                if val and val != "unknown":
                    con.execute("INSERT INTO traits(fencer_id,bout_id,side,trait,value,source,confidence,evidence,model) VALUES(?,?,?,?,?,'ai',?,?,?)",
                                (fid, bid, side, k, val, f.get(f"{k}_conf"), f.get("evidence_ja"), _last_model[0] or config.GEMINI_VIDEO_MODEL))
            if f.get("favorite_actions"):
                con.execute("INSERT INTO traits(fencer_id,bout_id,side,trait,value,source,confidence,evidence,model) VALUES(?,?,?,'favorite_actions',?,'ai',0.6,?,?)",
                            (fid, bid, side, json.dumps(f["favorite_actions"]), f.get("evidence_ja"), _last_model[0] or config.GEMINI_VIDEO_MODEL))
            for k in ("attack_build", "adaptation"):
                if f.get(f"{k}_ja"):
                    con.execute("INSERT INTO traits(fencer_id,bout_id,side,trait,value,detail_ja,source,confidence,model) VALUES(?,?,?,?,?,?,'ai',0.5,?)",
                                (fid, bid, side, k, k, f[f"{k}_ja"][:500], _last_model[0] or config.GEMINI_VIDEO_MODEL))
        rel = TALLER.get(b.get("taller") or "unknown")
        if rel and (b.get("taller_conf") is None or b["taller_conf"] >= 0.5):
            for side, fid, val in (("A", fa, rel[0]), ("B", fb, rel[1])):
                con.execute("INSERT INTO traits(fencer_id,bout_id,side,trait,value,source,confidence,model) VALUES(?,?,?,'height_rel',?,'ai',?,?)",
                            (fid, bid, side, val, b.get("taller_conf"), _last_model[0] or config.GEMINI_VIDEO_MODEL))
        for t in b.get("touches", []):
            scorer = {"left": "A", "right": "B"}.get(t["scorer"], t["scorer"])
            con.execute("INSERT INTO touches(bout_id,t,scorer,action,target,score_after,description_ja,source,confidence) VALUES(?,?,?,?,?,?,?,'ai',?)",
                        (bid, t["t"], scorer, t["action"], t["target"], t.get("score_after"), t.get("description_ja"), t.get("confidence")))
    return n


def _replace_ai_bouts(con, vid: int, partial: list) -> None:
    """Swap the old AI result for the new one in one transaction. Bouts that are verified/manual,
    or AI bouts carrying human-verified touches/traits, are kept and their segments not re-added."""
    from ..classify.rules import delete_rule_bouts
    human = ("(SELECT 1 FROM touches x WHERE x.bout_id=bouts.id AND x.source IN ('verified','manual')) "
             "OR EXISTS (SELECT 1 FROM traits t WHERE t.bout_id=bouts.id AND t.source IN ('verified','manual'))")
    con.execute(f"DELETE FROM bouts WHERE video_id=? AND source='ai' AND NOT EXISTS {human}", (vid,))
    occupied = [(r[0], r[1]) for r in con.execute("SELECT t_start, t_end FROM bouts WHERE video_id=? AND source!='rule'", (vid,))]
    first = next((w for w in partial if w["s"] in (None, 0)), None)
    if first and first["data"].get("is_epee_men") is False:
        con.execute("UPDATE videos SET is_epee_men=0, epee_source='ai' WHERE id=? AND COALESCE(epee_source,'rule')!='manual'", (vid,))
    for w in sorted(partial, key=lambda w: w["s"] or 0):
        _store_match(con, vid, w["data"], occupied)
    from .validate import validate_video
    validate_video(con, vid)
    if con.execute("SELECT 1 FROM bouts WHERE video_id=? AND source!='rule'", (vid,)).fetchone():
        delete_rule_bouts(con, vid)   # AI bouts supersede title-rule bouts (annotated ones survive)


def match_windows(dur: int) -> list:
    """(start, end) seconds of each analysis window; (None, None) = whole video."""
    return [(None, None)] if dur <= CHUNK_S else [(s, min(dur, s + CHUNK_S + 60)) for s in range(0, min(dur, MAX_VIDEO_S), CHUNK_S)]


def store_lesson(con, vid: int, data: dict) -> None:
    summary = data["summary_ja"]
    if data.get("key_points_ja"):
        summary += "\n" + "\n".join("・" + x for x in data["key_points_ja"])
    con.execute("UPDATE videos SET summary_ja=?, summary_source='ai', kind=CASE WHEN kind_source='manual' THEN kind ELSE ? END, "
                "kind_source=CASE WHEN kind_source='manual' THEN kind_source ELSE 'ai' END, analysis_state='done' WHERE id=?",
                (summary, data["kind"], vid))
    con.execute("DELETE FROM video_tags WHERE video_id=? AND source='ai'", (vid,))
    for tg in data.get("topics", []):
        con.execute("INSERT OR REPLACE INTO video_tags(video_id,tag,source,confidence) VALUES(?,?,'ai',0.7)", (vid, tg))


def store_match(con, vid: int, partial: list) -> None:
    """partial: [{"s": window start or None, "data": match JSON}] — replaces the previous AI result."""
    _replace_ai_bouts(con, vid, partial)
    summaries = [w["data"].get("summary_ja", "") for w in sorted(partial, key=lambda w: w["s"] or 0)]
    con.execute("UPDATE videos SET summary_ja=COALESCE(NULLIF(?, ''), summary_ja), "
                "summary_source=CASE WHEN summary_source='manual' THEN summary_source ELSE 'ai' END, analysis_state='done' WHERE id=?",
                ("\n".join(x for x in summaries if x)[:3000], vid))


@jobs.handler("analyze_video")
def job_analyze(p: dict, job_id: int) -> None:
    try:
        _job_analyze(p, job_id)
    except VideoInaccessible as e:
        con = db.get()
        con.execute("UPDATE videos SET analysis_state='skipped' WHERE id=?", (p["video_id"],))
        con.execute("UPDATE jobs SET last_error=? WHERE id=?", (f"skipped: Gemini cannot access video ({e})", job_id))
        con.commit()


def _job_analyze(p: dict, job_id: int) -> None:
    con = db.get()
    v = con.execute("SELECT * FROM videos WHERE id=?", (p["video_id"],)).fetchone()
    if not v or v["status"] not in ("ok", "embed_blocked") or v["not_fencing"] == 1:
        return
    res = p.get("resolution", "low")
    dur = v["duration_s"] or 0
    costs.guard(costs.estimate_video(dur or 1800, resolution=res), video_seconds=min(dur or 600, CHUNK_S))
    con.execute("UPDATE videos SET analysis_state='queued' WHERE id=? AND analysis_state!='done'", (v["id"],)); con.commit()
    url = v["url"]
    if v["kind"] in ("lesson", "tactics") or p.get("mode") == "lesson":
        prompt = LESSON_PROMPT.format(topics=", ".join(vocab.LESSON_TOPICS))
        data = _call(url, prompt, _schema_lesson(), 0 if dur > CHUNK_S else None, min(dur, CHUNK_S) if dur > CHUNK_S else None, res, job_id,
                     video_s=min(dur or 600, CHUNK_S), pool=config.GEMINI_POOL_LESSON)
        store_lesson(con, v["id"], data)
    else:
        windows = match_windows(dur)
        # Window results are checkpointed in the job payload (not the DB): a failure or quota stop
        # never wipes the previous analysis, and a resume never stores a window twice.
        partial = [w for w in (p.get("partial") or []) if isinstance(w, dict) and "data" in w]
        have = {w["s"] for w in partial}
        for s, e in windows:
            if s in have:
                continue
            prompt = MATCH_PROMPT.format(window="全体" if s is None else f"{s}秒〜{e}秒",
                                         actions=", ".join(vocab.ACTIONS), targets=", ".join(vocab.TARGETS))
            vs = (e - s) if s is not None else (dur or 600)
            costs.guard(costs.estimate_video(vs, resolution=res), video_seconds=vs)
            data = _call(url, prompt, _schema_match(), s, e, res, job_id, video_s=vs, pool=config.GEMINI_POOL_MATCH)
            partial.append({"s": s, "data": data})
            jobs.heartbeat(job_id, con, {k: x for k, x in {**p, "partial": partial}.items() if k != "resume_from"})
        store_match(con, v["id"], partial)
        con.execute("UPDATE jobs SET payload=? WHERE id=?",
                    (json.dumps({k: x for k, x in p.items() if k not in ("partial", "resume_from")}), job_id))
    if not dur and _last_seconds[0] > 30:   # duration unknown (no YouTube key): keep the token-based estimate
        con.execute("UPDATE videos SET duration_s=? WHERE id=? AND duration_s IS NULL", (int(_last_seconds[0]), v["id"]))
    refresh_fts(con, [v["id"]])
    con.commit()


# ---------------- batches & approval ----------------
LEVEL_PRIORITY = "CASE c.level WHEN 'OG' THEN 0 WHEN 'WCH' THEN 1 WHEN 'GP' THEN 2 WHEN 'WC' THEN 3 WHEN 'ZONAL' THEN 4 WHEN 'NATIONAL' THEN 5 ELSE 6 END"


def candidates(limit: int, kinds=("match", "lesson", "tactics"), max_s: int = MAX_VIDEO_S):
    q = (f"SELECT v.id, v.title, v.kind, v.duration_s, c.level FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id "
         f"WHERE v.status='ok' AND v.duplicate_of IS NULL AND (v.analysis_state IN ('none','failed') OR (v.analysis_state='queued' AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.kind='analyze_video' AND j.key=CAST(v.id AS TEXT) AND j.status IN ('pending','running')))) AND v.is_epee_men IS NOT 0 AND v.not_fencing IS NOT 1 "
         f"AND v.kind IN ({','.join('?' * len(kinds))}) AND (v.duration_s IS NULL OR v.duration_s BETWEEN 30 AND {int(max_s)}) "
         + ("AND v.duration_s IS NOT NULL " if max_s < MAX_VIDEO_S else "")
         + f"ORDER BY (v.is_epee_men IS 1) DESC, {LEVEL_PRIORITY}, v.published_at DESC LIMIT ?")
    return db.get().execute(q, (*kinds, limit)).fetchall()


def estimate_batch(limit: int = 50, resolution: str = "low", max_s: int = MAX_VIDEO_S) -> dict:
    rows = candidates(limit, max_s=max_s)
    tot = sum(costs.estimate_video_usd_display(r["duration_s"] or 1800, resolution=resolution,
                                   out_tokens=1500 if r["kind"] != "match" else 6000) for r in rows)
    hours = sum((r["duration_s"] or 0) for r in rows) / 3600
    secs = sum((r["duration_s"] or 1800) for r in rows)
    return {"tier": config.GEMINI_TIER,
            "days_on_free_tier": round(secs / config.FREE_YT_SECONDS_PER_DAY, 1) if config.GEMINI_TIER == "free" else None,
            "model": config.GEMINI_VIDEO_MODEL, "resolution": resolution, "n_videos": len(rows), "video_hours": round(hours, 1),
            "estimate_usd": round(tot, 2), "price_per_mtok": config.price(config.GEMINI_VIDEO_MODEL),
            "month_spent_usd": round(costs.month_spend(), 2), "budget_usd": costs.budget(),
            "by_kind": {k: sum(1 for r in rows if r["kind"] == k) for k in ("match", "lesson", "tactics")}}


def request_batch(limit: int = 50, resolution: str = "low", max_s: int = MAX_VIDEO_S) -> dict:
    est = estimate_batch(limit, resolution, max_s)
    ids = [r["id"] for r in candidates(limit, max_s=max_s)]
    key = f"batch-{time.time_ns()}"   # two batches can be made within one second (the web app's short ones)
    con = db.get()
    con.execute("INSERT INTO jobs(kind,key,payload,status) VALUES('approval',?,?,'held')",
                (key, json.dumps({**est, "video_ids": ids}, ensure_ascii=False)))
    con.commit()
    est["approval_id"] = con.execute("SELECT id FROM jobs WHERE kind='approval' AND key=?", (key,)).fetchone()[0]
    return est


_LONG_HINT = re.compile(r"\blive\b|stream|piste|\bday\s?0?\d\b|full (?:day|session|broadcast)|ライブ|配信|라이브|중계", re.I)


def analysis_priority(kind, is_epee_men, duration_s, title: str = "") -> int:
    """Lower runs first. Confirmed men's epee matches, then lessons/tactics, then unconfirmed matches;
    within a tier 20-45 min videos first: about 20 of the 40 free requests a day get an answer, so one
    request has to cover ~25 min to use up the 8 h/day of video (45 min = one analysis window)."""
    if kind == "match":
        tier = 20 if is_epee_men == 1 else (70 if is_epee_men is None else 90)
    else:
        tier = 40
    if not duration_s and _LONG_HINT.search(title or ""):
        tier += 100   # probable multi-hour livestream: would eat most of the free daily video allowance
    d = duration_s or 3600
    if d > 2 * 3600:
        tier += 100
    return tier + (0 if 1200 <= d <= CHUNK_S else 1 + min(int(d // 300), 18))   # then 5-minute steps, shortest first


APP_SHORT_S = 720
STREAM_S = 7200   # longer than 2 h = an all-day / piste stream   # the Gemini web app can open YouTube videos up to about 10-12 minutes


INTL_LEVELS = ("OG", "WCH", "WC", "GP", "ZONAL", "OTHER_INTL")


def _intl_or_japan(r) -> bool:
    return (r["event_level"] in INTL_LEVELS or r["lang_main"] == "ja" or "JPN" in (r["countries"] or "")
            or re.search(r"日本|全日本|インカレ|関東|関西|学生", r["title"] or "") is not None)


def app_active(con) -> bool:
    """The Mac mini's web-app worker handed off results in the last 36 hours."""
    return bool(con.execute("SELECT 1 FROM jobs WHERE kind='analyze_video' AND last_error='analyzed via Gemini web app' "
                            "AND updated_at > datetime('now','-36 hours') LIMIT 1").fetchone())


def reprioritize(con=None) -> int:
    """Re-rank pending analyze_video jobs (classification can change between runs)."""
    con = con or db.get()
    rows = con.execute(
        "SELECT j.id, j.priority, j.payload, v.title, v.kind, v.is_epee_men, v.duration_s, v.event_level, v.lang_main, v.countries, v.competition_id FROM jobs j "
        "JOIN videos v ON v.id = CAST(json_extract(j.payload,'$.video_id') AS INTEGER) "
        "WHERE j.kind='analyze_video' AND j.status='pending'").fetchall()
    app_on = app_active(con)
    # competitions whose men's épée bouts are on YouTube one by one: their all-day streams add little
    clips = {c for (c,) in con.execute(
        "SELECT competition_id FROM videos WHERE competition_id IS NOT NULL AND is_epee_men=1 AND duration_s<=1800 "
        "AND not_fencing IS NOT 1 GROUP BY competition_id HAVING COUNT(*)>=4")}
    n = 0
    for r in rows:
        pl = json.loads(r["payload"] or "{}")
        if (r["duration_s"] or 0) > STREAM_S and not (pl.get("partial") or pl.get("resume_from")):
            why = ("stream with other weapons / unknown weapon" if r["is_epee_men"] != 1 else
                   "stream: the bouts are already on YouTube as single-bout clips" if r["competition_id"] in clips else None)
            if why:
                con.execute("UPDATE jobs SET status='failed', last_error=? WHERE id=?", ("skipped " + why, r["id"]))
                n += 1
                continue
        # half-finished re-analyses keep their checkpointed windows → finish them first
        pr = 10 if (pl.get("partial") or pl.get("resume_from")) else analysis_priority(r["kind"], r["is_epee_men"], r["duration_s"], r["title"])
        if app_on and pr != 10 and r["duration_s"] and r["duration_s"] <= APP_SHORT_S and not pl.get("app_failed"):
            pr += 300     # the Mac mini's web app takes short videos: spend the API's video hours on long ones
        if pr != 10 and (r["duration_s"] or 0) > APP_SHORT_S and not _intl_or_japan(r):
            pr += 200
        if pr != 10 and (r["duration_s"] or 0) > STREAM_S:
            pr += 1000    # all-day streams (hours each) last: the single bouts and lessons first     # long streams of other countries' domestic events: after international and Japanese ones
        if pr != r["priority"]:
            con.execute("UPDATE jobs SET priority=? WHERE id=?", (pr, r["id"]))
            n += 1
    con.commit()
    return n


def approve_batch(approval_id: int, approve: bool) -> str:
    con = db.get()
    row = con.execute("SELECT * FROM jobs WHERE id=? AND kind='approval' AND status='held'", (approval_id,)).fetchone()
    if not row:
        return "not found / already decided"
    p = json.loads(row["payload"])
    if not approve:
        con.execute("UPDATE jobs SET status='failed', last_error='rejected' WHERE id=?", (approval_id,))
        con.commit()
        return "rejected"
    done = {r[0] for r in con.execute("SELECT id FROM videos WHERE analysis_state='done'")}
    p["video_ids"] = [v for v in p["video_ids"] if v not in done]
    for vid in p["video_ids"]:
        jobs.enqueue("analyze_video", str(vid), {"video_id": vid, "resolution": p.get("resolution", "low"), "batch": approval_id},
                     priority=80, max_attempts=3, reset=True, con=con)
    con.execute("UPDATE jobs SET status='done' WHERE id=?", (approval_id,))
    con.commit()
    reprioritize(con)
    return f"approved: {len(p['video_ids'])} videos queued (≈ ${p['estimate_usd']})"
