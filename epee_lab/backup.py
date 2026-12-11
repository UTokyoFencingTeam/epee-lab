"""Daily SQLite backup: online .backup() into backups/epee-YYYYMMDD.db.gz, keeping the newest KEEP copies.
Safe while the web app and worker are writing (sqlite's backup API takes a consistent snapshot)."""
from __future__ import annotations

import datetime as dt
import gzip
import shutil
import sqlite3

from . import config

KEEP = 14


def run() -> dict:
    out_dir = config.DATA_DIR.parent / "backups"
    out_dir.mkdir(exist_ok=True)
    day = dt.date.today().strftime("%Y%m%d")
    tmp = out_dir / f"epee-{day}.db"
    src = sqlite3.connect(config.DB_PATH)
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    dst.execute("PRAGMA journal_mode=DELETE")
    ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
    src.close()
    dst.close()
    gz = out_dir / f"epee-{day}.db.gz"
    with open(tmp, "rb") as f, gzip.open(gz, "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g)
    for p in (tmp, tmp.with_name(tmp.name + "-shm"), tmp.with_name(tmp.name + "-wal")):
        p.unlink(missing_ok=True)
    gz.chmod(0o600)
    old = sorted(out_dir.glob("epee-*.db.gz"))[:-KEEP]
    for p in old:
        p.unlink()
    return {"file": gz.name, "mb": round(gz.stat().st_size / 1e6, 1), "integrity": ok, "removed": len(old)}
