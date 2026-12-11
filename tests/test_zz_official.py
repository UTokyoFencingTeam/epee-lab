"""Official FIE results: parsing (from saved fixtures — no network), storage, linking, validation, API."""
import datetime as dt
import json
import os
import pathlib
import tempfile

os.environ.setdefault("EPEE_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("EPEE_SECRET_KEY", "test-secret")
os.environ.setdefault("GEMINI_TIER", "paid")

from fastapi.testclient import TestClient  # noqa: E402

from epee_lab import db  # noqa: E402
from epee_lab.analyze import validate  # noqa: E402
from epee_lab.classify import official  # noqa: E402
from epee_lab.sources import fie, fie_results as fr  # noqa: E402
from epee_lab.web.app import app  # noqa: E402
from epee_lab.web.auth import hash_pw  # noqa: E402

FIX = pathlib.Path(__file__).parent / "fixtures"
PIATTI, YAMADA = 49231, 24408     # finalists of the Heidenheim World Cup 2024 fixture (9-15)
IDS: dict[str, int] = {}


def fx(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeResp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d

    def raise_for_status(self):
        assert self.status_code < 400


def fake_get(url):
    """Stands in for fie._polite_get: serves the saved fixtures, 404 for anything else."""
    routes = {
        "/competitions?season=2024": "fie_competitions_2024.json",
        "/competition/2024/98/results/tableau": "fie_tableau_2024_98.json",
        "/competition/2024/98/results/pools": "fie_pools_2024_98.json",
        "/competition/2024/489/results/tableau": "fie_tableau_2024_489.json",
        "/competition/2024/98": "fie_competition_2024_98.json",
        "/competition/2024/489": "fie_competition_2024_489.json",
    }
    for frag, name in routes.items():
        if frag in url and (url.endswith(frag) or "?" in frag):
            return FakeResp(fx(name))
    return FakeResp({}, 404)


def _fencer(con, name, country, fie_id):
    last, first = name.split(" ", 1)
    return con.execute("INSERT INTO fencers(name,last_name,first_name,country,fie_id) VALUES(?,?,?,?,?)",
                       (name, last, first, country, fie_id)).lastrowid


def _video(con, pid, title, published="2024-02-24T00:00:00Z"):
    return con.execute("INSERT INTO videos(platform_id,url,title,description,published_at,duration_s,fingerprint,kind,is_epee_men) "
                       "VALUES(?,?,?,?,?,?,?,'match',1)", (pid, "https://www.youtube.com/watch?v=" + pid, title, "", published, 600,
                                                           "zzoff " + pid)).lastrowid


def _bout(con, vid, a, b, sa=None, sb=None, source="ai", rnd=None):
    return con.execute("INSERT INTO bouts(video_id,fencer_a_id,fencer_b_id,score_a,score_b,round,source,confidence) VALUES(?,?,?,?,?,?,?,0.8)",
                       (vid, a, b, sa, sb, rnd, source)).lastrowid


def setup_module():
    db.init_db()
    con = db.get()
    con.execute("INSERT INTO users(username,pw_hash,role) VALUES('offadmin',?,'admin')", (hash_pw("pw-off-123"),))
    IDS["piatti"] = _fencer(con, "PIATTI Enrico", "ITA", PIATTI)
    IDS["yamada"] = _fencer(con, "YAMADA Masaru", "JPN", YAMADA)
    con.commit()


# ---------------- parsing ----------------
def test_parse_competitions():
    cs = {c["competition_key"]: c for c in fr.parse_competitions(fx("fie_competitions_2024.json"))}
    assert cs["2024-98"]["level"] == "WC" and cs["2024-98"]["team"] == 0 and cs["2024-98"]["city"] == "Heidenheim"
    assert cs["2024-242"]["level"] == "OG" and cs["2024-113"]["level"] == "GP"
    assert cs["2024-224"]["level"] == "JR"                       # junior world championships
    assert cs["2024-489"]["team"] == 1 and cs["2024-248"]["team"] == 1
    assert cs["2024-98"]["url"] == "https://fie.org/competitions/2024/98"
    # other weapons / women are never taken
    assert fr.parse_competitions({"items": [{"competitionId": 1, "season": 2024, "weapon": "F", "gender": "M"},
                                            {"competitionId": 2, "season": 2024, "weapon": "E", "gender": "F"}]}) == []


def test_round_code():
    assert fr.round_code("Final", 2) == "F" and fr.round_code("Semi-finals", 4) == "SF"
    assert fr.round_code("Tableau of 8", 8) == "QF" and fr.round_code("Tableau of 64", 64) == "T64"
    assert fr.round_code("3e place", 2) == "BRONZE" and fr.round_code("7e place", 2) == "P7"
    assert fr.round_code("Tableau 5-8 de 4", 4) == "P5-8"
    assert fr.round_code(None, 16) == "T16" and fr.round_code(None, None) is None


def test_parse_tableau_individual():
    d = fx("fie_competition_2024_98.json")
    bouts = fr.parse_tableau(fx("fie_tableau_2024_98.json"), d["tableauList"], team=False)
    final = [b for b in bouts if b["round"] == "F"]
    assert len(final) == 1
    f = final[0]
    assert (f["fencer_a_fie_id"], f["fencer_b_fie_id"], f["score_a"], f["score_b"], f["winner"]) == (PIATTI, YAMADA, 9, 15, "b")
    assert f["table_id"] == "B2" and f["country_b"] == "JPN"
    assert all(b["fencer_a_fie_id"] and b["fencer_b_fie_id"] for b in bouts)          # byes are dropped
    assert not any("BYE" in (b["fencer_a_name"], b["fencer_b_name"]) for b in bouts)
    assert {b["round"] for b in bouts} == {"T256", "T128", "T64", "T32", "T16", "QF", "SF", "F"}
    assert len({(b["table_id"], b["seq"]) for b in bouts}) == len(bouts)


def test_parse_tableau_team():
    d = fx("fie_competition_2024_489.json")
    bouts = fr.parse_tableau(fx("fie_tableau_2024_489.json"), d["tableauList"], team=True)
    assert bouts and all(b["fencer_a_fie_id"] is None and b["fencer_b_fie_id"] is None for b in bouts)   # team ids are not athlete ids
    by = {(b["table_id"]): b for b in bouts}
    assert by["A2"]["round"] == "F" and by["H2"]["round"] == "BRONZE" and by["F2"]["round"] == "P5"
    assert by["A2"]["score_a"] is not None and max(by["A2"]["score_a"], by["A2"]["score_b"]) <= 45
    assert len(by["A2"]["fencer_a_name"]) == 3


def test_parse_pools():
    p = fx("fie_pools_2024_98.json")
    bouts = fr.parse_pools(p)
    n = sum(len(x["rows"]) * (len(x["rows"]) - 1) // 2 for x in p["pools"])
    assert len(bouts) == n and all(b["round"] == "POOL" for b in bouts)
    b = bouts[0]     # BERAN (row 0) beat GONELL (row 1) 2-1
    assert (b["fencer_a_fie_id"], b["fencer_b_fie_id"], b["score_a"], b["score_b"], b["winner"]) == (2224, 34260, 2, 1, "a")
    assert all(b["winner"] in ("a", "b") for b in bouts)


def test_seasons():
    assert fr.current_season(dt.date(2026, 12, 10)) == 2027 and fr.current_season(dt.date(2026, 8, 31)) == 2026
    assert fr.parse_seasons("2010-2012,2024") == [2010, 2011, 2012, 2024]
    assert fr.parse_seasons("current") == [fr.current_season()]


def test_norm_round():
    nr = official.norm_round
    assert nr("Final") == "F" and nr("Gold Medal Bout") == "F" and nr("Semi-Final 2") == "SF"
    assert nr("Quarter-Final") == "QF" and nr("Table of 32") == "T32" and nr("T64") == "T64"
    assert nr("Bronze Medal Bout") == "BRONZE" and nr("3/9") is None and nr(None) is None


# ---------------- crawl jobs (network replaced by fixtures) ----------------
def test_crawl_jobs_store_and_are_idempotent(monkeypatch):
    monkeypatch.setattr(fie, "_polite_get", fake_get)
    con = db.get()
    fr.job_season({"season": 2024}, 0)
    con.commit()
    keys = {r[0] for r in con.execute("SELECT key FROM jobs WHERE kind='fie_results_comp'")}
    assert {"2024-98", "2024-489", "2024-242"} <= keys
    fr.job_comp({"season": 2024, "comp_id": 98}, 0)
    fr.job_comp({"season": 2024, "comp_id": 489}, 0)
    fr.job_comp({"season": 2024, "comp_id": 242}, 0)      # fixture has no detail → 404 → nothing stored, no error
    n1 = con.execute("SELECT COUNT(*) FROM official_bouts WHERE competition_key='2024-98'").fetchone()[0]
    assert n1 == 43 + 42
    c = con.execute("SELECT * FROM official_competitions WHERE competition_key='2024-98'").fetchone()
    assert (c["status"], c["n_tableau"], c["n_pool"]) == ("done", 43, 42)
    assert con.execute("SELECT status FROM official_competitions WHERE competition_key='2024-242'").fetchone()[0] == "no_results"
    o = con.execute("SELECT * FROM official_bouts WHERE competition_key='2024-98' AND round='F'").fetchone()
    assert (o["season"], o["date"], o["city"], o["country"], o["level"], o["team"]) == (2024, "2024-02-22", "Heidenheim", "GER", "WC", 0)
    assert o["url"] == "https://fie.org/competitions/2024/98"
    assert con.execute("SELECT COUNT(*) FROM official_bouts WHERE competition_key='2024-489' AND team=1").fetchone()[0] == 29
    # unknown athletes of the tableau go to the existing fie_athlete job; known ones do not
    ath = {r[0] for r in con.execute("SELECT key FROM jobs WHERE kind='fie_athlete'")}
    assert "49378" in ath or "48462" in ath
    assert str(PIATTI) not in ath and str(YAMADA) not in ath
    # re-crawl: same rows, same ids (links stay valid)
    fr.job_comp({"season": 2024, "comp_id": 98}, 0)
    assert con.execute("SELECT COUNT(*) FROM official_bouts WHERE competition_key='2024-98'").fetchone()[0] == n1
    assert con.execute("SELECT id FROM official_bouts WHERE competition_key='2024-98' AND round='F'").fetchone()[0] == o["id"]
    assert fr.stats(con)["team"] == 29


# ---------------- linking + validation ----------------
def test_link_fills_round_and_flags_mismatch():
    con = db.get()
    v = _video(con, "zzoff1", "PIATTI Enrico (ITA) v YAMADA Masaru (JPN) - Men's Epee | World Cup Heidenheim 2024")
    ok = _bout(con, v, IDS["yamada"], IDS["piatti"], 15, 9)             # A/B swapped vs the official order
    bad = _bout(con, v, IDS["piatti"], IDS["yamada"], 12, 15)           # AI misread the final score
    ver = _bout(con, v, IDS["piatti"], IDS["yamada"], 8, 15, source="verified", rnd="SF")
    con.commit()
    IDS.update(v1=v, ok=ok, bad=bad, ver=ver)
    st = official.link_all(con)
    assert st["linked"] >= 3
    rows = {r["id"]: r for r in con.execute("SELECT * FROM bouts WHERE video_id=?", (v,))}
    oid = con.execute("SELECT id FROM official_bouts WHERE competition_key='2024-98' AND round='F'").fetchone()[0]
    assert all(r["official_bout_id"] == oid for r in rows.values())
    assert (rows[ok]["round"], rows[ok]["round_source"]) == ("F", "official")
    assert (rows[ok]["score_a"], rows[ok]["score_b"], rows[ok]["source"]) == (15, 9, "ai")       # scores/source untouched
    assert (rows[ver]["round"], rows[ver]["round_source"], rows[ver]["score_a"]) == ("SF", None, 8)  # verified is never overwritten
    o = official.official_for_bout(con, rows[ok])
    assert (o["score_a"], o["score_b"], o["winner"], o["swapped"], o["source"]) == (15, 9, "A", True, "official")
    o2 = official.official_for_bout(con, rows[bad])
    assert (o2["score_a"], o2["score_b"], o2["winner"]) == (9, 15, "B")

    validate.validate_video(con, v)
    con.commit()
    rows = {r["id"]: r for r in con.execute("SELECT * FROM bouts WHERE video_id=?", (v,))}
    assert rows[ok]["needs_review"] == 0
    assert rows[bad]["needs_review"] == 1 and "公式結果(FIE)と最終スコアが不一致: 公式 9-15" in rows[bad]["review_note"]
    assert rows[ver]["needs_review"] == 0                 # only AI bouts are judged
    assert validate.validate_all()["official_mismatch"] >= 1
    assert official.link_all(con)["rounds_filled"] == 0   # idempotent


def test_link_refuses_ambiguous_and_contradicted():
    con = db.get()
    # a second meeting of the same two fencers in the same year, same round
    con.execute("INSERT INTO official_competitions(competition_key,season,comp_id,name,level,city,start_date) VALUES('2024-9001',2024,9001,'Grand Prix','GP','Doha','2024-01-30')")
    con.execute("INSERT INTO official_bouts(competition_key,competition_name,season,date,city,level,team,round,table_id,seq,"
                "fencer_a_fie_id,fencer_b_fie_id,fencer_a_name,fencer_b_name,score_a,score_b,winner,url) "
                "VALUES('2024-9001','Grand Prix',2024,'2024-01-30','Doha','GP',0,'F','B2',0,?,?,'YAMADA Masaru','PIATTI Enrico',15,14,'a','https://fie.org/competitions/2024/9001')",
                (YAMADA, PIATTI))
    amb = _bout(con, _video(con, "zzoff2", "YAMADA v PIATTI epee final 2024", published="2024-12-01T00:00:00Z"), IDS["yamada"], IDS["piatti"])
    city = _bout(con, _video(con, "zzoff3", "YAMADA v PIATTI epee final Doha 2024", published="2024-12-01T00:00:00Z"), IDS["yamada"], IDS["piatti"])
    wrong_year = _bout(con, _video(con, "zzoff4", "YAMADA v PIATTI epee 2019", published="2024-12-01T00:00:00Z"), IDS["yamada"], IDS["piatti"])
    too_old = _bout(con, _video(con, "zzoff5", "YAMADA v PIATTI epee", published="2016-05-01T00:00:00Z"), IDS["yamada"], IDS["piatti"])
    score = _bout(con, _video(con, "zzoff6", "YAMADA v PIATTI epee final 2024", published="2024-12-01T00:00:00Z"), IDS["yamada"], IDS["piatti"], 15, 14)
    relay = _bout(con, _video(con, "zzoff8", "[GOLD] Japan v Italy team epee Heidenheim 2024"), IDS["yamada"], IDS["piatti"], 5, 3, rnd="3/9")
    nofie = _bout(con, _video(con, "zzoff7", "YAMADA v SOMEONE epee final Doha 2024"), IDS["yamada"], None)
    con.commit()
    official.link_all(con)
    link = lambda bid: con.execute("SELECT official_bout_id FROM bouts WHERE id=?", (bid,)).fetchone()[0]  # noqa: E731
    doha = con.execute("SELECT id FROM official_bouts WHERE competition_key='2024-9001'").fetchone()[0]
    assert link(amb) is None            # two finals in 2024, nothing tells them apart → no guess
    assert link(city) == doha           # the title names the city
    assert link(wrong_year) is None and link(too_old) is None and link(nofie) is None
    assert link(relay) is None          # a leg of a team match is never an individual bout
    assert link(score) == doha          # same year, only one of them ended 15-14
    assert con.execute("SELECT round FROM bouts WHERE id=?", (amb,)).fetchone()[0] is None
    # the Heidenheim video from the previous test still points at Heidenheim (city in its title)
    heid = con.execute("SELECT id FROM official_bouts WHERE competition_key='2024-98' AND round='F'").fetchone()[0]
    assert link(IDS["ok"]) == heid
    # when a link disappears, the round that was copied from it is taken back
    con.execute("DELETE FROM official_bouts WHERE id=?", (doha,))
    con.commit()
    official.link_all(con)
    r = con.execute("SELECT official_bout_id, round, round_source FROM bouts WHERE id=?", (city,)).fetchone()
    assert tuple(r) == (None, None, None)


# ---------------- API ----------------
def test_api_exposes_official():
    c = TestClient(app)
    assert c.post("/api/login", json={"username": "offadmin", "password": "pw-off-123"}).status_code == 200
    d = c.get(f"/api/videos/{IDS['v1']}").json()
    b = {x["id"]: x for x in d["bouts"]}
    o = b[IDS["ok"]]["official"]
    assert o["source"] == "official" and (o["score_a"], o["score_b"]) == (15, 9) and o["round"] == "F"
    assert o["url"] == "https://fie.org/competitions/2024/98" and o["city"] == "Heidenheim"
    assert b[IDS["ok"]]["round_source"] == "official"
    assert b[IDS["bad"]]["needs_review"] == 1
    f = c.get(f"/api/fencers/{IDS['yamada']}").json()
    off = f["official"]
    assert off["wins"] >= 1 and off["bouts"][0]["opponent"]["name"]
    fin = [x for x in off["bouts"] if x["round"] == "F" and x["opponent"]["fie_id"] == PIATTI][0]
    assert fin["won"] is True and (fin["score"], fin["opp_score"]) == (15, 9) and fin["opponent"]["id"] == IDS["piatti"]
    assert fin["video_id"] == IDS["v1"]
    assert any(x.get("official") for x in f["bouts"])
    # admin editing the round makes it the admin's
    r = c.patch(f"/api/admin/bouts/{IDS['ok']}", json={"round": "SF"})
    assert r.status_code == 200
    row = db.get().execute("SELECT round, round_source, source FROM bouts WHERE id=?", (IDS["ok"],)).fetchone()
    assert tuple(row) == ("SF", None, "manual")
    official.link_all()
    assert db.get().execute("SELECT round FROM bouts WHERE id=?", (IDS["ok"],)).fetchone()[0] == "SF"


def test_junior_event_matches_base_level_hint():
    """'Wuxi Worlds 2025 JME' is classified WCH by the title rules; the official bout is JR (fie_level CHM)."""
    video = {"title": "Wuxi Worlds 2025 JME - L4 - A v B", "published_at": None, "n_bouts": 1}
    comp = {"year": 2025, "city": "Wuxi", "level": "WCH"}
    bout = {"round": None, "round_source": None, "score_a": None, "score_b": None}
    cand = {"season": 2025, "date": "2025-04-13", "city": "Wuxi", "level": "JR", "fie_level": "CHM", "round": "SF", "score_a": 12, "score_b": 15,
            "competition_name": "Championnats du monde juniors-cadets"}
    assert official.pick(bout, video, [comp], [cand])[0] is cand
    wc = dict(cand, fie_level="A", city="Cairo")
    assert official.pick(bout, video, [comp], [wc])[0] is None


def test_title_round_breaks_ties_for_single_bout_videos():
    assert official.title_round("Euro Champs 2024 SME - L16 - A v B") == "T16"
    assert official.title_round("Westend GP 2024 SME - L8 - A v B") == "QF" and official.title_round("P256 - A v B") == "T256"
    assert official.title_round("Top 10 touches of 2024") is None and official.title_round("T7 hits") is None
    bout = {"round": None, "round_source": None, "score_a": None, "score_b": None}
    euro = {"season": 2024, "date": "2024-06-20", "city": "Basel", "level": "ZONAL", "fie_level": "CHZ", "round": "T16", "score_a": 15, "score_b": 5,
            "competition_name": "Championnats d'Europe"}
    sat = {"season": 2025, "date": "2024-10-05", "city": "Genève", "level": "OTHER", "fie_level": "SA", "round": "QF", "score_a": 14, "score_b": 13,
           "competition_name": "Tournoi Satelite"}
    v = {"title": "Euro Champs 2024 SME - L16 - A v B", "published_at": None, "n_bouts": 1}
    assert official.pick(bout, v, [], [sat, euro])[0] is euro
    assert official.pick(bout, dict(v, n_bouts=3), [], [sat, euro])[0] is None       # many bouts in the video → title round not trusted
    monal = dict(euro, competition_name="Challenge MONAL", city="Paris", level="WC", fie_level="A", round="T64")
    tbilisi = dict(euro, competition_name="Coupe du Monde", city="Tbilisi", level="WC", fie_level="A", round="T64")
    assert official.pick(bout, {"title": "Challenge Monal 2024 - A v B", "published_at": None, "n_bouts": 2}, [], [tbilisi, monal])[0] is monal
