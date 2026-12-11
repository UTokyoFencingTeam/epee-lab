import os, tempfile, json
_tmp = tempfile.mkdtemp()
os.environ["EPEE_DB"] = os.path.join(_tmp, "t.db")
os.environ["EPEE_SECRET_KEY"] = "test-secret"
os.environ["GEMINI_TIER"] = "paid"
from fastapi.testclient import TestClient
from epee_lab import db
from epee_lab.web.app import app
from epee_lab.web.auth import hash_pw
from epee_lab.classify import rules

def setup_module():
    db.init_db()
    con = db.get()
    con.execute("INSERT INTO users(username,pw_hash,role) VALUES('admin',?,'admin'),('mem',?,'member')", (hash_pw("pw-admin-1"), hash_pw("pw-mem-12")))
    con.execute("INSERT INTO fencers(id,name,last_name,first_name,country,hand,hand_source,fie_id) VALUES(1,'KANO Koki','KANO','Koki','JPN','R','official',1),(2,'CANNONE Romain','CANNONE','Romain','FRA','R','official',2),(3,'BOREL Yannick','BOREL','Yannick','FRA','L','official',3)")
    for fid, al in [(1,'KANO KOKI'),(2,'CANNONE ROMAIN'),(3,'BOREL YANNICK')]:
        con.execute("INSERT INTO fencer_aliases VALUES(?,?)", (al, fid))
    vids = [("v1","KANO Koki (JPN) v CANNONE Romain (FRA) - Men's Epee Final | 2023 World Championships Milan"),
            ("v2","BOREL Yannick (FRA) v KANO Koki (JPN) Men's Epee Semi-Final Grand Prix Doha 2024"),
            ("v3","Epee lesson: toe touch and distance drill"),
            ("v4","Women's Epee Final Budapest 2019")]
    for pid, t in vids:
        con.execute("INSERT INTO videos(platform_id,url,title,description,published_at,duration_s,fingerprint) VALUES(?,?,?,?,?,?,?)", (pid, "https://www.youtube.com/watch?v="+pid, t, "", "2024-01-01T00:00:00Z", 600, t.lower()))
    con.commit()
    print(rules.classify_all(only_new=False))
    # AI grip traits on bout of v1: A (KANO) pistol, B french
    b = con.execute("SELECT id FROM bouts WHERE video_id=1").fetchone()[0]
    con.execute("INSERT INTO traits(bout_id,side,fencer_id,trait,value,source,confidence) VALUES(?,?,?,?,?,?,?)", (b,'A',1,'grip','pistol','ai',0.8))
    con.execute("INSERT INTO traits(bout_id,side,fencer_id,trait,value,source,confidence) VALUES(?,?,?,?,?,?,?)", (b,'B',2,'grip','french','ai',0.8))
    con.execute("INSERT INTO touches(bout_id,t,scorer,action,target,source,confidence) VALUES(?,?,?,?,?,?,?)", (b,95,'A','foot_touch','foot','ai',0.7))
    con.commit()

def login(c, u, p):
    r = c.post("/api/login", json={"username": u, "password": p}); assert r.status_code == 200, r.text

def test_flow():
    c = TestClient(app)
    assert c.get("/api/videos").status_code == 401
    login(c, "admin", "pw-admin-1")
    r = c.get("/api/videos", params={"kind": "match"}).json()
    titles = [i["title"] for i in r["items"]]
    assert r["total"] == 2, titles
    v1 = [i for i in r["items"] if i["platform_id"] == "v1"][0]
    assert v1["competition"]["level"] == "WCH" and v1["bouts"][0]["fencer_a"]["name"] == "KANO Koki"
    # matchup: lefty vs anyone -> v2 only (BOREL L official)
    r = c.get("/api/videos", params={"a_hand": "L"}).json(); assert [i["platform_id"] for i in r["items"]] == ["v2"]
    # french vs pistol (order free)
    r = c.get("/api/videos", params={"a_grip": "pistol", "b_grip": "french"}).json(); assert [i["platform_id"] for i in r["items"]] == ["v1"]
    r = c.get("/api/videos", params={"a_grip": "french", "b_grip": "pistol"}).json(); assert r["total"] == 1
    # min_source official excludes ai grip
    r = c.get("/api/videos", params={"a_grip": "french", "min_source": "official"}).json(); assert r["total"] == 0
    # action + text + level + tag
    assert c.get("/api/videos", params={"action": "foot_touch"}).json()["total"] == 1
    assert c.get("/api/videos", params={"q": "CANNONE"}).json()["total"] == 1
    assert c.get("/api/videos", params={"level": "GP"}).json()["total"] == 1
    assert c.get("/api/videos", params={"tag": "foot_touch"}).json()["total"] == 1
    assert c.get("/api/videos", params={"fencer": 1}).json()["total"] == 2
    d = c.get("/api/videos/1").json(); assert d["bouts"][0]["touches"][0]["action"] == "foot_touch"
    assert any(x["id"] == 2 for x in d["related"])
    # personal
    assert c.post("/api/favorites/1").status_code == 200 and len(c.get("/api/favorites").json()) == 1
    c.post("/api/history", json={"video_id": 1, "t": 30}); assert c.get("/api/history").json()[0]["t"] == 30
    n = c.post("/api/notes", json={"video_id": 1, "t": 95, "body": "足突きのタイミング", "shared": True}).json()
    pl = c.post("/api/playlists", json={"name": "足突き集"}).json()
    c.post(f"/api/playlists/{pl['id']}/items", json={"video_id": 1, "t": 95})
    sh = c.post(f"/api/playlists/{pl['id']}/share").json()
    pub = TestClient(app).get(f"/api/share/{sh['token']}").json(); assert pub["items"][0]["t"] == 95
    # export
    r = c.get("/api/export", params={"format": "csv", "kind": "match"}); assert "KANO Koki" in r.text
    r = c.get("/api/export", params={"format": "xlsx"}); assert r.content[:2] == b"PK"
    # admin
    b = d["bouts"][0]["id"]
    assert c.patch(f"/api/admin/bouts/{b}", json={"t_start": 12, "verify": True}).status_code == 200
    assert c.get("/api/videos/1").json()["bouts"][0]["source"] == "verified"
    assert c.patch("/api/admin/videos/3", json={"kind": "tactics"}).status_code == 200
    dash = c.get("/api/admin/dashboard").json(); assert dash["counts"]["matches_epee_men"] == 2
    # member: shared note visible, cannot admin
    m = TestClient(app); login(m, "mem", "pw-mem-12")
    assert len(m.get("/api/notes", params={"video_id": 1}).json()) == 1
    assert m.patch("/api/admin/videos/1", json={"kind": "x"}).status_code == 403
    assert m.get("/api/admin/dashboard").status_code == 403

def test_approval_gate():
    from epee_lab.analyze import gemini
    from epee_lab import jobs
    est = gemini.request_batch(limit=10)
    assert est["n_videos"] >= 2 and est["estimate_usd"] > 0
    con = db.get()
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE kind='analyze_video'").fetchone()[0] == 0
    gemini.approve_batch(est["approval_id"], True)
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE kind='analyze_video'").fetchone()[0] == est["n_videos"]
    # budget 0 → jobs held/blocked, never call API
    row = jobs.claim(["analyze_video"])
    assert jobs.run_one(row) in ("held", "retry", "dead")
    assert con.execute("SELECT COUNT(*) FROM api_usage WHERE provider='gemini'").fetchone()[0] == 0

def test_free_tier_daily_cap(monkeypatch):
    from epee_lab import config, costs, jobs
    import pytest
    monkeypatch.setattr(config, "GEMINI_TIER", "free")
    costs.guard(999, video_seconds=600)            # free: budget irrelevant
    costs.record("gemini", "gemini-2.5-flash", 10**6, 10**5, units=config.FREE_YT_SECONDS_PER_DAY)
    assert db.get().execute("SELECT cost_usd FROM api_usage ORDER BY id DESC LIMIT 1").fetchone()[0] == 0
    with pytest.raises(jobs.Retry):
        costs.guard(0, video_seconds=60)           # over the daily 8h allowance → wait, don't fail
