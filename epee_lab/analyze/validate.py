"""Consistency checks on AI-extracted bouts. Problems lower confidence and flag `needs_review`;
nothing is deleted or 'corrected' automatically (no fabrication)."""
from __future__ import annotations

import re

from .. import db


def _parse_score(s: str | None):
    if not s:
        return None
    m = re.match(r"\s*(\d{1,2})\s*[-–:]\s*(\d{1,2})\s*$", s)
    return (int(m.group(1)), int(m.group(2))) if m else None


def check_bout(con, b) -> list[str]:
    issues: list[str] = []
    touches = con.execute("SELECT * FROM touches WHERE bout_id=? ORDER BY t", (b["id"],)).fetchall()
    is_team = (b["round"] or "").upper() == "TEAM"
    cap = 45 if is_team else 15
    for v in (b["score_a"], b["score_b"]):
        if v is not None and (v < 0 or v > cap):
            issues.append(f"スコアが範囲外({v})")
    if b["fencer_a_id"] and b["fencer_a_id"] == b["fencer_b_id"]:
        issues.append("同一選手が両側に登録")
    if b["t_start"] is not None and b["t_end"] is not None and b["t_end"] < b["t_start"]:
        issues.append("終了時刻が開始より前")
    prev = (0, 0)
    for t in touches:
        sc = _parse_score(t["score_after"])
        if sc:
            if sc[0] < prev[0] or sc[1] < prev[1]:
                issues.append(f"{t['t']}秒: スコアが減少({prev[0]}-{prev[1]}→{sc[0]}-{sc[1]})")
            prev = sc
        if b["t_start"] is not None and t["t"] < b["t_start"] - 5:
            issues.append(f"{t['t']}秒: 試合開始前の得点")
        if b["t_end"] is not None and t["t"] > b["t_end"] + 5:
            issues.append(f"{t['t']}秒: 試合終了後の得点")
    if touches and b["score_a"] is not None and b["score_b"] is not None and not is_team:
        a = sum(1 for t in touches if t["scorer"] in ("A", "double"))
        bb = sum(1 for t in touches if t["scorer"] in ("B", "double"))
        # highlight videos legitimately skip touches: only flag when the list claims MORE than the final score
        if a > b["score_a"] or bb > b["score_b"]:
            issues.append(f"得点数({a}-{bb})が最終スコア({b['score_a']}-{b['score_b']})を超える")
        if prev != (0, 0) and prev != (b["score_a"], b["score_b"]):
            issues.append(f"最後の途中スコア({prev[0]}-{prev[1]})と最終スコア({b['score_a']}-{b['score_b']})が不一致")
    issues += official_mismatch(con, b)
    return issues


def official_mismatch(con, b) -> list[str]:
    """Final score vs the linked official FIE bout (oriented to the video bout's A/B order)."""
    if "official_bout_id" not in b.keys() or not b["official_bout_id"] or b["score_a"] is None or b["score_b"] is None:
        return []
    from ..classify.official import official_for_bout
    o = official_for_bout(con, b)
    if not o or o["score_a"] is None or o["score_b"] is None:
        return []
    if (b["score_a"], b["score_b"]) == (o["score_a"], o["score_b"]):
        return []
    return [f"公式結果(FIE)と最終スコアが不一致: 公式 {o['score_a']}-{o['score_b']}"]


def validate_video(con, video_id: int) -> int:
    flagged = 0
    for b in con.execute("SELECT * FROM bouts WHERE video_id=? AND source='ai'", (video_id,)).fetchall():
        issues = check_bout(con, b)
        if issues:
            flagged += 1
            conf = round((b["confidence"] or 0.5) * 0.6, 2) if not b["needs_review"] else b["confidence"]
            con.execute("UPDATE bouts SET needs_review=1, review_note=?, confidence=? WHERE id=?",
                        ("; ".join(dict.fromkeys(issues))[:800], conf, b["id"]))
        else:
            con.execute("UPDATE bouts SET needs_review=0, review_note=NULL WHERE id=?", (b["id"],))
    return flagged


def validate_all() -> dict:
    con = db.get()
    vids = [r[0] for r in con.execute("SELECT DISTINCT video_id FROM bouts WHERE source='ai'")]
    flagged = sum(validate_video(con, v) for v in vids)
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM bouts WHERE source='ai'").fetchone()[0]
    mism = con.execute("SELECT COUNT(*) FROM bouts WHERE source='ai' AND needs_review=1 AND review_note LIKE '%公式結果(FIE)%'").fetchone()[0]
    return {"ai_bouts": total, "needs_review": flagged, "official_mismatch": mism}
