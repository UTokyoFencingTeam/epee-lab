"""Keep the catalog to sport fencing.

Searches such as 「エペ 解説」 also find Apex Legends videos (「エペ」 is the game's nickname in Japan),
and English searches find HEMA, katana reviews, kyudo and the like. videos.not_fencing:
  NULL = not checked, 1 = not sport fencing (hidden from the site, never analyzed), 0 = checked, fencing.
The row stays in the DB so the same video is not discovered again.

1. rule: obvious games / other sports in title or channel, with no fencing word anywhere → 1
2. Gemini (free text models): videos without any fencing word are judged from title + channel in batches
"""
from __future__ import annotations

import json
import re
import time

from .. import config, costs, db

FENCING = re.compile(
    r"fenc|escrim|scherm|esgrim|fecht|szerm|šerm|skerm|vívás|フェンシング|击剑|擊劍|펜싱|фехтов|"
    r"\bFIE\b|\bNAC\b|\bSYC\b|\bRJCC?\b|\bJO\b.*\b(?:epee|épée)|インカレ.*エペ|エペ.*(?:男子|女子|全日本|インカレ|ジュニア|国体|高校|大学|選手権)|"
    r"(?:男子|女子|全日本|インカレ|ジュニア|国体|高校|大学|選手権).*エペ", re.I)
# words only sport fencing uses (「エペ」 alone is not one: Apex Legends players say it too)
STRONG = re.compile(r"fenc|escrim|scherm|esgrim|fecht|szerm|šerm|skerm|vívás|フェンシング|击剑|擊劍|펜싱|фехтов|\bFIE\b", re.I)
OFFTOPIC = re.compile(
    r"apex|エーペックス|エイペックス|\balgs\b|エペ解説|プレデター|ランクマ|キーマウ|r-?99|レヴナント|フォートナイト|fortnite|valorant|ヴァロ|"
    r"cod mobile|bannerlord|assassin'?s creed|where ?winds ?meet|binding of isaac|minecraft|マイクラ|ゲーム実況|e-?sports?|eスポーツ|"
    r"弓道|kyudo|archery|アーチェリー|剣道|kendo|居合|iaido|スポーツチャンバラ|chanbara|taekwondo|テコンドー|"
    r"\bhema\b|longsword|historical fencing|scherma storica|katana|刀剣|wakizashi|samurai sword|bowling", re.I)


def _text(v) -> str:
    return f"{v['title'] or ''}\n{v['description'] or ''}\n{v['channel_title'] or ''}"


def rule(v) -> int | None:
    """1 when clearly not sport fencing, None when undecided."""
    head = f"{v['title'] or ''} {v['channel_title'] or ''}"
    if OFFTOPIC.search(head) and not STRONG.search(re.sub(OFFTOPIC, " ", _text(v))):
        return 1
    return None


PROMPT = """You screen a database of YouTube videos for a men's épée (sport fencing) research site.
For each video below (id | channel | title | start of description) give one category:
- "men_epee": sport fencing where épée is stated or certain (bouts, lessons, tactics) and it is not a women's event
- "other_fencing": sport fencing but women's épée, foil, sabre, or wheelchair fencing
- "fencing_unclear": sport fencing, but the weapon is not stated, or gender cannot be told (mixed-weapon streams, general footwork, fitness for fencers)
- "not_fencing": not sport fencing — video games (in Japanese 「エペ」 is also slang for the game Apex Legends), HEMA / historical /
  longsword, stage combat, eskrima, kendo, iaido, kyudo, archery, sports chanbara, taekwondo and other sports,
  katana / sword reviews or making, music, films, anime, history lectures, unrelated vlogs
FIE file names use codes: me=men's épée, we=women's épée, mf/wf=foil, ms/ws=sabre ("FE M E" = men's épée).
If unsure whether it is fencing at all, prefer a fencing category.
Return a JSON array with one object per video: {{"id": <id>, "cat": "<category>"}}.

{rows}"""


CATS = ("men_epee", "other_fencing", "fencing_unclear", "not_fencing")


def _ask(batch: list) -> dict[int, str]:
    from google.genai import types
    from ..analyze import gemini as G
    client = G._client()
    rows = "\n".join(f"{v['id']} | {(v['channel_title'] or '')[:60]} | {(v['title'] or '')[:150]} | "
                     f"{' '.join((v['description'] or '').split())[:160]}" for v in batch)
    schema = {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "integer"},
                                                                        "cat": {"type": "string", "enum": list(CATS)}},
                                         "required": ["id", "cat"]}}
    cfg = types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema, temperature=0)
    for model in [m for m in config.GEMINI_POOL_LESSON if G._blocked_until(m) <= time.time()]:
        try:
            resp = client.models.generate_content(model=model, contents=PROMPT.format(rows=rows), config=cfg)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                if "per day" in msg.lower() or "PerDay" in msg:
                    db.set_setting(f"quota_block:{model}", str(time.time() + G._retry_delay(msg)))
                else:
                    time.sleep(30)
                continue
            if any(x in msg for x in ("503", "500", "UNAVAILABLE", "INTERNAL", "overloaded")):
                time.sleep(10)
                continue   # busy model: try the next one
            raise
        um = resp.usage_metadata
        costs.record("gemini", model, (um.prompt_token_count or 0) if um else 0, (um.candidates_token_count or 0) if um else 0,
                     units=0, note="screen-fencing")
        return {int(x["id"]): x["cat"] for x in json.loads(resp.text) if "id" in x and x.get("cat") in CATS}
    return {}


def drop_jobs(con) -> int:
    """Pending analyses of excluded videos are pointless: close them."""
    n = con.execute("UPDATE jobs SET status='failed', last_error='not sport fencing' WHERE kind='analyze_video' "
                    "AND status IN ('pending','running','held') AND CAST(json_extract(payload,'$.video_id') AS INT) IN "
                    "(SELECT id FROM videos WHERE not_fencing=1)").rowcount
    con.commit()
    return n


def run(max_requests: int = 20, batch_size: int = 150, use_ai: bool = True) -> dict:
    db.init_db()   # adds the not_fencing column on older DBs
    con = db.get()
    st = {"rule": 0, "ai_checked": 0, "ai_excluded": 0, "requests": 0}
    # a person or a full analysis already said men's épée: trust that over a title-only judgment
    st["kept_confirmed"] = con.execute("UPDATE videos SET not_fencing=0 WHERE is_epee_men=1 AND epee_source IN ('ai','manual','verified') "
                                       "AND not_fencing IS NOT 0").rowcount
    from .rules import weapon_gender
    st["weapon_rule"] = 0
    for v in con.execute("SELECT id, title FROM videos WHERE is_epee_men IS NULL AND COALESCE(epee_source,'rule')='rule' AND kind!='club'").fetchall():
        me, conf = weapon_gender(v["title"] or "")
        if me is not None:
            con.execute("UPDATE videos SET is_epee_men=?, weapon_conf=?, epee_source='rule' WHERE id=?", (me, conf, v["id"]))
            st["weapon_rule"] += 1
    # kind rules improve over time: re-read the kind of rows still labelled by rules
    from .rules import kind_of, news_of
    st["kind_rule"] = 0
    for v in con.execute("SELECT id, title, description, discovered_via, kind, is_epee_men, channel_title, duration_s FROM videos WHERE kind_source='rule'").fetchall():
        via = v["discovered_via"] or ""
        k, conf = kind_of(v["title"] or "", v["description"] or "", via.split(":")[1] if via.startswith("search:") else None)
        if news_of(v["title"], v["channel_title"], v["duration_s"]):
            k, conf = "news", 0.7
        if v["is_epee_men"] == 0 and k == "match":
            k = "other"   # same as classify_video: bouts of other events are "other"
        if k != v["kind"]:
            con.execute("UPDATE videos SET kind=?, kind_conf=? WHERE id=?", (k, conf, v["id"]))
            st["kind_rule"] += 1
    # news reports whose kind the analysis set (it only knows match / lesson / tactics)
    st["news"] = 0
    for v in con.execute("SELECT id, title, channel_title, duration_s FROM videos WHERE kind_source='ai' AND kind!='news'").fetchall():
        if news_of(v["title"], v["channel_title"], v["duration_s"]):
            con.execute("UPDATE videos SET kind='news' WHERE id=?", (v["id"],)); st["news"] += 1
    # analyzed "matches" in which the analysis found no bout and describes photos / narration / studio talk
    from .rules import NARRATION_SUMMARY
    for v in con.execute("SELECT id, summary_ja FROM videos v WHERE kind='match' AND analysis_state='done' AND COALESCE(kind_source,'rule')!='manual' "
                         "AND NOT EXISTS (SELECT 1 FROM bouts b WHERE b.video_id=v.id)").fetchall():
        if re.search(NARRATION_SUMMARY, v["summary_ja"] or ""):
            con.execute("UPDATE videos SET kind='news' WHERE id=?", (v["id"],)); st["news"] += 1
    # pending analyses of news reports: not worth the free video hours
    st["news_jobs_closed"] = con.execute(
        "UPDATE jobs SET status='failed', last_error='skipped news report' WHERE kind='analyze_video' AND status='pending' "
        "AND CAST(json_extract(payload,'$.video_id') AS INTEGER) IN (SELECT id FROM videos WHERE kind='news')").rowcount
    con.commit()
    # FIE event codes are exact: they win over earlier title guesses (rule or the title-reading AI)
    from .rules import fie_code
    for v in con.execute("SELECT id, title, is_epee_men FROM videos WHERE kind!='club' AND (COALESCE(epee_source,'rule')='rule' "
                         "OR epee_note='judged from title/description')").fetchall():
        fc = fie_code(v["title"] or "")
        if fc is not None and fc != v["is_epee_men"]:
            con.execute("UPDATE videos SET is_epee_men=?, weapon_conf=0.9, epee_source='rule' WHERE id=?", (fc, v["id"]))
            st["weapon_rule"] += 1
    con.commit()
    rows = con.execute("SELECT * FROM videos WHERE not_fencing IS NULL AND kind != 'club'").fetchall()
    unsure = []
    for v in rows:
        if rule(v) == 1:
            con.execute("UPDATE videos SET not_fencing=1 WHERE id=?", (v["id"],)); st["rule"] += 1
        elif not FENCING.search(_text(v)) or OFFTOPIC.search(_text(v)):
            unsure.append(v)   # no fencing word, or fencing words next to HEMA / kendo / games: let the AI read it
    con.commit()
    # matches still without weapon/gender (club / national streams, plain names): the AI reads those too
    seen = {v["id"] for v in unsure}
    unsure += [v for v in con.execute("SELECT * FROM videos WHERE is_epee_men IS NULL AND COALESCE(epee_source,'rule')='rule' "
                                      "AND kind='match' AND not_fencing IS NOT 1 AND weapon_checked IS NULL").fetchall()
               if v["id"] not in seen]
    st["ai_weapon"] = 0
    while use_ai and unsure and st["requests"] < max_requests and config.GEMINI_API_KEY:
        batch, unsure = unsure[:batch_size], unsure[batch_size:]
        st["requests"] += 1
        res = _ask(batch)
        if not res:
            st["stopped"] = "Gemini text models at their daily quota"
            break
        for v in batch:
            cat = res.get(v["id"])
            if not cat:
                continue
            st["ai_checked"] += 1
            con.execute("UPDATE videos SET not_fencing=?, weapon_checked=1 WHERE id=?", (1 if cat == "not_fencing" else 0, v["id"]))
            if cat == "not_fencing":
                st["ai_excluded"] += 1
            elif cat in ("men_epee", "other_fencing") and v["is_epee_men"] is None and (v["epee_source"] or "rule") == "rule":
                con.execute("UPDATE videos SET is_epee_men=?, weapon_conf=0.7, epee_source='ai', "
                            "epee_note='judged from title/description' WHERE id=?", (1 if cat == "men_epee" else 0, v["id"]))
                st["ai_weapon"] += 1
        con.commit()
    st["left_unchecked"] = len(unsure)
    st["jobs_closed"] = drop_jobs(con)
    return st


def apply_reports(wrangler_json: str) -> tuple[str, dict]:
    """Members' "not fencing" reports from D1 (video_reports) → the batch DB. Returns SQL marking them applied in D1."""
    data = json.loads(wrangler_json or "[]")
    rows = [r for block in (data if isinstance(data, list) else [data]) for r in (block.get("results") or [])]
    db.init_db()
    con = db.get()
    st = {"hidden": 0, "not_men_epee": 0, "restored": 0}
    done = []
    for r in rows:
        vid = int(r["video_id"])
        if r.get("status") == "restored":
            con.execute("UPDATE videos SET not_fencing=0 WHERE id=?", (vid,))
            con.execute("UPDATE videos SET is_epee_men=NULL, epee_source='rule', epee_note=NULL WHERE id=? AND epee_note='reported by a member'", (vid,))
            st["restored"] += 1
        elif "男子エペではない" in (r.get("reason") or ""):
            con.execute("UPDATE videos SET is_epee_men=0, epee_source='manual', epee_note='reported by a member' WHERE id=?", (vid,))
            st["not_men_epee"] += 1
        else:
            con.execute("UPDATE videos SET not_fencing=1 WHERE id=?", (vid,))
            st["hidden"] += 1
        done.append(vid)
    con.commit()
    st["jobs_closed"] = drop_jobs(con)
    sql = "".join(f"UPDATE video_reports SET applied_at=datetime('now') WHERE video_id={v};\n" for v in done)
    return sql, st
