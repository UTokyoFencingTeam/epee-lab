"""Official athlete facts from fie.org (robots.txt allows all; we crawl politely, 1 page / 1.5 s).

The athlete page is server-rendered (Nuxt). Its __NUXT_DATA__ payload is a devalue-encoded
array; we resolve it and pick the athlete object (keys id,name,weapon,gender,hand,...).
Handedness from FIE is stored as source='official'.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata

import httpx

from .. import config, db, jobs

_last = [0.0]
MIN_INTERVAL_S = 1.5


def _polite_get(url: str) -> httpx.Response:
    """At most one fie.org request per 1.5 s — across processes too (daily run + a manual crawl):
    the timestamp of the last request lives in a small flock-protected file."""
    import fcntl
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        f = open(config.DATA_DIR / ".fie_rate", "a+")
    except OSError:
        f = None
    try:
        if f:
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            try:
                _last[0] = max(_last[0], float(f.read().strip() or 0))
            except ValueError:
                pass
        wait = MIN_INTERVAL_S - (time.time() - _last[0])
        if wait > 0:
            time.sleep(min(wait, MIN_INTERVAL_S))
        _last[0] = time.time()
        if f:
            f.seek(0)
            f.truncate()
            f.write(repr(_last[0]))
            f.flush()
    finally:
        if f:
            f.close()   # releases the lock; the request itself runs outside it
    return httpx.get(url, headers={"User-Agent": config.USER_AGENT}, timeout=30, follow_redirects=True)


def _devalue(arr: list):
    cache: dict[int, object] = {}

    def res(i):
        if not isinstance(i, int) or i < 0:
            return None
        if i in cache:
            return cache[i]
        v = arr[i]
        if isinstance(v, dict):
            out: dict = {}
            cache[i] = out
            for k, j in v.items():
                out[k] = res(j)
            return out
        if isinstance(v, list):
            if v and isinstance(v[0], str) and v[0] in ("ShallowReactive", "Reactive", "Ref", "ShallowRef"):
                r = res(v[1])
                cache[i] = r
                return r
            out_l: list = []
            cache[i] = out_l
            out_l.extend(res(j) for j in v)
            return out_l
        cache[i] = v
        return v

    return res


def parse_athlete(html: str) -> dict | None:
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return None
    arr = json.loads(m.group(1))
    res = _devalue(arr)
    for i, v in enumerate(arr):
        if isinstance(v, dict) and {"id", "name", "weapon", "gender", "hand"} <= set(v):
            a = res(i)
            if isinstance(a, dict) and isinstance(a.get("id"), int):
                return a
    return None


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^A-Za-z ]+", " ", s).upper()
    return re.sub(r"\s+", " ", s).strip()


def upsert_fencer(a: dict, con=None) -> int:
    con = con or db.get()
    hand = {"L": "L", "R": "R"}.get((a.get("hand") or "").upper()[:1])
    last = a.get("lastName") or ""
    first = a.get("firstName") or ""
    name = a.get("name") or f"{last} {first}".strip()
    country = a.get("countryCode") or a.get("country")
    row = con.execute("SELECT id FROM fencers WHERE fie_id=?", (a["id"],)).fetchone()
    vals = (name, last, first, country, a.get("dateOfBirth") or a.get("date"), hand,
            "official" if hand else None, a.get("height") if isinstance(a.get("height"), int) else None,
            a.get("rank") if isinstance(a.get("rank"), int) else None)
    if row:
        fid = row[0]
        # FIE leaves most heights empty: keep one Wikidata filled in instead of erasing it
        con.execute("UPDATE fencers SET name=?,last_name=?,first_name=?,country=?,birth_date=?,hand=?,hand_source=?,"
                    "height_source=CASE WHEN ? IS NULL THEN height_source ELSE 'fie' END,height=COALESCE(?,height),rank=?,updated_at=datetime('now') WHERE id=?",
                    (*vals[:7], vals[7], vals[7], vals[8], fid))
    else:
        fid = con.execute("INSERT INTO fencers(name,last_name,first_name,country,birth_date,hand,hand_source,height,rank,fie_id,height_source) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (*vals, a["id"], "fie" if vals[7] is not None else None)).lastrowid
    # aliases for title matching
    for al in {norm(name), norm(f"{first} {last}"), norm(f"{last} {first}")}:
        if al:
            con.execute("INSERT OR IGNORE INTO fencer_aliases(alias,fencer_id) VALUES(?,?)", (al, fid))
    from ..classify.fencers import merge_into
    merge_into(con, fid)
    if hand:
        con.execute("UPDATE traits SET superseded=1 WHERE fencer_id=? AND trait='hand' AND bout_id IS NULL AND source='official'", (fid,))
        con.execute("INSERT INTO traits(fencer_id,trait,value,source,confidence,evidence) VALUES(?,?,?,?,?,?)",
                    (fid, "hand", hand, "official", 1.0, f"https://fie.org/athletes/{a['id']}"))
    con.commit()
    return fid


@jobs.handler("fie_athlete")
def job_fie_athlete(p: dict, job_id: int) -> None:
    fie_id = int(p["fie_id"])
    r = _polite_get(f"https://fie.org/athletes/{fie_id}")
    if r.status_code == 404:
        return
    if r.status_code in (429, 503):
        raise jobs.Retry(f"HTTP {r.status_code}", 900)
    r.raise_for_status()
    a = parse_athlete(r.text)
    if not a:
        raise ValueError("athlete payload not found")
    # men's épée only (any category). weapon codes: E/F/S ; gender M/F
    if str(a.get("weapon", "")).upper().startswith("E") and str(a.get("gender", "")).upper().startswith("M"):
        upsert_fencer(a)


def enqueue_from_fency_sitemaps(paths: list[str]) -> int:
    ids: set[int] = set()
    for p in paths:
        ids.update(int(x) for x in re.findall(r"fency\.events/fencers/FIE(\d+)", open(p).read()))
    n = 0
    con = db.get()
    for i in sorted(ids, reverse=True):  # newer ids first
        n += jobs.enqueue("fie_athlete", str(i), {"fie_id": i}, priority=200, max_attempts=3, con=con)
    return n
