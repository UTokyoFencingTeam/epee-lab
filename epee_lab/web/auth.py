from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from fastapi import HTTPException, Request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .. import config, db

COOKIE = "epee_session"
MAX_AGE = 60 * 60 * 24 * 30


def _secret() -> str:
    if config.SECRET_KEY:
        return config.SECRET_KEY
    # generate once and persist into .env (never committed; .gitignore covers it)
    env = config.ROOT / ".env"
    key = secrets.token_urlsafe(48)
    with open(env, "a") as f:
        f.write(f"\nEPEE_SECRET_KEY={key}\n")
    os.chmod(env, 0o600)
    config.SECRET_KEY = key
    return key


def serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_secret(), salt="epee-session")


def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1)
    return "scrypt$" + salt.hex() + "$" + h.hex()


def check_pw(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except Exception:  # noqa: BLE001
        return False


_fails: dict[str, list[float]] = {}
_WINDOW = 600
_MAX_FAILS = 8
_MAX_KEYS = 5000


def _prune(now: float) -> None:
    """Keep the failure table bounded: drop expired keys, then the stalest ones."""
    for k in [k for k, v in _fails.items() if not v or now - v[-1] >= _WINDOW]:
        _fails.pop(k, None)
    if len(_fails) > _MAX_KEYS:
        for k in sorted(_fails, key=lambda k: _fails[k][-1])[: len(_fails) - _MAX_KEYS]:
            _fails.pop(k, None)


def throttle(*keys: str) -> None:
    """Raise 429 if any key (client address, username) has too many recent failures."""
    now = time.time()
    for key in keys:
        lst = _fails.get(key)
        if lst is None:
            continue
        lst = [t for t in lst if now - t < _WINDOW]
        if lst:
            _fails[key] = lst
        else:
            _fails.pop(key, None)
        if len(lst) >= _MAX_FAILS:
            raise HTTPException(429, "ログイン試行が多すぎます。10分後に再試行してください。")


def note_fail(*keys: str) -> None:
    now = time.time()
    for key in keys:
        _fails.setdefault(key, []).append(now)
    if len(_fails) > _MAX_KEYS:
        _prune(now)


def clear_fails(*keys: str) -> None:
    for key in keys:
        _fails.pop(key, None)


def make_token(uid: int, epoch: int) -> str:
    return serializer().dumps([uid, epoch])


def _parse_token(tok: str) -> tuple[int, int]:
    data = serializer().loads(tok, max_age=MAX_AGE)
    if isinstance(data, int):  # cookie issued before session epochs existed
        return data, 0
    if isinstance(data, list) and len(data) == 2 and all(isinstance(x, int) for x in data):
        return data[0], data[1]
    raise BadSignature("malformed session")


def current_user(request: Request) -> dict:
    tok = request.cookies.get(COOKIE)
    if not tok:
        raise HTTPException(401, "login required")
    try:
        uid, epoch = _parse_token(tok)
    except BadSignature:
        raise HTTPException(401, "invalid session")
    row = db.get().execute("SELECT id, username, display_name, role, session_epoch FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        raise HTTPException(401, "user not found")
    if (row["session_epoch"] or 0) != epoch:
        raise HTTPException(401, "session expired")
    return {k: row[k] for k in ("id", "username", "display_name", "role")}


def revoke_sessions(request: Request) -> None:
    """Server-side logout: bump the user's session epoch so every cookie issued so far stops working."""
    tok = request.cookies.get(COOKIE)
    if not tok:
        return
    try:
        uid, epoch = _parse_token(tok)
    except BadSignature:
        return
    con = db.get()
    con.execute("UPDATE users SET session_epoch=COALESCE(session_epoch,0)+1 WHERE id=? AND COALESCE(session_epoch,0)=?", (uid, epoch))
    con.commit()


def admin_user(request: Request) -> dict:
    u = current_user(request)
    if u["role"] != "admin":
        raise HTTPException(403, "admin only")
    return u
