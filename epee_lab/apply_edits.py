"""Apply catalog corrections that admins queued on the Cloudflare site (D1 table catalog_edits).

The Cloudflare site cannot change the catalog directly (it is static JSON built from the batch DB), so
admin edits to videos / bouts / traits / touches / tags are stored in D1 and replayed here, through the
same FastAPI admin handlers the Mac mini version used, before the daily pipeline runs. Ids therefore
refer to the same rows the admin saw in yesterday's catalog.

Input: the JSON that `wrangler d1 execute --json --command "SELECT id, op, body FROM catalog_edits ..."` prints.
Output: SQL that marks each edit applied (or failed) in D1, to run after the batch DB has been saved.
"""
from __future__ import annotations

import json
import re

OP_RE = re.compile(r"^(POST|PATCH|PUT|DELETE) (/api/admin/(?:videos|bouts|traits|touches|tags)(?:/\d+)?)$")


def _rows(wrangler_json: str) -> list[dict]:
    data = json.loads(wrangler_json or "[]")
    if isinstance(data, dict):
        data = [data]
    out: list[dict] = []
    for block in data:
        out.extend(block.get("results") or [])
    return out


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def apply(wrangler_json: str) -> tuple[str, dict]:
    from fastapi.testclient import TestClient
    from epee_lab.web import app as A
    from epee_lab.web.auth import admin_user, current_user

    batch_admin = {"id": None, "username": "batch", "display_name": "管理者の修正（Cloudflare）", "role": "admin"}
    A.app.dependency_overrides[admin_user] = lambda: batch_admin
    A.app.dependency_overrides[current_user] = lambda: batch_admin
    client = TestClient(A.app, raise_server_exceptions=False)
    sql: list[str] = []
    stats = {"applied": 0, "failed": 0}
    try:
        for e in sorted(_rows(wrangler_json), key=lambda r: r["id"]):
            m = OP_RE.match(e.get("op") or "")
            if not m:
                status, result = 400, "op が不正です"
            else:
                try:
                    body = json.loads(e.get("body") or "{}")
                except ValueError:
                    body = {}
                r = client.request(m.group(1), m.group(2), json=body)
                status, result = r.status_code, r.text[:500]
            ok = 200 <= status < 300
            stats["applied" if ok else "failed"] += 1
            sql.append(f"UPDATE catalog_edits SET applied_at=datetime('now'), result={_q(('ok ' if ok else f'error {status} ') + result)} "
                       f"WHERE id={int(e['id'])} AND applied_at IS NULL;")
    finally:
        A.app.dependency_overrides.pop(admin_user, None)
        A.app.dependency_overrides.pop(current_user, None)
    return "\n".join(sql) + ("\n" if sql else ""), stats
