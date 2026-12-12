"""Analysis through the Gemini web app (gemini.google.com), driven by a browser on the Mac mini.

Runs beside the API analysis (GitHub Actions): it works through the same pending analyze_video
queue, saves each result to data/app_results/<video_id>.json, and `export` bundles the new ones
(encrypted) for the daily Actions run, which imports them with `import_results` before using its
own API quota. The browser uses its own Chrome profile (data/gemini-profile); sign in once by hand
with `cli.py app-login`.
"""
from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path

from .. import config, db, vocab
from . import gemini as G

ROOT = Path(config.__file__).resolve().parent.parent
RESULTS = ROOT / "data" / "app_results"
PROFILE = ROOT / "data" / "gemini-profile"
APP_URL = "https://gemini.google.com/app"
APP_MODE = __import__("os").environ.get("EPEE_APP_MODE", "自動")   # the app's model picker ("自動" = auto, "Neon", ...);
# always set explicitly: the app remembers the last mode chosen on the account
LIMIT_HINTS = ("上限に達し", "制限に達し", "reached your limit", "limit reached", "try again later", "後でもう一度")


# ---------------- prompts & cleaning ----------------
def _json_rules(schema: dict) -> str:
    return ("\n出力形式: 次の JSON Schema に従う JSON を1つだけ、```json のコードブロックで返す。前後に説明文を書かない。"
            "enum の項目は必ず列挙された値から選ぶ。\n" + json.dumps(schema, ensure_ascii=False))


def match_prompt(url: str, s: int | None, e: int | None) -> str:
    window = "全体" if s is None else f"{s}秒〜{e}秒（この区間だけを見る）"
    return (url + "\n" + G.MATCH_PROMPT.format(window=window, actions=", ".join(vocab.ACTIONS), targets=", ".join(vocab.TARGETS))
            + "\n動画の映像と音声を実際に見て判断すること。" + _json_rules(G._schema_match()))


def lesson_prompt(url: str) -> str:
    return (url + "\n" + G.LESSON_PROMPT.format(topics=", ".join(vocab.LESSON_TOPICS))
            + "\n動画の映像と音声を実際に見て判断すること。" + _json_rules(G._schema_lesson()))


def parse_json(text: str) -> dict:
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return json.loads(m.group(1))


def _pick(v, allowed, default):
    return v if v in allowed else default


def _num(v, default=None):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else default


def clean_match(d: dict) -> dict:
    """Coerce a web-app reply to the API schema (the app has no response_schema enforcement)."""
    out = {"is_epee_men": d.get("is_epee_men") if isinstance(d.get("is_epee_men"), bool) else None,
           "summary_ja": str(d.get("summary_ja") or ""), "bouts": []}
    for b in d.get("bouts") or []:
        if not isinstance(b, dict) or _num(b.get("t_start")) is None:
            continue
        fencers = []
        for f in b.get("fencers") or []:
            if not isinstance(f, dict) or f.get("side") not in ("left", "right"):
                continue
            g = {"side": f["side"]}
            for k in ("name", "country", "name_evidence", "attack_build_ja", "adaptation_ja", "evidence_ja"):
                g[k] = f.get(k) if isinstance(f.get(k), str) and f.get(k) else None
            for k, allowed in G.TRAIT_ENUMS.items():
                g[k] = _pick(f.get(k), allowed, "unknown")
                g[f"{k}_conf"] = _num(f.get(f"{k}_conf"), 0.0)
            g["favorite_actions"] = [a for a in f.get("favorite_actions") or [] if a in vocab.ACTIONS]
            fencers.append(g)
        touches = []
        for t in b.get("touches") or []:
            if not isinstance(t, dict) or _num(t.get("t")) is None:
                continue
            touches.append({"t": int(t["t"]), "scorer": _pick(t.get("scorer"), ("left", "right", "double", "none"), "none"),
                            "action": _pick(t.get("action"), vocab.ACTIONS, "other"),
                            "target": _pick(t.get("target"), vocab.TARGETS, "unknown"),
                            "score_after": t.get("score_after") if isinstance(t.get("score_after"), str) else None,
                            "description_ja": str(t.get("description_ja") or ""),
                            "confidence": _num(t.get("confidence"), 0.5)})
        out["bouts"].append({"t_start": int(b["t_start"]), "t_end": int(_num(b.get("t_end"), b["t_start"])),
                             "round": b.get("round") if isinstance(b.get("round"), str) else None,
                             "score_left": _num(b.get("score_left")), "score_right": _num(b.get("score_right")),
                             "confidence": _num(b.get("confidence"), 0.5), "fencers": fencers, "touches": touches})
    return out


def clean_lesson(d: dict) -> dict:
    if not d.get("summary_ja"):
        raise ValueError("lesson reply without summary")
    return {"kind": _pick(d.get("kind"), ("lesson", "tactics", "match", "other"), "lesson"),
            "is_epee_men": d.get("is_epee_men") if isinstance(d.get("is_epee_men"), bool) else None,
            "summary_ja": str(d["summary_ja"]),
            "key_points_ja": [str(x) for x in d.get("key_points_ja") or []][:5],
            "topics": [x for x in d.get("topics") or [] if x in vocab.LESSON_TOPICS]}


# ---------------- browser ----------------
class AppLimit(Exception):
    """The web app says the daily limit is reached: stop for today."""


class GeminiApp:
    def __init__(self, headless: bool = False):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        PROFILE.mkdir(parents=True, exist_ok=True)
        self.ctx = self._pw.chromium.launch_persistent_context(str(PROFILE), channel="chrome", headless=headless,
                                                               viewport={"width": 1280, "height": 900}, locale="ja-JP",
                                                               # sign-in cookies are encrypted with the real macOS keychain;
                                                               # Playwright's mock keychain makes Chrome drop the sign-in
                                                               ignore_default_args=["--use-mock-keychain"])
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()

    def close(self):
        try:
            self.ctx.close()
        finally:
            self._pw.stop()

    def signed_in(self) -> bool:
        self.page.goto(APP_URL, wait_until="domcontentloaded")
        try:
            self.page.wait_for_selector("rich-textarea div.ql-editor", timeout=20000)
        except Exception:  # noqa: BLE001
            return False
        return "accounts.google.com" not in self.page.url and not self.page.locator("a[href*='ServiceLogin']").count()

    def select_mode(self, name: str) -> None:
        """Pick a model in the app's mode menu (e.g. "Neon"); raise if it is missing or locked."""
        p = self.page
        btn = p.locator("button[aria-label*='モード選択'], button[aria-label*='mode picker' i]").first
        btn.wait_for(state="visible", timeout=30000)
        if name.lower() in (btn.get_attribute("aria-label") or "").lower():
            return
        btn.click()
        item = p.locator("[role=menuitem], [role=menuitemradio]").filter(has_text=name).first
        item.wait_for(state="visible", timeout=10000)
        item.click()
        time.sleep(1)
        if name.lower() not in (btn.get_attribute("aria-label") or "").lower():
            raise RuntimeError(f"app mode {name} could not be selected")

    def ask(self, prompt: str, timeout_s: int = 600) -> str:
        p = self.page
        p.goto(APP_URL, wait_until="domcontentloaded")          # a fresh chat for every request
        if APP_MODE:
            self.select_mode(APP_MODE)
        box = p.locator("rich-textarea div.ql-editor").first   # a locator re-finds the box if the page re-renders it
        box.wait_for(state="visible", timeout=30000)
        time.sleep(3)
        n0 = p.locator("model-response").count()
        box.click()
        p.keyboard.insert_text(prompt)
        time.sleep(1.0)
        p.keyboard.press("Enter")
        t1 = time.time()                       # (the page's Trusted Types policy forbids wait_for_function strings)
        while p.locator("model-response").count() <= n0:
            if time.time() - t1 > 60:
                raise TimeoutError("prompt was not sent")
            time.sleep(1)
        last, stable, t0 = "", 0, time.time()
        while time.time() - t0 < timeout_s:
            time.sleep(3)
            resp = p.locator("model-response").last
            text = resp.inner_text()
            done = resp.locator("button[aria-label='良い回答'], button[aria-label='Good response']").count() > 0
            if any(h in text for h in LIMIT_HINTS) and "{" not in text:
                raise AppLimit(text[:200])
            stable = stable + 1 if text == last and text else 0
            last = text
            if (done and "```" not in text[-3:]) or stable >= 10:
                code = resp.locator("pre")
                return code.last.inner_text() if code.count() else text
        raise TimeoutError("web app reply timed out")


# ---------------- queue ----------------
def _done_ids() -> set[int]:
    """Analyzed here, whether or not handed off yet (sent/ = uploaded, awaiting the daily import)."""
    return {int(p.stem) for p in RESULTS.glob("**/*.json")} if RESULTS.exists() else set()


def pending(con, limit: int) -> list:
    """Same order as the API worker (priority, then age); skips videos already done here."""
    have = _done_ids()
    rows = con.execute(
        "SELECT j.id job_id, v.* FROM jobs j JOIN videos v ON v.id=json_extract(j.payload,'$.video_id') "
        "WHERE j.kind='analyze_video' AND j.status='pending' AND v.status IN ('ok','embed_blocked') "
        "AND v.duration_s BETWEEN 30 AND ? ORDER BY j.priority, j.id", (G.MAX_VIDEO_S,)).fetchall()
    return [r for r in rows if r["id"] not in have][:limit]


def _no_analysis(d: dict) -> bool:
    return d.get("is_epee_men") is None and not d.get("bouts")


def _ask(app: "GeminiApp", prompt: str, clean, tries: int = 3) -> dict:
    """Auto mode sometimes routes to a model that cannot open YouTube ("cannot access the video")
    or replies without JSON: ask again in a fresh chat."""
    err = None
    for _ in range(tries):
        try:
            d = clean(parse_json(app.ask(prompt)))
            if clean is clean_match and _no_analysis(d):
                raise ValueError("reply without any analysis: " + d["summary_ja"][:80])
            return d
        except (ValueError, json.JSONDecodeError) as e:
            err = e
            time.sleep(random.uniform(10, 20))
    raise err


def analyze_one(app: GeminiApp, v) -> dict:
    url, dur = v["url"], v["duration_s"] or 0
    if v["kind"] in ("lesson", "tactics"):
        return {"video_id": v["id"], "mode": "lesson", "data": _ask(app, lesson_prompt(url), clean_lesson)}
    partial = [{"s": s, "data": _ask(app, match_prompt(url, s, e), clean_match)} for s, e in G.match_windows(dur)]
    return {"video_id": v["id"], "mode": "match", "partial": partial}


def run(max_videos: int = 30, max_minutes: int = 600, headless: bool = False) -> dict:
    """Analyze up to max_videos pending videos through the web app. Stops at the app's limit."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    con = db.get()
    todo = pending(con, max_videos)
    stats = {"done": 0, "failed": 0, "stopped": None}
    if not todo:
        return stats
    app = GeminiApp(headless=headless)
    t_end = time.time() + max_minutes * 60
    try:
        if not app.signed_in():
            stats["stopped"] = "not signed in: run `cli.py app-login`"
            return stats
        for v in todo:
            if time.time() > t_end:
                stats["stopped"] = "time cap"
                break
            try:
                res = analyze_one(app, v)
            except AppLimit as e:
                stats["stopped"] = f"app limit: {e}"
                break
            except Exception as e:  # noqa: BLE001 — one bad reply must not stop the batch
                stats["failed"] += 1
                print(f"video {v['id']}: {type(e).__name__}: {str(e)[:150]}", flush=True)
                continue
            res["analyzed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            (RESULTS / f"{v['id']}.json").write_text(json.dumps(res, ensure_ascii=False))
            stats["done"] += 1
            print(f"video {v['id']} ok ({stats['done']}/{len(todo)})", flush=True)
            time.sleep(random.uniform(40, 90))   # human-like pace
    finally:
        app.close()
    return stats


def login() -> None:
    """Open the profile in ordinary (not automated) Chrome so a person can sign in to Google once.
    Close that Chrome window when done; the automated runs reuse the profile."""
    import subprocess
    PROFILE.mkdir(parents=True, exist_ok=True)
    subprocess.run(["open", "-na", "Google Chrome", "--args", f"--user-data-dir={PROFILE}", "--no-first-run", APP_URL], check=True)
    print("開いた Chrome で Google にログインし、Gemini が使えることを確認したら、その Chrome を終了してください（⌘Q）。")


# ---------------- hand-off to the daily run ----------------
def export(out: Path) -> int:
    """Bundle results not yet handed off into one JSON file (the caller encrypts and uploads it,
    then calls mark_sent)."""
    items = [json.loads(p.read_text()) for p in sorted(RESULTS.glob("*.json"))]
    if items:
        out.write_text(json.dumps(items, ensure_ascii=False))
    return len(items)


def mark_sent(bundle: Path) -> int:
    sent = RESULTS / "sent"
    sent.mkdir(parents=True, exist_ok=True)
    ids = [i["video_id"] for i in json.loads(bundle.read_text())]
    for vid in ids:
        f = RESULTS / f"{vid}.json"
        if f.exists():
            f.rename(sent / f.name)
    return len(ids)


def import_results(items: list, con=None) -> dict:
    """Store web-app results (daily Actions run). Videos already analyzed meanwhile are left alone."""
    con = con or db.get()
    st = {"imported": 0, "skipped": 0, "bad": 0}
    for it in items:
        vid = it.get("video_id")
        v = con.execute("SELECT id, analysis_state FROM videos WHERE id=?", (vid,)).fetchone()
        if not v or v["analysis_state"] == "done":
            st["skipped"] += 1
            continue
        try:
            if it.get("mode") == "lesson":
                G.store_lesson(con, vid, clean_lesson(it["data"]))
            else:
                G.store_match(con, vid, [{"s": w["s"], "data": clean_match(w["data"])} for w in it["partial"]])
            G.refresh_fts(con, [vid])
            con.execute("UPDATE jobs SET status='done', last_error='analyzed via Gemini web app', updated_at=datetime('now') "
                        "WHERE kind='analyze_video' AND json_extract(payload,'$.video_id')=? AND status IN ('pending','running','failed')",
                        (vid,))
            con.commit()
            st["imported"] += 1
        except Exception as e:  # noqa: BLE001
            con.rollback()
            st["bad"] += 1
            print(f"import {vid}: {type(e).__name__}: {str(e)[:150]}", flush=True)
    return st
