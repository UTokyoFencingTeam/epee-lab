"""Link video bouts to official FIE bouts (official_bouts) and expose the official result.

A video bout is linked only when both fencers are known FIE athletes and exactly one official bout
between them survives the hints we have (year / competition from the title, upload date, city, level,
round, score). Anything ambiguous stays unlinked — never a guess.

Provenance: the link itself never touches a bout's score. The only field copied is `round`, and only
when the bout has none and is not verified/manual (bouts.round_source='official' marks it, so it is
undone if the link goes away). The official score is shown next to the bout as source 'official'.
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata

from .. import db
from .rules import CITY_RE, ROUND_PATTERNS

PROTECTED = ("verified", "manual", "official")
_YEAR = re.compile(r"(?<!\d)(19[89]\d|20[0-3]\d)(?!\d)")


def _fold(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def _letters(s: str | None) -> str:
    return re.sub(r"[^a-z]", "", _fold(s))


# title city → FIE "location" spellings that do not contain it (Challenge Monal "Paris" is fenced in Saint-Maur)
_CITY_ALIASES = {"paris": ("saintmaur", "saintmaurdesfosses"), "kiev": ("kyiv",), "kyiv": ("kiev",),
                 "singapore": ("singapour",), "algiers": ("alger",), "cairo": ("lecaire",), "moscow": ("moscou",)}

_FIE_LEVEL = {"JO": "OG", "CHM": "WCH", "GP": "GP", "A": "WC", "CHZ": "ZONAL"}
_RELAY = re.compile(r"^\s*\d{1,2}\s*/\s*\d{1,2}\s*$")     # "3/9": a leg of a team match — never an individual bout

# titles often say "World Cup" for a Grand Prix and vice versa → same group
_LEVEL_GROUP = {"GP": "CUP", "WC": "CUP"}


def norm_round(r: str | None) -> str | None:
    """Free-text round ('Semi-Final 2', 'Table of 32', 'Gold Medal Bout') → F | SF | QF | T16 | ... | None."""
    if not r:
        return None
    u = r.strip().upper()
    if re.fullmatch(r"F|SF|QF|BRONZE|POOL|T\d{1,3}", u):
        return u
    m = re.search(r"(?:TABLE(?:AU)? (?:OF|DE) |LAST |ROUND OF |\bT)(\d{1,3})\b", u)
    if m:
        return {2: "F", 4: "SF", 8: "QF"}.get(int(m.group(1)), f"T{m.group(1)}")
    for p, code in ROUND_PATTERNS:
        if code != "TEAM" and re.search(p, r, re.I):
            return code
    return None


_GENERIC = {"coupe", "monde", "championnats", "championnat", "championship", "championships", "world", "grand", "tournoi",
            "satellite", "satelite", "challenge", "olympiques", "juniors", "junior", "cadets", "cadet", "equipes", "europe",
            "games", "asiatiques", "afrique", "panamericains", "qualification", "veterans", "trophee", "trophy", "international"}
_TITLE_ROUND = re.compile(r"(?<![A-Za-z0-9])(?:[LTP]|Table of |Tableau de |Last |Round of )(\d{1,3})(?![A-Za-z0-9])")


def title_round(title: str) -> str | None:
    """'L16' / 'T32' / 'P256' / 'Table of 64' in a title → T16 / T32 / T256 / T64 (L8 → QF, L4 → SF, L2 → F)."""
    m = _TITLE_ROUND.search(title or "")
    if not m:
        return None
    n = int(m.group(1))
    if n not in (2, 4, 8, 16, 32, 64, 128, 256, 512):
        return None
    return {2: "F", 4: "SF", 8: "QF"}.get(n, f"T{n}")


def _date(s: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def pick(bout, video, comps: list, cands: list) -> tuple[object | None, str]:
    """Choose the one official bout for a video bout, or (None, reason)."""
    if not cands:
        return None, "no official bout"
    if (bout["round"] or "").strip().upper() == "TEAM" or _RELAY.match(bout["round"] or ""):
        return None, "team match leg"
    title = video["title"] or ""
    published = _date(video["published_at"])
    years = {int(y) for y in _YEAR.findall(title)} | {c["year"] for c in comps if c["year"]}
    # an official bout cannot be newer than the video showing it (1 day slack for time zones)
    if published:
        cands = [c for c in cands if not _date(c["date"]) or _date(c["date"]) <= published + dt.timedelta(days=1)]
        if not cands:
            return None, "official bouts are newer than the video"
    if years:
        def year_ok(c):
            if c["season"] in years or ((c["date"] or "")[:4].isdigit() and int(c["date"][:4]) in years):
                return True
            return c["level"] == "OG" and c["season"] and c["season"] - 1 in years   # "Tokyo 2020" was fenced in 2021

        cands = [c for c in cands if year_ok(c)]
        if not cands:
            return None, "year hint does not match"
    # a city / level named by the title (or the video's competition) must not contradict the official bout
    hint_cities = {_letters(m) for m in CITY_RE.findall(title)} | {_letters(c["city"]) for c in comps if c["city"]}
    hint_levels = {c["level"] for c in comps if c["level"]}

    def compatible(c):
        cc = _letters(c["city"])
        if hint_cities and cc and not any(h and (h in cc or cc in h or cc in _CITY_ALIASES.get(h, ())) for h in hint_cities):
            return False
        if hint_levels and c["level"] and c["level"] != "OTHER":
            if "NATIONAL" in hint_levels and len(hint_levels) == 1:
                return False                      # national events are not FIE competitions
            groups = {_LEVEL_GROUP.get(lv, lv) for lv in hint_levels - {"NATIONAL", "OTHER"}}
            # a junior event is both 'JR' and its base level ("Junior World Championships" → JR + WCH)
            own = {c["level"], _FIE_LEVEL.get(c["fie_level"] or "", c["level"])}
            if groups and not groups & {_LEVEL_GROUP.get(lv, lv) for lv in own}:
                return False
        return True

    cands = [c for c in cands if compatible(c)]
    if not cands:
        return None, "city/level hint does not match"
    exact = [c for c in cands if _same_score(bout, c)]

    def soon(c, days=60):
        d = _date(c["date"])
        return bool(published and d and 0 <= (published - d).days <= days)

    if len(cands) == 1:
        c = cands[0]
        # without any year hint a lone candidate may just be the only meeting we happen to hold
        # (tableaux exist from ~2017): require the upload to follow the event, or the same score
        if years or soon(c) or exact:
            return c, "unique"
        return None, "single candidate but no year/date/score support"
    ftitle = _fold(title)
    cities = {_fold(c["city"]) for c in comps if c["city"]}
    levels = {c["level"] for c in comps if c["level"]}
    rnd = norm_round(bout["round"]) if (bout["round_source"] or "") != "official" else None
    if rnd is None and video["n_bouts"] == 1:
        rnd = title_round(title)          # "… SME - L16 - A v B": only trusted when the video is that one bout
    name_words = lambda c: {w for w in re.findall(r"[a-z]{5,}", _fold(c["competition_name"])) if w not in _GENERIC}  # noqa: E731
    filters = [
        ("name", lambda c: any(w in ftitle for w in name_words(c))),
        ("city", lambda c: bool(c["city"]) and len(c["city"]) >= 4 and (
            _fold(c["city"]) in ftitle or _fold(c["city"]) in cities
            or any(_letters(c["city"]) in _CITY_ALIASES.get(h, ()) for h in hint_cities))),
        ("level", lambda c: c["level"] in levels),
        ("round", lambda c: rnd is not None and c["round"] == rnd),
        ("date", soon),
        ("elimination", lambda c: c["round"] != "POOL"),
        ("score", lambda c: c in exact),
    ]
    used = []
    for name, f in filters:
        keep = [c for c in cands if f(c)]
        if keep and len(keep) < len(cands):
            cands = keep
            used.append(name)
        if len(cands) == 1:
            return cands[0], "+".join(used)
    return None, f"ambiguous ({len(cands)} official bouts)"


def _same_score(bout, c) -> bool:
    if bout["score_a"] is None or bout["score_b"] is None or c["score_a"] is None or c["score_b"] is None:
        return False
    return {(bout["score_a"], bout["score_b"])} <= {(c["score_a"], c["score_b"]), (c["score_b"], c["score_a"])}


def link_all(con=None) -> dict:
    """(Re)compute bouts.official_bout_id for every video bout. Idempotent."""
    con = con or db.get()
    stats = {"video_bouts": 0, "both_fie_ids": 0, "linked": 0, "ambiguous": 0, "no_official": 0, "rounds_filled": 0, "unlinked": 0}
    rows = con.execute(
        "SELECT b.*, fa.fie_id fie_a, fb.fie_id fie_b FROM bouts b "
        "LEFT JOIN fencers fa ON fa.id=b.fencer_a_id LEFT JOIN fencers fb ON fb.id=b.fencer_b_id").fetchall()
    for b in rows:
        stats["video_bouts"] += 1
        chosen = None
        if b["fie_a"] and b["fie_b"] and b["fie_a"] != b["fie_b"]:
            stats["both_fie_ids"] += 1
            video = con.execute("SELECT title, published_at, competition_id, (SELECT COUNT(*) FROM bouts x WHERE x.video_id=videos.id) n_bouts "
                                "FROM videos WHERE id=?", (b["video_id"],)).fetchone()
            comp_ids = [i for i in {b["competition_id"], video["competition_id"]} if i]
            comps = [con.execute("SELECT * FROM competitions WHERE id=?", (i,)).fetchone() for i in comp_ids]
            cands = con.execute(
                "SELECT o.*, oc.fie_level FROM official_bouts o LEFT JOIN official_competitions oc USING(competition_key) "
                "WHERE o.team=0 AND ((o.fencer_a_fie_id=? AND o.fencer_b_fie_id=?) "
                "OR (o.fencer_a_fie_id=? AND o.fencer_b_fie_id=?))", (b["fie_a"], b["fie_b"], b["fie_b"], b["fie_a"])).fetchall()
            chosen, why = pick(b, video, [c for c in comps if c], cands)
            if chosen is None:
                stats["no_official" if not cands else "ambiguous"] += 1
        new_id = chosen["id"] if chosen is not None else None
        if new_id != b["official_bout_id"]:
            con.execute("UPDATE bouts SET official_bout_id=? WHERE id=?", (new_id, b["id"]))
            if new_id is None:
                stats["unlinked"] += 1
        filled = (b["round_source"] or "") == "official"
        if chosen is not None:
            stats["linked"] += 1
            if chosen["round"] and b["source"] not in PROTECTED and (filled or not (b["round"] or "").strip()):
                if b["round"] != chosen["round"] or not filled:
                    con.execute("UPDATE bouts SET round=?, round_source='official' WHERE id=?", (chosen["round"], b["id"]))
                    stats["rounds_filled"] += 1
        elif filled:   # link gone → take back the round we had copied from it
            if b["source"] not in PROTECTED:
                con.execute("UPDATE bouts SET round=NULL, round_source=NULL WHERE id=?", (b["id"],))
            else:
                con.execute("UPDATE bouts SET round_source=NULL WHERE id=?", (b["id"],))
    con.commit()
    return stats


def official_for_bout(con, b) -> dict | None:
    """Official result oriented like the video bout (score_a belongs to the bout's fencer A)."""
    oid = b["official_bout_id"] if "official_bout_id" in b.keys() else None
    if not oid:
        return None
    o = con.execute("SELECT * FROM official_bouts WHERE id=?", (oid,)).fetchone()
    if not o:
        return None
    fa = con.execute("SELECT fie_id FROM fencers WHERE id=?", (b["fencer_a_id"],)).fetchone() if b["fencer_a_id"] else None
    swapped = bool(fa and fa["fie_id"] is not None and fa["fie_id"] == o["fencer_b_fie_id"] and fa["fie_id"] != o["fencer_a_fie_id"])
    sa, sb = (o["score_b"], o["score_a"]) if swapped else (o["score_a"], o["score_b"])
    winner = {"a": "B" if swapped else "A", "b": "A" if swapped else "B"}.get(o["winner"] or "")
    return {"id": o["id"], "source": "official", "competition_name": o["competition_name"], "season": o["season"],
            "date": o["date"], "city": o["city"], "country": o["country"], "level": o["level"], "category": o["category"],
            "round": o["round"], "score_a": sa, "score_b": sb, "winner": winner, "url": o["url"], "swapped": swapped,
            "fencer_a_name": o["fencer_b_name"] if swapped else o["fencer_a_name"],
            "fencer_b_name": o["fencer_a_name"] if swapped else o["fencer_b_name"]}


def fencer_official(con, fie_id: int | None, limit: int = 300) -> dict | None:
    """Official elimination bouts of one athlete (newest first), seen from that athlete's side."""
    if not fie_id:
        return None
    rec = con.execute(
        "SELECT SUM(CASE WHEN round!='POOL' AND ((fencer_a_fie_id=?1 AND winner='a') OR (fencer_b_fie_id=?1 AND winner='b')) THEN 1 ELSE 0 END),"
        " SUM(CASE WHEN round!='POOL' AND ((fencer_a_fie_id=?1 AND winner='b') OR (fencer_b_fie_id=?1 AND winner='a')) THEN 1 ELSE 0 END),"
        " SUM(CASE WHEN round='POOL' AND ((fencer_a_fie_id=?1 AND winner='a') OR (fencer_b_fie_id=?1 AND winner='b')) THEN 1 ELSE 0 END),"
        " SUM(CASE WHEN round='POOL' AND ((fencer_a_fie_id=?1 AND winner='b') OR (fencer_b_fie_id=?1 AND winner='a')) THEN 1 ELSE 0 END)"
        " FROM official_bouts WHERE team=0 AND (fencer_a_fie_id=?1 OR fencer_b_fie_id=?1)", (fie_id,)).fetchone()
    if not any(rec):
        return None
    bouts = []
    for o in con.execute(
            "SELECT o.*, f.id opp_local_id FROM official_bouts o "
            "LEFT JOIN fencers f ON f.fie_id = CASE WHEN o.fencer_a_fie_id=?1 THEN o.fencer_b_fie_id ELSE o.fencer_a_fie_id END "
            "WHERE o.team=0 AND o.round!='POOL' AND (o.fencer_a_fie_id=?1 OR o.fencer_b_fie_id=?1) "
            "ORDER BY o.date DESC, o.id DESC LIMIT ?2", (fie_id, limit)):
        me_a = o["fencer_a_fie_id"] == fie_id
        video = con.execute("SELECT video_id, t_start FROM bouts WHERE official_bout_id=? ORDER BY id LIMIT 1", (o["id"],)).fetchone()
        bouts.append({
            "id": o["id"], "date": o["date"], "season": o["season"], "competition_name": o["competition_name"],
            "city": o["city"], "country": o["country"], "level": o["level"], "category": o["category"], "round": o["round"],
            "opponent": {"id": o["opp_local_id"], "name": o["fencer_b_name"] if me_a else o["fencer_a_name"],
                         "country": o["country_b"] if me_a else o["country_a"],
                         "fie_id": o["fencer_b_fie_id"] if me_a else o["fencer_a_fie_id"]},
            "score": o["score_a"] if me_a else o["score_b"], "opp_score": o["score_b"] if me_a else o["score_a"],
            "won": None if not o["winner"] else (o["winner"] == "a") == me_a, "url": o["url"],
            "video_id": video["video_id"] if video else None, "t_start": video["t_start"] if video else None})
    return {"wins": rec[0] or 0, "losses": rec[1] or 0, "pool_wins": rec[2] or 0, "pool_losses": rec[3] or 0, "bouts": bouts}
