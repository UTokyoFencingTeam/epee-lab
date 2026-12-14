-- D1 (Cloudflare) schema: per-member data only. The video catalog is a static file (public/data/).
-- video_id < 10,000,000 = catalog video (ids from the batch DB); >= 10,000,000 = club video (club_videos.id).

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL COLLATE NOCASE,
  display_name TEXT,
  pw_hash TEXT NOT NULL,                 -- pbkdf2$<iterations>$<salt hex>$<hash hex>
  role TEXT NOT NULL DEFAULT 'member',   -- admin | member
  session_epoch INTEGER NOT NULL DEFAULT 0,
  invite_code TEXT,
  created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS invites (
  code TEXT PRIMARY KEY,
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now')),
  expires_at TEXT NOT NULL,
  max_uses INTEGER NOT NULL DEFAULT 30,
  uses INTEGER NOT NULL DEFAULT 0,
  revoked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS login_fails (
  key TEXT PRIMARY KEY,
  n INTEGER NOT NULL DEFAULT 0,
  first_at INTEGER NOT NULL              -- unix seconds
);

CREATE TABLE IF NOT EXISTS favorites (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL,
  created_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY(user_id, video_id)
);

CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL,
  t INTEGER DEFAULT 0,
  viewed_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_hist_u ON history(user_id, viewed_at);

CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL,
  t INTEGER,
  body TEXT NOT NULL,
  shared INTEGER NOT NULL DEFAULT 0,
  parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE,
  video_title TEXT,                      -- snapshot so "my notes" needs no catalog lookup
  created_at TEXT DEFAULT (datetime('now')),
  updated_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_notes_video ON notes(video_id, t);
CREATE INDEX IF NOT EXISTS ix_notes_user ON notes(user_id);
CREATE INDEX IF NOT EXISTS ix_notes_parent ON notes(parent_id);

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
  video_id INTEGER NOT NULL,
  t INTEGER,
  comment TEXT,
  position INTEGER NOT NULL DEFAULT 0,
  snap TEXT                              -- JSON card snapshot (title, platform_id, url, duration_s, kind) for the public share page
);
CREATE INDEX IF NOT EXISTS ix_pli ON playlist_items(playlist_id, position);

CREATE TABLE IF NOT EXISTS saved_searches (
  id INTEGER PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  query TEXT NOT NULL,
  seen_max_id INTEGER NOT NULL DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now')),
  used_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_saved_user ON saved_searches(user_id);

CREATE TABLE IF NOT EXISTS rec_feedback (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  video_id INTEGER NOT NULL,
  kind TEXT NOT NULL,
  created_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY(user_id, video_id)
);

CREATE TABLE IF NOT EXISTS club_videos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  platform TEXT NOT NULL DEFAULT 'youtube',
  platform_id TEXT NOT NULL UNIQUE,
  url TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT,
  channel_title TEXT,
  duration_s INTEGER,
  status TEXT NOT NULL DEFAULT 'ok',
  played_on TEXT,
  added_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  added_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- club ids start at 10,000,000 so they never collide with catalog ids
INSERT OR IGNORE INTO sqlite_sequence(name, seq) SELECT 'club_videos', 9999999 WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name='club_videos');

-- admin corrections to catalog data; the daily batch applies them to the batch DB and marks them applied
CREATE TABLE IF NOT EXISTS catalog_edits (
  id INTEGER PRIMARY KEY,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  op TEXT NOT NULL,                      -- e.g. PATCH /api/admin/videos/123
  body TEXT,                             -- JSON
  created_at TEXT DEFAULT (datetime('now')),
  applied_at TEXT,
  result TEXT
);

-- Discord: each member may register the webhook of their own channel; "share" / notes then post there.
CREATE TABLE IF NOT EXISTS user_discord (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  webhook TEXT NOT NULL,                  -- https://discord.com/api/webhooks/<id>/<token> (never sent back to the browser)
  channel_name TEXT,
  posted_at TEXT,                         -- last post (simple flood guard)
  n_recent INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT DEFAULT (datetime('now'))
);

-- members report videos that have nothing to do with fencing: hidden for everyone at once, written into the
-- batch DB (videos.not_fencing) by the next daily / publish run. An admin can put one back (status 'restored').
CREATE TABLE IF NOT EXISTS video_reports (
  video_id INTEGER PRIMARY KEY,
  user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  reason TEXT,
  title TEXT,
  status TEXT NOT NULL DEFAULT 'hidden',  -- hidden | restored
  created_at TEXT DEFAULT (datetime('now')),
  applied_at TEXT
);

-- usage seen by admins: the days each member opened the site (Japan date) and when they were last seen
CREATE TABLE IF NOT EXISTS user_days (
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  day TEXT NOT NULL,
  PRIMARY KEY (user_id, day)
);
CREATE TABLE IF NOT EXISTS user_seen (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  last_seen TEXT
);

-- small key/value state (e.g. when the Drive folder was last read)
CREATE TABLE IF NOT EXISTS app_state (
  k TEXT PRIMARY KEY,
  v TEXT
);
