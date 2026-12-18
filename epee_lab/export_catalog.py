"""Write the read-only catalog the Cloudflare site serves as static files (cf/public/data/).

The browser loads catalog.json once and does search, filters, sort, recommendations and "similar
videos" itself (static files are free and unlimited on Cloudflare; the D1 database only holds
per-member data). Shapes are exactly what the FastAPI endpoints return, built with the same
functions, so the existing screens work unchanged.

  catalog.json      vocab, competitions, fencer list; video_parts = number of videos-<i>.json
  videos-<i>.json   every public video card + search facets, in parts (Cloudflare: 25 MiB per file)
  v/<id % 64>.json  per-video detail: description, bouts with traits and touches
  f/<id % 64>.json  per-fencer page: traits summary, bouts, official FIE results
  rec.json          recommendation features (see recommend.py)
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

from . import db, recommend, vocab
from .classify.rules import event_of, kind_of
from .web import app as A

SHARDS = 64
VIDEOS_PER_PART = 6000    # ≈ 6 MB each
SRC_RANK = {"rule": 0, "ai": 1, "manual": 2, "verified": 2, "official": 3}


def _dump(path: Path, obj) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    path.write_text(s)
    return len(s)


def _facets(con, v, card, comp_year) -> dict:
    """Everything build_query() filters on that the card itself does not carry."""
    vid = v["id"]
    yr = v["event_year"] or comp_year or (int(v["published_at"][:4]) if v["published_at"] and v["published_at"][:4].isdigit() else None)
    text = [v["title"] or "", (v["description"] or "")[:2000], v["channel_title"] or "", v["summary_ja"] or ""]   # = videos_fts columns
    bouts = []
    cty = set(c for c in (v["countries"] or "").split(",") if c)
    for b in con.execute("SELECT * FROM bouts WHERE video_id=?", (vid,)):
        sides = {}
        hts = {}
        for side, fcol, rawcol in (("A", "fencer_a_id", "fencer_a_raw"), ("B", "fencer_b_id", "fencer_b_raw")):
            fid = b[fcol]
            tr: dict[str, list] = {}
            if fid:
                f = con.execute("SELECT name, name_ja, country, hand, hand_source, height FROM fencers WHERE id=?", (fid,)).fetchone()
                if f:
                    if isinstance(f["height"], int) and 150 <= f["height"] <= 215:
                        hts[side] = f["height"]
                    text += [f["name"] or "", f["name_ja"] or ""]
                    if f["country"]:
                        cty.add(f["country"])
                    if f["hand"]:
                        tr.setdefault("hand", []).append([f["hand"], f["hand_source"] or "official"])
                for t in con.execute("SELECT trait, value, source FROM traits WHERE superseded=0 AND bout_id IS NULL AND fencer_id=? "
                                     "AND trait IN ('hand','grip','style','pommeling')", (fid,)):
                    tr.setdefault(t["trait"], []).append([t["value"], t["source"]])
            for t in con.execute("SELECT trait, value, source FROM traits WHERE superseded=0 AND bout_id=? AND side=? "
                                 "AND trait IN ('hand','grip','style','pommeling','height_rel')", (b["id"], side)):
                tr.setdefault(t["trait"], []).append([t["value"], t["source"]])
            text.append(b[rawcol] or "")
            sides[side] = {"f": fid, "t": tr}
        acts = [[t["action"], t["source"]] for t in con.execute("SELECT action, source FROM touches WHERE bout_id=? AND action IS NOT NULL", (b["id"],))]
        hb = {"A": sides["A"], "B": sides["B"], "act": acts, "nr": b["needs_review"]}
        if len(hts) == 2:   # registered heights (FIE / Wikidata): A minus B in cm
            hb["hd"] = hts["A"] - hts["B"]
        bouts.append(hb)
    return {"yr": yr, "lvl": v["event_level"] or (card["competition"] or {}).get("level"), "cty": sorted(cty),
            "ev": event_of(v["title"] or "", v["is_epee_men"]),
            # bouts of other events are stored as kind 'other': the title rule says what they really are
            "k2": kind_of(v["title"] or "", (v["description"] or "")[:400], None)[0] if v["kind"] == "other" else None,
            "txt": " ".join(t for t in text if t).lower(), "b": bouts, "dup": v["duplicate_of"]}


def build(out: Path) -> dict:
    con = db.get()
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "v").mkdir(parents=True)
    (out / "f").mkdir(parents=True)

    vrows = con.execute("SELECT v.*, c.year cyear FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id "
                        "WHERE v.duplicate_of IS NULL AND v.kind != 'club' AND v.not_fencing IS NOT 1 ORDER BY v.id").fetchall()
    cards = A.video_cards(con, vrows, 0)
    for card, v in zip(cards, vrows):
        card.pop("is_fav", None)
        card.pop("added_by", None)
        card["_x"] = _facets(con, v, card, v["cyear"])

    vshards: list[dict] = [{} for _ in range(SHARDS)]
    for v in vrows:
        bouts = []
        for b in con.execute("SELECT * FROM bouts WHERE video_id=? ORDER BY t_start, id", (v["id"],)):
            d = A._bout_summary(con, b)
            d["traits"] = A.rows(con.execute("SELECT * FROM traits WHERE bout_id=? AND superseded=0 ORDER BY side, trait", (b["id"],)))
            d["touches"] = A.rows(con.execute("SELECT * FROM touches WHERE bout_id=? ORDER BY t", (b["id"],)))
            bouts.append(d)
        vshards[v["id"] % SHARDS][v["id"]] = {"description": v["description"], "bouts": bouts}
    for i, sh in enumerate(vshards):
        _dump(out / "v" / f"{i}.json", sh)

    fencers = A.rows(con.execute(
        "SELECT f.id, f.name, f.name_ja, f.country, f.hand, f.fie_id, f.provisional, "
        "(SELECT COUNT(*) FROM bouts b WHERE b.fencer_a_id=f.id OR b.fencer_b_id=f.id) n_bouts, f.rank FROM fencers f"))
    fshards: list[dict] = [{} for _ in range(SHARDS)]
    for f in fencers:
        if f["n_bouts"] or f["fie_id"]:
            fshards[f["id"] % SHARDS][f["id"]] = A.fencer(f["id"], u={"id": 0, "role": "member"})
    for i, sh in enumerate(fshards):
        _dump(out / "f" / f"{i}.json", sh)

    idx = recommend.index(con, refresh=True)
    rec = {"feats": {vid: sorted(fs) for vid, fs in idx.feats.items()}, "meta": idx.meta, "names": idx.names,
           "type_w": recommend.TYPE_W}
    _dump(out / "rec.json", rec)

    cat = {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "vocab": A.get_vocab(),
        "competitions": A.competitions(u={"id": 0, "role": "member"}),
        "fencers": fencers,
        "videos": cards,
        "stats": {"analysis": dict(con.execute("SELECT analysis_state, COUNT(*) FROM videos GROUP BY 1").fetchall())},
        "dashboard": A.dashboard_data(),   # the admin page's numbers, as of this build
    }
    # Cloudflare serves files up to 25 MiB: the video cards go in parts the browser loads side by side;
    # empty (None) fields are left out (the screens read a missing field the same as null)
    vids = [{k: x for k, x in c.items() if x is not None} for c in cat.pop("videos")]
    parts = [vids[i:i + VIDEOS_PER_PART] for i in range(0, len(vids), VIDEOS_PER_PART)] or [[]]
    for i, part in enumerate(parts):
        _dump(out / f"videos-{i}.json", part)
    sizes = [(out / f"videos-{i}.json").stat().st_size for i in range(len(parts))]   # bytes (Japanese text is multibyte)
    cat["video_parts"] = len(parts)
    _dump(out / "catalog.json", cat)
    size = (out / "catalog.json").stat().st_size
    assert max(sizes + [size]) < 24e6, "a catalog file is close to Cloudflare's 25 MiB limit: lower VIDEOS_PER_PART"
    return {"videos": len(cards), "fencers": sum(len(s) for s in fshards), "catalog_mb": round((size + sum(sizes)) / 1e6, 1),
            "video_parts": len(parts), "largest_mb": round(max(sizes + [size]) / 1e6, 1)}
