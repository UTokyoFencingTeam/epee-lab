"""Regression tests for review findings: admin corrections and verified data must survive
re-classification and re-analysis; jobs must not commit half-written state."""
import json
import os
import tempfile

os.environ.setdefault("EPEE_DB", os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("EPEE_SECRET_KEY", "test-secret")

from epee_lab import db, jobs  # noqa: E402
from epee_lab.analyze import gemini  # noqa: E402
from epee_lab.classify import rules  # noqa: E402

TITLE = "ALPHA Anton (HUN) v BETA Boris (FRA) - Men's Epee Final | Grand Prix Doha 2025"


def _video(pid, title=TITLE, **kw):
    con = db.get()
    cols = {"platform_id": pid, "url": "https://www.youtube.com/watch?v=" + pid, "title": title, "description": "",
            "published_at": "2025-01-01T00:00:00Z", "duration_s": 600, "fingerprint": title.lower(), **kw}
    vid = con.execute(f"INSERT INTO videos({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(cols.values())).lastrowid
    con.commit()
    return vid


def setup_module():
    db.init_db()


def test_classify_keeps_admin_corrections():
    con = db.get()
    vid = _video("ps_cls1")
    rules.classify_all(only_new=False)
    b = con.execute("SELECT * FROM bouts WHERE video_id=?", (vid,)).fetchone()
    assert b["source"] == "rule"
    # admin fixes the score (as the PATCH handler does) and adds a verified trait
    con.execute("UPDATE bouts SET score_a=15, score_b=9, source='manual' WHERE id=?", (b["id"],))
    con.execute("INSERT INTO traits(bout_id,side,trait,value,source) VALUES(?,'A','grip','pistol','verified')", (b["id"],))
    con.execute("UPDATE videos SET is_epee_men=0, epee_source='ai' WHERE id=?", (vid,))
    con.commit()
    rules.classify_all(only_new=False)
    b2 = con.execute("SELECT * FROM bouts WHERE video_id=?", (vid,)).fetchall()
    assert len(b2) == 1 and b2[0]["id"] == b["id"] and b2[0]["score_a"] == 15
    assert con.execute("SELECT COUNT(*) FROM traits WHERE bout_id=?", (b["id"],)).fetchone()[0] == 1
    assert con.execute("SELECT is_epee_men FROM videos WHERE id=?", (vid,)).fetchone()[0] == 0


def test_annotated_rule_bout_survives():
    con = db.get()
    vid = _video("ps_cls2", title=TITLE.replace("Doha", "Cali"))
    rules.classify_all(only_new=False)
    bid = con.execute("SELECT id FROM bouts WHERE video_id=?", (vid,)).fetchone()[0]
    con.execute("INSERT INTO traits(bout_id,side,trait,value,source) VALUES(?,'B','hand','L','verified')", (bid,))
    con.commit()
    rules.classify_all(only_new=False)
    assert con.execute("SELECT id FROM bouts WHERE video_id=?", (vid,)).fetchone()[0] == bid


def _fake(bouts):
    return {"is_epee_men": True, "summary_ja": "要約", "bouts": bouts}


def _bout(t0, sa=15, sb=9):
    return {"t_start": t0, "t_end": t0 + 200, "round": "F", "score_left": sa, "score_right": sb, "confidence": 0.9,
            "fencers": [{"side": "left", "name": "ALPHA Anton"}, {"side": "right", "name": "BETA Boris"}],
            "touches": [{"t": t0 + 30, "scorer": "left", "action": "foot_touch", "target": "foot", "score_after": "1-0"}]}


def test_reanalysis_is_atomic_and_keeps_verified(monkeypatch):
    con = db.get()
    vid = _video("ps_ana1", title="some long stream", duration_s=6000)
    monkeypatch.setattr(gemini.costs, "guard", lambda *a, **k: None)
    calls = []

    def fake_call(url, prompt, schema, s, e, *a, **k):
        calls.append(s)
        return _fake([_bout((s or 0) + 100)])
    monkeypatch.setattr(gemini, "_call", fake_call)
    jobs.enqueue("analyze_video", f"t{vid}", {"video_id": vid})
    row = con.execute("SELECT * FROM jobs WHERE key=?", (f"t{vid}",)).fetchone()
    gemini._job_analyze(json.loads(row["payload"]), row["id"])
    ai = con.execute("SELECT id, t_start FROM bouts WHERE video_id=? ORDER BY t_start", (vid,)).fetchall()
    assert [r["t_start"] for r in ai] == [100, 2800, 5500]          # 3 windows, no duplicates
    # admin verifies a touch on the first bout
    con.execute("UPDATE touches SET source='verified' WHERE bout_id=?", (ai[0]["id"],)); con.commit()

    # re-analysis that fails in window 2 must not touch the stored result
    def failing(url, prompt, schema, s, e, *a, **k):
        if s == 2700:
            raise jobs.Retry("quota", 60)
        return _fake([_bout((s or 0) + 100)])
    monkeypatch.setattr(gemini, "_call", failing)
    con.execute("UPDATE jobs SET status='done' WHERE key=?", (f"t{vid}",)); con.commit()
    jobs.enqueue("analyze_video", f"t{vid}", {"video_id": vid}, reset=True)
    con.execute("UPDATE jobs SET status='running' WHERE key=?", (f"t{vid}",)); con.commit()
    row = con.execute("SELECT * FROM jobs WHERE key=?", (f"t{vid}",)).fetchone()
    assert jobs.run_one(row) == "retry"
    assert con.execute("SELECT COUNT(*) FROM bouts WHERE video_id=?", (vid,)).fetchone()[0] == 3
    # resume: only the missing windows are called, verified bout kept, no duplicates
    calls.clear()
    monkeypatch.setattr(gemini, "_call", fake_call)
    row = con.execute("SELECT * FROM jobs WHERE key=?", (f"t{vid}",)).fetchone()
    gemini._job_analyze(json.loads(row["payload"]), row["id"])
    assert calls == [2700, 5400]
    rows = con.execute("SELECT id, t_start FROM bouts WHERE video_id=? ORDER BY t_start", (vid,)).fetchall()
    assert [r["t_start"] for r in rows] == [100, 2800, 5500]
    assert rows[0]["id"] == ai[0]["id"]                               # the verified one survived


def test_run_one_rolls_back_and_refunds_hold():
    con = db.get()

    @jobs.handler("t_partial")
    def _h(p, job_id):
        db.get().execute("INSERT INTO settings(key,value) VALUES('t_partial_write','x')")
        raise jobs.Hold("no key")
    jobs.enqueue("t_partial", "k1", {}, max_attempts=2)
    for _ in range(3):
        con.execute("UPDATE jobs SET status='pending' WHERE kind='t_partial'"); con.commit()
        row = jobs.claim(["t_partial"])
        assert jobs.run_one(row) == "held"
    r = con.execute("SELECT attempts, status FROM jobs WHERE kind='t_partial'").fetchone()
    assert r["attempts"] == 0 and r["status"] == "held"
    assert con.execute("SELECT 1 FROM settings WHERE key='t_partial_write'").fetchone() is None


def test_max_attempts_exact():
    con = db.get()
    runs = []

    @jobs.handler("t_fail")
    def _h(p, job_id):
        runs.append(1)
        raise ValueError("boom")
    jobs.enqueue("t_fail", "k1", {}, max_attempts=2)
    for _ in range(4):
        con.execute("UPDATE jobs SET next_run_at=datetime('now') WHERE kind='t_fail'"); con.commit()
        row = jobs.claim(["t_fail"])
        if not row:
            break
        jobs.run_one(row)
    assert len(runs) == 2
    assert con.execute("SELECT status FROM jobs WHERE kind='t_fail'").fetchone()[0] == "dead"


def test_dedupe_prefers_live_copy():
    con = db.get()
    t = "Dedupe Test Men's Epee Final Somewhere 2019 unique"
    a = _video("ps_dd1", title=t, published_at="2019-01-01T00:00:00Z", status="dead")
    b = _video("ps_dd2", title=t, published_at="2020-01-01T00:00:00Z", status="ok")
    rules.dedupe(con); con.commit()
    assert con.execute("SELECT duplicate_of FROM videos WHERE id=?", (b,)).fetchone()[0] is None
    assert con.execute("SELECT duplicate_of FROM videos WHERE id=?", (a,)).fetchone()[0] == b
