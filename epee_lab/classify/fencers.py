"""Provisional fencers from raw names in titles / AI output, merged into FIE records later.

A provisional fencer has fie_id NULL and provisional=1. It lets people search by fencer before the
official FIE record exists; when the FIE crawl brings the official record, bouts and traits are moved
over and the provisional row is deleted. Hand is never set on provisional fencers (no guessing).
"""
from __future__ import annotations

import re

from .. import db
from ..sources.fie import norm

ISO2_TO_IOC = {
    "FR": "FRA", "IT": "ITA", "HU": "HUN", "JP": "JPN", "KR": "KOR", "CN": "CHN", "US": "USA", "CH": "SUI", "DE": "GER",
    "UA": "UKR", "RU": "RUS", "EE": "EST", "IL": "ISR", "EG": "EGY", "VE": "VEN", "CZ": "CZE", "ES": "ESP", "PL": "POL",
    "NL": "NED", "CA": "CAN", "KZ": "KAZ", "HK": "HKG", "GB": "GBR", "BR": "BRA", "AR": "ARG", "CO": "COL", "MX": "MEX",
    "SE": "SWE", "NO": "NOR", "DK": "DEN", "FI": "FIN", "AT": "AUT", "BE": "BEL", "RO": "ROU", "BG": "BUL", "GR": "GRE",
    "TR": "TUR", "GE": "GEO", "AZ": "AZE", "BY": "BLR", "LV": "LAT", "LT": "LTU", "SK": "SVK", "SI": "SLO", "HR": "CRO",
    "RS": "SRB", "PT": "POR", "IE": "IRL", "AU": "AUS", "NZ": "NZL", "SG": "SGP", "TW": "TPE", "TH": "THA", "IN": "IND",
    "IR": "IRI", "KW": "KUW", "QA": "QAT", "SA": "KSA", "AE": "UAE", "TN": "TUN", "DZ": "ALG", "MA": "MAR", "SN": "SEN",
    "CL": "CHI", "PE": "PER", "CU": "CUB", "PR": "PUR", "UZ": "UZB", "KG": "KGZ", "MN": "MGL", "PH": "PHI", "MY": "MAS",
    "ID": "INA", "VN": "VIE", "LU": "LUX", "CY": "CYP", "MD": "MDA", "AM": "ARM",
}
TEAM_WORDS = {"FRANCE", "ITALY", "HUNGARY", "JAPAN", "KOREA", "CHINA", "USA", "SWITZERLAND", "GERMANY", "UKRAINE", "RUSSIA",
              "ESTONIA", "ISRAEL", "EGYPT", "CZECH", "CZECHIA", "SPAIN", "POLAND", "NETHERLANDS", "CANADA", "KAZAKHSTAN",
              "TEAM", "VENEZUELA", "BRAZIL", "GREAT BRITAIN", "HONG KONG", "SWEDEN", "NORWAY", "AUSTRIA", "ROMANIA"}
FLAG_RE = re.compile(r"([\U0001F1E6-\U0001F1FF]{2})")
CODE_RE = re.compile(r"\(([A-Z]{3})\)|\b([A-Z]{3})\s*$")


def _flag_to_ioc(s: str) -> str | None:
    m = FLAG_RE.search(s)
    if not m:
        return None
    iso = "".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in m.group(1))
    return ISO2_TO_IOC.get(iso)


def parse_raw(raw: str) -> tuple[str, str | None, str | None] | None:
    """→ (display name 'SURNAME Given', surname, country) or None if not a person's name."""
    country = None
    m = CODE_RE.search(raw)
    if m:
        country = m.group(1) or m.group(2)
    country = country or _flag_to_ioc(raw)
    name = FLAG_RE.sub(" ", raw)
    name = re.sub(r"\([A-Z]{3}\)", " ", name)
    if country:
        name = re.sub(rf"\b{country}\b\s*$", " ", name)
    name = re.sub(r"[^\w'’\- .]", " ", name).strip(" .-")
    name = re.sub(r"\s+", " ", name)
    toks = name.split()
    if not toks or len(toks) > 5 or any(ch.isdigit() for ch in name):
        return None
    if norm(name) in TEAM_WORDS or (len(toks) == 1 and len(toks[0]) < 3):
        return None
    caps = [t for t in toks if len(t) > 1 and t.isupper()]
    if caps:  # FIE style: SURNAME in capitals
        surname = " ".join(caps)
        given = " ".join(t for t in toks if t not in caps)
    elif len(toks) == 1:
        surname, given = toks[0], ""
    else:  # "Given Surname" (western order) is the common YouTube style
        surname, given = toks[-1], " ".join(toks[:-1])
    display = f"{surname.upper()} {given}".strip()
    return display, norm(surname), country


def _find_existing(con, display: str, surname: str, country: str | None) -> int | None:
    r = con.execute("SELECT fencer_id FROM fencer_aliases WHERE alias=?", (norm(display),)).fetchone()
    if r:
        return r[0]
    rows = con.execute("SELECT id, country FROM fencers WHERE last_name=? OR (provisional=1 AND name=?)",
                       (surname, display)).fetchall()
    if country:
        rows = [x for x in rows if x["country"] in (country, None)]
    return rows[0]["id"] if len(rows) == 1 else None


def materialize(con=None) -> dict:
    """Give every bout side with a raw name a fencer id (existing or provisional)."""
    con = con or db.get()
    made = linked = 0
    for b in con.execute("SELECT id, fencer_a_id, fencer_b_id, fencer_a_raw, fencer_b_raw FROM bouts").fetchall():
        for col, raw in (("fencer_a_id", b["fencer_a_raw"]), ("fencer_b_id", b["fencer_b_raw"])):
            if b[col] or not raw:
                continue
            p = parse_raw(raw)
            if not p:
                continue
            display, surname, country = p
            fid = _find_existing(con, display, surname, country)
            if not fid:
                fid = con.execute("INSERT INTO fencers(name,last_name,country,provisional) VALUES(?,?,?,1)",
                                  (display, surname, country)).lastrowid
                con.execute("INSERT OR IGNORE INTO fencer_aliases(alias,fencer_id) VALUES(?,?)", (norm(display), fid))
                made += 1
            con.execute(f"UPDATE bouts SET {col}=? WHERE id=?", (fid, b["id"]))
            linked += 1
    con.commit()
    return {"provisional_created": made, "sides_linked": linked}


def merge_into(con, official_id: int) -> int:
    """Move provisional fencers matching this official FIE fencer onto it."""
    f = con.execute("SELECT * FROM fencers WHERE id=?", (official_id,)).fetchone()
    if not f:
        return 0
    aliases = {r[0] for r in con.execute("SELECT alias FROM fencer_aliases WHERE fencer_id=?", (official_id,))}
    official_tokens = sorted(norm(f["name"]).split())
    cands = con.execute("SELECT * FROM fencers WHERE provisional=1 AND (country IS NULL OR country=?)", (f["country"],)).fetchall()
    n = 0
    for p in cands:
        p_alias = norm(p["name"])
        single_surname = p_alias == f["last_name"]
        same_tokens = sorted(p_alias.split()) == official_tokens  # order-free: "PARK Sangyoung" == "SANGYOUNG Park"
        # merge when full name matches, or surname-only provisional and this is the only official with that surname+country
        if p_alias in aliases or same_tokens or (single_surname and con.execute(
                "SELECT COUNT(*) FROM fencers WHERE provisional=0 AND last_name=? AND country=?",
                (f["last_name"], f["country"])).fetchone()[0] == 1):
            for col in ("fencer_a_id", "fencer_b_id"):
                con.execute(f"UPDATE bouts SET {col}=? WHERE {col}=?", (official_id, p["id"]))
            con.execute("UPDATE traits SET fencer_id=? WHERE fencer_id=?", (official_id, p["id"]))
            con.execute("UPDATE OR IGNORE fencer_aliases SET fencer_id=? WHERE fencer_id=?", (official_id, p["id"]))
            con.execute("DELETE FROM fencers WHERE id=?", (p["id"],))
            n += 1
    return n


def merge_all(con=None) -> int:
    con = con or db.get()
    n = sum(merge_into(con, r[0]) for r in con.execute("SELECT id FROM fencers WHERE provisional=0").fetchall())
    con.commit()
    return n
