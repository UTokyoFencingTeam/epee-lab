"""YouTube discovery through the official YouTube Data API v3 only.

YouTube's robots.txt disallows /results, /feeds and /youtubei, so we never scrape;
everything goes through the Data API (needs YOUTUBE_API_KEY, free quota 10,000 units/day).
We store metadata and play through the official embedded player — no video downloads.
"""
from __future__ import annotations

import json
import re
import unicodedata

import httpx

from .. import config, costs, db, jobs

API = "https://www.googleapis.com/youtube/v3/"
DISCOVERY_FILE = config.DATA_DIR / "discovery.json"
QUOTA_SAFETY = 0.92  # leave headroom for daily runs / manual work


def _call(endpoint: str, params: dict, units: int, job_id: int | None = None) -> dict:
    if not config.YOUTUBE_API_KEY:
        raise jobs.Hold("YOUTUBE_API_KEY が未設定です（.env）")
    if costs.youtube_units_today() + units > config.YOUTUBE_DAILY_QUOTA * QUOTA_SAFETY:
        raise jobs.Retry("YouTube daily quota reached", 6 * 3600)
    r = httpx.get(API + endpoint, params=params, headers={"X-Goog-Api-Key": config.YOUTUBE_API_KEY}, timeout=30)
    costs.record("youtube", endpoint, units=units, job_id=job_id)
    if r.status_code == 403 and "quota" in r.text.lower():
        raise jobs.Retry("quotaExceeded", 6 * 3600)
    if r.status_code >= 500 or r.status_code == 429:
        raise jobs.Retry(f"HTTP {r.status_code}", 600)
    if r.status_code >= 400:
        # never echo the key
        raise RuntimeError(f"YouTube API {endpoint} HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


def iso_duration(s: str | None) -> int | None:
    if not s:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s)
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def fingerprint(title: str) -> str:
    t = unicodedata.normalize("NFKD", title.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = re.sub(r"[^a-z0-9぀-ヿ一-鿿]+", " ", t)
    stop = {"the", "fencing", "highlights", "full", "hd", "video", "official", "live"}
    return " ".join(w for w in t.split() if w not in stop)[:160]


def _upsert_stub(con, vid: str, sn: dict, via: str) -> bool:
    title = sn.get("title") or ""
    if title in ("Private video", "Deleted video"):
        return False
    cur = con.execute(
        "INSERT OR IGNORE INTO videos(platform,platform_id,url,title,description,channel_id,channel_title,published_at,discovered_via,fingerprint) "
        "VALUES('youtube',?,?,?,?,?,?,?,?,?)",
        (vid, f"https://www.youtube.com/watch?v={vid}", title, sn.get("description"),
         sn.get("videoOwnerChannelId") or sn.get("channelId"), sn.get("videoOwnerChannelTitle") or sn.get("channelTitle"),
         sn.get("publishedAt"), via, fingerprint(title)))
    return cur.rowcount > 0


def _queue_details(con, ids: list[str]) -> None:
    for i in range(0, len(ids), 50):
        chunk = ids[i:i + 50]
        jobs.enqueue("yt_details", ",".join(chunk)[:200] + f"#{len(chunk)}", {"ids": chunk}, priority=50, con=con)


@jobs.handler("yt_channel")
def job_channel(p: dict, job_id: int) -> None:
    con = db.get()
    pl = p.get("playlist_id")
    if not pl:
        h = p["handle"]
        q = {"id": h} if h.startswith("UC") else {"forHandle": h}
        d = _call("channels", {"part": "contentDetails,snippet", **q}, 1, job_id)
        if not d.get("items"):
            raise RuntimeError(f"unknown channel {h}")
        pl = d["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
    token = p.get("page_token")
    pages = 0
    while True:
        params = {"part": "snippet,contentDetails", "playlistId": pl, "maxResults": 50}
        if token:
            params["pageToken"] = token
        d = _call("playlistItems", params, 1, job_id)
        new_ids = []
        for it in d.get("items", []):
            vid = it["contentDetails"]["videoId"]
            if _upsert_stub(con, vid, it["snippet"], f"channel:{p['handle']}"):
                new_ids.append(vid)
        con.commit()
        _queue_details(con, new_ids)
        token = d.get("nextPageToken")
        pages += 1
        # incremental mode: stop when a whole page had nothing new
        if not token or (p.get("incremental") and not new_ids):
            break
        if pages % 20 == 0:  # checkpoint so a crash resumes mid-channel
            con.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps({**p, "playlist_id": pl, "page_token": token}), job_id))
            con.commit()


@jobs.handler("yt_search")
def job_search(p: dict, job_id: int) -> None:
    con = db.get()
    token = None
    for _ in range(int(p.get("pages", 2))):
        params = {"part": "snippet", "q": p["q"], "type": "video", "maxResults": 50, "order": p.get("order", "relevance")}
        if p.get("lang"):
            params["relevanceLanguage"] = p["lang"]
        if token:
            params["pageToken"] = token
        d = _call("search", params, 100, job_id)
        new_ids = []
        for it in d.get("items", []):
            vid = it["id"].get("videoId")
            if vid and _upsert_stub(con, vid, it["snippet"], f"search:{p.get('kind_hint') or ''}:{p['q']}"):
                new_ids.append(vid)
        con.commit()
        _queue_details(con, new_ids)
        token = d.get("nextPageToken")
        if not token:
            break


@jobs.handler("yt_details")
def job_details(p: dict, job_id: int) -> None:
    ids = p["ids"]
    d = _call("videos", {"part": "snippet,contentDetails,status", "id": ",".join(ids), "maxResults": 50}, 1, job_id)
    con = db.get()
    seen = set()
    for it in d.get("items", []):
        seen.add(it["id"])
        sn, cd, stt = it["snippet"], it["contentDetails"], it.get("status", {})
        status = "ok"
        if stt.get("privacyStatus") == "private":
            status = "private"
        elif stt.get("embeddable") is False:
            status = "embed_blocked"
        # club videos keep the member's own title / memo and stay out of title-based dedupe (fingerprint NULL)
        con.execute("UPDATE videos SET title=CASE WHEN kind='club' THEN title ELSE ? END, "
                    "description=CASE WHEN kind='club' THEN description ELSE ? END, "
                    "channel_id=?, channel_title=?, published_at=?, duration_s=?, lang=?, "
                    "status=?, last_checked=datetime('now'), fingerprint=CASE WHEN kind='club' THEN NULL ELSE ? END, "
                    "updated_at=datetime('now') WHERE platform='youtube' AND platform_id=?",
                    (sn.get("title"), sn.get("description"), sn.get("channelId"), sn.get("channelTitle"), sn.get("publishedAt"),
                     iso_duration(cd.get("duration")), sn.get("defaultAudioLanguage") or sn.get("defaultLanguage"),
                     status, fingerprint(sn.get("title") or ""), it["id"]))
    for vid in set(ids) - seen:
        con.execute("UPDATE videos SET status='dead', last_checked=datetime('now') WHERE platform='youtube' AND platform_id=?", (vid,))
    con.commit()


def plan_discovery(deep: bool = False) -> dict:
    cfg = json.loads(DISCOVERY_FILE.read_text())
    pages = cfg["max_pages"]["deep" if deep else "default"]
    con = db.get()
    n = {"channels": 0, "searches": 0}
    for ch in cfg["channels"]:
        # full scan first time; afterwards incremental (reset job each daily run)
        key = ch["handle"]
        done_before = con.execute("SELECT 1 FROM jobs WHERE kind='yt_channel' AND key=? AND status='done'", (key,)).fetchone()
        n["channels"] += jobs.enqueue("yt_channel", key, {"handle": ch["handle"], "incremental": bool(done_before)},
                                      priority=10, reset=True, con=con)
    queries: list[tuple[str, str]] = []
    for kind in ("match", "lesson", "tactics"):
        queries += [(kind, q) for q in cfg["searches"][kind]]
    my = cfg["searches"]["match_years"]
    for t in my["template"]:
        for ev in my["events"]:
            for y in my["years"]:
                queries.append(("match", t.format(event=ev, year=y)))
    for kind, q in queries:
        key = f"{q}|p{pages}"
        n["searches"] += jobs.enqueue("yt_search", key, {"q": q, "pages": pages, "kind_hint": kind},
                                      priority=30 if kind == "match" else 40, con=con)
    # weekly "newest first" sweep for new uploads (≈ 100 units per query)
    import datetime as _dt
    week = _dt.date.today().strftime("%G-W%V")
    for kind in ("match", "lesson", "tactics"):
        for q in cfg["searches"][kind][:12]:
            n["searches"] += jobs.enqueue("yt_search", f"{q}|recent|{week}", {"q": q, "pages": 1, "order": "date", "kind_hint": kind},
                                          priority=60, con=con)
    return n
