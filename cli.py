#!/usr/bin/env python3
"""epee-lab command line.

  cli.py init                         create DB, admin user prompt-less (see `adduser`)
  cli.py adduser NAME [--admin]       create user (password from EPEE_NEWPASS env or random, printed once)
  cli.py fie-seed                     enqueue FIE athlete crawl from Fency sitemaps (data/raw)
  cli.py yt-plan                      enqueue YouTube discovery (channels + search queries)
  cli.py worker [--kinds a,b] [--minutes N] [--sleep S]   drain the job queue (resumable)
  cli.py classify [--all]             rule-based classification of collected videos
  cli.py linkcheck [--limit N]        enqueue oEmbed link checks for stale videos
  cli.py import-urls FILE             register YouTube URLs listed in a text file (oEmbed, no key needed)
  cli.py estimate [--limit N] [--resolution low|default]  cost estimate for AI video analysis
  cli.py request-analysis --limit N   create a pending approval batch (needs approve)
  cli.py approve ID                   approve a batch → enqueue analyze jobs
  cli.py budget USD                   set monthly budget (0 = paid APIs disabled)
  cli.py status                       print counts / jobs / costs
  cli.py serve                        run web app on 127.0.0.1:8840
  cli.py daily                        scheduled maintenance (discovery, classify, linkcheck, worker)
  cli.py fie-results [--seasons 2010-2026|current] [--refresh] [--no-drain] [--minutes N] [--athletes]
                                      crawl official FIE men's épée results (resumable), then link video bouts
  cli.py fie-link                     link video bouts to official FIE bouts + re-validate AI scores
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import secrets
import sys
import time
from pathlib import Path

from epee_lab import config, costs, db, jobs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cli")
for _noisy in ("httpx", "httpx2", "httpcore", "google_genai", "urllib3"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)   # request URLs can carry keys


def _load_handlers():
    # importing registers @jobs.handler functions
    import importlib
    for m in ("epee_lab.sources.fie", "epee_lab.sources.fie_results", "epee_lab.sources.youtube", "epee_lab.sources.linkcheck", "epee_lab.analyze.gemini"):
        importlib.import_module(m)


def cmd_init(a):
    db.init_db()
    print("DB ready:", config.DB_PATH)


def cmd_adduser(a):
    from epee_lab.web.auth import hash_pw
    pw = os.environ.get("EPEE_NEWPASS") or secrets.token_urlsafe(10)
    con = db.get()
    con.execute("INSERT INTO users(username,display_name,pw_hash,role) VALUES(?,?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET pw_hash=excluded.pw_hash, role=excluded.role",
                (a.name, a.display or a.name, hash_pw(pw), "admin" if a.admin else "member"))
    con.commit()
    if not os.environ.get("EPEE_NEWPASS"):
        cred = config.DATA_DIR / f"initial_password_{a.name}.txt"
        cred.write_text(pw + "\n")
        os.chmod(cred, 0o600)
        print(f"user {a.name} created; password written to {cred} (chmod 600)")
    else:
        print(f"user {a.name} saved")


def cmd_fie_seed(a):
    from epee_lab.sources import fie
    n = fie.enqueue_from_fency_sitemaps(sorted(glob.glob(str(config.DATA_DIR / "raw" / "fency_sitemap_*.xml"))))
    print("enqueued", n)


def cmd_yt_plan(a):
    from epee_lab.sources import youtube
    print(youtube.plan_discovery(deep=a.deep))


def _analysis_lock(block: bool):
    """Held by the resident analysis worker; the daily run skips its own analysis drain while it is held."""
    import fcntl
    f = open(os.path.join(config.DATA_DIR, "analysis_worker.lock"), "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | (0 if block else fcntl.LOCK_NB))
        return f
    except OSError:
        f.close()
        return None


def cmd_worker(a):
    _load_handlers()
    kinds = a.kinds.split(",") if a.kinds else None
    if a.forever:
        lock = _analysis_lock(block=True) if kinds and "analyze_video" in kinds else None
        while True:   # resident mode: launchd keeps it alive; idle/quota waits are cheap sleeps
            if lock:
                from epee_lab.analyze import gemini
                gemini.reprioritize()
            st = jobs.drain(kinds, limit=a.limit, sleep_s=a.sleep)
            if st:
                log.info("worker pass: %s", st)
            time.sleep(300 if not st.get("done") else 5)
    run_id = db.get().execute("INSERT INTO runs(task) VALUES(?)", (f"worker:{a.kinds or 'all'}",)).lastrowid
    db.get().commit()
    st = jobs.drain(kinds, limit=a.limit, sleep_s=a.sleep, stop_after_s=a.minutes * 60 if a.minutes else None)
    db.get().execute("UPDATE runs SET finished_at=datetime('now'), ok=1, summary=? WHERE id=?", (json.dumps(st), run_id))
    db.get().commit()
    print(st)


def cmd_classify(a):
    from epee_lab.classify import rules
    print(rules.classify_all(only_new=not a.all))
    from epee_lab.classify import official   # rule bouts may be rebuilt → restore official links
    print({"fie_link": official.link_all()})


def cmd_linkcheck(a):
    from epee_lab.sources import linkcheck
    print("enqueued", linkcheck.enqueue_stale(days=a.days, limit=a.limit))


def cmd_import(a):
    from epee_lab.sources.linkcheck import import_urls
    groups: dict[str, list[str]] = {}
    for line in open(a.file, encoding="utf-8"):
        parts = line.rstrip("\n").split("\t")
        cat = parts[1].strip() if len(parts) > 1 and parts[1].strip() in ("match", "lesson", "tactics") else ""
        groups.setdefault(cat, []).append(parts[0])
    for cat, urls in groups.items():
        # "search:<kind>:" prefix lets the rule classifier use the category as a weak hint
        print(cat or "-", import_urls("\n".join(urls), via=f"search:{cat}:import" if cat else "import"))


def cmd_validate(a):
    from epee_lab.analyze.validate import validate_all
    print(validate_all())


def cmd_fie_link(a):
    from epee_lab.analyze.validate import validate_all
    from epee_lab.classify import official
    from epee_lab.sources import fie_results
    out = {"link": official.link_all(), "validate": validate_all(), "official": fie_results.stats()}
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_fie_results(a):
    """Enqueue season jobs and drain them. Interrupt at any time: re-running continues where it stopped."""
    _load_handlers()
    from epee_lab.sources import fie_results
    seasons = fie_results.parse_seasons(a.seasons) if a.seasons else \
        list(range(fie_results.FIRST_SEASON, fie_results.current_season() + 1))
    print("season jobs enqueued:", fie_results.enqueue_seasons(seasons, refresh=a.refresh))
    if a.no_drain:
        return
    stop = a.minutes * 60 if a.minutes else None
    print("results:", jobs.drain(fie_results.KINDS, stop_after_s=stop))
    cmd_fie_link(a)
    if a.athletes:   # official profiles of athletes seen in the tableaux (merges provisional fencers), then re-link
        print("athletes:", jobs.drain(["fie_athlete"], stop_after_s=stop))
        cmd_fie_link(a)


def cmd_estimate(a):
    from epee_lab.analyze import gemini
    print(json.dumps(gemini.estimate_batch(limit=a.limit, resolution=a.resolution), ensure_ascii=False, indent=2))


def cmd_request_analysis(a):
    from epee_lab.analyze import gemini
    print(json.dumps(gemini.request_batch(limit=a.limit, resolution=a.resolution), ensure_ascii=False, indent=2))


def cmd_approve(a):
    from epee_lab.analyze import gemini
    print(gemini.approve_batch(a.id, True))


def cmd_budget(a):
    db.set_setting("monthly_budget_usd", str(a.usd))
    print("monthly budget =", a.usd)


def cmd_status(a):
    _load_handlers()
    from epee_lab.web.app import dashboard_data
    print(json.dumps(dashboard_data(), ensure_ascii=False, indent=2))


def cmd_serve(a):
    import uvicorn
    uvicorn.run("epee_lab.web.app:app", host=config.HOST, port=config.PORT, proxy_headers=True,
                forwarded_allow_ips="127.0.0.1", log_level="info")


def cmd_build_catalog(a):
    from epee_lab import export_catalog
    from pathlib import Path
    print(export_catalog.build(Path(a.out)))


def cmd_backup(a):
    from epee_lab import backup
    print(backup.run())


def _cap(name: str, default_min: float) -> float:
    """Seconds a daily step may run: EPEE_<NAME>_MIN overrides the default (GitHub Actions uses short caps)."""
    return float(os.environ.get(f"EPEE_{name}_MIN", default_min)) * 60


def cmd_strip_personal(a):
    """Empty member tables (accounts, notes, favourites...) in this DB copy: the batch DB on GitHub holds catalog data only."""
    con = db.get()
    for t in ("notes", "favorites", "history", "playlist_items", "playlists", "saved_searches", "rec_feedback", "invites"):
        con.execute(f"DELETE FROM {t}")
    con.execute("UPDATE edits SET user_id=NULL")
    con.execute("UPDATE videos SET added_by=NULL")
    con.execute("DELETE FROM videos WHERE kind='club'")
    con.execute("DELETE FROM users")
    con.commit()
    con.execute("VACUUM")
    print("personal data removed")


def cmd_apply_edits(a):
    """Replay admin corrections queued on the Cloudflare site; write SQL that marks them done in D1."""
    from epee_lab import apply_edits
    sql, stats = apply_edits.apply(open(a.file, encoding="utf-8").read())
    open(a.out, "w", encoding="utf-8").write(sql)
    print(json.dumps(stats))


def cmd_app_login(a):
    from epee_lab.analyze import app
    app.login()


def cmd_app_analyze(a):
    """Mac mini: analyze pending videos through the Gemini web app (results → data/app_results)."""
    from epee_lab.analyze import app
    print(json.dumps(app.run(a.max, a.minutes, a.headless), ensure_ascii=False))


def cmd_app_export(a):
    from epee_lab.analyze import app
    if a.mark_sent:
        print(json.dumps({"marked_sent": app.mark_sent(Path(a.out))}))
    else:
        print(json.dumps({"exported": app.export(Path(a.out))}))


def cmd_lesson_captions(a):
    """Summarize pending lesson/tactics videos from their captions (monid free tier + Gemini text)."""
    from epee_lab.analyze import transcript
    print(json.dumps(transcript.run(a.max), ensure_ascii=False))


def cmd_wikidata_heights(a):
    from epee_lab.sources import wikidata
    print(wikidata.refresh())


def cmd_screen_fencing(a):
    """Hide videos that are not sport fencing (Apex Legends 「エペ」, HEMA, kyudo...): rules + Gemini free text models."""
    from epee_lab.classify import screen
    print(json.dumps(screen.run(a.max_requests, use_ai=not a.no_ai), ensure_ascii=False))


def cmd_apply_reports(a):
    """Members' reports (D1 video_reports, as printed by wrangler --json) → batch DB; writes SQL marking them applied."""
    from epee_lab.classify import screen
    sql, st = screen.apply_reports(Path(a.file).read_text())
    Path(a.out).write_text(sql)
    print(json.dumps(st, ensure_ascii=False))


def cmd_import_app(a):
    """Daily run: store results the Mac mini produced with the Gemini web app."""
    from epee_lab.analyze import app
    items = []
    for f in a.files:
        items += json.loads(open(f, encoding="utf-8").read())
    print(json.dumps(app.import_results(items)))


# the free tier analyses ~20 videos a day (8 h of video) plus ~12 through the Mac mini's web app:
# queueing more only buries the queue; the priority order still decides what runs first
AUTO_QUEUE_PER_DAY = 40
APP_QUEUE_TARGET = 200   # short videos kept waiting for the web app (it does up to ~30 per run, several runs a day)


def cmd_daily(a):
    """Scheduled run: discovery → details → classify → linkcheck → (approved) analysis. Safe to re-run."""
    import fcntl
    lock = open(config.DATA_DIR / ".daily.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another daily run is in progress; exiting")
        return
    _load_handlers()
    from epee_lab.classify import rules
    from epee_lab.sources import linkcheck, youtube
    run_id = db.get().execute("INSERT INTO runs(task) VALUES('daily')").lastrowid
    db.get().commit()
    summary: dict = {}
    try:
        try:   # first thing: a consistent copy of the DB, kept 14 days
            from epee_lab import backup
            summary["backup"] = backup.run()
        except Exception as e:  # noqa: BLE001
            summary["backup_error"] = repr(e)
        if config.YOUTUBE_API_KEY:
            summary["plan"] = youtube.plan_discovery(deep=False)
            summary["yt"] = jobs.drain(["yt_channel", "yt_search", "yt_details"], stop_after_s=_cap("YT", 40))
        summary["classify"] = rules.classify_all(only_new=False)
        try:   # official FIE results: current season only (new competitions + those of the last 45 days)
            from epee_lab.classify import official
            from epee_lab.sources import fie_results
            fie_results.enqueue_seasons([fie_results.current_season()], refresh=True)
            summary["fie_results"] = jobs.drain(fie_results.KINDS, stop_after_s=_cap("FIE", 30))
            summary["fie_link"] = official.link_all()
        except Exception as e:  # noqa: BLE001 — never let the results crawl block the rest of the daily run
            summary["fie_results_error"] = repr(e)
        from epee_lab.analyze.validate import validate_all
        summary["validate"] = validate_all()  # cheap; picks up newly crawled fencers
        summary["linkcheck_enq"] = linkcheck.enqueue_stale(days=14, limit=800)
        summary["other"] = jobs.drain(["linkcheck", "fie_athlete"], stop_after_s=_cap("OTHER", 60), sleep_s=0)
        try:   # heights FIE leaves empty, from Wikidata (one free request)
            from epee_lab.sources import wikidata
            summary["heights"] = wikidata.refresh()
        except Exception as e:  # noqa: BLE001
            summary["heights_error"] = repr(e)[:200]
        if config.GEMINI_API_KEY and config.GEMINI_TIER == "free":
            # free tier costs nothing → queue a day's worth automatically (paid tier always needs approval)
            from epee_lab.analyze import gemini
            b = gemini.request_batch(limit=AUTO_QUEUE_PER_DAY)
            if b["n_videos"]:
                summary["auto_approved"] = gemini.approve_batch(b["approval_id"], True)
            # the Mac mini's web app only takes videos up to 12 min and sat idle for want of them
            if gemini.app_active(db.get()):
                pend = db.get().execute("SELECT COUNT(*) FROM jobs j JOIN videos v ON v.id=CAST(json_extract(j.payload,'$.video_id') AS INTEGER) "
                                        "WHERE j.kind='analyze_video' AND j.status='pending' AND v.duration_s BETWEEN 30 AND ?",
                                        (gemini.APP_SHORT_S,)).fetchone()[0]
                if pend < APP_QUEUE_TARGET:
                    b = gemini.request_batch(limit=APP_QUEUE_TARGET - pend, max_s=gemini.APP_SHORT_S)
                    if b["n_videos"]:
                        summary["auto_approved_short"] = gemini.approve_batch(b["approval_id"], True)
        lk = _analysis_lock(block=False)
        if lk:   # no resident worker running: drain here
            summary["analysis"] = jobs.drain(["analyze_video", "summarize"], stop_after_s=_cap("ANALYSIS", 180))
            lk.close()
        else:
            summary["analysis"] = "resident worker active"
        ok = 1
    except Exception as e:  # noqa: BLE001
        summary["error"] = repr(e)
        ok = 0
    db.get().execute("UPDATE runs SET finished_at=datetime('now'), ok=?, summary=? WHERE id=?",
                     (ok, json.dumps(summary, ensure_ascii=False)[:4000], run_id))
    db.get().commit()
    print(json.dumps(summary, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = p.add_subparsers(dest="cmd", required=True)
    sp.add_parser("init").set_defaults(f=cmd_init)
    s = sp.add_parser("adduser"); s.add_argument("name"); s.add_argument("--admin", action="store_true"); s.add_argument("--display"); s.set_defaults(f=cmd_adduser)
    sp.add_parser("fie-seed").set_defaults(f=cmd_fie_seed)
    s = sp.add_parser("yt-plan"); s.add_argument("--deep", action="store_true"); s.set_defaults(f=cmd_yt_plan)
    s = sp.add_parser("worker"); s.add_argument("--kinds"); s.add_argument("--limit", type=int); s.add_argument("--minutes", type=float); s.add_argument("--sleep", type=float, default=0); s.add_argument("--forever", action="store_true"); s.set_defaults(f=cmd_worker)
    s = sp.add_parser("classify"); s.add_argument("--all", action="store_true"); s.set_defaults(f=cmd_classify)
    s = sp.add_parser("linkcheck"); s.add_argument("--days", type=int, default=14); s.add_argument("--limit", type=int, default=1000); s.set_defaults(f=cmd_linkcheck)
    sp.add_parser("validate").set_defaults(f=cmd_validate)
    s = sp.add_parser("fie-results"); s.add_argument("--seasons"); s.add_argument("--refresh", action="store_true"); s.add_argument("--no-drain", action="store_true"); s.add_argument("--minutes", type=float); s.add_argument("--athletes", action="store_true"); s.set_defaults(f=cmd_fie_results)
    sp.add_parser("fie-link").set_defaults(f=cmd_fie_link)
    s = sp.add_parser("import-urls"); s.add_argument("file"); s.set_defaults(f=cmd_import)
    for name, fn in (("estimate", cmd_estimate), ("request-analysis", cmd_request_analysis)):
        s = sp.add_parser(name); s.add_argument("--limit", type=int, default=50); s.add_argument("--resolution", default="low"); s.set_defaults(f=fn)
    s = sp.add_parser("approve"); s.add_argument("id", type=int); s.set_defaults(f=cmd_approve)
    s = sp.add_parser("budget"); s.add_argument("usd", type=float); s.set_defaults(f=cmd_budget)
    sp.add_parser("status").set_defaults(f=cmd_status)
    sp.add_parser("serve").set_defaults(f=cmd_serve)
    sp.add_parser("daily").set_defaults(f=cmd_daily)
    sp.add_parser("backup").set_defaults(f=cmd_backup)
    sp.add_parser("strip-personal").set_defaults(f=cmd_strip_personal)
    s = sp.add_parser("app-login"); s.set_defaults(f=cmd_app_login)
    s = sp.add_parser("app-analyze"); s.add_argument("--max", type=int, default=30); s.add_argument("--minutes", type=int, default=600)
    s.add_argument("--headless", action="store_true"); s.set_defaults(f=cmd_app_analyze)
    s = sp.add_parser("app-export"); s.add_argument("--out", required=True); s.add_argument("--mark-sent", action="store_true"); s.set_defaults(f=cmd_app_export)
    s = sp.add_parser("apply-reports"); s.add_argument("file"); s.add_argument("--out", required=True); s.set_defaults(f=cmd_apply_reports)
    sp.add_parser("wikidata-heights").set_defaults(f=cmd_wikidata_heights)
    s = sp.add_parser("screen-fencing"); s.add_argument("--max-requests", type=int, default=20); s.add_argument("--no-ai", action="store_true"); s.set_defaults(f=cmd_screen_fencing)
    s = sp.add_parser("lesson-captions"); s.add_argument("--max", type=int, default=45); s.set_defaults(f=cmd_lesson_captions)
    s = sp.add_parser("import-app"); s.add_argument("files", nargs="*"); s.set_defaults(f=cmd_import_app)
    s = sp.add_parser("apply-edits"); s.add_argument("file"); s.add_argument("--out", required=True); s.set_defaults(f=cmd_apply_edits)
    bc = sp.add_parser("build-catalog")
    bc.add_argument("--out", default="cf/public/data")
    bc.set_defaults(f=cmd_build_catalog)
    a = p.parse_args()
    if a.cmd != "init":
        db.init_db()
    a.f(a)


if __name__ == "__main__":
    sys.exit(main())
