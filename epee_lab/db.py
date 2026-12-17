"""SQLite schema and connection helpers.

Provenance model: every analytical fact (trait / touch / bout boundary / tag) carries
`source` (official | ai | verified | manual | rule), `confidence` (0..1) and `evidence`.
Unknown values are simply absent — never filled with guesses.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = r"""
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS videos (
  id            INTEGER PRIMARY KEY,
  platform      TEXT NOT NULL DEFAULT 'youtube',
  platform_id   TEXT NOT NULL,               -- e.g. YouTube video id
  url           TEXT NOT NULL,
  title         TEXT NOT NULL,
  description   TEXT,
  channel_id    TEXT,
  channel_title TEXT,
  published_at  TEXT,
  duration_s    INTEGER,
  lang          TEXT,
  kind          TEXT NOT NULL DEFAULT 'unknown', -- match | lesson | tactics | other | unknown | club
  kind_source   TEXT,                        -- rule | ai | manual
  kind_conf     REAL,
  is_epee_men   INTEGER,                     -- 1 yes / 0 no / NULL unknown
  weapon_conf   REAL,
  competition_id INTEGER REFERENCES competitions(id),
  status        TEXT NOT NULL DEFAULT 'ok',  -- ok | dead | private | embed_blocked
  last_checked  TEXT,
  fingerprint   TEXT,                        -- normalized title fingerprint for dedupe
  duplicate_of  INTEGER REFERENCES videos(id),
  discovered_via TEXT,
  summary_ja    TEXT,
  summary_source TEXT,
  analysis_state TEXT NOT NULL DEFAULT 'none', -- none | queued | done | failed | skipped
  added_at      TEXT NOT NULL DEFAULT (datetime('now')),
  updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE(platform, platform_id)
);
CREATE INDEX IF NOT EXISTS ix_videos_kind ON videos(kind, is_epee_men);
CREATE INDEX IF NOT EXISTS ix_videos_fp ON videos(fingerprint);

CREATE TABLE IF NOT EXISTS competitions (
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL,
  level     TEXT,      -- OG | WCH | GP | WC | ZONAL | NATIONAL | OTHER
  year      INTEGER,
  city      TEXT,
  country   TEXT,
  UNIQUE(name, year)
);

CREATE TABLE IF NOT EXISTS fencers (
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL,         -- canonical "LASTNAME Firstname"
  last_name TEXT,
  first_name TEXT,
  name_ja   TEXT,
  country   TEXT,                  -- IOC/FIE 3-letter
  fie_id    INTEGER UNIQUE,
  birth_date TEXT,
  hand      TEXT,                  -- L | R  (official from FIE when available)
  hand_source TEXT,
  height    INTEGER,
  rank      INTEGER,
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_fencers_last ON fencers(last_name);

CREATE TABLE IF NOT EXISTS fencer_aliases (
  alias TEXT PRIMARY KEY,          -- normalized uppercase ascii
  fencer_id INTEGER NOT NULL REFERENCES fencers(id) ON DELETE CASCADE
);

-- A bout (試合) inside a video. One video may hold many bouts.
CREATE TABLE IF NOT EXISTS bouts (
  id         INTEGER PRIMARY KEY,
  video_id   INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  competition_id INTEGER REFERENCES competitions(id),
  round      TEXT,                 -- F | SF | QF | T16 | T32 | T64 | POOL | TEAM | ...
  fencer_a_id INTEGER REFERENCES fencers(id),
  fencer_b_id INTEGER REFERENCES fencers(id),
  fencer_a_raw TEXT,
  fencer_b_raw TEXT,
  a_side     TEXT,                 -- which side of screen fencer A is on at start: L | R
  t_start    INTEGER,              -- seconds
  t_end      INTEGER,
  score_a    INTEGER,
  score_b    INTEGER,
  source     TEXT NOT NULL,        -- rule | ai | official | verified | manual
  confidence REAL,
  evidence   TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_bouts_video ON bouts(video_id);
CREATE INDEX IF NOT EXISTS ix_bouts_fa ON bouts(fencer_a_id);
CREATE INDEX IF NOT EXISTS ix_bouts_fb ON bouts(fencer_b_id);

-- Per-fencer characteristics, observed in a bout (bout_id) or overall (bout_id NULL)
-- trait: hand | grip | pommeling | style | distance | favorite_actions | attack_build | adaptation
CREATE TABLE IF NOT EXISTS traits (
  id         INTEGER PRIMARY KEY,
  fencer_id  INTEGER REFERENCES fencers(id) ON DELETE CASCADE,
  bout_id    INTEGER REFERENCES bouts(id) ON DELETE CASCADE,
  side       TEXT,                 -- A | B within the bout (works even if fencer unresolved)
  trait      TEXT NOT NULL,
  value      TEXT NOT NULL,        -- controlled vocab or short text (JSON list for actions)
  detail_ja  TEXT,
  source     TEXT NOT NULL,        -- official | ai | verified | manual
  confidence REAL,
  evidence   TEXT,
  model      TEXT,
  superseded INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_traits_f ON traits(fencer_id, trait);
CREATE INDEX IF NOT EXISTS ix_traits_b ON traits(bout_id);

-- Scoring actions (得点場面)
CREATE TABLE IF NOT EXISTS touches (
  id        INTEGER PRIMARY KEY,
  bout_id   INTEGER NOT NULL REFERENCES bouts(id) ON DELETE CASCADE,
  t         INTEGER NOT NULL,      -- seconds in video
  scorer    TEXT,                  -- A | B | double | none
  action    TEXT,                  -- controlled vocab (see vocab.py)
  target    TEXT,                  -- foot | leg | hand | arm | body | mask | unknown
  score_after TEXT,
  description_ja TEXT,
  source    TEXT NOT NULL,
  confidence REAL,
  evidence  TEXT
);
CREATE INDEX IF NOT EXISTS ix_touches_b ON touches(bout_id);
CREATE INDEX IF NOT EXISTS ix_touches_a ON touches(action);

-- Topic tags for lesson / tactics videos (and matches)
CREATE TABLE IF NOT EXISTS video_tags (
  video_id  INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  tag       TEXT NOT NULL,
  source    TEXT NOT NULL,
  confidence REAL,
  PRIMARY KEY(video_id, tag)
);
CREATE INDEX IF NOT EXISTS ix_tags_tag ON video_tags(tag);

CREATE VIRTUAL TABLE IF NOT EXISTS videos_fts USING fts5(
  title, description, channel_title, summary_ja, names,
  tokenize='trigram'
);

-- ---------- users & personal data ----------
CREATE TABLE IF NOT EXISTS users (
  id        INTEGER PRIMARY KEY,
  username  TEXT UNIQUE NOT NULL,
  display_name TEXT,
  pw_hash   TEXT NOT NULL,
  role      TEXT NOT NULL DEFAULT 'member',   -- admin | member
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS favorites (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  created_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY(user_id, video_id)
);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  t INTEGER DEFAULT 0,
  viewed_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_hist_u ON history(user_id, viewed_at);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  t INTEGER,
  body TEXT NOT NULL,
  shared INTEGER NOT NULL DEFAULT 0,   -- 1 = visible to all members
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS playlists (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  description TEXT,
  shared INTEGER NOT NULL DEFAULT 0,
  share_token TEXT UNIQUE,
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS playlist_items (
  id INTEGER PRIMARY KEY,
  playlist_id INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  t INTEGER,
  comment TEXT,
  position INTEGER NOT NULL DEFAULT 0
);

-- audit trail for admin corrections
CREATE TABLE IF NOT EXISTS edits (
  id INTEGER PRIMARY KEY,
  user_id INTEGER REFERENCES users(id),
  entity TEXT NOT NULL, entity_id INTEGER NOT NULL,
  field TEXT NOT NULL, old_value TEXT, new_value TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);

-- ---------- operations ----------
CREATE TABLE IF NOT EXISTS jobs (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,              -- yt_search | yt_channel | yt_details | fie_athlete | linkcheck | analyze_video | summarize ...
  key  TEXT NOT NULL,              -- idempotency key
  payload TEXT,                    -- JSON
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | running | done | failed | dead | held
  attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 5,
  next_run_at TEXT DEFAULT (datetime('now')),
  last_error TEXT,
  priority INTEGER NOT NULL DEFAULT 100,
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now')),
  UNIQUE(kind, key)
);
CREATE INDEX IF NOT EXISTS ix_jobs_q ON jobs(status, kind, priority, next_run_at);

CREATE TABLE IF NOT EXISTS api_usage (
  id INTEGER PRIMARY KEY,
  ts TEXT DEFAULT (datetime('now')),
  provider TEXT NOT NULL,          -- gemini | youtube | codex
  model TEXT,
  units REAL,                      -- quota units (youtube)
  input_tokens INTEGER, output_tokens INTEGER,
  cost_usd REAL NOT NULL DEFAULT 0,
  job_id INTEGER,
  note TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, task TEXT, started_at TEXT DEFAULT (datetime('now')),
  finished_at TEXT, ok INTEGER, summary TEXT
);
"""

_local = threading.local()


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    return con


def get() -> sqlite3.Connection:
    con = getattr(_local, "con", None)
    if con is None:
        con = connect()
        _local.con = con
    return con


@contextmanager
def tx(con: sqlite3.Connection | None = None):
    con = con or get()
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


MIGRATIONS = [
    "ALTER TABLE traits ADD COLUMN side TEXT",
    "ALTER TABLE fencers ADD COLUMN provisional INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE bouts ADD COLUMN needs_review INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE bouts ADD COLUMN review_note TEXT",
    "ALTER TABLE users ADD COLUMN session_epoch INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE videos ADD COLUMN epee_source TEXT",
    "ALTER TABLE videos ADD COLUMN comp_source TEXT",
    "UPDATE videos SET epee_source='manual' WHERE kind_source='manual' AND epee_source IS NULL",
    # ---- official FIE results (sources/fie_results.py) ----
    """CREATE TABLE IF NOT EXISTS official_competitions (
         competition_key TEXT PRIMARY KEY,      -- "<season>-<FIE competitionId>"
         season INTEGER NOT NULL, comp_id INTEGER NOT NULL,
         name TEXT, team INTEGER NOT NULL DEFAULT 0,
         category TEXT,                         -- S senior | J junior | C cadet | V veteran
         level TEXT,                            -- OG | WCH | GP | WC | ZONAL | OTHER
         fie_level TEXT,                        -- FIE competitionCategory (JO, CHM, GP, A, CHZ, SA, ...)
         city TEXT, country TEXT, start_date TEXT, end_date TEXT, url TEXT,
         status TEXT NOT NULL DEFAULT 'new',    -- new | done | no_results
         n_tableau INTEGER NOT NULL DEFAULT 0, n_pool INTEGER NOT NULL DEFAULT 0,
         crawled_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS official_bouts (
         id INTEGER PRIMARY KEY,
         competition_key TEXT NOT NULL, competition_name TEXT,
         season INTEGER, date TEXT, city TEXT, country TEXT, level TEXT, category TEXT,
         team INTEGER NOT NULL DEFAULT 0,
         round TEXT,                            -- F | SF | QF | T16.. | BRONZE | P5-8.. | POOL
         table_id TEXT NOT NULL,                -- FIE table id (B8, A256, ...) or "P<pool no>"
         seq INTEGER NOT NULL,                  -- position inside the table / pool
         fencer_a_fie_id INTEGER, fencer_b_fie_id INTEGER,   -- NULL for team matches
         fencer_a_name TEXT, fencer_b_name TEXT,
         country_a TEXT, country_b TEXT,
         score_a INTEGER, score_b INTEGER,
         winner TEXT,                           -- 'a' | 'b' | NULL
         url TEXT,
         fetched_at TEXT DEFAULT (datetime('now')),
         UNIQUE(competition_key, table_id, seq))""",
    "CREATE INDEX IF NOT EXISTS ix_ob_fa ON official_bouts(fencer_a_fie_id)",
    "CREATE INDEX IF NOT EXISTS ix_ob_fb ON official_bouts(fencer_b_fie_id)",
    "ALTER TABLE bouts ADD COLUMN official_bout_id INTEGER REFERENCES official_bouts(id) ON DELETE SET NULL",
    "ALTER TABLE bouts ADD COLUMN round_source TEXT",   # 'official' when round was filled from the linked FIE bout
    "ALTER TABLE fencers ADD COLUMN height_source TEXT",   # 'fie' | 'wikidata'
    "CREATE INDEX IF NOT EXISTS ix_bouts_official ON bouts(official_bout_id)",
    "ALTER TABLE videos ADD COLUMN epee_note TEXT",   # evidence for AI (Claude/Gemini) weapon+gender judgments
    # event metadata read from title/description: rule (regex) < ai (Claude/Gemini reading the title) < manual
    "ALTER TABLE videos ADD COLUMN event_year INTEGER",
    "ALTER TABLE videos ADD COLUMN event_level TEXT",
    "ALTER TABLE videos ADD COLUMN age_cat TEXT",
    "ALTER TABLE videos ADD COLUMN event_name TEXT",
    "ALTER TABLE videos ADD COLUMN countries TEXT",
    "ALTER TABLE videos ADD COLUMN meta_source TEXT",
    "ALTER TABLE videos ADD COLUMN meta_conf REAL",
    "CREATE INDEX IF NOT EXISTS ix_videos_event ON videos(event_level, age_cat, event_year)",
    "ALTER TABLE videos ADD COLUMN lang_main TEXT",
    "CREATE INDEX IF NOT EXISTS ix_videos_lang ON videos(lang_main)",
    "ALTER TABLE videos ADD COLUMN not_fencing INTEGER",
    "ALTER TABLE videos ADD COLUMN weapon_checked INTEGER",   # 1 = the AI already read the title for weapon/gender   # 1 = not sport fencing (games, HEMA, kyudo...): hidden, never analyzed
    # ---- self sign-up with invite codes ----
    """CREATE TABLE IF NOT EXISTS invites (
         code TEXT PRIMARY KEY,
         created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
         created_at TEXT NOT NULL DEFAULT (datetime('now')),
         expires_at TEXT NOT NULL,               -- UTC 'YYYY-MM-DD HH:MM:SS'
         max_uses INTEGER NOT NULL DEFAULT 30,
         uses INTEGER NOT NULL DEFAULT 0,
         revoked INTEGER NOT NULL DEFAULT 0)""",
    "ALTER TABLE users ADD COLUMN invite_code TEXT",          # which invite a self-registered user came in with
    # ---- club videos (部内動画): kind='club', added by any member, never part of the research pipeline ----
    "ALTER TABLE videos ADD COLUMN added_by INTEGER REFERENCES users(id) ON DELETE SET NULL",
    "ALTER TABLE videos ADD COLUMN played_on TEXT",           # YYYY-MM-DD the bout / practice took place
    "CREATE INDEX IF NOT EXISTS ix_videos_added_by ON videos(added_by)",
    # ---- note replies (one level deep) ----
    "ALTER TABLE notes ADD COLUMN parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE",
    "CREATE INDEX IF NOT EXISTS ix_notes_video ON notes(video_id, t)",
    "CREATE INDEX IF NOT EXISTS ix_notes_parent ON notes(parent_id)",
    # ---- saved searches and recommendation feedback ----
    """CREATE TABLE IF NOT EXISTS saved_searches (
         id INTEGER PRIMARY KEY,
         user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
         name TEXT NOT NULL,
         query TEXT NOT NULL,          -- the #/search hash query (filters only)
         seen_max_id INTEGER NOT NULL DEFAULT 0,   -- videos.id high-water mark when last opened
         created_at TEXT DEFAULT (datetime('now')),
         used_at TEXT DEFAULT (datetime('now'))
       )""",
    "CREATE INDEX IF NOT EXISTS ix_saved_user ON saved_searches(user_id)",
    """CREATE TABLE IF NOT EXISTS rec_feedback (
         user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
         video_id INTEGER NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
         kind TEXT NOT NULL,           -- 'hide' (not interested)
         created_at TEXT DEFAULT (datetime('now')),
         PRIMARY KEY(user_id, video_id)
       )""",
]


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = connect()
    con.executescript(SCHEMA)
    for m in MIGRATIONS:
        try:
            con.execute(m)
        except sqlite3.OperationalError:
            pass  # already applied
    con.commit()
    con.close()


def setting(key: str, default: str | None = None) -> str | None:
    r = get().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_setting(key: str, value: str) -> None:
    con = get()
    con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
    con.commit()
