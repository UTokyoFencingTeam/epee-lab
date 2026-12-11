"""Invite-code sign-up, account self-service, club videos (部内動画) and note replies."""
import os
import tempfile

os.environ.setdefault("EPEE_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("EPEE_SECRET_KEY", "test-secret")
os.environ.setdefault("GEMINI_TIER", "paid")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from epee_lab import db  # noqa: E402
from epee_lab.analyze import gemini  # noqa: E402
from epee_lab.classify import rules  # noqa: E402
from epee_lab.sources import linkcheck  # noqa: E402
from epee_lab.web import auth  # noqa: E402
from epee_lab.web.app import app  # noqa: E402

YT = "https://youtu.be/"
TITLE = "KANO Koki v CANNONE Romain - Men's Epee Final 2023 World Championships"   # would classify as a match


def setup_module():
    db.init_db()
    con = db.get()
    con.execute("INSERT OR IGNORE INTO users(username,display_name,pw_hash,role) VALUES('cs_admin','管理',?,'admin'),"
                "('cs_a','A部員',?,'member'),('cs_b','B部員',?,'member')",
                (auth.hash_pw("cs-admin-pw1"), auth.hash_pw("cs-a-pw-123"), auth.hash_pw("cs-b-pw-123")))
    con.commit()
    auth._fails.clear()


def teardown_module():
    auth._fails.clear()


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    auth._fails.clear()
    monkeypatch.setattr(linkcheck, "fetch_oembed", lambda vid: (200, {"title": TITLE, "author_name": "club channel"}))
    monkeypatch.setattr(linkcheck.config, "YOUTUBE_API_KEY", "")
    yield
    auth._fails.clear()


def client(user="cs_admin", pw="cs-admin-pw1"):
    c = TestClient(app)
    r = c.post("/api/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return c


def invite(**kw):
    r = client().post("/api/admin/invites", json=kw)
    assert r.status_code == 200, r.text
    return r.json()["code"]


def reg(code, username, password="longenough1", c=None, **kw):
    return (c or TestClient(app)).post("/api/register", json={"code": code, "username": username, "password": password, **kw})


# ---------------- A: invites / register ----------------
def test_invites_are_admin_only_with_defaults():
    assert TestClient(app).get("/api/admin/invites").status_code == 401
    assert client("cs_a", "cs-a-pw-123").post("/api/admin/invites", json={}).status_code == 403
    adm = client()
    r = adm.post("/api/admin/invites")           # no body → 14 days, 30 uses
    assert r.status_code == 200, r.text
    inv = r.json()
    assert inv["max_uses"] == 30 and inv["uses"] == 0 and inv["state"] == "active" and len(inv["code"]) >= 8
    days = db.get().execute("SELECT julianday(expires_at)-julianday(created_at) FROM invites WHERE code=?", (inv["code"],)).fetchone()[0]
    assert 13.9 < days < 14.1
    assert adm.post("/api/admin/invites", json={"days": 0}).status_code == 400
    assert adm.post("/api/admin/invites", json={"max_uses": "many"}).status_code == 400
    assert any(i["code"] == inv["code"] for i in adm.get("/api/admin/invites").json())


def test_register_good_logs_in_as_member():
    code = invite()
    c = TestClient(app)
    r = reg(code.lower(), "new.user_1", c=c, display_name="新入部員")   # codes are case-insensitive
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "member" and r.json()["user"]["display_name"] == "新入部員"
    me = c.get("/api/me")                               # same cookie as /api/login
    assert me.status_code == 200 and me.json()["user"]["username"] == "new.user_1"
    assert c.get("/api/admin/invites").status_code == 403
    assert db.get().execute("SELECT uses FROM invites WHERE code=?", (code,)).fetchone()[0] == 1
    client("new.user_1", "longenough1")                 # and the password works for a normal login


def test_register_validation_does_not_consume_the_invite():
    code = invite()
    assert reg(code, "ab").status_code == 400                         # too short
    assert reg(code, "bad name!").status_code == 400                  # illegal characters
    assert reg(code, "x" * 33).status_code == 400
    assert reg(code, "okname", password="short").status_code == 400
    assert reg(code, "CS_A").status_code == 400                       # taken (case-insensitive)
    assert reg(code, "okname", display_name=["x"]).status_code == 400
    assert db.get().execute("SELECT uses FROM invites WHERE code=?", (code,)).fetchone()[0] == 0
    assert not db.get().execute("SELECT 1 FROM users WHERE username='okname'").fetchone()
    assert not db.get().in_transaction


def test_register_rejects_expired_used_up_revoked_and_unknown():
    con = db.get()
    expired = invite()
    con.execute("UPDATE invites SET expires_at=datetime('now','-1 minute') WHERE code=?", (expired,))
    con.commit()
    assert reg(expired, "late_user").status_code == 400

    once = invite(max_uses=1)
    assert reg(once, "first_one").status_code == 200
    r = reg(once, "second_one")
    assert r.status_code == 400 and "上限" in r.json()["detail"]

    revoked = invite()
    adm = client()
    assert adm.delete(f"/api/admin/invites/{revoked}").status_code == 200
    assert adm.delete("/api/admin/invites/NOPE").status_code == 404
    assert reg(revoked, "revoked_user").status_code == 400
    assert reg("NOSUCHCODE", "nobody_1").status_code == 400
    assert reg("", "nobody_1").status_code == 400
    for name in ("late_user", "second_one", "revoked_user", "nobody_1"):
        assert not con.execute("SELECT 1 FROM users WHERE username=?", (name,)).fetchone(), name
    states = {i["code"]: i["state"] for i in adm.get("/api/admin/invites").json()}
    assert (states[expired], states[once], states[revoked]) == ("expired", "used_up", "revoked")


def test_register_throttle_by_address():
    good = invite()
    c = TestClient(app)
    codes = [reg(f"WRONG{i}", f"guess_{i}", c=c).status_code for i in range(auth._MAX_FAILS + 2)]
    assert codes[:auth._MAX_FAILS] == [400] * auth._MAX_FAILS and codes[auth._MAX_FAILS:] == [429, 429], codes
    # guessing is cut off even when the next guess would be right; rotating X-Forwarded-For does not help
    assert c.post("/api/register", json={"code": good, "username": "guess_ok", "password": "longenough1"},
                  headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 429
    assert not db.get().execute("SELECT 1 FROM users WHERE username='guess_ok'").fetchone()
    client()   # logins are throttled separately: a wrong invite code does not lock people out


def test_account_display_name_and_password_change():
    code = invite()
    c1, c2 = TestClient(app), TestClient(app)
    assert reg(code, "acct_user", "first-password", c=c1).status_code == 200
    assert c2.post("/api/login", json={"username": "acct_user", "password": "first-password"}).status_code == 200
    assert TestClient(app).patch("/api/me", json={"display_name": "x"}).status_code == 401

    assert c1.patch("/api/me", json={"display_name": "  改名  "}).json()["user"]["display_name"] == "改名"
    assert c1.patch("/api/me", json={"display_name": ""}).status_code == 400
    assert c1.patch("/api/me", json={"display_name": "x" * 41}).status_code == 400
    assert c1.get("/api/me").json()["user"]["display_name"] == "改名"

    assert c1.post("/api/me/password", json={"current_password": "wrong", "new_password": "second-password"}).status_code == 400
    assert c1.post("/api/me/password", json={"current_password": "first-password", "new_password": "short"}).status_code == 400
    assert c2.get("/api/me").status_code == 200
    assert c1.post("/api/me/password", json={"current_password": "first-password", "new_password": "second-password"}).status_code == 200
    assert c1.get("/api/me").status_code == 200            # this browser stays signed in
    assert c2.get("/api/me").status_code == 401            # every other session is revoked
    assert TestClient(app).post("/api/login", json={"username": "acct_user", "password": "first-password"}).status_code == 401
    client("acct_user", "second-password")


# ---------------- B: club videos ----------------
def add_club(c, pid, **kw):
    return c.post("/api/club/videos", json={"url": YT + pid, **kw})


def test_club_add_list_and_isolation_from_research():
    a, b = client("cs_a", "cs-a-pw-123"), client("cs_b", "cs-b-pw-123")
    assert TestClient(app).post("/api/club/videos", json={"url": YT + "clubvid0001"}).status_code == 401
    assert TestClient(app).get("/api/club/videos").status_code == 401
    assert a.post("/api/club/videos", json={"url": "https://example.com/x"}).status_code == 400
    assert add_club(a, "clubvid0001", played_on="2024/13/99").status_code == 400

    r = add_club(a, "clubvid0001", played_on="2021-11-30", memo="山田 vs 佐藤")
    assert r.status_code == 200, r.text
    v = r.json()
    vid = v["id"]
    assert v["title"] == TITLE and v["played_on"] == "2021-11-30" and v["added_by_name"] == "A部員" and v["can_edit"] is True
    row = db.get().execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
    aid = db.get().execute("SELECT id FROM users WHERE username='cs_a'").fetchone()[0]
    assert (row["kind"], row["kind_source"], row["discovered_via"], row["added_by"]) == ("club", "manual", f"club:{aid}", aid)
    assert row["event_year"] == 2021 and row["description"] == "山田 vs 佐藤" and row["fingerprint"] is None

    dup = add_club(b, "clubvid0001")
    assert dup.status_code == 409 and dup.json()["video_id"] == vid
    r2 = add_club(b, "clubvid0002", title="  部内戦 12月  ")
    assert r2.status_code == 200 and r2.json()["title"] == "部内戦 12月" and r2.json()["played_on"] is None

    # the rule classifier leaves club videos alone: kind stays, no bout from the "A v B" title, no tags
    rules.classify_all(only_new=False)
    row = db.get().execute("SELECT * FROM videos WHERE id=?", (vid,)).fetchone()
    assert (row["kind"], row["kind_source"], row["event_year"], row["competition_id"]) == ("club", "manual", 2021, None)
    assert db.get().execute("SELECT COUNT(*) FROM bouts WHERE video_id=?", (vid,)).fetchone()[0] == 0
    assert db.get().execute("SELECT COUNT(*) FROM video_tags WHERE video_id=?", (vid,)).fetchone()[0] == 0
    assert row["duplicate_of"] is None

    # never queued for Gemini, never in the research search (default or scope=all); kind=club is explicit
    assert vid not in {r["id"] for r in gemini.candidates(100000)}
    for params in ({}, {"scope": "all"}, {"q": "KANO"}, {"scope": "all", "q": "部内戦"}):
        ids = {i["id"] for i in a.get("/api/videos", params={**params, "per": 100}).json()["items"]}
        assert vid not in ids and r2.json()["id"] not in ids, params
    assert vid in {i["id"] for i in a.get("/api/videos", params={"kind": "club"}).json()["items"]}

    lst = b.get("/api/club/videos").json()
    # newest first by the day it was played (the day it was added when no date was given)
    assert [x["id"] for x in lst if x["id"] in (vid, r2.json()["id"])] == [r2.json()["id"], vid]
    mine = {x["id"]: x["can_edit"] for x in lst}
    assert mine[vid] is False and mine[r2.json()["id"]] is True
    d = b.get(f"/api/videos/{vid}").json()
    assert d["video"]["kind"] == "club" and d["video"]["can_edit"] is False and d["video"]["added_by_name"] == "A部員"


def test_club_oembed_failures(monkeypatch):
    a = client("cs_a", "cs-a-pw-123")
    monkeypatch.setattr(linkcheck, "fetch_oembed", lambda vid: (401, {}))
    r = add_club(a, "privatevid1")
    assert r.status_code == 400 and "限定公開" in r.json()["detail"]
    monkeypatch.setattr(linkcheck, "fetch_oembed", lambda vid: (404, {}))
    assert add_club(a, "missingvid1").status_code == 400

    def boom(vid):
        raise linkcheck.httpx.ConnectError("down")
    monkeypatch.setattr(linkcheck, "fetch_oembed", boom)
    assert add_club(a, "networkvid1").status_code == 502
    assert not db.get().execute("SELECT 1 FROM videos WHERE platform_id IN ('privatevid1','missingvid1','networkvid1')").fetchone()
    assert not db.get().in_transaction


def test_club_edit_delete_permissions():
    a, b, adm = client("cs_a", "cs-a-pw-123"), client("cs_b", "cs-b-pw-123"), client()
    va = add_club(a, "clubperm001").json()["id"]
    vb = add_club(b, "clubperm002").json()["id"]
    con = db.get()
    research = con.execute("INSERT INTO videos(platform_id,url,title,kind) VALUES('clubperm_rs','https://www.youtube.com/watch?v=clubperm_rs','zz research','lesson')").lastrowid
    con.commit()

    assert b.patch(f"/api/club/videos/{va}", json={"title": "hijack"}).status_code == 403
    assert b.delete(f"/api/club/videos/{va}").status_code == 403
    assert TestClient(app).delete(f"/api/club/videos/{va}").status_code == 401
    r = a.patch(f"/api/club/videos/{va}", json={"title": "山田 vs 佐藤 15本", "played_on": "2025-04-01", "memo": "後半の距離"})
    assert r.status_code == 200 and (r.json()["title"], r.json()["played_on"], r.json()["description"]) == ("山田 vs 佐藤 15本", "2025-04-01", "後半の距離")
    assert con.execute("SELECT event_year FROM videos WHERE id=?", (va,)).fetchone()[0] == 2025
    assert a.patch(f"/api/club/videos/{va}", json={"title": " "}).status_code == 400
    assert a.patch(f"/api/club/videos/{va}", json={"played_on": "tomorrow"}).status_code == 400
    assert adm.patch(f"/api/club/videos/{vb}", json={"played_on": None}).status_code == 200     # admin may edit anyone's

    # only club videos can be deleted here — a research video is 404 even for an admin
    assert adm.delete(f"/api/club/videos/{research}").status_code == 404
    assert adm.patch(f"/api/club/videos/{research}", json={"title": "x"}).status_code == 404
    assert con.execute("SELECT 1 FROM videos WHERE id=?", (research,)).fetchone()
    # and the kind of a video cannot be flipped between club and research by the admin editor
    assert adm.patch(f"/api/admin/videos/{va}", json={"kind": "match"}).status_code == 400
    assert adm.patch(f"/api/admin/videos/{research}", json={"kind": "club"}).status_code == 400
    assert adm.patch(f"/api/admin/videos/{research}", json={"kind": "tactics"}).status_code == 200

    # notes / favourites go with the video; owner and admin can delete
    nid = b.post("/api/notes", json={"video_id": va, "t": 5, "body": "いい", "shared": True}).json()["id"]
    assert b.post(f"/api/favorites/{va}").status_code == 200
    assert a.delete(f"/api/club/videos/{va}").status_code == 200
    assert not con.execute("SELECT 1 FROM videos WHERE id=?", (va,)).fetchone()
    assert not con.execute("SELECT 1 FROM notes WHERE id=?", (nid,)).fetchone()
    assert not con.execute("SELECT 1 FROM videos_fts WHERE rowid=?", (va,)).fetchone()
    assert a.get(f"/api/videos/{va}").status_code == 404
    assert adm.delete(f"/api/club/videos/{vb}").status_code == 200
    assert adm.delete(f"/api/club/videos/{vb}").status_code == 404
    assert not con.in_transaction
    assert add_club(a, "clubperm001").status_code == 200       # a deleted video can be added again


def test_club_videos_hidden_from_public_playlist_link():
    a = client("cs_a", "cs-a-pw-123")
    vid = add_club(a, "clubshare01").json()["id"]
    pl = a.post("/api/playlists", json={"name": "cs share"}).json()["id"]
    assert a.post(f"/api/playlists/{pl}/items", json={"video_id": vid}).status_code == 200
    tok = a.post(f"/api/playlists/{pl}/share").json()["token"]
    assert len(a.get(f"/api/playlists/{pl}").json()["items"]) == 1
    assert TestClient(app).get(f"/api/share/{tok}").json()["items"] == []


# ---------------- C: note replies / shared visibility ----------------
def test_note_replies_and_shared_visibility():
    a, b, adm = client("cs_a", "cs-a-pw-123"), client("cs_b", "cs-b-pw-123"), client()
    vid = add_club(a, "clubnotes01").json()["id"]
    assert TestClient(app).post("/api/notes", json={"video_id": vid, "t": 1, "body": "x"}).status_code == 401

    late = a.post("/api/notes", json={"video_id": vid, "t": 90, "body": "後半: 距離が近い", "shared": True}).json()
    early = b.post("/api/notes", json={"video_id": vid, "t": 12, "body": "出だしの足突き", "shared": True}).json()
    private = a.post("/api/notes", json={"video_id": vid, "t": 40, "body": "自分用", "shared": False}).json()
    assert late["shared"] == 1 and private["shared"] == 0 and late["parent_id"] is None
    assert a.post("/api/notes", json={"video_id": vid, "t": -5, "body": "x"}).status_code == 400
    assert a.post("/api/notes", json={"video_id": vid, "t": "soon", "body": "x"}).status_code == 400
    assert a.post("/api/notes", json={"video_id": vid, "t": 1, "body": "  "}).status_code == 400

    # B sees everyone's shared notes sorted by position, with authors — not A's private one
    nb = b.get(f"/api/videos/{vid}").json()["notes"]
    assert [(n["id"], n["author"]) for n in nb] == [(early["id"], "B部員"), (late["id"], "A部員")]
    assert [n["id"] for n in a.get("/api/notes", params={"video_id": vid}).json()] == [early["id"], private["id"], late["id"]]

    # replies: one level deep, inherit position + visibility, listed right after their note
    r1 = b.post("/api/notes", json={"parent_id": late["id"], "body": "たしかに。次は下がる"})
    assert r1.status_code == 200, r1.text
    r1 = r1.json()
    assert (r1["parent_id"], r1["t"], r1["shared"], r1["video_id"]) == (late["id"], 90, 1, vid)
    r2 = a.post("/api/notes", json={"parent_id": r1["id"], "body": "OK"}).json()       # reply to a reply → same thread
    assert r2["parent_id"] == late["id"]
    assert b.post("/api/notes", json={"parent_id": private["id"], "body": "見えないはず"}).status_code == 404
    assert b.post("/api/notes", json={"parent_id": 99999999, "body": "x"}).status_code == 404
    assert b.post("/api/notes", json={"parent_id": late["id"], "body": ""}).status_code == 400
    own = a.post("/api/notes", json={"parent_id": private["id"], "body": "追記"}).json()   # replying to my own private note stays private
    assert own["shared"] == 0
    seq = [(n["id"], n["parent_id"]) for n in b.get(f"/api/videos/{vid}").json()["notes"]]
    assert seq == [(early["id"], None), (late["id"], None), (r1["id"], late["id"]), (r2["id"], late["id"])]
    assert own["id"] not in {n["id"] for n in b.get("/api/notes", params={"video_id": vid}).json()}

    # "replies to me": A sees B's reply (not A's own), B sees A's reply in the thread B does not own? no — only under B's notes
    assert [n["id"] for n in a.get("/api/notes/replies").json() if n["video_id"] == vid] == [r1["id"]]
    assert a.get("/api/notes/replies").json()[0]["parent_body"] == "後半: 距離が近い"
    assert [n for n in b.get("/api/notes/replies").json() if n["video_id"] == vid] == []
    mine = {n["id"]: n for n in a.get("/api/notes/mine").json()}
    assert mine[late["id"]]["n_replies"] == 1 and r2["id"] in mine

    # club list counts shared notes (incl. replies) only
    card = [x for x in a.get("/api/club/videos").json() if x["id"] == vid][0]
    assert card["n_notes"] == 4 and card["last_note_at"]

    # only the author (or an admin) edits; a reply cannot be moved or made private on its own
    assert b.put(f"/api/notes/{late['id']}", json={"body": "改ざん"}).status_code == 404
    assert b.put(f"/api/notes/{r1['id']}", json={"body": "次は下がって突く", "t": 1, "shared": False}).status_code == 200
    row = db.get().execute("SELECT body, t, shared FROM notes WHERE id=?", (r1["id"],)).fetchone()
    assert tuple(row) == ("次は下がって突く", 90, 1)
    assert a.put(f"/api/notes/{late['id']}", json={"t": 95}).status_code == 200            # replies follow the note's position
    assert db.get().execute("SELECT t FROM notes WHERE id=?", (r1["id"],)).fetchone()[0] == 95

    # un-sharing a note hides the whole thread from the others
    assert a.put(f"/api/notes/{late['id']}", json={"shared": False}).status_code == 200
    assert [n["id"] for n in b.get(f"/api/videos/{vid}").json()["notes"]] == [early["id"]]
    assert late["id"] in {n["id"] for n in a.get(f"/api/videos/{vid}").json()["notes"]}
    assert a.put(f"/api/notes/{late['id']}", json={"shared": True}).status_code == 200
    assert len(b.get(f"/api/videos/{vid}").json()["notes"]) == 4

    # deleting a note removes its replies; others cannot delete it, an admin can
    assert b.delete(f"/api/notes/{late['id']}").status_code == 404
    assert adm.delete(f"/api/notes/{late['id']}").status_code == 200
    assert not db.get().execute("SELECT 1 FROM notes WHERE id IN (?,?)", (r1["id"], r2["id"])).fetchone()
    assert [n["id"] for n in b.get(f"/api/videos/{vid}").json()["notes"]] == [early["id"]]
