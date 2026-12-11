"""Durable job queue on SQLite: idempotent enqueue, retry with exponential backoff,
crash-safe (stale 'running' jobs are re-queued on start), pause via 'held'."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
import traceback
from typing import Callable

from . import db

log = logging.getLogger("jobs")

HANDLERS: dict[str, Callable[[dict, int], None]] = {}


class Retry(Exception):
    """Raise to retry later without counting as a hard failure (e.g. quota exhausted)."""

    def __init__(self, msg: str, delay_s: int = 3600):
        super().__init__(msg)
        self.delay_s = delay_s


class Hold(Exception):
    """Raise to park the job until a human acts (e.g. budget approval needed)."""


def handler(kind: str):
    def deco(fn):
        HANDLERS[kind] = fn
        return fn
    return deco


def enqueue(kind: str, key: str, payload: dict | None = None, priority: int = 100,
            max_attempts: int = 5, reset: bool = False, con=None) -> bool:
    con = con or db.get()
    cur = con.execute(
        "INSERT OR IGNORE INTO jobs(kind,key,payload,priority,max_attempts) VALUES(?,?,?,?,?)",
        (kind, key, json.dumps(payload or {}, ensure_ascii=False), priority, max_attempts))
    if cur.rowcount == 0 and reset:
        con.execute("UPDATE jobs SET status='pending', attempts=0, next_run_at=datetime('now'), payload=?, updated_at=datetime('now') "
                    "WHERE kind=? AND key=? AND status IN ('done','failed','dead','held')",
                    (json.dumps(payload or {}, ensure_ascii=False), kind, key))
    con.commit()
    return cur.rowcount > 0


def heartbeat(job_id: int, con=None, payload: dict | None = None) -> None:
    """Long handlers call this so recover_stale() does not hand their job to a second worker."""
    con = con or db.get()
    if payload is None:
        con.execute("UPDATE jobs SET updated_at=datetime('now') WHERE id=?", (job_id,))
    else:
        con.execute("UPDATE jobs SET updated_at=datetime('now'), payload=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), job_id))
    con.commit()


def recover_stale(con=None) -> int:
    con = con or db.get()
    n = con.execute("UPDATE jobs SET status='pending', updated_at=datetime('now') "
                    "WHERE status='running' AND updated_at < datetime('now','-30 minutes')").rowcount
    con.commit()
    return n


def release_held(con=None) -> int:
    """Re-queue jobs parked for missing keys / budget; they re-park themselves if still blocked."""
    con = con or db.get()
    n = con.execute("UPDATE jobs SET status='pending', next_run_at=datetime('now') WHERE status='held' AND kind!='approval'").rowcount
    con.commit()
    return n


def claim(kinds: list[str] | None = None, con=None):
    con = con or db.get()
    q = "SELECT * FROM jobs WHERE status='pending' AND next_run_at <= datetime('now')"
    args: list = []
    if kinds:
        q += " AND kind IN (%s)" % ",".join("?" * len(kinds))
        args += kinds
    q += " ORDER BY priority, id LIMIT 1"
    with db.tx(con):
        row = con.execute(q, args).fetchone()
        if not row:
            return None
        con.execute("UPDATE jobs SET status='running', attempts=attempts+1, updated_at=datetime('now') WHERE id=?", (row["id"],))
    return row


def _finish(con, job_id: int, status: str, err: str | None = None, delay_s: int = 0):
    con.execute("UPDATE jobs SET status=?, last_error=?, next_run_at=datetime('now', ?), updated_at=datetime('now') WHERE id=?",
                (status, err, f"+{delay_s} seconds", job_id))
    con.commit()


def run_one(row, con=None) -> str:
    con = con or db.get()
    fn = HANDLERS.get(row["kind"])
    if not fn:
        _finish(con, row["id"], "failed", f"no handler for {row['kind']}")
        return "failed"
    attempt = row["attempts"] + 1          # claim() incremented it in the DB
    try:
        fn(json.loads(row["payload"] or "{}"), row["id"])
        _finish(con, row["id"], "done")
        return "done"
    except Retry as e:
        con.rollback()                     # never commit a handler's half-written state
        con.execute("UPDATE jobs SET attempts=MAX(0, attempts-1) WHERE id=?", (row["id"],))
        _finish(con, row["id"], "pending", str(e), e.delay_s)
        return "retry"
    except Hold as e:
        con.rollback()
        con.execute("UPDATE jobs SET attempts=MAX(0, attempts-1) WHERE id=?", (row["id"],))
        _finish(con, row["id"], "held", str(e))
        return "held"
    except Exception as e:  # noqa: BLE001
        con.rollback()
        err = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}"
        log.warning("job %s %s failed: %s", row["kind"], row["key"], e)
        if attempt >= row["max_attempts"]:
            _finish(con, row["id"], "dead", err)
            return "dead"
        delay = min(6 * 3600, 60 * (4 ** (attempt - 1)))
        _finish(con, row["id"], "pending", err, delay)
        return "retry"


def drain(kinds: list[str] | None = None, limit: int | None = None, sleep_s: float = 0.0,
          stop_after_s: float | None = None) -> dict:
    con = db.get()
    recover_stale(con)
    release_held(con)
    stats: dict[str, int] = {}
    n = 0
    t0 = time.time()
    while True:
        if limit is not None and n >= limit:
            break
        if stop_after_s and time.time() - t0 > stop_after_s:
            break
        try:
            row = claim(kinds, con)
        except sqlite3.OperationalError as e:  # "database is locked": another process is writing
            log.warning("claim: %s; retrying", e)
            time.sleep(5)
            continue
        if not row:
            break
        r = run_one(row, con)
        stats[r] = stats.get(r, 0) + 1
        n += 1
        if sleep_s:
            time.sleep(sleep_s)
    return stats


def counts(con=None) -> dict:
    con = con or db.get()
    out: dict[str, dict[str, int]] = {}
    for r in con.execute("SELECT kind,status,COUNT(*) n FROM jobs GROUP BY kind,status"):
        out.setdefault(r["kind"], {})[r["status"]] = r["n"]
    return out
