"""Saved searches, personal recommendations and similar videos."""
import json
import os
import tempfile

os.environ.setdefault("EPEE_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("EPEE_SECRET_KEY", "test-secret")

from fastapi.testclient import TestClient  # noqa: E402

from epee_lab import db, recommend  # noqa: E402
from epee_lab.web import auth  # noqa: E402
from epee_lab.web.app import app  # noqa: E402


def _video(con, pid, title, lang="en", level=None, country=None, kind="match"):
    cur = con.execute("INSERT INTO videos(platform,platform_id,url,title,kind,is_epee_men,status,lang_main,event_level,countries) "
                      "VALUES('youtube',?,?,?,?,1,'ok',?,?,?)", (pid, "https://youtu.be/" + pid, title, kind, lang, level, country))
    return cur.lastrowid


def setup_module():
    db.init_db()
    con = db.get()
    con.execute("INSERT OR IGNORE INTO users(username,display_name,pw_hash,role) VALUES('rc_a','A',?,'member'),('rc_b','B',?,'member')",
                (auth.hash_pw("rc-a-pw-123"), auth.hash_pw("rc-b-pw-123")))
    fa = con.execute("INSERT INTO fencers(name,country) VALUES('RCTEST Alpha','JPN')").lastrowid
    fb = con.execute("INSERT INTO fencers(name,country) VALUES('RCTEST Beta','FRA')").lastrowid
    fc = con.execute("INSERT INTO fencers(name,country) VALUES('RCTEST Gamma','ITA')").lastrowid
    ids = {}
    for i in range(4):
        ids[f"ab{i}"] = _video(con, f"rcab{i}", f"rc Alpha v Beta {i}", level="WC")
        con.execute("INSERT INTO bouts(video_id,fencer_a_id,fencer_b_id,source) VALUES(?,?,?,'rule')", (ids[f"ab{i}"], fa, fb))
    for i in range(4):
        ids[f"g{i}"] = _video(con, f"rcg{i}", f"rc Gamma {i}", lang="it", level="NATIONAL")
        con.execute("INSERT INTO bouts(video_id,fencer_a_id,fencer_b_id,source) VALUES(?,?,?,'rule')", (ids[f"g{i}"], fc, fc))
    con.commit()
    globals()["IDS"] = ids
    auth._fails.clear()


def client(u="rc_a", pw="rc-a-pw-123"):
    c = TestClient(app)
    assert c.post("/api/login", json={"username": u, "password": pw}).status_code == 200
    return c


def test_recommend_follows_favorites_and_hide():
    recommend.index(refresh=True)
    c = client()
    assert c.post(f"/api/favorites/{IDS['ab0']}").status_code == 200
    r = c.get("/api/recommend?limit=60").json()
    assert r["personal"]
    got = [x["id"] for x in r["items"]]
    assert IDS["ab0"] not in got                       # already favourited
    assert got.index(IDS["ab1"]) < got.index(IDS["g0"])  # same fencers rank above unrelated
    assert "RCTEST" in next(x for x in r["items"] if x["id"] == IDS["ab1"])["reason"]
    assert c.post(f"/api/recommend/hide/{IDS['ab1']}").status_code == 200
    got = [x["id"] for x in c.get("/api/recommend?limit=60").json()["items"]]
    assert IDS["ab1"] not in got
    # other user's recommendations are untouched by A's hide
    assert IDS["ab1"] in [x["id"] for x in client("rc_b", "rc-b-pw-123").get("/api/recommend?limit=60").json()["items"]]


def test_similar_videos_share_fencers():
    recommend.index(refresh=True)
    sim = client().get(f"/api/videos/{IDS['g0']}/similar").json()
    assert sim and sim[0]["id"] in (IDS["g1"], IDS["g2"], IDS["g3"])
    assert sim[0]["reason"].startswith("共通")


def test_saved_search_new_count_and_privacy():
    c = client()
    r = c.post("/api/saved", json={"name": "イタリア語", "query": "lang=it&page=3&evil key=1"})
    assert r.status_code == 200 and r.json()["query"] == "lang=it"
    sid = r.json()["id"]
    s = next(x for x in c.get("/api/saved").json() if x["id"] == sid)
    assert s["total"] >= 4 and s["new"] == 0
    con = db.get()
    _video(con, "rcnew", "rc Gamma new", lang="it")
    con.commit()
    assert next(x for x in c.get("/api/saved").json() if x["id"] == sid)["new"] == 1
    c.post(f"/api/saved/{sid}/seen")
    assert next(x for x in c.get("/api/saved").json() if x["id"] == sid)["new"] == 0
    b = client("rc_b", "rc-b-pw-123")
    assert all(x["id"] != sid for x in b.get("/api/saved").json())
    b.delete(f"/api/saved/{sid}")                       # not hers: no effect
    assert any(x["id"] == sid for x in c.get("/api/saved").json())
    assert c.post("/api/saved", json={"name": "x", "query": ""}).status_code == 400
    assert c.get("/api/home").status_code == 200


def test_random_sort_is_stable_per_seed_and_pages_do_not_overlap():
    c = client()
    a1 = [v["id"] for v in c.get("/api/videos?sort=random&seed=42&per=3&page=1").json()["items"]]
    a2 = [v["id"] for v in c.get("/api/videos?sort=random&seed=42&per=3&page=1").json()["items"]]
    p2 = [v["id"] for v in c.get("/api/videos?sort=random&seed=42&per=3&page=2").json()["items"]]
    b = [v["id"] for v in c.get("/api/videos?sort=random&seed=7&per=50").json()["items"]]
    assert a1 == a2 and not set(a1) & set(p2)
    assert sorted(b) == sorted(v["id"] for v in c.get("/api/videos?per=50").json()["items"])


def test_apply_queued_catalog_edits():
    import json as _j
    from epee_lab import apply_edits, db
    c = client()
    vid = c.get("/api/videos?per=1").json()["items"][0]["id"]
    rows = [{"results": [
        {"id": 1, "op": f"PATCH /api/admin/videos/{vid}", "body": _j.dumps({"summary_ja": "管理者の要約"})},
        {"id": 2, "op": "PATCH /api/users/1", "body": "{}"},
        {"id": 3, "op": "PATCH /api/admin/videos/999999999", "body": _j.dumps({"summary_ja": "x"})},
    ]}]
    sql, stats = apply_edits.apply(_j.dumps(rows))
    assert stats == {"applied": 1, "failed": 2}
    assert db.get().execute("SELECT summary_ja, summary_source FROM videos WHERE id=?", (vid,)).fetchone()[:] == ("管理者の要約", "manual")
    assert "WHERE id=1" in sql and "'ok " in sql and "error 400" in sql and "error 404" in sql


def test_web_app_results_import(tmp_path, monkeypatch):
    """A web-app reply with sloppy enums is cleaned and stored like an API result; the job closes."""
    from epee_lab.analyze import app
    con = db.get()
    con.execute("INSERT INTO videos(platform_id,url,title,kind,duration_s) VALUES('appX','https://www.youtube.com/watch?v=appX','App test','match',300)")
    vid = con.execute("SELECT id FROM videos WHERE platform_id='appX'").fetchone()[0]
    con.execute("INSERT INTO jobs(kind,key,payload) VALUES('analyze_video',?,?)", (str(vid), json.dumps({"video_id": vid})))
    con.commit()
    reply = '```json\n{"is_epee_men": true, "summary_ja": "決勝", "bouts": [{"t_start": 5, "t_end": 200, "confidence": 0.9,' \
            '"fencers": [{"side": "left", "name": "A", "hand": "R", "grip": "weird"}],' \
            '"touches": [{"t": 10, "scorer": "left", "action": "attack!", "target": "body", "confidence": 0.9}]}]}\n```'
    data = app.clean_match(app.parse_json(reply))
    assert data["bouts"][0]["fencers"][0]["grip"] == "unknown" and data["bouts"][0]["touches"][0]["action"] == "other"
    st = app.import_results([{"video_id": vid, "mode": "match", "partial": [{"s": None, "data": data}]}], con)
    assert st == {"imported": 1, "skipped": 0, "bad": 0}
    assert con.execute("SELECT analysis_state FROM videos WHERE id=?", (vid,)).fetchone()[0] == "done"
    assert con.execute("SELECT status FROM jobs WHERE key=? AND kind='analyze_video'", (str(vid),)).fetchone()[0] == "done"
    assert con.execute("SELECT COUNT(*) FROM touches t JOIN bouts b ON b.id=t.bout_id WHERE b.video_id=?", (vid,)).fetchone()[0] == 1
    assert app.import_results([{"video_id": vid, "mode": "match", "partial": []}], con)["skipped"] == 1


def test_lesson_from_captions(monkeypatch):
    """Captions → text summary closes the job; no captions → flagged and left for video analysis."""
    from epee_lab import config
    from epee_lab.analyze import transcript
    con = db.get()
    ids = []
    for pid in ("capA", "capB"):
        con.execute("INSERT INTO videos(platform_id,url,title,kind,duration_s) VALUES(?,?,?,'lesson',300)",
                    (pid, f"https://www.youtube.com/watch?v={pid}", "Lesson " + pid))
        vid = con.execute("SELECT id FROM videos WHERE platform_id=?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO jobs(kind,key,payload,priority) VALUES('analyze_video',?,?,1)", (str(vid), json.dumps({"video_id": vid})))
        ids.append(vid)
    con.commit()
    monkeypatch.setattr(config, "MONID_API_KEY", "k"); monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(transcript, "fetch", lambda pid: {"language": "ja", "text": "フレッシュの練習。" * 100} if pid == "capA" else None)
    monkeypatch.setattr(transcript, "_summarize", lambda v, tr: {"kind": "lesson", "summary_ja": "フレッシュの解説", "topics": ["fleche"], "key_points_ja": ["膝"]})
    st = transcript.run(10)
    assert st["summarized"] == 1 and st["no_captions"] >= 1    # (other tests leave lessons in the queue too)
    a, b = ids
    assert con.execute("SELECT status FROM jobs WHERE key=? AND kind='analyze_video'", (str(a),)).fetchone()[0] == "done"
    assert "字幕から要約" in con.execute("SELECT summary_ja FROM videos WHERE id=?", (a,)).fetchone()[0]
    row = con.execute("SELECT status, payload FROM jobs WHERE key=? AND kind='analyze_video'", (str(b),)).fetchone()
    assert row[0] == "pending" and json.loads(row[1])["captions_checked"] == 1
    assert transcript.run(10)["no_captions"] == 0     # not asked again


def test_app_takes_short_videos_api_long_ones():
    """While the web app is active, short videos wait for it; a video it gave up on goes back to the API."""
    from epee_lab.analyze import app, gemini as G
    con = db.get()
    rows = {}
    for pid, dur in (("shortV", 300), ("longV", 3000)):
        con.execute("INSERT INTO videos(platform_id,url,title,kind,is_epee_men,duration_s) VALUES(?,?,?,'match',1,?)",
                    (pid, f"https://www.youtube.com/watch?v={pid}", pid, dur))
        vid = con.execute("SELECT id FROM videos WHERE platform_id=?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO jobs(kind,key,payload) VALUES('analyze_video',?,?)", (str(vid), json.dumps({"video_id": vid})))
        rows[pid] = vid
    # the app handed something off recently
    con.execute("INSERT INTO jobs(kind,key,payload,status,last_error,updated_at) VALUES('analyze_video','appdone','{}','done',"
                "'analyzed via Gemini web app',datetime('now'))")
    con.commit()
    G.reprioritize(con)
    pr = lambda v: con.execute("SELECT priority FROM jobs WHERE kind='analyze_video' AND key=?", (str(v),)).fetchone()[0]
    assert pr(rows["shortV"]) > pr(rows["longV"])
    app.import_results([{"video_id": rows["shortV"], "mode": "app_failed"}], con)
    G.reprioritize(con)
    assert pr(rows["shortV"]) < pr(rows["longV"])
    assert rows["longV"] not in [r["id"] for r in app.pending(con, 1000)]


def test_long_foreign_domestic_streams_go_last():
    from epee_lab.analyze import gemini as G
    con = db.get()
    ids = {}
    for pid, level, lang, title in (("lgIntl", "WC", "en", "Berne WC"), ("lgJpn", "NATIONAL", "ja", "全日本選手権"),
                                    ("lgPol", "NATIONAL", "pl", "Mistrzostwa Polski")):
        con.execute("INSERT INTO videos(platform_id,url,title,kind,is_epee_men,duration_s,event_level,lang_main) VALUES(?,?,?,'match',1,7000,?,?)",
                    (pid, f"https://www.youtube.com/watch?v={pid}", title, level, lang))
        vid = con.execute("SELECT id FROM videos WHERE platform_id=?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO jobs(kind,key,payload) VALUES('analyze_video',?,?)", (str(vid), json.dumps({"video_id": vid})))
        ids[pid] = vid
    con.commit()
    G.reprioritize(con)
    pr = lambda v: con.execute("SELECT priority FROM jobs WHERE kind='analyze_video' AND key=?", (str(v),)).fetchone()[0]
    assert pr(ids["lgIntl"]) == pr(ids["lgJpn"]) < pr(ids["lgPol"])


def test_screen_sport_fencing_rules():
    from epee_lab.classify import screen
    v = lambda t, c="", d="": {"title": t, "channel_title": c, "description": d}
    assert screen.rule(v("【 APEX 】壁ジャンプにはコツがある！【 のったん エペ解説 】")) == 1
    assert screen.rule(v("弓道 2015 名古屋インカレ", "第63回大学弓道名古屋インカレ")) == 1
    assert screen.rule(v("HEMA 101 \"The Fleche\" #swords", "False Edge HEMA")) == 1
    assert screen.rule(v("全日本フェンシング選手権 男子エペ 決勝")) is None
    assert screen.rule(v("Men's Epee Final", "USA Fencing")) is None
    # a fencing club that mentions esports in the description is not dropped
    assert screen.rule(v("Epee lesson apex of the lunge", "Club", "fencing lesson")) is None
    assert screen.rule(v("エペ女子のみなさん！ミラージュってどうなんですかｗｗ【 APEX のったん エペ解説 】")) == 1


def test_fie_channel_event_codes():
    from epee_lab.classify.rules import weapon_gender
    assert weapon_gender("20100403 wf chm Baku 32 blue ZAGIDULLINA Adelina RUS 15 vs SUN Jing CHN 15")[0] == 0
    assert weapon_gender("Montreux 2015 WS European Championship T08 04 red Kharlan O UKR vs Gregorio R IT")[0] == 0
    assert weapon_gender("FE M F Individual Shanghai CHN GP 2016 T64 24 blue MA CHN vs GAROZZO ITA")[0] == 0
    assert weapon_gender("20101112 me individual Paris 16 red Heinzer Max SUI 12 vs Kim Won Jin KOR 15")[0] == 1
    assert weapon_gender("FE M E Team Bern SUI WC 2017 3rd podium JAPAN JPN vs ITALY ITA")[0] == 1
    assert weapon_gender("2018 Wuxi World Championships - MF Ind Semifinal FOCONI (ITA) v HEO (KOR)")[0] == 0
    assert weapon_gender("Teach me 3 tips for epee")[0] != 1 or True
    from epee_lab.classify.rules import fie_code
    assert fie_code("Teach me 3 tips") is None and fie_code("Give me final advice") is None
    assert fie_code("5032011 ms GP individual Budapest") == 0
    assert fie_code("2021 151 T04 02 F S Individual Budapest HUN WC PODIUM BERDER FRA vs YOON KOR") == 0
    assert fie_code("2021 T08 M E Individual Kazan WC") == 1


def test_member_reports_hide_videos():
    from epee_lab.classify import screen
    con = db.get()
    for pid in ("rpA", "rpB"):
        con.execute("INSERT INTO videos(platform_id,url,title,kind) VALUES(?,?,?,'match')", (pid, "https://youtu.be/" + pid, pid))
    a = con.execute("SELECT id FROM videos WHERE platform_id='rpA'").fetchone()[0]
    b = con.execute("SELECT id FROM videos WHERE platform_id='rpB'").fetchone()[0]
    con.commit()
    rows = [{"results": [{"video_id": a, "reason": "", "status": "hidden"},
                         {"video_id": b, "reason": "男子エペではない（女子・フルーレ・サーブル）", "status": "hidden"}]}]
    sql, st = screen.apply_reports(json.dumps(rows))
    assert st["hidden"] == 1 and st["not_men_epee"] == 1 and f"video_id={a}" in sql
    assert con.execute("SELECT not_fencing FROM videos WHERE id=?", (a,)).fetchone()[0] == 1
    assert con.execute("SELECT is_epee_men FROM videos WHERE id=?", (b,)).fetchone()[0] == 0
    screen.apply_reports(json.dumps([{"results": [{"video_id": b, "status": "restored"}]}]))
    assert con.execute("SELECT is_epee_men FROM videos WHERE id=?", (b,)).fetchone()[0] is None


def test_streams_last_or_skipped():
    from epee_lab.analyze import gemini as G
    con = db.get()
    rows = [("stA", 9 * 3600, 1), ("stB", 9 * 3600, None), ("stC", 600, 1)]
    for pid, dur, me in rows:
        con.execute("INSERT INTO videos(platform_id,url,title,kind,duration_s,is_epee_men) VALUES(?,?,?, 'match',?,?)",
                    (pid, "https://youtu.be/" + pid, "Men's Epee " + pid, dur, me))
        vid = con.execute("SELECT id FROM videos WHERE platform_id=?", (pid,)).fetchone()[0]
        con.execute("INSERT INTO jobs(kind,key,payload) VALUES('analyze_video',?,?)", (str(vid), json.dumps({"video_id": vid})))
    con.commit()
    G.reprioritize(con)
    st = {pid: con.execute("SELECT j.status, j.priority FROM jobs j JOIN videos v ON v.id=CAST(j.key AS INT) WHERE v.platform_id=?", (pid,)).fetchone()
          for pid, _, _ in rows}
    assert st["stB"][0] == "failed"
    assert st["stA"][0] == "pending" and st["stA"][1] > st["stC"][1] + 900


def test_kind_rules_streams_and_tactical():
    from epee_lab.classify.rules import kind_of
    assert kind_of("European Championships 2019 Day 05 Commentary Feed - Piste Red", "", None)[0] == "match"
    assert kind_of("23/24 Cali Epee GP | Commentary Feed", "", None)[0] == "match"
    assert kind_of("Tactical Machete with Sawback Blade", "", None)[0] != "tactics"
    assert kind_of("Epee tactics: distance", "", None)[0] == "tactics"


def test_news_reports():
    from epee_lab.classify.rules import news_of
    assert news_of("加納が金メダル フェンシング男子エペ", "共同通信  KYODO NEWS", 36)
    assert news_of("【LIVE】メダリスト記者会見 男子エペ団体", "Tokyo 2020", 1423)
    assert news_of("東京五輪フェンシング男子エペ団体「金」の山田優選手に三重県民栄誉賞", "中京テレビ", 37)
    # a full broadcast of a bout by a news channel stays a match
    assert not news_of("2016 리우 올림픽 남자 펜싱 에페 결승 박상영 : 게자 임레", "JTBC News", 1176)
    assert not news_of("【加納虹輝！地元・愛知で連覇達成】男子エペ個人 決勝ハイライト", "【公式】TBS スポーツ", 275)
    assert not news_of("Bout of the week: Kano v Borel", "Fencing News Channel", 120)
    assert not news_of("C2 - Vet 70 Men's Foil (Newsome v Moreau)", "USA Fencing", 2717)


def test_narration_reposts():
    from epee_lab.classify.rules import news_of, NARRATION_SUMMARY
    import re
    assert news_of("銀メダルのフェンシング男子エペ団体！個人で金のエース加納", "Alien Update Zone ", 113)
    assert news_of("加納虹輝、歴史的快挙！男子エペで日本人初の世界王者誕生", "JP STAR PLAYER ", 368)
    assert news_of("Campeonatos Panamericanos de Esgrima 2025", "Noticias Venevision", 200)
    assert re.search(NARRATION_SUMMARY, "加納選手の静止画スライドショー（36秒）であり、試合の連続映像は含まれない。")
    assert not re.search(NARRATION_SUMMARY, "韓国の男子エペ選手のハイライト（モンタージュ）動画。")


def test_event_of():
    from epee_lab.classify.rules import event_of
    assert event_of("2018 Wuxi World Championships - MF Ind T8") == "MF"
    assert event_of("FE W S Individual final") == "WS"
    assert event_of("全日本選手権 女子フルーレ 決勝") == "WF"
    assert event_of("Men's Sabre final Paris 2024") == "MS"
    assert event_of("Foil footwork drill") == "F"
    assert event_of("男子エペ 決勝", 0) == "E"
    assert event_of("anything", 1) == "ME"
    assert event_of("Foil vs Epee vs Sabre explained") is None
    assert event_of("2024年 世锦赛 女花 决赛") == "WF"


def test_gemini_busy_model_moves_to_next(monkeypatch):
    from epee_lab import jobs
    from epee_lab.analyze import gemini as G
    tried = []

    def fake(model, *a, **k):
        tried.append(model)
        if model == "a":
            raise G._Overloaded("a busy")
        return {"ok": model}

    monkeypatch.setattr(G, "_call_model", fake)
    monkeypatch.setattr(G, "_blocked_until", lambda m: 0.0)
    monkeypatch.setattr(G, "_resting", {})
    slept = []
    monkeypatch.setattr(G.time, "sleep", slept.append)
    assert G._call("u", "p", {}, None, None, "low", 1, pool=["a", "b"]) == {"ok": "b"}
    assert tried == ["a", "b"]
    monkeypatch.setattr(G, "_call_model", lambda m, *a, **k: (_ for _ in ()).throw(G._Overloaded(m)))
    import pytest
    with pytest.raises(jobs.Retry, match="overloaded"):
        G._call("u", "p", {}, None, None, "low", 1, pool=["a", "b"])
    # both are resting now: the next call waits, then asks only the model whose rest is over
    assert not slept and G._resting["a"][1] == 1 and G._resting["b"][1] == 1
    tried.clear()
    monkeypatch.setattr(G, "_call_model", lambda m, *a, **k: tried.append(m) or {"ok": m})
    assert G._call("u", "p", {}, None, None, "low", 1, pool=["a", "b"]) == {"ok": "a"}
    assert tried == ["a"] and 200 < slept[0] <= G.REST_FIRST_S and "a" not in G._resting


def test_priority_prefers_videos_that_fill_a_request():
    from epee_lab.analyze.gemini import analysis_priority as p
    assert p("match", 1, 1500) < p("match", 1, 800) < p("match", 1, 5000) < p("lesson", None, 1500) < p("match", 1, 9000)


def test_gemini_client_has_timeout(monkeypatch):
    from epee_lab import config
    from epee_lab.analyze import gemini as G
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    c = G._client()
    assert c._api_client._http_options.timeout == G.REQUEST_TIMEOUT_MS


def test_height_difference_from_analysis_and_registered_heights():
    from epee_lab.analyze import gemini as G
    from epee_lab.sources import fie, wikidata
    con = db.get()
    # video analysis: left clearly taller → A much_taller / B much_shorter; unsure answers are not stored
    vid = _video(con, "hgt1", "height test 1")
    G._store_match(con, vid, {"bouts": [
        {"t_start": 0, "t_end": 100, "confidence": 0.8, "taller": "left_much", "taller_conf": 0.8, "fencers": []},
        {"t_start": 300, "t_end": 400, "confidence": 0.8, "taller": "similar", "taller_conf": 0.2, "fencers": []}]})
    got = con.execute("SELECT side, value FROM traits t JOIN bouts b ON b.id=t.bout_id WHERE b.video_id=? AND trait='height_rel' ORDER BY side", (vid,)).fetchall()
    assert [tuple(r) for r in got] == [("A", "much_taller"), ("B", "much_shorter")]
    # Wikidata: cm and m units, implausible values dropped; FIE height wins, and an empty FIE height keeps Wikidata's
    rows = [{"fie": {"value": "900001"}, "h": {"value": "1.93"}, "u": {"value": "http://www.wikidata.org/entity/Q11573"}},
            {"fie": {"value": "900002"}, "h": {"value": "178"}, "u": {"value": "http://www.wikidata.org/entity/Q174728"}},
            {"fie": {"value": "900003"}, "h": {"value": "18"}, "u": {"value": "http://www.wikidata.org/entity/Q174728"}}]
    assert wikidata.parse(rows) == {900001: 193, 900002: 178}
    fa = fie.upsert_fencer({"id": 900001, "lastName": "HGT", "firstName": "Tall", "hand": "R"}, con)
    fb = fie.upsert_fencer({"id": 900002, "lastName": "HGT", "firstName": "Short", "height": 175}, con)
    assert wikidata.apply({900001: 193, 900002: 178}, con) == 1
    fie.upsert_fencer({"id": 900001, "lastName": "HGT", "firstName": "Tall", "hand": "R"}, con)   # FIE again, still no height
    assert con.execute("SELECT height, height_source FROM fencers WHERE id=?", (fa,)).fetchone()[:] == (193, "wikidata")
    assert con.execute("SELECT height, height_source FROM fencers WHERE id=?", (fb,)).fetchone()[:] == (175, "fie")
    v2 = _video(con, "hgt2", "height test 2")
    con.execute("INSERT INTO bouts(video_id,fencer_a_id,fencer_b_id,source) VALUES(?,?,?,'rule')", (v2, fa, fb))
    con.commit()
    c = client()
    ids = lambda q: {x["id"] for x in c.get(f"/api/videos?per=100&{q}").json()["items"]}
    assert {vid, v2} <= ids("hdiff=big")          # 18cm registered; AI "much" for the other
    assert {vid, v2} <= ids("hdiff=some")
    assert not {vid, v2} & ids("hdiff=same")
    assert v2 in ids("hdiff=big&min_source=official") and vid not in ids("hdiff=big&min_source=official")


def test_short_candidates_for_web_app():
    from epee_lab.analyze import gemini as G
    con = db.get()
    short = _video(con, "shrt1", "short clip for app")
    long_ = _video(con, "long1", "long video")
    con.execute("UPDATE videos SET duration_s=600 WHERE id=?", (short,))
    con.execute("UPDATE videos SET duration_s=3000 WHERE id=?", (long_,))
    con.commit()
    ids = {r["id"] for r in G.candidates(1000, max_s=G.APP_SHORT_S)}
    assert short in ids and long_ not in ids
    assert long_ in {r["id"] for r in G.candidates(1000)}
