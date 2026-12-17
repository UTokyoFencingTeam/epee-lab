from __future__ import annotations

import csv
import datetime as dt
import io
import json
import secrets
import sqlite3
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .. import config, costs, db, jobs, recommend, vocab
from ..classify.official import fencer_official, official_for_bout
from ..classify.rules import refresh_fts
import functools
import inspect
import re

from fastapi.routing import APIRoute

from .auth import (COOKIE, MAX_AGE, admin_user, check_pw, clear_fails, current_user, hash_pw, make_token, note_fail,
                   revoke_sessions, throttle)

STATIC = config.ROOT / "epee_lab" / "web" / "static"
app = FastAPI(title="epee-lab", docs_url=None, redoc_url=None, openapi_url=None)
db.init_db()


def _tx_safe(fn):
    """Sync handlers run in a worker thread with a thread-local SQLite connection. If a handler
    raises (or returns) with a write transaction still open, roll it back *in that same thread* so
    the connection never keeps the database write-locked for later requests."""
    if inspect.iscoroutinefunction(fn):
        return fn

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        finally:
            try:
                con = db.get()
                if con.in_transaction:
                    con.rollback()
            except Exception:  # noqa: BLE001
                pass
    return wrapper


class TxSafeRoute(APIRoute):
    def __init__(self, path, endpoint, **kw):
        super().__init__(path, _tx_safe(endpoint), **kw)


app.router.route_class = TxSafeRoute


def _int(v, name: str = "value", default: int | None = None) -> int:
    """Parse a client-supplied integer; 400 (not 500) on garbage. Empty/None → default when given."""
    if v is None or v == "":
        if default is not None:
            return default
        raise HTTPException(400, f"{name} は必須です")
    if isinstance(v, bool):
        raise HTTPException(400, f"{name} は整数で指定してください")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise HTTPException(400, f"{name} は整数で指定してください")


def _need_video(con, vid: int) -> None:
    if not con.execute("SELECT 1 FROM videos WHERE id=?", (vid,)).fetchone():
        raise HTTPException(404, "動画が見つかりません")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self' https://www.youtube.com https://s.ytimg.com; "
        "frame-src https://www.youtube.com https://www.youtube-nocookie.com; img-src 'self' data: https://i.ytimg.com https://static.fie.org; "
        "style-src 'self' 'unsafe-inline'; connect-src 'self'")
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/") or request.url.path == "/":
        resp.headers["Cache-Control"] = "no-cache"   # revalidate (ETag) so phones pick up new JS right away
    return resp


def rows(cur) -> list[dict]:
    return [dict(r) for r in cur]


# ---------------- auth ----------------
@app.post("/api/login")
def login(request: Request, response: Response, body: dict = Body(...)):
    # request.client is already proxy-aware (uvicorn --proxy-headers only honours trusted proxies);
    # never read X-Forwarded-For ourselves — a client could rotate it to dodge the throttle.
    username, password = str(body.get("username") or ""), str(body.get("password") or "")
    keys = ("ip:" + (request.client.host if request.client else "?"), "user:" + username.strip().lower()[:100])
    throttle(*keys)
    u = db.get().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    if not u or not check_pw(password, u["pw_hash"]):
        note_fail(*keys)
        raise HTTPException(401, "ユーザー名またはパスワードが違います")
    clear_fails(keys[1])
    _set_session(request, response, u["id"], u["session_epoch"] or 0)
    return {"user": {k: u[k] for k in ("id", "username", "display_name", "role")}}


def _set_session(request: Request, response: Response, uid: int, epoch: int) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(COOKIE, make_token(uid, epoch), max_age=MAX_AGE, httponly=True, samesite="lax", secure=secure)


USERNAME_RE = re.compile(r"[A-Za-z0-9_.-]{3,32}")
INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O/1/I: codes get read aloud and typed on phones
INVITE_STATE = ("CASE WHEN revoked=1 THEN 'revoked' WHEN expires_at <= datetime('now') THEN 'expired' "
                "WHEN uses >= max_uses THEN 'used_up' ELSE 'active' END")


def _str(body: dict, key: str, max_len: int, strip: bool = True) -> str:
    v = body.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise HTTPException(400, f"{key} は文字列で指定してください")
    v = v.strip() if strip else v
    if len(v) > max_len:
        raise HTTPException(400, f"{key} は {max_len} 文字以内で入力してください")
    return v


def _password(body: dict, key: str = "password") -> str:
    pw = _str(body, key, 200, strip=False)
    if len(pw) < 8:
        raise HTTPException(400, "パスワードは8文字以上にしてください")
    return pw


@app.post("/api/register")
def register(request: Request, response: Response, body: dict = Body(...)):
    """Self sign-up with an invite code issued by an admin. Wrong codes count against the same
    per-address throttle as failed logins use (separate key, same window / limit)."""
    key = "reg:" + (request.client.host if request.client else "?")
    throttle(key)
    code = re.sub(r"[\s-]", "", _str(body, "code", 64)).upper()
    con = db.get()
    inv = con.execute(f"SELECT {INVITE_STATE} state FROM invites WHERE code=?", (code,)).fetchone() if code else None
    if not inv or inv["state"] != "active":
        note_fail(key)
        raise HTTPException(400, {"revoked": "この招待コードは無効になっています", "expired": "この招待コードは期限切れです",
                                  "used_up": "この招待コードは使用回数の上限に達しました"}.get(inv["state"] if inv else "", "招待コードが正しくありません"))
    username = _str(body, "username", 32)
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(400, "ユーザー名は半角英数字と _ . - の3〜32文字にしてください")
    pw_hash = hash_pw(_password(body))
    display = _str(body, "display_name", 40) or username
    try:
        with db.tx(con):
            # claim one use atomically: two people racing for the last use cannot both get in
            if con.execute("UPDATE invites SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses AND expires_at>datetime('now')",
                           (code,)).rowcount != 1:
                raise HTTPException(400, "招待コードが正しくありません")
            if con.execute("SELECT 1 FROM users WHERE username=? COLLATE NOCASE", (username,)).fetchone():
                raise HTTPException(400, "そのユーザー名は使われています")
            uid = con.execute("INSERT INTO users(username,display_name,pw_hash,role,invite_code) VALUES(?,?,?,'member',?)",
                              (username, display, pw_hash, code)).lastrowid
    except sqlite3.IntegrityError:
        raise HTTPException(400, "そのユーザー名は使われています")
    _set_session(request, response, uid, 0)
    return {"user": {"id": uid, "username": username, "display_name": display, "role": "member"}}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    revoke_sessions(request)  # server-side: cookies issued before this stop working (all devices of this user)
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(u=Depends(current_user)):
    return {"user": u}


@app.patch("/api/me")
def me_update(body: dict = Body(...), u=Depends(current_user)):
    display = _str(body, "display_name", 40)
    if not display:
        raise HTTPException(400, "表示名を入力してください")
    con = db.get()
    con.execute("UPDATE users SET display_name=? WHERE id=?", (display, u["id"]))
    con.commit()
    return {"user": {**u, "display_name": display}}


@app.post("/api/me/password")
def me_password(request: Request, response: Response, body: dict = Body(...), u=Depends(current_user)):
    """Change my own password. Bumps the session epoch, so every other device is signed out;
    this browser gets a fresh cookie."""
    key = f"pwchange:{u['id']}"
    throttle(key)
    con = db.get()
    row = con.execute("SELECT pw_hash FROM users WHERE id=?", (u["id"],)).fetchone()
    if not check_pw(_str(body, "current_password", 200, strip=False), row["pw_hash"]):
        note_fail(key)
        raise HTTPException(400, "現在のパスワードが違います")
    new_hash = hash_pw(_password(body, "new_password"))
    clear_fails(key)
    con.execute("UPDATE users SET pw_hash=?, session_epoch=COALESCE(session_epoch,0)+1 WHERE id=?", (new_hash, u["id"]))
    epoch = con.execute("SELECT session_epoch FROM users WHERE id=?", (u["id"],)).fetchone()[0]
    con.commit()
    _set_session(request, response, u["id"], epoch)
    return {"ok": True}


# ---------------- reference ----------------
@app.get("/api/vocab")
def get_vocab():
    return {"traits": vocab.TRAITS, "actions": vocab.ACTIONS, "targets": vocab.TARGETS, "lesson_topics": vocab.LESSON_TOPICS,
            "kinds": vocab.KINDS, "levels": vocab.LEVELS, "rounds": vocab.ROUNDS, "sources": vocab.SOURCES,
            "ages": vocab.AGES, "countries": vocab.COUNTRIES, "langs": vocab.LANGS}


@app.get("/api/competitions")
def competitions(u=Depends(current_user)):
    return rows(db.get().execute(
        "SELECT c.*, (SELECT COUNT(*) FROM videos v WHERE v.competition_id=c.id AND v.duplicate_of IS NULL) n_videos "
        "FROM competitions c ORDER BY year DESC, level"))


@app.get("/api/fencers")
def fencers(q: str = "", limit: int = 30, u=Depends(current_user)):
    like = f"%{q.strip()}%"
    return rows(db.get().execute(
        "SELECT f.id, f.name, f.name_ja, f.country, f.hand, f.fie_id, f.provisional, "
        "(SELECT COUNT(*) FROM bouts b WHERE b.fencer_a_id=f.id OR b.fencer_b_id=f.id) n_bouts "
        "FROM fencers f WHERE f.name LIKE ? OR f.name_ja LIKE ? OR f.country = ? "
        "ORDER BY n_bouts DESC, (f.rank IS NULL), f.rank, f.name LIMIT ?", (like, like, q.strip().upper(), min(limit, 100))))


def _fencer_ref(con, fid):
    if not fid:
        return None
    r = con.execute("SELECT id, name, name_ja, country, hand, CASE WHEN height BETWEEN 150 AND 215 THEN height END height, "
                    "height_source FROM fencers WHERE id=?", (fid,)).fetchone()
    return dict(r) if r else None


def _bout_summary(con, b) -> dict:
    d = {k: b[k] for k in ("id", "video_id", "round", "t_start", "t_end", "score_a", "score_b", "source", "confidence",
                           "fencer_a_raw", "fencer_b_raw", "evidence", "competition_id", "needs_review", "review_note")}
    d["fencer_a"] = _fencer_ref(con, b["fencer_a_id"])
    d["fencer_b"] = _fencer_ref(con, b["fencer_b_id"])
    d["round_source"] = b["round_source"]
    d["official"] = official_for_bout(con, b)   # linked official FIE result (source 'official'), oriented A/B
    return d


def _action_list(value) -> list[str]:
    """favorite_actions is stored as a JSON list of action keys, but tolerate legacy plain text
    ("foot_touch, fleche" or free text) instead of crashing."""
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        s = str(value or "").strip()
        items = None
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                pass
        if items is None:
            items = re.split(r"[,、\n]", s)
    out: list[str] = []
    for x in items:
        x = str(x).strip() if x is not None else ""
        if x and x not in out:
            out.append(x)
    return out


def _norm_trait_value(trait: str, value) -> str:
    """Validate/normalise a trait value coming from an admin: enum traits must use the vocab,
    favorite_actions becomes a JSON list of vocab.ACTIONS keys, free-text traits must be non-empty."""
    spec = vocab.TRAITS.get(trait)
    if spec is None:
        raise HTTPException(400, "unknown trait")
    if trait == "favorite_actions":
        by_label = {v: k for k, v in vocab.ACTIONS.items()}
        acts = list(dict.fromkeys(by_label.get(a, a) for a in _action_list(value)))  # keys or Japanese labels
        bad = [a for a in acts if a not in vocab.ACTIONS]
        if not acts or bad:
            raise HTTPException(400, "favorite_actions は技キーのリストで指定してください" + (f"（不明: {', '.join(bad)[:200]}）" if bad else ""))
        return json.dumps(acts, ensure_ascii=False)
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, "value は必須です")
    value = value.strip()
    if spec["values"] is not None and value not in spec["values"]:
        raise HTTPException(400, f"{trait} の値は {', '.join(spec['values'])} のいずれかです")
    return value[:2000]


@app.get("/api/fencers/{fid}")
def fencer(fid: int, u=Depends(current_user)):
    con = db.get()
    f = con.execute("SELECT * FROM fencers WHERE id=?", (fid,)).fetchone()
    if not f:
        raise HTTPException(404)
    traits = rows(con.execute(
        "SELECT t.*, b.video_id FROM traits t LEFT JOIN bouts b ON b.id=t.bout_id "
        "WHERE t.superseded=0 AND (t.fencer_id=? OR (t.bout_id IN (SELECT id FROM bouts WHERE fencer_a_id=?) AND t.side='A') "
        "OR (t.bout_id IN (SELECT id FROM bouts WHERE fencer_b_id=?) AND t.side='B')) ORDER BY t.trait, t.created_at DESC", (fid, fid, fid)))
    rank = {"official": 4, "verified": 3, "manual": 3, "ai": 1, "rule": 0}
    acc: dict[str, dict[str, dict]] = {}
    for t in traits:
        if t["trait"] in ("attack_build", "adaptation", "height_rel"):   # height_rel is relative to that bout's opponent
            continue
        vals = _action_list(t["value"]) if t["trait"] == "favorite_actions" else [t["value"]]
        for val in vals:
            s = acc.setdefault(t["trait"], {}).setdefault(val, {"value": val, "count": 0, "best_source": t["source"]})
            s["count"] += 1
            if rank.get(t["source"], 0) > rank.get(s["best_source"], 0):
                s["best_source"] = t["source"]
    # summary[trait] = [{value,count,best_source}] — most frequent first, then most trusted
    summary: dict[str, Any] = {k: sorted(v.values(), key=lambda s: (-s["count"], -rank.get(s["best_source"], 0), s["value"]))
                               for k, v in acc.items()}
    bouts = [_bout_summary(con, b) for b in con.execute(
        "SELECT * FROM bouts WHERE fencer_a_id=? OR fencer_b_id=? ORDER BY id DESC LIMIT 300", (fid, fid))]
    return {"fencer": dict(f), "traits": traits, "summary": summary, "bouts": bouts,
            "official": fencer_official(con, f["fie_id"])}


# ---------------- search ----------------
SRC_SETS = {"official": ("official",), "verified": ("official", "verified", "manual"),
            "ai": ("official", "verified", "manual", "ai", "rule")}


def _side_cond(side: str, filt: dict, sources: tuple, args: list) -> str:
    """SQL condition: the fencer on `side` ('A'/'B') of bout b satisfies all trait filters."""
    fcol = "b.fencer_a_id" if side == "A" else "b.fencer_b_id"
    parts = []
    ph = ",".join("?" * len(sources))
    for trait, val in filt.items():
        if not val:
            continue
        sub = (f"EXISTS (SELECT 1 FROM traits t WHERE t.superseded=0 AND t.trait=? AND t.value=? AND t.source IN ({ph}) AND "
               f"((t.bout_id=b.id AND t.side=?) OR (t.bout_id IS NULL AND t.fencer_id={fcol})))")
        sub_args = [trait, val, *sources, side]
        if trait == "hand":
            # fencers.hand shortcut must honour the same trust level (NULL hand_source = FIE import = official)
            sub = (f"(EXISTS (SELECT 1 FROM fencers ff WHERE ff.id={fcol} AND ff.hand=? "
                   f"AND COALESCE(ff.hand_source,'official') IN ({ph})) OR {sub})")
            sub_args = [val, *sources, *sub_args]
        parts.append(sub)
        args += sub_args
    return " AND ".join(parts) if parts else "1"


YEAR_EXPR = "COALESCE(v.event_year, c.year, CAST(substr(v.published_at,1,4) AS INT))"


HDIFF_SQL = {"big": (">= 10", ("much_taller", "much_shorter")),
             "some": (">= 5", ("much_taller", "much_shorter", "taller", "shorter")),
             "same": ("< 5", ("similar",))}


def build_query(p: dict, uid: int) -> tuple[str, list]:
    where = ["v.duplicate_of IS NULL"]
    args: list = []
    if p.get("q"):
        # every whitespace-separated term must match (AND). Terms of 3+ chars go to the trigram FTS
        # index as quoted phrases; shorter ones (trigram can't match them) fall back to LIKE.
        terms = p["q"].split()[:12]
        fts = ['"' + t.replace('"', '""') + '"' for t in terms if len(t) >= 3]
        if fts:
            where.append("v.id IN (SELECT rowid FROM videos_fts WHERE videos_fts MATCH ?)")
            args.append(" ".join(fts))
        for t in terms:
            if len(t) >= 3:
                continue
            like = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(v.title LIKE ? ESCAPE '\\' OR v.summary_ja LIKE ? ESCAPE '\\' OR v.id IN (SELECT b.video_id FROM bouts b "
                         "LEFT JOIN fencers f1 ON f1.id=b.fencer_a_id LEFT JOIN fencers f2 ON f2.id=b.fencer_b_id "
                         "WHERE f1.name_ja LIKE ? ESCAPE '\\' OR f2.name_ja LIKE ? ESCAPE '\\' "
                         "OR b.fencer_a_raw LIKE ? ESCAPE '\\' OR b.fencer_b_raw LIKE ? ESCAPE '\\'))")
            args += [like] * 6
    if p.get("kind"):
        ks = p["kind"].split(",")
        where.append(f"v.kind IN ({','.join('?' * len(ks))})")
        args += ks
        if set(ks) <= {"match"}:
            where.append("v.is_epee_men IS NOT 0")
    elif p.get("scope") != "all":
        # default view: men's épée content only (channel crawls also bring in foil/sabre/women/other videos)
        where.append("v.kind IN ('match','lesson','tactics') AND v.is_epee_men IS NOT 0")
    else:
        where.append("v.kind != 'club'")   # club videos (部内動画) live on their own page, never in the research list
    if p.get("level"):
        ls = p["level"].split(",")
        where.append(f"COALESCE(v.event_level, c.level) IN ({','.join('?' * len(ls))})")
        args += ls
    if p.get("age"):
        ag = p["age"].split(",")
        where.append(f"v.age_cat IN ({','.join('?' * len(ag))})")
        args += ag
    # event year: title/AI reading first, then the competition, upload year only as a last resort
    if p.get("year_from"):
        where.append(f"{YEAR_EXPR} >= ?")
        args.append(_int(p["year_from"], "year_from"))
    if p.get("year_to"):
        where.append(f"{YEAR_EXPR} <= ?")
        args.append(_int(p["year_to"], "year_to"))
    if p.get("country"):
        cs = [c for c in p["country"].split(",") if c][:10]
        conds = []
        for c in cs:
            conds.append("(',' || COALESCE(v.countries,'') || ',') LIKE ? OR v.id IN (SELECT b.video_id FROM bouts b "
                         "JOIN fencers fc ON fc.id IN (b.fencer_a_id, b.fencer_b_id) WHERE fc.country=?)")
            args += [f"%,{c},%", c]
        if conds:
            where.append("(" + " OR ".join(conds) + ")")
    if p.get("lang"):
        lg = [x for x in p["lang"].split(",") if x][:10]
        if "none" in lg:
            lg = [x for x in lg if x != "none"]
            where.append("(v.lang_main IS NULL" + (f" OR v.lang_main IN ({','.join('?' * len(lg))}))" if lg else ")"))
        else:
            where.append(f"v.lang_main IN ({','.join('?' * len(lg))})")
        args += lg
    if p.get("fencer"):
        where.append("v.id IN (SELECT video_id FROM bouts WHERE fencer_a_id=? OR fencer_b_id=?)")
        args += [_int(p["fencer"], "fencer")] * 2
    if p.get("fencer_q"):
        like = f"%{p['fencer_q']}%"
        where.append("v.id IN (SELECT b.video_id FROM bouts b LEFT JOIN fencers f1 ON f1.id=b.fencer_a_id LEFT JOIN fencers f2 ON f2.id=b.fencer_b_id "
                     "WHERE f1.name LIKE ? OR f2.name LIKE ? OR f1.name_ja LIKE ? OR f2.name_ja LIKE ? OR b.fencer_a_raw LIKE ? OR b.fencer_b_raw LIKE ?)")
        args += [like] * 6
    if p.get("tag"):
        for tg in p["tag"].split(","):
            where.append("v.id IN (SELECT video_id FROM video_tags WHERE tag=?)")
            args.append(tg)
    sources = SRC_SETS.get(p.get("min_source") or "ai", SRC_SETS["ai"])
    if p.get("action"):
        where.append("v.id IN (SELECT b.video_id FROM touches t JOIN bouts b ON b.id=t.bout_id WHERE t.action=? "
                     f"AND t.source IN ({','.join('?' * len(sources))}))")
        args += [p["action"], *sources]
    if p.get("hdiff") in HDIFF_SQL:   # same rule as cf/web/local.js heightOk()
        reg, rels = HDIFF_SQL[p["hdiff"]]
        hd = "(SELECT ABS(fa.height-fb.height) FROM fencers fa, fencers fb WHERE fa.id=b.fencer_a_id AND fb.id=b.fencer_b_id " \
             "AND fa.height BETWEEN 150 AND 215 AND fb.height BETWEEN 150 AND 215)"
        cond = f"({hd} {reg})" if "official" in sources else "0"
        cond += (f" OR ({hd} IS NULL OR 'official' NOT IN ({','.join('?' * len(sources))})) AND EXISTS (SELECT 1 FROM traits t WHERE t.bout_id=b.id "
                 f"AND t.side='A' AND t.trait='height_rel' AND t.superseded=0 AND t.value IN ({','.join('?' * len(rels))}) "
                 f"AND t.source IN ({','.join('?' * len(sources))}))")
        where.append(f"v.id IN (SELECT b.video_id FROM bouts b WHERE {cond})")
        args += [*sources, *rels, *sources]
    fa = {k: p.get(f"a_{k}") or p.get(f"any_{k}") for k in ("hand", "grip", "style", "pommeling")}
    fb = {k: p.get(f"b_{k}") for k in ("hand", "grip", "style", "pommeling")}
    if any(fa.values()) or any(fb.values()):
        a1: list = []
        c1 = f"({_side_cond('A', fa, sources, a1)} AND {_side_cond('B', fb, sources, a1)})"
        c2 = f"({_side_cond('B', fa, sources, a1)} AND {_side_cond('A', fb, sources, a1)})"
        where.append(f"v.id IN (SELECT b.video_id FROM bouts b WHERE {c1} OR {c2})")
        args += a1
    if p.get("fav") in ("1", 1, True):
        where.append("v.id IN (SELECT video_id FROM favorites WHERE user_id=?)")
        args.append(uid)
    if p.get("needs_review") in ("1", 1, True):
        where.append("v.id IN (SELECT video_id FROM bouts WHERE needs_review=1)")
    if p.get("status"):
        where.append("v.status=?")
        args.append(p["status"])
    return " AND ".join(where), args


# year is INTEGER on competitions but TEXT inside published_at — CAST so both compare as numbers;
# every sort ends with v.id so paging is deterministic.
_YEAR = "COALESCE(v.event_year, c.year, CAST(substr(v.published_at,1,4) AS INTEGER))"
SORTS = {"new": f"{_YEAR} DESC, v.published_at DESC, v.id DESC",
         "old": f"{_YEAR} ASC, v.published_at ASC, v.id ASC",
         "duration": "v.duration_s DESC, v.id DESC",
         "relevance": "v.analysis_state='done' DESC, c.level IS NULL, v.published_at DESC, v.id DESC"}


def video_cards(con, vrows, uid: int) -> list[dict]:
    out = []
    for v in vrows:
        d = {k: v[k] for k in ("id", "platform", "platform_id", "url", "title", "channel_title", "published_at", "duration_s",
                               "kind", "kind_source", "status", "summary_ja", "analysis_state", "is_epee_men",
                               "epee_source", "epee_note", "event_year", "event_level", "age_cat", "event_name", "countries", "lang_main",
                               "meta_source", "played_on", "added_by")}
        c = con.execute("SELECT id,name,level,year FROM competitions WHERE id=?", (v["competition_id"],)).fetchone() if v["competition_id"] else None
        d["competition"] = dict(c) if c else None
        d["tags"] = rows(con.execute("SELECT tag, source, confidence FROM video_tags WHERE video_id=?", (v["id"],)))
        d["bouts"] = [_bout_summary(con, b) for b in con.execute("SELECT * FROM bouts WHERE video_id=? ORDER BY t_start, id", (v["id"],))]
        d["is_fav"] = bool(con.execute("SELECT 1 FROM favorites WHERE user_id=? AND video_id=?", (uid, v["id"])).fetchone())
        out.append(d)
    return out


@app.get("/api/videos")
def search(request: Request, u=Depends(current_user)):
    p = dict(request.query_params)
    con = db.get()
    where, args = build_query(p, u["id"])
    base = f"FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id WHERE {where}"
    total = con.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
    per = max(1, min(100, _int(p.get("per"), "per", 20)))
    page = max(1, min(10 ** 6, _int(p.get("page"), "page", 1)))
    order = SORTS.get(p.get("sort", "new"), SORTS["new"])
    if p.get("sort") == "random":   # shuffled but stable for one seed, so paging never repeats or skips a video
        seed = _int(p.get("seed"), "seed", 1) % 1000003
        order = f"((v.id * 2654435761 + {seed} * 40503) % 4294967291), v.id"
    vr = con.execute(f"SELECT v.* {base} ORDER BY {order} LIMIT ? OFFSET ?",
                     (*args, per, (page - 1) * per)).fetchall()
    return {"total": total, "page": page, "per": per, "items": video_cards(con, vr, u["id"])}


def related(con, vid: int, uid: int, n: int = 10) -> list[dict]:
    # public videos: idf-weighted feature overlap + co-viewing (recommend.similar), with a reason per card
    if vid in recommend.index(con).feats:
        picks = recommend.similar(con, vid, uid, n)
        if picks:
            return _cards_with(con, picks, uid)
    q = """
    WITH me AS (SELECT fencer_a_id f FROM bouts WHERE video_id=:v UNION SELECT fencer_b_id FROM bouts WHERE video_id=:v),
         mytags AS (SELECT tag FROM video_tags WHERE video_id=:v),
         myv AS (SELECT * FROM videos WHERE id=:v)
    SELECT v.*, (
        3 * (SELECT COUNT(*) FROM bouts b WHERE b.video_id=v.id AND (b.fencer_a_id IN (SELECT f FROM me WHERE f IS NOT NULL) OR b.fencer_b_id IN (SELECT f FROM me WHERE f IS NOT NULL)))
      + 2 * COALESCE(v.competition_id IS NOT NULL AND v.competition_id=(SELECT competition_id FROM myv), 0)
      + (SELECT COUNT(*) FROM video_tags t WHERE t.video_id=v.id AND t.tag IN (SELECT tag FROM mytags))
      + COALESCE(v.kind=(SELECT kind FROM myv), 0) * 0.5
      + COALESCE(v.channel_id=(SELECT channel_id FROM myv), 0) * 0.3
    ) score
    FROM videos v WHERE v.id != :v AND v.duplicate_of IS NULL AND v.status='ok' AND v.is_epee_men IS NOT 0
      AND (v.kind = 'club') = ((SELECT kind FROM myv) = 'club')
    ORDER BY score DESC, v.published_at DESC LIMIT :n"""
    vr = [r for r in con.execute(q, {"v": vid, "n": n}).fetchall() if r["score"] > 0.5]
    return video_cards(con, vr, uid)


@app.get("/api/videos/{vid}")
def video(vid: int, u=Depends(current_user)):
    con = db.get()
    v = con.execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
    if not v:
        raise HTTPException(404)
    card = video_cards(con, [v], u["id"])[0]
    card["description"] = v["description"]
    bouts = []
    for b in con.execute("SELECT * FROM bouts WHERE video_id=? ORDER BY t_start, id", (vid,)):
        d = _bout_summary(con, b)
        d["traits"] = rows(con.execute("SELECT * FROM traits WHERE bout_id=? AND superseded=0 ORDER BY side, trait", (b["id"],)))
        d["touches"] = rows(con.execute("SELECT * FROM touches WHERE bout_id=? ORDER BY t", (b["id"],)))
        bouts.append(d)
    if v["added_by"]:
        a = con.execute("SELECT COALESCE(display_name,username) FROM users WHERE id=?", (v["added_by"],)).fetchone()
        card["added_by_name"] = a[0] if a else None
    card["can_edit"] = v["kind"] == "club" and (u["role"] == "admin" or v["added_by"] == u["id"])
    return {"video": card, "bouts": bouts, "notes": _video_notes(con, vid, u["id"]), "related": related(con, vid, u["id"])}


@app.get("/api/videos/{vid}/related")
def video_related(vid: int, u=Depends(current_user)):
    return related(db.get(), vid, u["id"], 20)


# ---------------- personal ----------------
@app.get("/api/favorites")
def favs(u=Depends(current_user)):
    con = db.get()
    vr = con.execute("SELECT v.* FROM favorites f JOIN videos v ON v.id=f.video_id WHERE f.user_id=? ORDER BY f.created_at DESC", (u["id"],)).fetchall()
    return video_cards(con, vr, u["id"])


@app.post("/api/favorites/{vid}")
def fav_add(vid: int, u=Depends(current_user)):
    con = db.get()
    _need_video(con, vid)
    con.execute("INSERT OR IGNORE INTO favorites(user_id,video_id) VALUES(?,?)", (u["id"], vid))
    con.commit()
    return {"ok": True}


@app.delete("/api/favorites/{vid}")
def fav_del(vid: int, u=Depends(current_user)):
    con = db.get()
    con.execute("DELETE FROM favorites WHERE user_id=? AND video_id=?", (u["id"], vid))
    con.commit()
    return {"ok": True}


@app.post("/api/history")
def hist_add(body: dict = Body(...), u=Depends(current_user)):
    con = db.get()
    vid, t = _int(body.get("video_id"), "video_id"), _int(body.get("t"), "t", 0)
    _need_video(con, vid)
    r = con.execute("SELECT id FROM history WHERE user_id=? AND video_id=? AND viewed_at > datetime('now','-3 hours') ORDER BY id DESC LIMIT 1",
                    (u["id"], vid)).fetchone()
    if r:
        con.execute("UPDATE history SET t=?, viewed_at=datetime('now') WHERE id=?", (t, r[0]))
    else:
        con.execute("INSERT INTO history(user_id,video_id,t) VALUES(?,?,?)", (u["id"], vid, t))
    con.commit()
    return {"ok": True}


@app.get("/api/history")
def hist(limit: int = 50, u=Depends(current_user)):
    con = db.get()
    hs = con.execute("SELECT h.video_id, h.t, h.viewed_at FROM history h WHERE h.user_id=? ORDER BY h.viewed_at DESC LIMIT ?",
                     (u["id"], min(limit, 300))).fetchall()
    out = []
    for h in hs:
        v = con.execute("SELECT * FROM videos WHERE id=?", (h["video_id"],)).fetchone()
        if v:
            out.append({"video": video_cards(con, [v], u["id"])[0], "t": h["t"], "viewed_at": h["viewed_at"]})
    return out


# ---------- saved searches / recommendations ----------
def _need_name() -> str:
    raise HTTPException(400, "名前を入力してください")


_SAVED_KEYS = re.compile(r"^[a-z_]{1,20}$")


def _clean_query(q: str) -> str:
    from urllib.parse import parse_qsl, urlencode
    pairs = [(k, v) for k, v in parse_qsl(q.lstrip("?"))[:40] if _SAVED_KEYS.match(k) and k not in ("page", "per", "open") and v]
    return urlencode(pairs)[:2000]


@app.get("/api/saved")
def saved_list(u=Depends(current_user)):
    return recommend.saved_with_counts(db.get(), u["id"], build_query)


@app.post("/api/saved")
def saved_add(body: dict = Body(...), u=Depends(current_user)):
    con = db.get()
    name = (_str(body, "name", 60) or _need_name())
    q = _clean_query(str(body.get("query") or ""))
    if not q:
        raise HTTPException(400, "保存する条件がありません")
    if con.execute("SELECT COUNT(*) FROM saved_searches WHERE user_id=?", (u["id"],)).fetchone()[0] >= 50:
        raise HTTPException(400, "保存できる条件は50件までです")
    mx = con.execute("SELECT COALESCE(MAX(id),0) FROM videos").fetchone()[0]
    cur = con.execute("INSERT INTO saved_searches(user_id,name,query,seen_max_id) VALUES(?,?,?,?)", (u["id"], name, q, mx))
    con.commit()
    return {"id": cur.lastrowid, "query": q}


@app.post("/api/saved/{sid}/seen")
def saved_seen(sid: int, u=Depends(current_user)):
    con = db.get()
    mx = con.execute("SELECT COALESCE(MAX(id),0) FROM videos").fetchone()[0]
    con.execute("UPDATE saved_searches SET seen_max_id=?, used_at=datetime('now') WHERE id=? AND user_id=?", (mx, sid, u["id"]))
    con.commit()
    return {"ok": True}


@app.patch("/api/saved/{sid}")
def saved_rename(sid: int, body: dict = Body(...), u=Depends(current_user)):
    con = db.get()
    con.execute("UPDATE saved_searches SET name=? WHERE id=? AND user_id=?", ((_str(body, "name", 60) or _need_name()), sid, u["id"]))
    con.commit()
    return {"ok": True}


@app.delete("/api/saved/{sid}")
def saved_del(sid: int, u=Depends(current_user)):
    con = db.get()
    con.execute("DELETE FROM saved_searches WHERE id=? AND user_id=?", (sid, u["id"]))
    con.commit()
    return {"ok": True}


def _cards_with(con, picks, uid: int) -> list[dict]:
    ids = [p[0] for p in picks]
    if not ids:
        return []
    vr = {r["id"]: r for r in con.execute(f"SELECT * FROM videos WHERE id IN ({','.join('?' * len(ids))})", ids)}
    cards = {c["id"]: c for c in video_cards(con, [vr[i] for i in ids if i in vr], uid)}
    out = []
    for vid, score, why in picks:
        if vid in cards:
            c = cards[vid]
            c["reason"] = why
            out.append(c)
    return out


@app.get("/api/recommend")
def recommend_api(limit: int = 20, kind: str | None = None, u=Depends(current_user)):
    con = db.get()
    if kind and kind not in ("match", "lesson", "tactics"):
        raise HTTPException(400, "kind が不正です")
    r = recommend.recommend(con, u["id"], max(1, min(limit, 60)), kind)
    return {"personal": r["personal"], "signals": r["signals"], "items": _cards_with(con, r["items"], u["id"])}


@app.get("/api/videos/{vid}/similar")
def similar_api(vid: int, limit: int = 10, u=Depends(current_user)):
    con = db.get()
    _need_video(con, vid)
    return _cards_with(con, recommend.similar(con, vid, u["id"], max(1, min(limit, 30))), u["id"])


@app.post("/api/recommend/hide/{vid}")
def rec_hide(vid: int, u=Depends(current_user)):
    con = db.get()
    _need_video(con, vid)
    con.execute("INSERT OR REPLACE INTO rec_feedback(user_id,video_id,kind) VALUES(?,?,'hide')", (u["id"], vid))
    con.commit()
    return {"ok": True}


@app.delete("/api/recommend/hide/{vid}")
def rec_unhide(vid: int, u=Depends(current_user)):
    con = db.get()
    con.execute("DELETE FROM rec_feedback WHERE user_id=? AND video_id=?", (u["id"], vid))
    con.commit()
    return {"ok": True}


@app.get("/api/home")
def home(u=Depends(current_user)):
    con = db.get()
    cont = []
    for h in con.execute("SELECT h.video_id, MAX(h.t) t, MAX(h.viewed_at) at FROM history h JOIN videos v ON v.id=h.video_id "
                         "WHERE h.user_id=? AND h.t >= 30 AND (v.duration_s IS NULL OR h.t < v.duration_s - 60) "
                         "GROUP BY h.video_id ORDER BY at DESC LIMIT 6", (u["id"],)).fetchall():
        v = con.execute("SELECT * FROM videos WHERE id=?", (h["video_id"],)).fetchone()
        if v:
            c = video_cards(con, [v], u["id"])[0]
            c["resume_t"] = h["t"]
            cont.append(c)
    club_new = con.execute("SELECT COUNT(*) FROM videos WHERE kind='club' AND added_at > datetime('now','-7 days')").fetchone()[0]
    replies = con.execute("SELECT COUNT(*) FROM notes r JOIN notes p ON p.id=r.parent_id WHERE p.user_id=? AND r.user_id!=? "
                          "AND r.created_at > datetime('now','-7 days')", (u["id"], u["id"])).fetchone()[0]
    return {"continue": cont, "saved": recommend.saved_with_counts(con, u["id"], build_query),
            "club_new": club_new, "replies": replies}


def _video_notes(con, vid: int, uid: int) -> list[dict]:
    """Notes of one video that `uid` may see, flat: top-level notes (mine + shared) by position, each
    followed by its replies (oldest first). A reply is only listed under a note the user can see."""
    top = rows(con.execute("SELECT n.*, COALESCE(u.display_name,u.username) author FROM notes n JOIN users u ON u.id=n.user_id "
                           "WHERE n.video_id=? AND n.parent_id IS NULL AND (n.user_id=? OR n.shared=1) ORDER BY n.t, n.id", (vid, uid)))
    reps: dict[int, list[dict]] = {}
    for r in con.execute("SELECT n.*, COALESCE(u.display_name,u.username) author FROM notes n JOIN users u ON u.id=n.user_id "
                         "WHERE n.video_id=? AND n.parent_id IS NOT NULL AND (n.user_id=? OR n.shared=1) ORDER BY n.id", (vid, uid)):
        reps.setdefault(r["parent_id"], []).append(dict(r))
    out = []
    for n in top:
        out.append(n)
        out += reps.get(n["id"], [])
    return out


@app.get("/api/notes")
def notes(video_id: int, u=Depends(current_user)):
    return _video_notes(db.get(), video_id, u["id"])


@app.get("/api/notes/mine")
def notes_mine(u=Depends(current_user)):
    return rows(db.get().execute("SELECT n.*, v.title video_title, COALESCE(u.display_name,u.username) author, "
                                 "(SELECT COUNT(*) FROM notes r WHERE r.parent_id=n.id AND r.user_id!=n.user_id) n_replies FROM notes n "
                                 "JOIN videos v ON v.id=n.video_id JOIN users u ON u.id=n.user_id WHERE n.user_id=? ORDER BY n.updated_at DESC, n.id DESC", (u["id"],)))


@app.get("/api/notes/replies")
def notes_replies(u=Depends(current_user)):
    """Replies other members wrote under my notes (newest first)."""
    return rows(db.get().execute(
        "SELECT r.*, v.title video_title, COALESCE(a.display_name,a.username) author, p.body parent_body "
        "FROM notes r JOIN notes p ON p.id=r.parent_id JOIN videos v ON v.id=r.video_id JOIN users a ON a.id=r.user_id "
        "WHERE p.user_id=? AND r.user_id!=? AND r.shared=1 ORDER BY r.created_at DESC, r.id DESC LIMIT 300", (u["id"], u["id"])))


def _note_t(v, default=None):
    """Note position in seconds: non-negative int or None."""
    if v is None or v == "":
        return default
    t = _int(v, "t")
    if t < 0 or t > 60 * 60 * 24:
        raise HTTPException(400, "t が範囲外です")
    return t


def _note_body(body: dict, default: str | None = None) -> str:
    v = body.get("body", default)
    if not isinstance(v, str) or not v.strip():
        raise HTTPException(400, "本文が空です")
    return v.strip()[:5000]


@app.post("/api/notes")
def note_add(body: dict = Body(...), u=Depends(current_user)):
    con = db.get()
    text = _note_body(body)
    if body.get("parent_id") not in (None, ""):
        # reply: one level deep (a reply to a reply hangs under the same top-level note); it takes the
        # position, video and visibility of the note it answers
        p = con.execute("SELECT * FROM notes WHERE id=?", (_int(body["parent_id"], "parent_id"),)).fetchone()
        if p and p["parent_id"]:
            p = con.execute("SELECT * FROM notes WHERE id=?", (p["parent_id"],)).fetchone()
        if not p or not (p["shared"] or p["user_id"] == u["id"]):
            raise HTTPException(404, "返信先のメモが見つかりません")
        nid = con.execute("INSERT INTO notes(user_id,video_id,t,body,shared,parent_id) VALUES(?,?,?,?,?,?)",
                          (u["id"], p["video_id"], p["t"], text, p["shared"], p["id"])).lastrowid
    else:
        vid = _int(body.get("video_id"), "video_id")
        _need_video(con, vid)
        nid = con.execute("INSERT INTO notes(user_id,video_id,t,body,shared) VALUES(?,?,?,?,?)",
                          (u["id"], vid, _note_t(body.get("t")), text, 1 if body.get("shared") else 0)).lastrowid
    con.commit()
    return dict(con.execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone())


def _own_note(nid, u):
    n = db.get().execute("SELECT * FROM notes WHERE id=?", (nid,)).fetchone()
    if not n or (n["user_id"] != u["id"] and u["role"] != "admin"):
        raise HTTPException(404)
    return n


@app.put("/api/notes/{nid}")
def note_upd(nid: int, body: dict = Body(...), u=Depends(current_user)):
    n = _own_note(nid, u)
    con = db.get()
    text = _note_body(body, n["body"])
    if n["parent_id"]:   # a reply keeps the position and visibility of the note it answers
        con.execute("UPDATE notes SET body=?, updated_at=datetime('now') WHERE id=?", (text, nid))
    else:
        shared = 1 if body.get("shared", n["shared"]) else 0
        con.execute("UPDATE notes SET body=?, t=?, shared=?, updated_at=datetime('now') WHERE id=?",
                    (text, _note_t(body.get("t", n["t"]), n["t"]), shared, nid))
        con.execute("UPDATE notes SET t=(SELECT t FROM notes WHERE id=?), shared=? WHERE parent_id=?", (nid, shared, nid))
    con.commit()
    return {"ok": True}


@app.delete("/api/notes/{nid}")
def note_del(nid: int, u=Depends(current_user)):
    _own_note(nid, u)
    con = db.get()
    con.execute("DELETE FROM notes WHERE id=?", (nid,))
    con.commit()
    return {"ok": True}


@app.get("/api/playlists")
def playlists(u=Depends(current_user)):
    out = rows(db.get().execute(
        "SELECT p.*, COALESCE(u.display_name,u.username) owner, p.user_id=? mine, (SELECT COUNT(*) FROM playlist_items i WHERE i.playlist_id=p.id) n_items "
        "FROM playlists p JOIN users u ON u.id=p.user_id WHERE p.user_id=? OR p.shared=1 ORDER BY mine DESC, p.created_at DESC, p.id DESC", (u["id"], u["id"])))
    for p in out:
        p["mine"] = bool(p["mine"])  # real boolean (SQLite gives 0/1)
    return out


@app.post("/api/playlists")
def pl_add(body: dict = Body(...), u=Depends(current_user)):
    con = db.get()
    pid = con.execute("INSERT INTO playlists(user_id,name,description,shared) VALUES(?,?,?,?)",
                      (u["id"], (body.get("name") or "無題")[:200], body.get("description"), 1 if body.get("shared") else 0)).lastrowid
    con.commit()
    return dict(con.execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone())


def _pl(pid, u, write=False):
    p = db.get().execute("SELECT * FROM playlists WHERE id=?", (pid,)).fetchone()
    if not p or (p["user_id"] != u["id"] and not (p["shared"] and not write) and u["role"] != "admin"):
        raise HTTPException(404)
    return p


def _pl_items(con, pid, uid):
    out = []
    for it in con.execute("SELECT * FROM playlist_items WHERE playlist_id=? ORDER BY position, id", (pid,)):
        v = con.execute("SELECT * FROM videos WHERE id=?", (it["video_id"],)).fetchone()
        if v:
            out.append({"id": it["id"], "video": video_cards(con, [v], uid)[0], "t": it["t"], "comment": it["comment"], "position": it["position"]})
    return out


@app.get("/api/playlists/{pid}")
def pl_get(pid: int, u=Depends(current_user)):
    p = _pl(pid, u)
    return {"playlist": {**dict(p), "mine": p["user_id"] == u["id"]}, "items": _pl_items(db.get(), pid, u["id"])}


@app.put("/api/playlists/{pid}")
def pl_upd(pid: int, body: dict = Body(...), u=Depends(current_user)):
    p = _pl(pid, u, True)
    con = db.get()
    shared = 1 if body.get("shared", p["shared"]) else 0
    name = str(body.get("name") or p["name"])[:200]
    # un-sharing also revokes the public link: the token is cleared (a later re-share issues a new one)
    con.execute("UPDATE playlists SET name=?, description=?, shared=?, share_token=CASE WHEN ? THEN share_token ELSE NULL END WHERE id=?",
                (name, body.get("description", p["description"]), shared, shared, pid))
    con.commit()
    return {"ok": True}


@app.delete("/api/playlists/{pid}")
def pl_del(pid: int, u=Depends(current_user)):
    _pl(pid, u, True)
    con = db.get()
    con.execute("DELETE FROM playlists WHERE id=?", (pid,))
    con.commit()
    return {"ok": True}


@app.post("/api/playlists/{pid}/items")
def pl_item_add(pid: int, body: dict = Body(...), u=Depends(current_user)):
    _pl(pid, u, True)
    con = db.get()
    pos = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM playlist_items WHERE playlist_id=?", (pid,)).fetchone()[0]
    vid = _int(body.get("video_id"), "video_id")
    _need_video(con, vid)
    con.execute("INSERT INTO playlist_items(playlist_id,video_id,t,comment,position) VALUES(?,?,?,?,?)",
                (pid, vid, body.get("t"), body.get("comment"), pos))
    con.commit()
    return {"ok": True}


@app.delete("/api/playlists/{pid}/items/{iid}")
def pl_item_del(pid: int, iid: int, u=Depends(current_user)):
    _pl(pid, u, True)
    con = db.get()
    con.execute("DELETE FROM playlist_items WHERE id=? AND playlist_id=?", (iid, pid))
    con.commit()
    return {"ok": True}


@app.post("/api/playlists/{pid}/share")
def pl_share(pid: int, request: Request, body: dict | None = Body(None), u=Depends(current_user)):
    """Issue (or return) the public read-only link. Sharing by link also sets shared=1.
    `{rotate:true}` replaces the token (old link dies); `{revoke:true}` removes the link."""
    p = _pl(pid, u, True)
    body = body or {}
    con = db.get()
    if body.get("revoke"):
        con.execute("UPDATE playlists SET share_token=NULL WHERE id=?", (pid,))
        con.commit()
        return {"token": None, "url": None}
    tok = p["share_token"] if (p["share_token"] and p["shared"] and not body.get("rotate")) else secrets.token_urlsafe(16)
    con.execute("UPDATE playlists SET share_token=?, shared=1 WHERE id=?", (tok, pid))
    con.commit()
    base = str(request.base_url).rstrip("/")
    return {"token": tok, "url": f"{base}/#/share/{tok}"}


@app.delete("/api/playlists/{pid}/share")
def pl_unshare(pid: int, u=Depends(current_user)):
    _pl(pid, u, True)
    con = db.get()
    con.execute("UPDATE playlists SET share_token=NULL WHERE id=?", (pid,))
    con.commit()
    return {"ok": True}


@app.get("/api/share/{token}")
def share(token: str):
    con = db.get()
    p = None
    if len(token) >= 16:
        p = con.execute("SELECT id, name, description, created_at FROM playlists WHERE share_token=? AND shared=1", (token,)).fetchone()
    if not p:
        raise HTTPException(404)
    # the public link never exposes club videos (unlisted practice footage), whoever put them in the list
    items = [it for it in _pl_items(con, p["id"], -1) if it["video"]["kind"] != "club"]
    for it in items:  # public view: strip personal flags
        it["video"].pop("is_fav", None)
    return {"playlist": dict(p), "items": items}


# ---------------- club videos (部内動画) ----------------
def _played_on(v) -> str | None:
    if v is None or v == "":
        return None
    try:
        if not isinstance(v, str):
            raise ValueError
        d = dt.date.fromisoformat(v.strip()[:10])
    except ValueError:
        raise HTTPException(400, "実施日は YYYY-MM-DD で指定してください")
    if not 1990 <= d.year <= dt.date.today().year + 1:
        raise HTTPException(400, "実施日が範囲外です")
    return d.isoformat()


def _club_rows(con, u: dict, where: str = "", args: tuple = ()) -> list[dict]:
    out = rows(con.execute(
        "SELECT v.id, v.platform, v.platform_id, v.url, v.title, v.description, v.channel_title, v.duration_s, v.status, v.kind, "
        "v.played_on, v.added_at, v.added_by, COALESCE(a.display_name, a.username) added_by_name, "
        "(SELECT COUNT(*) FROM notes n WHERE n.video_id=v.id AND n.shared=1) n_notes, "
        "(SELECT MAX(n.created_at) FROM notes n WHERE n.video_id=v.id AND n.shared=1) last_note_at "
        f"FROM videos v LEFT JOIN users a ON a.id=v.added_by WHERE v.kind='club' {where} "
        "ORDER BY COALESCE(v.played_on, substr(v.added_at,1,10)) DESC, v.id DESC LIMIT 500", args))
    for r in out:
        r["can_edit"] = u["role"] == "admin" or r["added_by"] == u["id"]
    return out


def _club_video(vid: int, u: dict):
    """The club video `vid` if `u` may change it (the member who added it, or an admin)."""
    v = db.get().execute("SELECT * FROM videos WHERE id=? AND kind='club'", (vid,)).fetchone()
    if not v:
        raise HTTPException(404, "部内動画が見つかりません")
    if u["role"] != "admin" and v["added_by"] != u["id"]:
        raise HTTPException(403, "追加した本人か管理者だけが変更できます")
    return v


@app.get("/api/club/videos")
def club_list(u=Depends(current_user)):
    return _club_rows(db.get(), u)


@app.post("/api/club/videos")
def club_add(body: dict = Body(...), u=Depends(current_user)):
    from ..sources.linkcheck import ClubVideoError, add_club_video
    url = _str(body, "url", 500)
    if not url:
        raise HTTPException(400, "YouTube の URL を入力してください")
    title, memo, played = _str(body, "title", 200), _str(body, "memo", 5000), _played_on(body.get("played_on"))
    con = db.get()
    if con.execute("SELECT COUNT(*) FROM videos WHERE kind='club' AND added_by=? AND added_at > datetime('now','-1 hour')",
                   (u["id"],)).fetchone()[0] >= 30 and u["role"] != "admin":
        raise HTTPException(429, "短時間に追加しすぎです。しばらくしてからもう一度試してください")
    try:
        vid = add_club_video(url, u["id"], title or None, played, memo or None)
    except ClubVideoError as e:
        return JSONResponse({"detail": e.message, "video_id": e.video_id}, status_code=e.status)
    return _club_rows(con, u, "AND v.id=?", (vid,))[0]


@app.patch("/api/club/videos/{vid}")
def club_update(vid: int, body: dict = Body(...), u=Depends(current_user)):
    v = _club_video(vid, u)
    upd: dict = {}
    if "title" in body:
        upd["title"] = _str(body, "title", 200)
        if not upd["title"]:
            raise HTTPException(400, "タイトルを入力してください")
    if "played_on" in body:
        upd["played_on"] = _played_on(body["played_on"])
        upd["event_year"] = int(upd["played_on"][:4]) if upd["played_on"] else None
    if "memo" in body:
        upd["description"] = _str(body, "memo", 5000) or None
    con = db.get()
    if upd:
        for k, val in upd.items():
            _audit(con, u["id"], "videos", vid, k, v[k], val)
        con.execute("UPDATE videos SET " + ",".join(f"{k}=?" for k in upd) + ", updated_at=datetime('now') WHERE id=? AND kind='club'",
                    (*upd.values(), vid))
        refresh_fts(con, [vid])
        con.commit()
    return _club_rows(con, u, "AND v.id=?", (vid,))[0]


@app.delete("/api/club/videos/{vid}")
def club_delete(vid: int, u=Depends(current_user)):
    v = _club_video(vid, u)
    con = db.get()
    with db.tx(con):
        _audit(con, u["id"], "videos", vid, "delete", f"{v['platform_id']} {v['title']}"[:300], None)
        con.execute("UPDATE videos SET duplicate_of=NULL WHERE duplicate_of=?", (vid,))
        con.execute("DELETE FROM videos_fts WHERE rowid=?", (vid,))
        # notes, favourites, history, playlist items, bouts and tags go with it (ON DELETE CASCADE)
        con.execute("DELETE FROM videos WHERE id=? AND kind='club'", (vid,))
    return {"ok": True}


# ---------------- export ----------------
EXPORT_COLS = ["video_id", "title", "url_at_bout", "kind", "competition", "level", "year", "age", "countries", "round", "fencer_a", "country_a", "hand_a",
               "fencer_b", "country_b", "hand_b", "score_a", "score_b", "t_start", "t_end", "bout_source", "bout_confidence",
               "tags", "channel", "published_at", "duration_s", "status", "summary_ja"]


def export_rows(p: dict, uid: int):
    con = db.get()
    where, args = build_query(p, uid)
    vr = con.execute(f"SELECT v.*, c.name cname, c.level clevel, c.year cyear FROM videos v LEFT JOIN competitions c ON c.id=v.competition_id "
                     f"WHERE {where} ORDER BY {SORTS['new']} LIMIT 20000", args).fetchall()
    for v in vr:
        tags = ",".join(r[0] for r in con.execute("SELECT tag FROM video_tags WHERE video_id=?", (v["id"],)))
        base = {"video_id": v["id"], "title": v["title"], "kind": v["kind"], "competition": v["event_name"] or v["cname"], "level": v["event_level"] or v["clevel"],
                "year": v["event_year"] or v["cyear"], "age": v["age_cat"], "countries": v["countries"],
                "tags": tags, "channel": v["channel_title"], "published_at": v["published_at"], "duration_s": v["duration_s"],
                "status": v["status"], "summary_ja": v["summary_ja"]}
        bs = con.execute("SELECT * FROM bouts WHERE video_id=? ORDER BY t_start", (v["id"],)).fetchall()
        if not bs:
            yield {**base, "url_at_bout": v["url"]}
        for b in bs:
            fa, fb = _fencer_ref(con, b["fencer_a_id"]) or {}, _fencer_ref(con, b["fencer_b_id"]) or {}
            yield {**base, "url_at_bout": v["url"] + (f"&t={b['t_start']}s" if b["t_start"] else ""), "round": b["round"],
                   "fencer_a": fa.get("name") or b["fencer_a_raw"], "country_a": fa.get("country"), "hand_a": fa.get("hand"),
                   "fencer_b": fb.get("name") or b["fencer_b_raw"], "country_b": fb.get("country"), "hand_b": fb.get("hand"),
                   "score_a": b["score_a"], "score_b": b["score_b"], "t_start": b["t_start"], "t_end": b["t_end"],
                   "bout_source": b["source"], "bout_confidence": b["confidence"]}


def _cell(v):
    """Spreadsheet formula-injection guard: prefix text starting with = + - @ TAB CR LF with a quote.
    Empty strings and non-strings pass through untouched."""
    if isinstance(v, str) and v and v[0] in "=+-@\t\r\n":
        return "'" + v
    return v


@app.get("/api/export")
def export(request: Request, u=Depends(current_user)):
    p = dict(request.query_params)
    fmt = p.pop("format", "csv")
    data = list(export_rows(p, u["id"]))
    if fmt == "xlsx":
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "epee"
        ws.append(EXPORT_COLS)
        for r in data:
            ws.append([_cell(r.get(c)) for c in EXPORT_COLS])
        ws.freeze_panes = "A2"
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 headers={"Content-Disposition": "attachment; filename=epee_export.xlsx"})
    buf = io.StringIO()
    buf.write("﻿")  # BOM so Excel opens UTF-8 Japanese correctly
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLS, extrasaction="ignore")
    w.writeheader()
    for r in data:
        w.writerow({k: _cell(v) for k, v in r.items()})
    return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=epee_export.csv"})


# ---------------- admin ----------------
def dashboard_data() -> dict:
    con = db.get()
    one = lambda q, *a: con.execute(q, a).fetchone()[0]  # noqa: E731
    return {
        "counts": {
            "videos": one("SELECT COUNT(*) FROM videos WHERE duplicate_of IS NULL"),
            "duplicates": one("SELECT COUNT(*) FROM videos WHERE duplicate_of IS NOT NULL"),
            "by_kind": {r[0]: r[1] for r in con.execute("SELECT kind, COUNT(*) FROM videos WHERE duplicate_of IS NULL AND is_epee_men IS NOT 0 GROUP BY kind")},
            "matches_epee_men": one("SELECT COUNT(*) FROM videos WHERE kind='match' AND is_epee_men=1 AND duplicate_of IS NULL"),
            "bouts": one("SELECT COUNT(*) FROM bouts"),
            "bouts_by_source": {r[0]: r[1] for r in con.execute("SELECT source, COUNT(*) FROM bouts GROUP BY source")},
            "fencers": one("SELECT COUNT(*) FROM fencers"),
            "fencers_with_hand": one("SELECT COUNT(*) FROM fencers WHERE hand IS NOT NULL"),
            "traits_by_source": {r[0]: r[1] for r in con.execute("SELECT source, COUNT(*) FROM traits WHERE superseded=0 GROUP BY source")},
            "touches": one("SELECT COUNT(*) FROM touches"),
            "bouts_needs_review": one("SELECT COUNT(*) FROM bouts WHERE needs_review=1"),
            "fencers_provisional": one("SELECT COUNT(*) FROM fencers WHERE provisional=1"),
            "analyzed": one("SELECT COUNT(*) FROM videos WHERE analysis_state='done'"),
            "dead_links": one("SELECT COUNT(*) FROM videos WHERE status!='ok'"),
            "competitions": one("SELECT COUNT(*) FROM competitions"),
            "official_bouts": one("SELECT COUNT(*) FROM official_bouts"),
            "bouts_official_linked": one("SELECT COUNT(*) FROM bouts WHERE official_bout_id IS NOT NULL"),
        },
        "jobs": jobs.counts(con),
        "cost": {"month_usd": round(costs.month_spend(), 4), "today_usd": round(costs.today_spend(), 4), "budget_usd": costs.budget(),
                 "by_model": costs.by_model_month(), "youtube_units_today": costs.youtube_units_today(),
                 "youtube_quota": config.YOUTUBE_DAILY_QUOTA},
        "keys": {"youtube": bool(config.YOUTUBE_API_KEY), "gemini": bool(config.GEMINI_API_KEY)},
        "recent_runs": rows(con.execute("SELECT task, started_at, finished_at, ok, summary FROM runs ORDER BY id DESC LIMIT 15")),
        "pending_approvals": [{"id": r["id"], "created_at": r["created_at"], **{k: json.loads(r["payload"]).get(k) for k in
                               ("estimate_usd", "n_videos", "video_hours", "model", "by_kind")}}
                              for r in con.execute("SELECT * FROM jobs WHERE kind='approval' AND status='held' ORDER BY id DESC")],
    }


@app.get("/api/admin/dashboard")
def dashboard(u=Depends(admin_user)):
    return dashboard_data()


def _audit(con, uid, entity, eid, field, old, new):
    con.execute("INSERT INTO edits(user_id,entity,entity_id,field,old_value,new_value) VALUES(?,?,?,?,?,?)",
                (uid, entity, eid, field, None if old is None else str(old), None if new is None else str(new)))


def _patch(table: str, eid: int, body: dict, allowed: set, u: dict, extra: dict | None = None):
    con = db.get()
    old = con.execute(f"SELECT * FROM {table} WHERE id=?", (eid,)).fetchone()
    if not old:
        raise HTTPException(404)
    upd = {k: v for k, v in body.items() if k in allowed}
    upd.update(extra or {})
    if not upd:
        return {"ok": True}
    for k, v in upd.items():
        _audit(con, u["id"], table, eid, k, old[k], v)
    con.execute(f"UPDATE {table} SET " + ",".join(f"{k}=?" for k in upd) + " WHERE id=?", (*upd.values(), eid))
    con.commit()
    return {"ok": True}


@app.patch("/api/admin/videos/{vid}")
def adm_video(vid: int, body: dict = Body(...), u=Depends(admin_user)):
    extra = {}
    if "kind" in body:
        cur = db.get().execute("SELECT kind FROM videos WHERE id=?", (vid,)).fetchone()
        if body["kind"] not in vocab.KINDS:
            raise HTTPException(400, "unknown kind")
        if cur and (body["kind"] == "club") != (cur["kind"] == "club"):
            # a club video is unlisted practice footage: it must never slide into the research list (or back)
            raise HTTPException(400, "部内動画と研究用動画の種別は相互に変更できません")
        extra["kind_source"] = "manual"
    if "is_epee_men" in body:
        extra["epee_source"] = "manual"
    if "competition_id" in body:
        extra["comp_source"] = "manual"
    if "summary_ja" in body:
        extra["summary_source"] = "manual"
    r = _patch("videos", vid, body, {"kind", "is_epee_men", "competition_id", "summary_ja", "status"}, u, extra)
    refresh_fts(db.get(), [vid]); db.get().commit()
    return r


BOUT_FIELDS = {"round", "fencer_a_id", "fencer_b_id", "t_start", "t_end", "score_a", "score_b", "competition_id", "fencer_a_raw", "fencer_b_raw"}


@app.post("/api/admin/bouts")
def adm_bout_add(body: dict = Body(...), u=Depends(admin_user)):
    con = db.get()
    f = {k: body.get(k) for k in BOUT_FIELDS}
    bid = con.execute("INSERT INTO bouts(video_id," + ",".join(f) + ",source,confidence) VALUES(?," + ",".join("?" * len(f)) + ",'manual',1.0)",
                      (int(body["video_id"]), *f.values())).lastrowid
    _audit(con, u["id"], "bouts", bid, "create", None, json.dumps(body, ensure_ascii=False))
    refresh_fts(con, [int(body["video_id"])])
    con.commit()
    return {"id": bid}


@app.patch("/api/admin/bouts/{bid}")
def adm_bout(bid: int, body: dict = Body(...), u=Depends(admin_user)):
    if body.get("verify"):
        extra = {"source": "verified", "confidence": 1.0, "needs_review": 0}
    else:   # any correction makes the bout the admin's: rules/AI re-runs must not replace it
        extra = {"source": "manual", "confidence": 1.0, "needs_review": 0} if any(k in body for k in BOUT_FIELDS) else {}
    if "round" in body:
        extra["round_source"] = None   # the round is now the admin's, no longer copied from the official bout
    r = _patch("bouts", bid, body, BOUT_FIELDS, u, extra)
    vid = db.get().execute("SELECT video_id FROM bouts WHERE id=?", (bid,)).fetchone()[0]
    refresh_fts(db.get(), [vid]); db.get().commit()
    return r


@app.delete("/api/admin/bouts/{bid}")
def adm_bout_del(bid: int, u=Depends(admin_user)):
    con = db.get()
    b = con.execute("SELECT video_id FROM bouts WHERE id=?", (bid,)).fetchone()
    if not b:
        raise HTTPException(404)
    _audit(con, u["id"], "bouts", bid, "delete", None, None)
    con.execute("DELETE FROM bouts WHERE id=?", (bid,))
    refresh_fts(con, [b["video_id"]])  # fencer names of the deleted bout must leave the search index
    con.commit()
    return {"ok": True}


@app.post("/api/admin/traits")
def adm_trait_add(body: dict = Body(...), u=Depends(admin_user)):
    con = db.get()
    if not isinstance(body.get("trait"), str) or body["trait"] not in vocab.TRAITS:
        raise HTTPException(400, "unknown trait")
    body["value"] = _norm_trait_value(body["trait"], body.get("value"))
    if not body.get("fencer_id") and not body.get("bout_id"):
        raise HTTPException(400, "fencer_id か bout_id が必要です")
    if body.get("fencer_id") and not con.execute("SELECT 1 FROM fencers WHERE id=?", (body["fencer_id"],)).fetchone():
        raise HTTPException(404, "選手が見つかりません")
    if body.get("bout_id") and not con.execute("SELECT 1 FROM bouts WHERE id=?", (body["bout_id"],)).fetchone():
        raise HTTPException(404, "試合が見つかりません")
    src = body.get("source") if body.get("source") in ("verified", "manual") else "manual"
    if body.get("bout_id") and body.get("fencer_id") and not body.get("side"):
        b = con.execute("SELECT fencer_a_id, fencer_b_id FROM bouts WHERE id=?", (body["bout_id"],)).fetchone()
        if b:
            body["side"] = "A" if b["fencer_a_id"] == body["fencer_id"] else ("B" if b["fencer_b_id"] == body["fencer_id"] else None)
    tid = con.execute("INSERT INTO traits(fencer_id,bout_id,side,trait,value,detail_ja,source,confidence,evidence) VALUES(?,?,?,?,?,?,?,1.0,?)",
                      (body.get("fencer_id"), body.get("bout_id"), body.get("side"), body["trait"], body["value"], body.get("detail_ja"), src,
                       f"by {u['username']}")).lastrowid
    if body["trait"] == "hand" and body.get("fencer_id") and not body.get("bout_id"):
        f = con.execute("SELECT hand_source FROM fencers WHERE id=?", (body["fencer_id"],)).fetchone()
        if f and f[0] != "official":
            con.execute("UPDATE fencers SET hand=?, hand_source=? WHERE id=?", (body["value"], src, body["fencer_id"]))
    _audit(con, u["id"], "traits", tid, "create", None, json.dumps(body, ensure_ascii=False))
    con.commit()
    return {"id": tid}


@app.patch("/api/admin/traits/{tid}")
def adm_trait(tid: int, body: dict = Body(...), u=Depends(admin_user)):
    extra = {"source": "verified", "confidence": 1.0} if body.get("verify") else {}
    if "value" in body and not body.get("verify"):
        extra = {"source": "manual", "confidence": 1.0}
    if "value" in body:
        t = db.get().execute("SELECT trait FROM traits WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404)
        body = {**body, "value": _norm_trait_value(t["trait"], body["value"])}
    return _patch("traits", tid, body, {"value", "detail_ja", "fencer_id", "side"}, u, extra)


@app.delete("/api/admin/traits/{tid}")
def adm_trait_del(tid: int, u=Depends(admin_user)):
    con = db.get()
    _audit(con, u["id"], "traits", tid, "delete", None, None)
    con.execute("UPDATE traits SET superseded=1 WHERE id=?", (tid,))
    con.commit()
    return {"ok": True}


@app.patch("/api/admin/touches/{tid}")
def adm_touch(tid: int, body: dict = Body(...), u=Depends(admin_user)):
    extra = {"source": "verified", "confidence": 1.0} if body.get("verify") else ({"source": "manual"} if body else {})
    return _patch("touches", tid, body, {"action", "target", "scorer", "t", "description_ja", "score_after"}, u, extra)


@app.delete("/api/admin/touches/{tid}")
def adm_touch_del(tid: int, u=Depends(admin_user)):
    con = db.get()
    _audit(con, u["id"], "touches", tid, "delete", None, None)
    con.execute("DELETE FROM touches WHERE id=?", (tid,))
    con.commit()
    return {"ok": True}


@app.post("/api/admin/tags")
def adm_tag_add(body: dict = Body(...), u=Depends(admin_user)):
    con = db.get()
    con.execute("INSERT OR REPLACE INTO video_tags(video_id,tag,source,confidence) VALUES(?,?,'manual',1.0)", (int(body["video_id"]), body["tag"]))
    _audit(con, u["id"], "video_tags", int(body["video_id"]), "add", None, body["tag"])
    con.commit()
    return {"ok": True}


@app.delete("/api/admin/tags")
def adm_tag_del(body: dict = Body(...), u=Depends(admin_user)):
    con = db.get()
    con.execute("DELETE FROM video_tags WHERE video_id=? AND tag=?", (int(body["video_id"]), body["tag"]))
    _audit(con, u["id"], "video_tags", int(body["video_id"]), "remove", body["tag"], None)
    con.commit()
    return {"ok": True}


@app.get("/api/admin/users")
def adm_users(u=Depends(admin_user)):
    return rows(db.get().execute("SELECT id, username, display_name, role, created_at FROM users ORDER BY id"))


@app.post("/api/admin/users")
def adm_user_add(body: dict = Body(...), u=Depends(admin_user)):
    if len(body.get("password") or "") < 8:
        raise HTTPException(400, "パスワードは8文字以上")
    con = db.get()
    try:
        con.execute("INSERT INTO users(username,display_name,pw_hash,role) VALUES(?,?,?,?)",
                    (body["username"], body.get("display_name") or body["username"], hash_pw(body["password"]),
                     "admin" if body.get("role") == "admin" else "member"))
    except Exception:  # noqa: BLE001
        raise HTTPException(400, "そのユーザー名は使われています")
    con.commit()
    return {"ok": True}


@app.delete("/api/admin/users/{uid}")
def adm_user_del(uid: int, u=Depends(admin_user)):
    if uid == u["id"]:
        raise HTTPException(400, "自分自身は削除できません")
    con = db.get()
    # edits.user_id has no ON DELETE action: keep the audit trail but detach it from the user
    con.execute("UPDATE edits SET user_id=NULL WHERE user_id=?", (uid,))
    con.execute("DELETE FROM users WHERE id=?", (uid,))
    con.commit()
    return {"ok": True}


@app.get("/api/admin/invites")
def adm_invites(u=Depends(admin_user)):
    return rows(db.get().execute(
        f"SELECT i.code, i.created_at, i.expires_at, i.max_uses, i.uses, i.revoked, {INVITE_STATE} state, "
        "COALESCE(c.display_name, c.username) created_by_name FROM invites i LEFT JOIN users c ON c.id=i.created_by "
        "ORDER BY i.created_at DESC, i.rowid DESC LIMIT 200"))


@app.post("/api/admin/invites")
def adm_invite_add(body: dict | None = Body(None), u=Depends(admin_user)):
    body = body or {}
    days, max_uses = _int(body.get("days"), "days", 14), _int(body.get("max_uses"), "max_uses", 30)
    if not 1 <= days <= 365:
        raise HTTPException(400, "有効期間は 1〜365 日で指定してください")
    if not 1 <= max_uses <= 1000:
        raise HTTPException(400, "使用回数は 1〜1000 で指定してください")
    con = db.get()
    code = "".join(secrets.choice(INVITE_ALPHABET) for _ in range(10))
    con.execute("INSERT INTO invites(code,created_by,expires_at,max_uses) VALUES(?,?,datetime('now',?),?)",
                (code, u["id"], f"+{days} days", max_uses))
    _audit(con, u["id"], "invites", 0, "create", None, f"{code[:3]}… {days}d x{max_uses}")
    con.commit()
    return dict(con.execute(f"SELECT code, created_at, expires_at, max_uses, uses, revoked, {INVITE_STATE} state FROM invites WHERE code=?",
                            (code,)).fetchone())


@app.delete("/api/admin/invites/{code}")
def adm_invite_revoke(code: str, u=Depends(admin_user)):
    con = db.get()
    if con.execute("UPDATE invites SET revoked=1 WHERE code=?", (code,)).rowcount != 1:
        raise HTTPException(404, "招待コードが見つかりません")
    _audit(con, u["id"], "invites", 0, "revoke", f"{code[:3]}…", None)
    con.commit()
    return {"ok": True}


@app.post("/api/admin/budget")
def adm_budget(body: dict = Body(...), u=Depends(admin_user)):
    v = float(body["monthly_usd"])
    if v < 0:
        raise HTTPException(400)
    db.set_setting("monthly_budget_usd", str(v))
    return {"ok": True, "budget_usd": v}


@app.post("/api/admin/approvals/{aid}")
def adm_approve(aid: int, body: dict = Body(...), u=Depends(admin_user)):
    from ..analyze import gemini
    return {"result": gemini.approve_batch(aid, bool(body.get("approve")))}


@app.post("/api/admin/import")
def adm_import(body: dict = Body(...), u=Depends(admin_user)):
    from ..sources.linkcheck import import_urls
    return import_urls(body.get("text", "")[:200000], via=f"manual:{u['username']}")


# ---------------- static ----------------
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def health():
    return {"ok": True}


app.mount("/static", StaticFiles(directory=STATIC), name="static")
