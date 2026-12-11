"""Dead-link detection.

With an API key: videos.list in batches of 50 (1 quota unit / 50 videos).
Without: YouTube's public oEmbed endpoint (an official, documented API) — 200 = ok,
401/403 = embedding disabled or private, 400/404 = removed.
"""
from __future__ import annotations

import time

import httpx

from .. import config, db, jobs


def enqueue_stale(days: int = 14, limit: int = 1000) -> int:
    con = db.get()
    rows = con.execute("SELECT platform_id FROM videos WHERE platform='youtube' AND duplicate_of IS NULL AND "
                       "(last_checked IS NULL OR last_checked < datetime('now', ?)) ORDER BY last_checked LIMIT ?",
                       (f"-{days} days", limit)).fetchall()
    ids = [r[0] for r in rows]
    n = 0
    stamp = time.strftime("%Y%m%d")
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        if config.YOUTUBE_API_KEY:
            n += jobs.enqueue("yt_details", f"lc{stamp}:{chunk[0]}#{len(chunk)}", {"ids": chunk}, priority=150, con=con)
        else:
            n += jobs.enqueue("linkcheck", f"lc{stamp}:{chunk[0]}#{len(chunk)}", {"ids": chunk}, priority=150, con=con)
    return n


@jobs.handler("linkcheck")
def job_linkcheck(p: dict, job_id: int) -> None:
    con = db.get()
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=20) as c:
        for vid in p["ids"]:
            r = c.get("https://www.youtube.com/oembed", params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"})
            if r.status_code == 200:
                st = "ok"
            elif r.status_code in (401, 403):
                st = "embed_blocked"
            elif r.status_code in (400, 404):
                st = "dead"
            else:
                raise jobs.Retry(f"oembed HTTP {r.status_code}", 1800)
            con.execute("UPDATE videos SET status=?, last_checked=datetime('now') WHERE platform='youtube' AND platform_id=?", (st, vid))
            con.commit()
            time.sleep(0.5)


YT_ID = __import__("re").compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})")


def import_urls(text: str, via: str = "manual") -> dict:
    """Register YouTube URLs pasted by a person. Metadata via oEmbed (no key) or videos.list (key)."""
    from .youtube import fingerprint
    con = db.get()
    ids = list(dict.fromkeys(YT_ID.findall(text)))
    added, exists, failed = [], 0, []
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=20) as c:
        for vid in ids:
            if con.execute("SELECT 1 FROM videos WHERE platform='youtube' AND platform_id=?", (vid,)).fetchone():
                exists += 1
                continue
            r = c.get("https://www.youtube.com/oembed", params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"})
            if r.status_code != 200:
                failed.append(vid)
                continue
            j = r.json()
            con.execute("INSERT INTO videos(platform,platform_id,url,title,channel_title,discovered_via,fingerprint,last_checked) "
                        "VALUES('youtube',?,?,?,?,?,?,datetime('now'))",
                        (vid, f"https://www.youtube.com/watch?v={vid}", j.get("title") or vid, j.get("author_name"), via, fingerprint(j.get("title") or "")))
            con.commit()
            added.append(vid)
            time.sleep(0.3)
    if added and config.YOUTUBE_API_KEY:
        for i in range(0, len(added), 50):
            jobs.enqueue("yt_details", f"imp:{added[i]}#{len(added[i:i+50])}", {"ids": added[i:i + 50]}, priority=20, con=con)
    if added:
        from ..classify.rules import classify_all
        classify_all(only_new=True)
    return {"found": len(ids), "added": len(added), "already": exists, "failed": failed}


def fetch_oembed(vid: str) -> tuple[int, dict]:
    """(HTTP status, JSON) of YouTube's oEmbed for one video id. Works for unlisted (限定公開) videos."""
    with httpx.Client(headers={"User-Agent": config.USER_AGENT}, timeout=20) as c:
        r = c.get("https://www.youtube.com/oembed", params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"})
    try:
        return r.status_code, (r.json() if r.status_code == 200 else {})
    except ValueError:
        return r.status_code, {}


class ClubVideoError(Exception):
    def __init__(self, status: int, message: str, video_id: int | None = None):
        super().__init__(message)
        self.status, self.message, self.video_id = status, message, video_id


def add_club_video(url: str, uid: int, title: str | None = None, played_on: str | None = None, memo: str | None = None) -> int:
    """Register one club video (部内動画) added by a member. Like import_urls (oEmbed; yt_details when a key
    exists) but kind='club' / kind_source='manual', so the rule classifier, title dedupe and the Gemini
    queue never touch it. Returns videos.id; raises ClubVideoError(status, message)."""
    m = YT_ID.search(url or "")
    if not m:
        raise ClubVideoError(400, "YouTube の URL を貼り付けてください（例: https://youtu.be/xxxxxxxxxxx）")
    vid = m.group(1)
    con = db.get()
    ex = con.execute("SELECT id, kind FROM videos WHERE platform='youtube' AND platform_id=?", (vid,)).fetchone()
    if ex:
        raise ClubVideoError(409, "この動画はすでに部内動画に登録されています" if ex["kind"] == "club"
                             else "この動画はすでに研究用データベースに登録されています", ex["id"])
    try:
        status, j = fetch_oembed(vid)
    except httpx.HTTPError:
        raise ClubVideoError(502, "YouTube に接続できませんでした。少し待ってからもう一度試してください")
    if status in (401, 403):
        raise ClubVideoError(400, "この動画は非公開か埋め込み不可です。YouTube で「限定公開」にして埋め込みを許可してください")
    if status != 200:
        raise ClubVideoError(400, "動画が見つかりません。URL を確認してください")
    try:
        cur = con.execute(
            "INSERT INTO videos(platform,platform_id,url,title,description,channel_title,kind,kind_source,kind_conf,epee_source,"
            "discovered_via,added_by,played_on,event_year,last_checked) "
            "VALUES('youtube',?,?,?,?,?,'club','manual',1.0,'manual',?,?,?,?,datetime('now'))",
            (vid, f"https://www.youtube.com/watch?v={vid}", title or j.get("title") or vid, memo or None, j.get("author_name"),
             f"club:{uid}", uid, played_on, int(played_on[:4]) if played_on else None))
    except db.sqlite3.IntegrityError:   # two members pasted the same URL at once
        con.rollback()
        raise ClubVideoError(409, "この動画はすでに登録されています")
    new_id = cur.lastrowid
    if config.YOUTUBE_API_KEY:   # duration / status; job_details keeps a club video's title and memo
        jobs.enqueue("yt_details", f"club:{vid}#1", {"ids": [vid]}, priority=20, reset=True, con=con)
    from ..classify.rules import refresh_fts
    refresh_fts(con, [new_id])
    con.commit()
    return new_id
