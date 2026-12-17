"""Fencers' heights from Wikidata (free, one SPARQL request), matched by FIE fencer ID (P2423).

FIE profiles carry a height for few fencers; Wikidata adds several hundred more. A height FIE
gives always wins: Wikidata only fills fencers FIE leaves empty."""
from __future__ import annotations

import requests

from .. import db

ENDPOINT = "https://query.wikidata.org/sparql"
QUERY = """SELECT ?fie ?h ?u WHERE {
  ?p wdt:P2423 ?fie ; p:P2048/psv:P2048 [ wikibase:quantityAmount ?h ; wikibase:quantityUnit ?u ] .
}"""
UNITS = {"Q174728": 1.0, "Q11573": 100.0}   # centimetre, metre
MIN_CM, MAX_CM = 150, 215


def plausible(h) -> bool:
    return isinstance(h, int) and MIN_CM <= h <= MAX_CM


def parse(rows: list[dict]) -> dict[int, int]:
    out: dict[int, int] = {}
    for r in rows:
        try:
            fie = int(r["fie"]["value"])
            mult = UNITS.get(r["u"]["value"].rsplit("/", 1)[-1])
            h = round(float(r["h"]["value"]) * mult) if mult else None
        except (KeyError, ValueError, TypeError):
            continue
        if plausible(h):
            out.setdefault(fie, h)
    return out


def fetch() -> dict[int, int]:
    r = requests.get(ENDPOINT, params={"query": QUERY, "format": "json"}, timeout=90,
                     headers={"User-Agent": "epee-lab/0.1 (fencing video research)", "Accept": "application/sparql-results+json"})
    r.raise_for_status()
    return parse(r.json()["results"]["bindings"])


def apply(heights: dict[int, int], con=None) -> int:
    con = con or db.get()
    n = 0
    for fie, h in heights.items():
        n += con.execute("UPDATE fencers SET height=?, height_source='wikidata' WHERE fie_id=? "
                         "AND (height IS NULL OR height_source='wikidata' OR height NOT BETWEEN ? AND ?) AND height IS NOT ?",
                         (h, fie, MIN_CM, MAX_CM, h)).rowcount
    con.commit()
    return n


def refresh() -> dict:
    hs = fetch()
    return {"wikidata_heights": len(hs), "updated": apply(hs)}
