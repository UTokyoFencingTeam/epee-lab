"""Personal recommendations and "similar videos".

Content-based: every video becomes a bag of features (fencers, competition, level, age, language,
countries, kind, tags, channel). A user's taste profile is the weighted sum of the features of what
they favourited, wrote notes on, watched, and searched for (saved searches), decayed by age. Candidates
are scored by how much of the profile they hit (idf-weighted, length-normalised), blended with a
quality / club-popularity prior and a small per-day shuffle so the list changes from day to day.
Each pick carries a one-line Japanese reason. "Not interested" removes a video and counts against its
features. No AI calls: everything is SQL + arithmetic over the local DB.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import parse_qsl

from . import db, vocab

TYPE_W = {"fen": 1.6, "comp": 1.0, "tag": 1.0, "lang": 0.8, "kind": 0.7, "cty": 0.6, "lvl": 0.6, "age": 0.6, "ch": 0.4}
TOP_LEVELS = {"OG", "WCH", "GP", "WC"}
HALF_LIFE_DAYS = 45.0
CACHE_TTL = 600

_lock = threading.Lock()
_cache: dict = {"at": 0.0, "idx": None}


class Index:
    def __init__(self, feats: dict[int, set[str]], meta: dict[int, dict], df: Counter, names: dict[str, str]):
        self.feats, self.meta, self.names = feats, meta, names
        n = max(len(feats), 1)
        self.idf = {f: math.log((n + 1) / (c + 0.5)) for f, c in df.items()}
        self.inv: dict[str, list[int]] = defaultdict(list)
        for vid, fs in feats.items():
            for f in fs:
                self.inv[f].append(vid)

    def w(self, f: str) -> float:
        return TYPE_W.get(f.split(":", 1)[0], 0.5) * self.idf.get(f, 0.0)


def _build(con) -> Index:
    feats: dict[int, set[str]] = {}
    meta: dict[int, dict] = {}
    for r in con.execute(
            "SELECT v.id, v.kind, v.lang_main, v.countries, v.age_cat, COALESCE(v.event_level, c.level) lvl, v.competition_id, "
            "v.channel_id, v.analysis_state, COALESCE(v.event_year, c.year, CAST(substr(v.published_at,1,4) AS INT)) yr "
            "FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id "
            "WHERE v.duplicate_of IS NULL AND v.kind IN ('match','lesson','tactics') AND v.is_epee_men IS NOT 0 "
            "AND v.status NOT IN ('dead','private') AND v.not_fencing IS NOT 1"):
        fs = {f"kind:{r['kind']}"}
        if r["lang_main"]:
            fs.add(f"lang:{r['lang_main']}")
        for c in (r["countries"] or "").split(","):
            if c:
                fs.add(f"cty:{c}")
        if r["age_cat"]:
            fs.add(f"age:{r['age_cat']}")
        if r["lvl"] and r["lvl"] != "OTHER":
            fs.add(f"lvl:{r['lvl']}")
        if r["competition_id"]:
            fs.add(f"comp:{r['competition_id']}")
        if r["channel_id"]:
            fs.add(f"ch:{r['channel_id']}")
        feats[r["id"]] = fs
        meta[r["id"]] = {"done": r["analysis_state"] == "done", "lvl": r["lvl"], "yr": r["yr"] or 0,
                         "comp": r["competition_id"], "ch": r["channel_id"]}
    names: dict[str, str] = {}
    for r in con.execute("SELECT b.video_id, f.id, COALESCE(f.name_ja, f.name) nm, f.country FROM bouts b "
                         "JOIN fencers f ON f.id IN (b.fencer_a_id, b.fencer_b_id)"):
        fs = feats.get(r["video_id"])
        if fs is not None:
            fs.add(f"fen:{r['id']}")
            names[f"fen:{r['id']}"] = r["nm"]
            if r["country"]:
                fs.add(f"cty:{r['country']}")
    for r in con.execute("SELECT video_id, tag FROM video_tags"):
        fs = feats.get(r["video_id"])
        if fs is not None:
            fs.add(f"tag:{r['tag']}")
    for r in con.execute("SELECT id, name FROM competitions"):
        names[f"comp:{r['id']}"] = r["name"]
    for r in con.execute("SELECT channel_id, MAX(channel_title) t FROM videos WHERE channel_id IS NOT NULL AND not_fencing IS NOT 1 "
                         "GROUP BY channel_id"):
        names[f"ch:{r['channel_id']}"] = r["t"]
    df: Counter = Counter()
    for fs in feats.values():
        df.update(fs)
    return Index(feats, meta, df, names)


def index(con=None, refresh: bool = False) -> Index:
    with _lock:
        if refresh or _cache["idx"] is None or time.time() - _cache["at"] > CACHE_TTL:
            _cache["idx"] = _build(con or db.get())
            _cache["at"] = time.time()
        return _cache["idx"]


def label(idx: Index, f: str) -> str:
    t, _, k = f.partition(":")
    if t == "fen":
        return f"{idx.names.get(f, '選手')} 選手"
    if t == "comp":
        return idx.names.get(f) or "同じ大会"
    if t == "ch":
        return f"チャンネル「{idx.names.get(f) or k}」"
    if t == "lang":
        return vocab.LANGS.get(k, k)
    if t == "cty":
        return vocab.COUNTRIES.get(k, k) + "の選手"
    if t == "lvl":
        return vocab.LEVELS.get(k, k)
    if t == "age":
        return vocab.AGES.get(k, k)
    if t == "kind":
        return vocab.KINDS.get(k, k)
    if t == "tag":
        return vocab.LESSON_TOPICS.get(k) or vocab.ACTIONS.get(k) or k
    return k


# ---------- the user's taste profile ----------
def _decay(ts: str | None, now: dt.datetime) -> float:
    if not ts:
        return 1.0
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", ""))
    except ValueError:
        return 1.0
    days = max((now - t).total_seconds() / 86400, 0)
    return 0.5 ** (days / HALF_LIFE_DAYS)


def _saved_feats(query: str) -> list[str]:
    q = dict(parse_qsl(query))
    out = []
    for k in q.get("kind", "").split(","):
        if k:
            out.append(f"kind:{k}")
    for k in q.get("level", "").split(","):
        if k:
            out.append(f"lvl:{k}")
    for k in q.get("age", "").split(","):
        if k:
            out.append(f"age:{k}")
    for k in q.get("tag", "").split(","):
        if k:
            out.append(f"tag:{k}")
    if q.get("lang") and q["lang"] != "none":
        out.append(f"lang:{q['lang']}")
    if q.get("country"):
        out += [f"cty:{c}" for c in q["country"].split(",") if c]
    if q.get("fencer", "").isdigit():
        out.append(f"fen:{q['fencer']}")
    return out


def signals(con, uid: int) -> tuple[dict[int, float], set[int], set[int], list[str]]:
    """(video -> interaction weight, seen videos, hidden videos, saved-search features)."""
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    w: dict[int, float] = defaultdict(float)
    seen: set[int] = set()
    for r in con.execute("SELECT video_id, created_at FROM favorites WHERE user_id=?", (uid,)):
        w[r[0]] += 4.0 * _decay(r[1], now)
        seen.add(r[0])
    for r in con.execute("SELECT video_id, MAX(updated_at), COUNT(*) FROM notes WHERE user_id=? GROUP BY video_id", (uid,)):
        w[r[0]] += min(3.0 + 0.5 * (r[2] - 1), 5.0) * _decay(r[1], now)
    for r in con.execute("SELECT video_id, MAX(viewed_at), MAX(t), COUNT(*) FROM history WHERE user_id=? GROUP BY video_id", (uid,)):
        w[r[0]] += (1.0 + min((r[2] or 0) / 300, 1.0) + min(0.3 * (r[3] - 1), 1.0)) * _decay(r[1], now)
        seen.add(r[0])
    hidden = {r[0] for r in con.execute("SELECT video_id FROM rec_feedback WHERE user_id=? AND kind='hide'", (uid,))}
    saved: list[str] = []
    for r in con.execute("SELECT query FROM saved_searches WHERE user_id=?", (uid,)):
        saved += _saved_feats(r[0])
    return dict(w), seen, hidden, saved


def profile(idx: Index, inter: dict[int, float], hidden: set[int], saved: list[str]) -> dict[str, float]:
    prof: dict[str, float] = defaultdict(float)
    for vid, wt in inter.items():
        fs = idx.feats.get(vid)
        if not fs:
            continue
        norm = 1 / math.sqrt(len(fs))
        for f in fs:
            prof[f] += wt * norm
    for f in saved:
        prof[f] += 1.5
    for vid in hidden:
        for f in idx.feats.get(vid, ()):
            prof[f] -= 1.0 / math.sqrt(len(idx.feats[vid]))
    return {f: v * idx.w(f) for f, v in prof.items() if v * idx.w(f) != 0}


def _popularity(con, exclude_uid: int) -> dict[int, float]:
    pop: dict[int, float] = defaultdict(float)
    for r in con.execute("SELECT video_id, COUNT(*) FROM favorites WHERE user_id!=? AND created_at > datetime('now','-90 days') "
                         "GROUP BY video_id", (exclude_uid,)):
        pop[r[0]] += 2 * r[1]
    for r in con.execute("SELECT video_id, COUNT(DISTINCT user_id) FROM history WHERE user_id!=? AND viewed_at > datetime('now','-60 days') "
                         "GROUP BY video_id", (exclude_uid,)):
        pop[r[0]] += r[1]
    for r in con.execute("SELECT video_id, COUNT(*) FROM notes WHERE shared=1 AND user_id!=? GROUP BY video_id", (exclude_uid,)):
        pop[r[0]] += 1.5 * r[1]
    return {k: math.log1p(v) for k, v in pop.items()}


def _jitter(uid: int, vid: int) -> float:
    h = hashlib.blake2b(f"{uid}:{vid}:{dt.date.today()}".encode(), digest_size=4).digest()
    return int.from_bytes(h, "big") / 2 ** 32


def _prior(idx: Index, vid: int, pop: dict[int, float], this_year: int) -> float:
    m = idx.meta[vid]
    p = 0.25 * min(pop.get(vid, 0.0), 2.0)
    p += 0.2 if m["done"] else 0.0
    p += 0.15 if m["lvl"] in TOP_LEVELS else 0.0
    p += 0.1 * max(0.0, 1 - (this_year - m["yr"]) / 10) if m["yr"] else 0.0
    return p


def recommend(con, uid: int, limit: int = 20, kind: str | None = None) -> dict:
    idx = index(con)
    inter, seen, hidden, saved = signals(con, uid)
    prof = profile(idx, inter, hidden, saved)
    pop = _popularity(con, uid)
    year = dt.date.today().year
    exclude = seen | hidden
    personal = bool(prof)
    scores: dict[int, float] = defaultdict(float)
    if personal:
        top = sorted(((f, v) for f, v in prof.items() if v > 0), key=lambda x: -x[1])[:60]
        for f, v in top:
            for vid in idx.inv.get(f, ()):
                scores[vid] += v
        for vid in list(scores):
            scores[vid] /= math.sqrt(len(idx.feats[vid]))
            for f in idx.feats[vid]:
                if prof.get(f, 0) < 0:
                    scores[vid] += prof[f] / math.sqrt(len(idx.feats[vid]))
    else:
        for vid in idx.feats:
            scores[vid] = 0.0
    if kind:
        scores = {v: s for v, s in scores.items() if f"kind:{kind}" in idx.feats[v]}
    mx = max((s for s in scores.values()), default=0) or 1.0
    ranked = []
    for vid, s in scores.items():
        if vid in exclude:
            continue
        final = (0.75 * max(s, 0) / mx if personal else 0) + 0.25 * _prior(idx, vid, pop, year) + 0.06 * _jitter(uid, vid)
        ranked.append((final, vid))
    ranked.sort(reverse=True)
    picks, per_group = [], Counter()
    for final, vid in ranked:
        m = idx.meta[vid]
        g1, g2 = ("comp", m["comp"]), ("ch", m["ch"])
        if (m["comp"] and per_group[g1] >= 2) or (m["ch"] and per_group[g2] >= 3):
            continue
        per_group[g1] += 1
        per_group[g2] += 1
        picks.append((vid, final, _reason(idx, vid, prof, pop, personal)))
        if len(picks) >= limit:
            break
    return {"personal": personal, "signals": len(inter) + len(saved), "items": picks}


def _reason(idx: Index, vid: int, prof: dict[str, float], pop: dict[int, float], personal: bool) -> str:
    if personal:
        contrib = sorted(((prof.get(f, 0), f) for f in idx.feats[vid]), reverse=True)
        best = [f for v, f in contrib[:2] if v > 0]
        if best:
            return "よく見る: " + "・".join(label(idx, f) for f in best)
    if pop.get(vid, 0) > 0:
        return "部内でよく見られています"
    m = idx.meta[vid]
    if m["lvl"] in TOP_LEVELS:
        return f"{vocab.LEVELS.get(m['lvl'])}の注目動画"
    return "AI 解析済みの動画" if m["done"] else "新しく集めた動画"


def similar(con, vid: int, uid: int, limit: int = 10) -> list[tuple[int, float, str]]:
    idx = index(con)
    fs = idx.feats.get(vid)
    if not fs:
        return []
    hidden = {r[0] for r in con.execute("SELECT video_id FROM rec_feedback WHERE user_id=? AND kind='hide'", (uid,))}
    scores: dict[int, float] = defaultdict(float)
    hits: dict[int, list[str]] = defaultdict(list)
    for f in fs:
        wf = idx.w(f)
        if wf <= 0 or len(idx.inv.get(f, ())) > 3000:
            continue
        for other in idx.inv[f]:
            if other != vid:
                scores[other] += wf
                hits[other].append(f)
    # people who engaged with this video also engaged with ...
    co = con.execute("SELECT x.video_id, COUNT(DISTINCT x.user_id) FROM (SELECT user_id, video_id FROM favorites UNION ALL "
                     "SELECT user_id, video_id FROM history) x WHERE x.user_id IN (SELECT user_id FROM favorites WHERE video_id=? "
                     "UNION SELECT user_id FROM history WHERE video_id=?) AND x.video_id!=? GROUP BY x.video_id", (vid, vid, vid)).fetchall()
    for r in co:
        if r[0] in idx.feats:
            scores[r[0]] += 1.5 * math.log1p(r[1])
    out = []
    for other, s in sorted(scores.items(), key=lambda x: -x[1] / math.sqrt(len(idx.feats[x[0]]))):
        if other in hidden:
            continue
        top = sorted(hits.get(other, []), key=lambda f: -idx.w(f))[:2]
        why = ("共通: " + "・".join(label(idx, f) for f in top)) if top else "この動画を見た人がよく見ています"
        out.append((other, s / math.sqrt(len(idx.feats[other])), why))
        if len(out) >= limit:
            break
    return out


# ---------- saved searches ----------
def saved_with_counts(con, uid: int, build_query) -> list[dict]:
    out = []
    for r in con.execute("SELECT * FROM saved_searches WHERE user_id=? ORDER BY used_at DESC", (uid,)).fetchall():
        p = dict(parse_qsl(r["query"]))
        try:
            where, args = build_query(p, uid)
            base = f"FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id WHERE {where}"
            total = con.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
            new = con.execute(f"SELECT COUNT(*) {base} AND v.id > ?", (*args, r["seen_max_id"])).fetchone()[0]
        except Exception:  # noqa: BLE001 — a stale filter must not break the list
            total = new = None
        out.append({"id": r["id"], "name": r["name"], "query": r["query"], "total": total, "new": new,
                    "created_at": r["created_at"], "used_at": r["used_at"]})
    return out
