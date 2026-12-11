"""Regression tests for the web code-review fixes (items 8-18)."""
import csv
import io
import json
import os
import tempfile

os.environ.setdefault("EPEE_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("EPEE_SECRET_KEY", "test-secret")
os.environ.setdefault("GEMINI_TIER", "paid")

from fastapi.testclient import TestClient  # noqa: E402

from epee_lab import db  # noqa: E402
from epee_lab.classify.rules import refresh_fts  # noqa: E402
from epee_lab.web import auth  # noqa: E402
from epee_lab.web.app import _cell, app  # noqa: E402

V: dict[str, int] = {}   # platform_id -> videos.id
F: dict[str, int] = {}   # name -> fencers.id
B: dict[str, int] = {}


def setup_module():
    db.init_db()
    con = db.get()
    con.execute("INSERT OR IGNORE INTO users(username,pw_hash,role) VALUES('rv_admin',?,'admin'),('rv_mem',?,'member'),('rv_victim',?,'member')",
                (auth.hash_pw("rv-admin-pw1"), auth.hash_pw("rv-mem-pw12"), auth.hash_pw("rv-victim-1")))
    for name, hand, src in [("ZZTRAIT Alpha", None, None), ("ZZHAND Manual", "R", "manual"), ("ZZHAND Official", "R", "official")]:
        F[name] = con.execute("INSERT INTO fencers(name,hand,hand_source) VALUES(?,?,?)", (name, hand, src)).lastrowid
    comp = con.execute("INSERT INTO competitions(name,level,year) VALUES('ZZ Review Cup','OTHER',2030)").lastrowid
    # kind=lesson so the fixtures of test_api (which may share this DB) are unaffected
    vids = [("rv_a", "zzsort alpha clip", "2009-05-01T00:00:00Z", comp, ""),       # year 2030 from competition (INT)
            ("rv_b", "zzsort bravo clip", "2019-05-01T00:00:00Z", None, ""),        # year from published_at (TEXT)
            ("rv_c", "zzsort charlie clip", "2031-05-01T00:00:00Z", None, ""),
            ("rv_d", "zzsort delta clip", "2019-05-01T00:00:00Z", None, ""),        # same timestamp as rv_b → id tiebreak
            ("rv_e", "", "2001-01-01T00:00:00Z", None, "\tcmd"),                     # empty title, TAB-leading summary
            ("rv_f", "=HYPERLINK(1) zzformula", "2001-01-02T00:00:00Z", None, "+1"),
            ("rv_g", "zzmulti quartz 突き nebula", "2002-01-01T00:00:00Z", None, ""),
            ("rv_h", "zzmulti quartz only", "2002-01-02T00:00:00Z", None, "")]
    for pid, title, pub, cid, summ in vids:
        V[pid] = con.execute("INSERT INTO videos(platform_id,url,title,description,published_at,duration_s,kind,competition_id,summary_ja) "
                             "VALUES(?,?,?,?,?,?,'lesson',?,?)",
                             (pid, "https://www.youtube.com/watch?v=" + pid, title, "", pub, 60, cid, summ)).lastrowid
    for key, pid, fa, fb in [("trait", "rv_a", "ZZTRAIT Alpha", None), ("man", "rv_b", "ZZHAND Manual", None), ("off", "rv_c", "ZZHAND Official", None)]:
        B[key] = con.execute("INSERT INTO bouts(video_id,fencer_a_id,fencer_b_id,fencer_b_raw,source,confidence) VALUES(?,?,?,?,'manual',1.0)",
                             (V[pid], F[fa], fb, "ZZOPPONENT Raw")).lastrowid
    ins = "INSERT INTO traits(bout_id,side,fencer_id,trait,value,source,confidence) VALUES(?,?,?,?,?,?,?)"
    fid, bid = F["ZZTRAIT Alpha"], B["trait"]
    con.execute(ins, (bid, "A", fid, "favorite_actions", "足突きが得意, fleche", "ai", 0.5))        # legacy plain text
    con.execute(ins, (bid, "A", fid, "favorite_actions", json.dumps(["fleche", "lunge"]), "verified", 1.0))
    con.execute(ins, (bid, "A", fid, "grip", "pistol", "ai", 0.6))
    con.execute(ins, (None, None, fid, "grip", "pistol", "verified", 1.0))
    con.execute(ins, (None, None, fid, "grip", "french", "ai", 0.4))
    con.execute(ins, (B["man"], "A", F["ZZHAND Manual"], "style", "counter", "manual", 1.0))
    con.execute(ins, (B["off"], "A", F["ZZHAND Official"], "style", "counter", "official", 1.0))
    tq = "INSERT INTO touches(bout_id,t,scorer,action,target,source,confidence) VALUES(?,?,?,?,?,?,?)"
    con.execute(tq, (B["man"], 5, "A", "corps_a_corps", "body", "ai", 0.5))
    con.execute(tq, (B["off"], 5, "A", "corps_a_corps", "body", "verified", 1.0))
    refresh_fts(con, list(V.values()))
    con.commit()
    auth._fails.clear()


def teardown_module():
    auth._fails.clear()


def client(user="rv_admin", pw="rv-admin-pw1"):
    c = TestClient(app)
    r = c.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return c


def pids(r):
    assert r.status_code == 200, r.text
    return [i["platform_id"] for i in r.json()["items"]]


# ---- 8: fencer summary ----
def test_fencer_summary_plain_text_trait():
    c = client()
    r = c.get(f"/api/fencers/{F['ZZTRAIT Alpha']}")
    assert r.status_code == 200, r.text
    s = r.json()["summary"]
    assert isinstance(s["grip"], list)
    assert s["grip"][0] == {"value": "pistol", "count": 2, "best_source": "verified"}
    assert s["grip"][1] == {"value": "french", "count": 1, "best_source": "ai"}
    fav = {x["value"]: x for x in s["favorite_actions"]}
    assert fav["fleche"]["count"] == 2 and fav["fleche"]["best_source"] == "verified"
    assert "足突きが得意" in fav and "lunge" in fav
    assert s["favorite_actions"][0]["value"] == "fleche"


def test_admin_trait_validation():
    c = client()
    fid = F["ZZTRAIT Alpha"]
    assert c.post("/api/admin/traits", json={"fencer_id": fid, "trait": "grip", "value": "banana"}).status_code == 400
    assert c.post("/api/admin/traits", json={"fencer_id": fid, "trait": "grip"}).status_code == 400
    assert c.post("/api/admin/traits", json={"fencer_id": fid, "trait": "favorite_actions", "value": "nonsense"}).status_code == 400
    assert c.post("/api/admin/traits", json={"fencer_id": 987654, "trait": "grip", "value": "french"}).status_code == 404
    r = c.post("/api/admin/traits", json={"fencer_id": fid, "trait": "favorite_actions", "value": "beat, 足突き"})
    assert r.status_code == 200, r.text
    con = db.get()
    assert json.loads(con.execute("SELECT value FROM traits WHERE id=?", (r.json()["id"],)).fetchone()[0]) == ["beat", "foot_touch"]
    r2 = c.post("/api/admin/traits", json={"fencer_id": fid, "trait": "favorite_actions", "value": ["feint"]})
    assert r2.status_code == 200
    assert c.patch(f"/api/admin/traits/{r2.json()['id']}", json={"value": "x y z"}).status_code == 400
    assert c.patch(f"/api/admin/traits/{r2.json()['id']}", json={"value": "remise"}).status_code == 200
    assert con.execute("SELECT value FROM traits WHERE id=?", (r2.json()["id"],)).fetchone()[0] == '["remise"]'
    assert not con.in_transaction
    assert c.get(f"/api/fencers/{fid}").status_code == 200


# ---- 9: sorting ----
def test_sort_new_old_mixed_year_sources():
    c = client()
    lo, hi = sorted([V["rv_b"], V["rv_d"]])
    by_id = {v: k for k, v in V.items()}
    # competition year 2030 (INT) must sort between 2031 and 2019 taken from published_at (TEXT)
    assert pids(c.get("/api/videos", params={"q": "zzsort", "sort": "new"})) == ["rv_c", "rv_a", by_id[hi], by_id[lo]]
    assert pids(c.get("/api/videos", params={"q": "zzsort", "sort": "old"})) == [by_id[lo], by_id[hi], "rv_a", "rv_c"]
    # stable paging thanks to the id tiebreaker
    p1 = pids(c.get("/api/videos", params={"q": "zzsort", "sort": "new", "per": 3, "page": 1}))
    p2 = pids(c.get("/api/videos", params={"q": "zzsort", "sort": "new", "per": 3, "page": 2}))
    assert p1 + p2 == ["rv_c", "rv_a", by_id[hi], by_id[lo]]


def test_bad_numeric_params_are_400_not_500():
    c = client()
    for params in ({"per": "abc"}, {"page": "x"}, {"year_from": "20x4"}, {"year_to": "?"}, {"fencer": "me"}):
        assert c.get("/api/videos", params=params).status_code == 400, params
    assert c.get("/api/videos", params={"per": "", "page": ""}).status_code == 200
    assert c.get("/api/export", params={"year_from": "abc"}).status_code == 400


# ---- 10: integrity errors / open transactions ----
def test_missing_video_is_404_and_db_not_locked():
    c = client()
    con = db.get()
    assert c.post("/api/favorites/999999").status_code == 404
    assert c.post("/api/history", json={"video_id": 999999, "t": 3}).status_code == 404
    assert c.post("/api/history", json={"t": 3}).status_code == 400
    assert c.post("/api/notes", json={"video_id": 999999, "body": "x"}).status_code == 404
    pl = c.post("/api/playlists", json={"name": "rv 404"}).json()
    assert c.post(f"/api/playlists/{pl['id']}/items", json={"video_id": 999999}).status_code == 404
    assert c.post(f"/api/playlists/{pl['id']}/items", json={"video_id": "abc"}).status_code == 400
    assert not con.in_transaction
    # a second connection can take the write lock immediately → nothing was left open
    other = db.connect()
    other.execute("PRAGMA busy_timeout=200")
    other.execute("BEGIN IMMEDIATE")
    other.execute("ROLLBACK")
    other.close()
    assert c.post(f"/api/favorites/{V['rv_a']}").status_code == 200
    assert c.delete(f"/api/favorites/{V['rv_a']}").status_code == 200


def test_open_transaction_is_rolled_back_after_handler_error():
    from fastapi import HTTPException

    @app.post("/api/_test/leak")
    def _leak():
        db.get().execute("INSERT INTO settings(key,value) VALUES('rv_leak','1')")
        raise HTTPException(418, "boom")

    @app.post("/api/_test/crash")
    def _crash():
        db.get().execute("INSERT INTO settings(key,value) VALUES('rv_leak2','1')")
        raise RuntimeError("boom")

    c = TestClient(app, raise_server_exceptions=False)
    assert c.post("/api/_test/leak").status_code == 418
    assert c.post("/api/_test/crash").status_code == 500
    other = db.connect()
    other.execute("PRAGMA busy_timeout=200")
    other.execute("BEGIN IMMEDIATE")   # would raise "database is locked" if a handler thread kept its transaction
    assert other.execute("SELECT COUNT(*) FROM settings WHERE key LIKE 'rv_leak%'").fetchone()[0] == 0
    other.execute("ROLLBACK")
    other.close()


def test_admin_user_delete_with_audit_rows():
    c = client()
    con = db.get()
    uid = con.execute("SELECT id FROM users WHERE username='rv_victim'").fetchone()[0]
    con.execute("INSERT INTO edits(user_id,entity,entity_id,field) VALUES(?,?,?,?)", (uid, "videos", V["rv_a"], "kind"))
    con.commit()
    assert c.delete(f"/api/admin/users/{uid}").status_code == 200
    assert con.execute("SELECT COUNT(*) FROM users WHERE id=?", (uid,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM edits WHERE entity='videos' AND entity_id=? AND field='kind' AND user_id IS NULL",
                       (V["rv_a"],)).fetchone()[0] == 1


# ---- 12: login throttle ----
def test_login_throttle_ignores_xff_rotation():
    auth._fails.clear()
    c = TestClient(app)
    try:
        codes = [c.post("/api/login", json={"username": f"nobody{i}", "password": "x"},
                        headers={"X-Forwarded-For": f"10.9.{i}.1"}).status_code for i in range(10)]
        assert codes[:8] == [401] * 8 and codes[8:] == [429, 429], codes
        # even the right password is refused while the address is throttled
        assert c.post("/api/login", json={"username": "rv_mem", "password": "rv-mem-pw12"},
                      headers={"X-Forwarded-For": "203.0.113.7"}).status_code == 429
    finally:
        auth._fails.clear()


def test_login_throttle_per_username_and_bounded():
    auth._fails.clear()
    try:
        for _ in range(auth._MAX_FAILS):
            auth.note_fail("ip:a-different-address", "user:rv_mem")
        auth._fails.pop("ip:a-different-address")
        assert TestClient(app).post("/api/login", json={"username": "RV_mem", "password": "wrong"}).status_code == 429
        auth._fails.clear()
        for i in range(auth._MAX_KEYS + 500):
            auth.note_fail(f"ip:{i}")
        assert len(auth._fails) <= auth._MAX_KEYS
    finally:
        auth._fails.clear()


# ---- 13: min_source ----
def test_min_source_semantics():
    c = client()
    q = {"a_hand": "R", "a_style": "counter"}
    assert set(pids(c.get("/api/videos", params=q))) == {"rv_b", "rv_c"}
    assert set(pids(c.get("/api/videos", params={**q, "min_source": "verified"}))) == {"rv_b", "rv_c"}
    # official: manual hand_source and manual trait no longer qualify
    assert pids(c.get("/api/videos", params={**q, "min_source": "official"})) == ["rv_c"]
    assert pids(c.get("/api/videos", params={"q": "zzsort", "a_hand": "R", "min_source": "official"})) == ["rv_c"]
    # touches honour min_source too
    a = {"action": "corps_a_corps", "q": "zzsort"}
    assert set(pids(c.get("/api/videos", params=a))) == {"rv_b", "rv_c"}
    assert pids(c.get("/api/videos", params={**a, "min_source": "verified"})) == ["rv_c"]
    assert pids(c.get("/api/videos", params={**a, "min_source": "official"})) == []


# ---- 14: multi-word search ----
def test_multi_word_search():
    c = client()
    assert set(pids(c.get("/api/videos", params={"q": "zzmulti quartz"}))) == {"rv_g", "rv_h"}
    assert pids(c.get("/api/videos", params={"q": "nebula zzmulti"})) == ["rv_g"]          # order-free AND
    assert pids(c.get("/api/videos", params={"q": "  zzmulti   nebula  "})) == ["rv_g"]
    assert pids(c.get("/api/videos", params={"q": "zzmulti 突き"})) == ["rv_g"]             # short term → LIKE
    assert pids(c.get("/api/videos", params={"q": "zzmulti absent"})) == []
    assert pids(c.get("/api/videos", params={"q": 'zzmulti "quartz'})) == []                # quotes are escaped, no 500
    assert c.get("/api/videos", params={"q": 'a" OR b* NEAR( %_'}).status_code == 200


# ---- 15: export formula guard ----
def test_cell_guard_unit():
    assert _cell("") == "" and _cell(None) is None and _cell(5) == 5 and _cell("plain") == "plain"
    for bad in ("=1+1", "+1", "-1", "@SUM(A1)", "\tx", "\rx", "\nx"):
        assert _cell(bad) == "'" + bad


def test_csv_xlsx_empty_cell_and_tab_guard():
    c = client()
    r = c.get("/api/export", params={"format": "csv", "kind": "lesson"})
    assert r.status_code == 200
    recs = {x["url_at_bout"].split("v=")[1].split("&")[0]: x for x in csv.DictReader(io.StringIO(r.text.lstrip("﻿")))}
    assert recs["rv_e"]["title"] == ""                 # empty stays empty, no stray quote
    assert recs["rv_e"]["summary_ja"] == "'\tcmd"
    assert recs["rv_f"]["title"] == "'=HYPERLINK(1) zzformula" and recs["rv_f"]["summary_ja"] == "'+1"
    assert recs["rv_h"]["title"] == "zzmulti quartz only" and recs["rv_h"]["round"] == ""
    from openpyxl import load_workbook
    x = c.get("/api/export", params={"format": "xlsx", "kind": "lesson"})
    ws = load_workbook(io.BytesIO(x.content)).active
    hdr = [cell.value for cell in ws[1]]
    rows = {str(row[hdr.index("url_at_bout")]).split("v=")[1].split("&")[0]: row for row in ws.iter_rows(min_row=2, values_only=True)}
    assert rows["rv_e"][hdr.index("title")] in (None, "")
    assert rows["rv_f"][hdr.index("title")] == "'=HYPERLINK(1) zzformula"


# ---- 16: playlists ----
def test_playlist_mine_is_boolean():
    a, m = client(), client("rv_mem", "rv-mem-pw12")
    pl = a.post("/api/playlists", json={"name": "rv shared", "shared": True}).json()
    mine = [p for p in a.get("/api/playlists").json() if p["id"] == pl["id"]][0]
    theirs = [p for p in m.get("/api/playlists").json() if p["id"] == pl["id"]][0]
    assert mine["mine"] is True and theirs["mine"] is False
    assert m.post(f"/api/playlists/{pl['id']}/share").status_code == 404   # only the owner can issue links


def test_playlist_share_revoke_and_rotate():
    c, pub = client(), TestClient(app)
    pl = c.post("/api/playlists", json={"name": "rv share"}).json()
    assert c.post(f"/api/playlists/{pl['id']}/items", json={"video_id": V["rv_a"], "t": 7}).status_code == 200
    tok = c.post(f"/api/playlists/{pl['id']}/share").json()["token"]
    assert pub.get(f"/api/share/{tok}").json()["items"][0]["t"] == 7
    assert c.post(f"/api/playlists/{pl['id']}/share").json()["token"] == tok            # idempotent
    assert c.get(f"/api/playlists/{pl['id']}").json()["playlist"]["shared"] == 1
    # rotate: old link dies, new one works
    tok2 = c.post(f"/api/playlists/{pl['id']}/share", json={"rotate": True}).json()["token"]
    assert tok2 != tok and pub.get(f"/api/share/{tok}").status_code == 404
    assert pub.get(f"/api/share/{tok2}").status_code == 200
    # un-sharing kills the link, and re-sharing issues a fresh token
    assert c.put(f"/api/playlists/{pl['id']}", json={"shared": False}).status_code == 200
    assert pub.get(f"/api/share/{tok2}").status_code == 404
    assert c.get(f"/api/playlists/{pl['id']}").json()["playlist"]["share_token"] is None
    tok3 = c.post(f"/api/playlists/{pl['id']}/share").json()["token"]
    assert tok3 not in (tok, tok2) and pub.get(f"/api/share/{tok3}").status_code == 200
    # shared=0 with a leftover token (legacy rows) must not be served either
    con = db.get()
    con.execute("UPDATE playlists SET shared=0 WHERE id=?", (pl["id"],)); con.commit()
    assert pub.get(f"/api/share/{tok3}").status_code == 404
    con.execute("UPDATE playlists SET shared=1 WHERE id=?", (pl["id"],)); con.commit()
    # explicit revoke
    assert c.post(f"/api/playlists/{pl['id']}/share", json={"revoke": True}).json()["token"] is None
    assert pub.get(f"/api/share/{tok3}").status_code == 404
    tok4 = c.post(f"/api/playlists/{pl['id']}/share").json()["token"]
    assert c.delete(f"/api/playlists/{pl['id']}/share").status_code == 200
    assert pub.get(f"/api/share/{tok4}").status_code == 404


# ---- 18: misc ----
def test_bout_delete_refreshes_fts():
    c = client()
    assert pids(c.get("/api/videos", params={"q": "ZZOPPONENT zzsort alpha"})) == ["rv_a"]
    assert c.delete(f"/api/admin/bouts/{B['trait']}").status_code == 200
    assert pids(c.get("/api/videos", params={"q": "ZZOPPONENT zzsort alpha"})) == []
    assert pids(c.get("/api/videos", params={"q": "zzsort alpha"})) == ["rv_a"]
    assert c.delete(f"/api/admin/bouts/{B['trait']}").status_code == 404


def test_logout_invalidates_session_server_side():
    c = client("rv_mem", "rv-mem-pw12")
    stolen = c.cookies.get(auth.COOKIE)
    assert stolen and c.get("/api/me").status_code == 200
    assert c.post("/api/logout").status_code == 200
    replay = TestClient(app)
    replay.cookies.set(auth.COOKIE, stolen)
    assert replay.get("/api/me").status_code == 401            # the old cookie is dead, not just forgotten
    c2 = client("rv_mem", "rv-mem-pw12")
    assert c2.get("/api/me").json()["user"]["username"] == "rv_mem"
    assert "session_epoch" not in c2.get("/api/me").json()["user"]
    # pre-epoch cookies (plain uid payload) still work until that user's first logout
    uid = db.get().execute("SELECT id FROM users WHERE username='rv_admin'").fetchone()[0]
    legacy = TestClient(app)
    legacy.cookies.set(auth.COOKIE, auth.serializer().dumps(uid))
    assert legacy.get("/api/me").status_code == 200
    assert TestClient(app).post("/api/logout").status_code == 200   # no cookie → still ok
