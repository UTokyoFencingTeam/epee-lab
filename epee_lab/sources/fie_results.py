"""Official FIE men's épée results (individual + team): direct-elimination tableaux and pools.

Source: the public JSON API that fie.org's own (Nuxt) pages call — no auth, robots.txt allows all:

  GET /api/fie/competitions?season=Y&weapon=E&gender=M&pageSize=200     competition list of a season
  GET /api/fie/competition/{season}/{competitionId}                      details incl. tableauList (round names)
  GET /api/fie/competition/{season}/{competitionId}/results/tableau      DE bracket: both fencers (FIE ids), scores, winner
  GET /api/fie/competition/{season}/{competitionId}/results/pools        pool sheets

Every request goes through fie._polite_get (>= 1.5 s apart, also across processes). The crawl is two
job kinds on the durable queue, so it can be interrupted and resumed at any point:

  fie_results_season  key "<season>"            → lists competitions, enqueues one job per competition
  fie_results_comp    key "<season>-<compId>"   → stores that competition's bouts in official_bouts

Team matches only expose the two nations and the match score (no relay legs); their fencer ids are NULL.
"""
from __future__ import annotations

import datetime as dt
import logging
import re

from .. import db, jobs
from . import fie

log = logging.getLogger("fie_results")

API = "https://fie.org/api/fie"
KINDS = ["fie_results_season", "fie_results_comp"]
FIRST_SEASON = 2010

# FIE competitionCategory → our level vocabulary (vocab.LEVELS)
_LEVEL = {"JO": "OG", "CHM": "WCH", "GP": "GP", "A": "WC", "CHZ": "ZONAL"}


def current_season(today: dt.date | None = None) -> int:
    """FIE seasons run September → August and are named after the year they end in."""
    d = today or dt.date.today()
    return d.year + 1 if d.month >= 9 else d.year


def public_url(season: int, comp_id: int) -> str:
    return f"https://fie.org/competitions/{season}/{comp_id}"


def level_of(fie_level: str | None, category: str | None) -> str:
    if (category or "").upper() in ("J", "C"):
        return "JR"
    if (category or "").upper() not in ("S", ""):
        return "OTHER"       # veterans etc.
    return _LEVEL.get((fie_level or "").upper(), "OTHER")


# ---------------- parsing (pure functions; tested from fixtures) ----------------
def parse_competitions(payload: dict) -> list[dict]:
    """Competition list → rows for official_competitions (men's épée only)."""
    out = []
    for it in payload.get("items") or []:
        if str(it.get("weapon", "")).upper() != "E" or str(it.get("gender", "")).upper() != "M":
            continue
        if it.get("competitionId") is None or it.get("season") is None:
            continue
        season, cid = int(it["season"]), int(it["competitionId"])
        out.append({
            "competition_key": f"{season}-{cid}", "season": season, "comp_id": cid,
            "name": (it.get("name") or "").strip(), "team": 1 if str(it.get("type", "")).upper() == "E" else 0,
            "category": it.get("category"), "fie_level": it.get("competitionCategory"),
            "level": level_of(it.get("competitionCategory"), it.get("category")),
            "city": (it.get("location") or "").strip() or None, "country": it.get("federation"),
            "start_date": it.get("startDate"), "end_date": it.get("endDate") or it.get("startDate"),
            "url": public_url(season, cid),
        })
    return out


_PLACE_RANGE = re.compile(r"(\d+)\s*[-–]\s*(\d+)")
_PLACE_ONE = re.compile(r"(\d+)\s*(?:e|è|ème|eme|er|st|nd|rd|th)?\s*place|place\s*(\d+)", re.I)


def round_code(name: str | None, size: int | None) -> str | None:
    """'Final' → F, 'Tableau of 64' → T64, '3e place' → BRONZE, 'Tableau 5-8 de 4' → P5-8, '7e place' → P7."""
    name = name or ""
    m = _PLACE_RANGE.search(name)
    if m:
        return f"P{m.group(1)}-{m.group(2)}"
    m = _PLACE_ONE.search(name)
    if m:
        n = int(m.group(1) or m.group(2))
        return "BRONZE" if n == 3 else f"P{n}"
    if not size:
        m = re.search(r"(\d+)", name)
        size = int(m.group(1)) if m else None
    if not size:
        return None
    return {2: "F", 4: "SF", 8: "QF"}.get(size, f"T{size}")


def _int(v) -> int | None:
    try:
        return int(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _clean(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def parse_tableau(payload: dict, tableau_list: list[dict] | None, team: bool) -> list[dict]:
    """DE bracket → bout dicts. Byes and unplayed slots (no opponent / no result at all) are skipped."""
    names = {t.get("tableId"): t for t in (tableau_list or [])}
    out = []
    for suite in payload.get("tableau") or []:
        for table_id, matches in (suite.get("rounds") or {}).items():
            meta = names.get(table_id) or {}
            size = _int(meta.get("size")) or _int(re.sub(r"\D", "", table_id or ""))
            rnd = round_code(meta.get("name"), size)
            for seq, m in enumerate(matches or []):
                f1, f2 = m.get("fencer1") or {}, m.get("fencer2") or {}
                n1, n2 = _clean(f1.get("name")), _clean(f2.get("name"))
                if m.get("isBye") or not n1 or not n2 or "BYE" in (n1.upper(), n2.upper()):
                    continue
                i1, i2 = _int(f1.get("id")), _int(f2.get("id"))
                if not team and (i1 is None or i2 is None):
                    continue
                s1, s2 = _int(f1.get("score")), _int(f2.get("score"))
                w = "a" if f1.get("isWinner") else "b" if f2.get("isWinner") else None
                if w is None and s1 is None and s2 is None:
                    continue      # not fenced yet
                out.append({"round": rnd, "table_id": table_id, "seq": seq,
                            "fencer_a_fie_id": None if team else i1, "fencer_b_fie_id": None if team else i2,
                            "fencer_a_name": n1, "fencer_b_name": n2,
                            "country_a": f1.get("nationality") or None, "country_b": f2.get("nationality") or None,
                            "score_a": s1, "score_b": s2, "winner": w})
    return out


def parse_pools(payload: dict) -> list[dict]:
    """Pool sheets → one bout per pair. rows[i].matches[j] is what fencer i scored against fencer j."""
    out = []
    for pool in payload.get("pools") or []:
        rows = pool.get("rows") or []
        pid = pool.get("poolId")
        n = len(rows)
        for i in range(n):
            for j in range(i + 1, n):
                a, b = rows[i], rows[j]
                ma = (a.get("matches") or [])[j] if j < len(a.get("matches") or []) else None
                mb = (b.get("matches") or [])[i] if i < len(b.get("matches") or []) else None
                if not ma or not mb:
                    continue
                ia, ib = _int(a.get("fencerId")), _int(b.get("fencerId"))
                if ia is None or ib is None:
                    continue
                w = "a" if ma.get("v") else "b" if mb.get("v") else None
                out.append({"round": "POOL", "table_id": f"P{pid}", "seq": i * 100 + j,
                            "fencer_a_fie_id": ia, "fencer_b_fie_id": ib,
                            "fencer_a_name": _clean(a.get("name")), "fencer_b_name": _clean(b.get("name")),
                            "country_a": a.get("nationality") or None, "country_b": b.get("nationality") or None,
                            "score_a": _int(ma.get("score")), "score_b": _int(mb.get("score")), "winner": w})
    return out


# ---------------- storage ----------------
_COMP_COLS = ("season", "comp_id", "name", "team", "category", "level", "fie_level", "city", "country",
              "start_date", "end_date", "url")


def upsert_competition(con, c: dict) -> None:
    con.execute(
        f"INSERT INTO official_competitions(competition_key,{','.join(_COMP_COLS)}) VALUES(?{',?' * len(_COMP_COLS)}) "
        f"ON CONFLICT(competition_key) DO UPDATE SET {','.join(f'{k}=excluded.{k}' for k in _COMP_COLS)}",
        (c["competition_key"], *[c.get(k) for k in _COMP_COLS]))


def store_bouts(con, comp, bouts: list[dict]) -> int:
    """Upsert a competition's bouts on the natural key (competition, table, position) so ids — and the
    video links pointing at them — stay stable on re-crawl. Rows that vanished upstream are removed."""
    stamp = con.execute("SELECT strftime('%Y-%m-%d %H:%M:%f','now')").fetchone()[0]
    for b in bouts:
        con.execute(
            "INSERT INTO official_bouts(competition_key,competition_name,season,date,city,country,level,category,team,"
            "round,table_id,seq,fencer_a_fie_id,fencer_b_fie_id,fencer_a_name,fencer_b_name,country_a,country_b,"
            "score_a,score_b,winner,url,fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(competition_key,table_id,seq) DO UPDATE SET competition_name=excluded.competition_name,"
            "season=excluded.season,date=excluded.date,city=excluded.city,country=excluded.country,level=excluded.level,"
            "category=excluded.category,team=excluded.team,round=excluded.round,"
            "fencer_a_fie_id=excluded.fencer_a_fie_id,fencer_b_fie_id=excluded.fencer_b_fie_id,"
            "fencer_a_name=excluded.fencer_a_name,fencer_b_name=excluded.fencer_b_name,"
            "country_a=excluded.country_a,country_b=excluded.country_b,score_a=excluded.score_a,score_b=excluded.score_b,"
            "winner=excluded.winner,url=excluded.url,fetched_at=excluded.fetched_at",
            (comp["competition_key"], comp["name"], comp["season"], comp["start_date"], comp["city"], comp["country"],
             comp["level"], comp["category"], comp["team"], b["round"], b["table_id"], b["seq"],
             b["fencer_a_fie_id"], b["fencer_b_fie_id"], b["fencer_a_name"], b["fencer_b_name"],
             b["country_a"], b["country_b"], b["score_a"], b["score_b"], b["winner"], comp["url"], stamp))
    if bouts:   # an empty answer never wipes what we already have
        stale = [r[0] for r in con.execute(
            "SELECT id FROM official_bouts WHERE competition_key=? AND fetched_at<?", (comp["competition_key"], stamp))]
        for oid in stale:
            con.execute("UPDATE bouts SET official_bout_id=NULL WHERE official_bout_id=?", (oid,))
            con.execute("DELETE FROM official_bouts WHERE id=?", (oid,))
    return len(bouts)


def enqueue_unknown_athletes(con, bouts: list[dict]) -> int:
    """Athletes we have never crawled go through the existing fie_athlete job (full official profile,
    men's épée check, merge of provisional fencers) — we never create fencer rows from a bare name here."""
    ids = {i for b in bouts if b["round"] != "POOL" for i in (b["fencer_a_fie_id"], b["fencer_b_fie_id"]) if i}
    n = 0
    for i in sorted(ids):
        if con.execute("SELECT 1 FROM fencers WHERE fie_id=?", (i,)).fetchone():
            continue
        n += jobs.enqueue("fie_athlete", str(i), {"fie_id": i}, priority=300, max_attempts=3, con=con)
    return n


# ---------------- network ----------------
def _get_json(url: str) -> dict | None:
    r = fie._polite_get(url)
    if r.status_code == 404:
        return None
    if r.status_code in (429, 502, 503, 504):
        raise jobs.Retry(f"HTTP {r.status_code}", 900)
    r.raise_for_status()
    return r.json()


def fetch_season(season: int) -> list[dict]:
    comps: dict[str, dict] = {}
    page = 1
    while page <= 20:
        d = _get_json(f"{API}/competitions?season={season}&weapon=E&gender=M&pageSize=200&page={page}") or {}
        items = d.get("items") or []
        for c in parse_competitions(d):
            comps[c["competition_key"]] = c
        got = (page - 1) * int(d.get("pageSize") or 200) + len(items)
        if not items or got >= int(d.get("totalFound") or 0):
            break
        page += 1
    return list(comps.values())


def _needs_crawl(row, refresh: bool, today: str) -> bool:
    if row["start_date"] and row["start_date"] > today:
        return False                      # not held yet
    if row["status"] == "new":
        return True
    if not refresh:
        return False
    # refresh (daily run): recent competitions may still be filling in; old empty ones are final
    recent = (row["end_date"] or row["start_date"] or "") >= (dt.date.fromisoformat(today) - dt.timedelta(days=45)).isoformat()
    return recent


@jobs.handler("fie_results_season")
def job_season(p: dict, job_id: int) -> None:
    season = int(p["season"])
    refresh = bool(p.get("refresh"))
    comps = fetch_season(season)
    con = db.get()
    for c in comps:
        upsert_competition(con, c)
    con.commit()
    today = dt.date.today().isoformat()
    n = 0
    for row in con.execute("SELECT * FROM official_competitions WHERE season=? ORDER BY start_date DESC", (season,)).fetchall():
        if _needs_crawl(row, refresh, today):
            n += jobs.enqueue("fie_results_comp", row["competition_key"], {"season": season, "comp_id": row["comp_id"]},
                              priority=150, max_attempts=4, reset=True, con=con)
    log.info("season %s: %d competitions, %d queued", season, len(comps), n)


@jobs.handler("fie_results_comp")
def job_comp(p: dict, job_id: int) -> None:
    season, cid = int(p["season"]), int(p["comp_id"])
    key = f"{season}-{cid}"
    con = db.get()
    detail = _get_json(f"{API}/competition/{season}/{cid}")
    if detail and not con.execute("SELECT 1 FROM official_competitions WHERE competition_key=?", (key,)).fetchone():
        for c in parse_competitions({"items": [detail]}):
            upsert_competition(con, c)
    con.commit()
    comp = con.execute("SELECT * FROM official_competitions WHERE competition_key=?", (key,)).fetchone()
    if not comp:
        return
    bouts: list[dict] = []
    n_pool = 0
    tl = (detail or {}).get("tableauList") or []
    if tl:
        tab = _get_json(f"{API}/competition/{season}/{cid}/results/tableau") or {}
        bouts = parse_tableau(tab, tl, bool(comp["team"]))
        if not comp["team"]:
            pools = parse_pools(_get_json(f"{API}/competition/{season}/{cid}/results/pools") or {})
            n_pool = len(pools)
            bouts += pools
    with db.tx(con):
        store_bouts(con, comp, bouts)
        if bouts or comp["status"] != "done":
            con.execute("UPDATE official_competitions SET status=?, n_tableau=?, n_pool=?, crawled_at=datetime('now') "
                        "WHERE competition_key=?", ("done" if bouts else "no_results", len(bouts) - n_pool, n_pool, key))
    enqueue_unknown_athletes(con, bouts)
    log.info("%s %s %s: %d DE + %d pool bouts", key, comp["name"], comp["city"], len(bouts) - n_pool, n_pool)


def enqueue_seasons(seasons: list[int], refresh: bool = False) -> int:
    con = db.get()
    n = 0
    for s in sorted(set(seasons), reverse=True):     # newest first
        n += jobs.enqueue("fie_results_season", str(s), {"season": s, "refresh": refresh},
                          priority=min(149, 130 + max(0, current_season() - s)), max_attempts=4, reset=True, con=con)
    return n


def parse_seasons(spec: str) -> list[int]:
    """'2010-2026' / '2024' / '2019,2022-2024' / 'current'."""
    out: list[int] = []
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part == "current":
            out.append(current_season())
        elif "-" in part:
            a, b = part.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    return out


def stats(con=None) -> dict:
    con = con or db.get()
    one = lambda q: con.execute(q).fetchone()[0]  # noqa: E731
    return {
        "competitions": one("SELECT COUNT(*) FROM official_competitions"),
        "competitions_with_results": one("SELECT COUNT(*) FROM official_competitions WHERE status='done'"),
        "official_bouts": one("SELECT COUNT(*) FROM official_bouts"),
        "de_individual": one("SELECT COUNT(*) FROM official_bouts WHERE team=0 AND round!='POOL'"),
        "pool": one("SELECT COUNT(*) FROM official_bouts WHERE round='POOL'"),
        "team": one("SELECT COUNT(*) FROM official_bouts WHERE team=1"),
        "seasons": [r[0] for r in con.execute("SELECT DISTINCT season FROM official_bouts ORDER BY season")],
        "linked_video_bouts": one("SELECT COUNT(*) FROM bouts WHERE official_bout_id IS NOT NULL"),
    }
