from epee_lab.classify import rules as R

def test_weapon():
    assert R.weapon_gender("Men's Epee Final | Paris 2024 Olympic Games")[0] == 1
    assert R.weapon_gender("Women's Epee Final | Budapest 2019")[0] == 0
    assert R.weapon_gender("Foil Men Final Tokyo")[0] == 0
    assert R.weapon_gender("男子エペ 決勝 全日本選手権2023")[0] == 1
    assert R.weapon_gender("Épée Hommes - Finale - Coupe du Monde Berne 2023")[0] == 1
    assert R.weapon_gender("Wheelchair Epee Men Final")[0] == 0
    assert R.weapon_gender("Epee lesson with coach")[0] is None

def test_kind_level_round():
    t = "KANO Koki (JPN) v CANNONE Romain (FRA) - Men's Epee Final | 2023 World Championships Milan"
    assert R.kind_of(t, "", None)[0] == "match"
    assert R.level_of(t) == "WCH"
    assert R.round_of(t) == "F"
    assert R.year_of(t, None) == 2023
    assert R.kind_of("Epee lesson: toe touch drill", "", None)[0] == "lesson"
    assert R.kind_of("Epee tactics explained: distance", "", None)[0] == "tactics"
    assert R.level_of("2024 Grand Prix Doha Men's Epee") == "GP"
    assert R.level_of("全日本選手権 男子エペ") == "NATIONAL"
    assert R.round_of("Men's Epee Semi-Final Bern World Cup") == "SF"

def test_split():
    a, b = R.split_fencers("KANO Koki (JPN) v CANNONE Romain (FRA) - Men's Epee Final")
    assert a.startswith("KANO") and b.startswith("CANNONE")
    a, b = R.split_fencers("Fencing Highlights | Siklosi vs Borel | Men's Epee")
    assert a == "Siklosi" and b == "Borel"
    assert R.split_fencers("Epee footwork drills for beginners") is None

def test_zh_and_hint():
    assert R.weapon_gender("2026【重劍大獎賽 卡搭爾 多哈站】男重 個人「FINAL」TULEN Tristan (NED) VS (ITA) MENCARELLI")[0] == 1
    assert R.kind_of("Importance of Angulation", "", "lesson")[0] == "lesson"
    assert R.kind_of("Tough Calls in Epee: Corps-a-Corps", "", None)[0] == "tactics"

def test_split_real():
    assert R.split_fencers("Tokyo 2021 [FINAL] Cannone (FRA) v Siklosi (HUN) | Olympic Fencing") == ("Cannone (FRA)", "Siklosi (HUN)")
    assert R.split_fencers("[GOLD] Matteo GALASSI 🇮🇹 - KANO Koki 🇯🇵 | FIE Medellin Epee Grand Prix 2026") == ("Matteo GALASSI 🇮🇹", "KANO Koki 🇯🇵")
    assert R.split_fencers("FIEDLER Jörg GER vs KWEON Youngjun KOR, July 20, 2014")[1].startswith("KWEON")
    assert R.round_of("[GOLD] Matteo GALASSI - KANO Koki") == "F"

def test_parse_raw():
    from epee_lab.classify.fencers import parse_raw
    assert parse_raw("Matteo GALASSI 🇮🇹") == ("GALASSI Matteo", "GALASSI", "ITA")
    assert parse_raw("Cannone (FRA)") == ("CANNONE", "CANNONE", "FRA")
    assert parse_raw("Gergely Siklosi 🇭🇺") == ("SIKLOSI Gergely", "SIKLOSI", "HUN")
    assert parse_raw("Park Sangyoung KOR")[2] == "KOR"
    assert parse_raw("France 🇫🇷") is None
    assert parse_raw("Czech 🇨🇿") is None

def test_merge_provisional(tmp_path, monkeypatch):
    import os, importlib
    monkeypatch.setenv("EPEE_DB", str(tmp_path / "m.db"))
    from epee_lab import config, db
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "m.db"); monkeypatch.setattr(db, "DB_PATH", tmp_path / "m.db")
    db._local.con = None
    db.init_db(); con = db.get()
    from epee_lab.classify.fencers import materialize, merge_all
    con.execute("INSERT INTO videos(id,platform_id,url,title) VALUES(1,'x','u','t')")
    con.execute("INSERT INTO bouts(video_id,fencer_a_raw,fencer_b_raw,source) VALUES(1,'Park Sangyoung KOR','Matteo GALASSI 🇮🇹','rule')")
    con.commit()
    assert materialize(con)["provisional_created"] == 2
    con.execute("INSERT INTO fencers(name,last_name,first_name,country,fie_id,hand) VALUES('PARK Sangyoung','PARK','Sangyoung','KOR',1,'R')")
    con.execute("INSERT INTO fencer_aliases VALUES('PARK SANGYOUNG',(SELECT id FROM fencers WHERE fie_id=1))")
    con.commit()
    assert merge_all(con) == 1
    b = con.execute("SELECT f.fie_id FROM bouts b JOIN fencers f ON f.id=b.fencer_a_id").fetchone()
    assert b[0] == 1
    db._local.con = None
