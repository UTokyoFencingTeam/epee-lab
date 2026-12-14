// Épée Lab on Cloudflare Workers (free plan).
// - Static app shell: public/ (served by the assets binding, no Worker invocation).
// - /data/*: the video catalog built daily by GitHub Actions; members only (cookie check, no DB read).
// - /api/*: per-member data in D1 (accounts, notes, favourites, history, playlists, saved searches, club videos).
// Search, recommendations and video/fencer pages are computed in the browser from the catalog
// (public/js/local.js), so D1 reads stay far below the free 5M rows/day.

const COOKIE = 'epee_session';
const MAX_AGE = 60 * 60 * 24 * 60;          // 60 days
const PBKDF2_ITER = 20000;                    // keeps login under the free plan's 10 ms CPU budget
const CLUB_BASE = 10_000_000;
const INVITE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
const FAIL_WINDOW = 15 * 60, FAIL_LIMIT = 8;

class HttpError extends Error {
  constructor(status, detail) { super(detail); this.status = status; this.detail = detail; }
}
const bad = (msg) => new HttpError(400, msg);
const json = (obj, status = 200, headers = {}) =>
  new Response(JSON.stringify(obj), { status, headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store', ...headers } });

// ---------- crypto ----------
const enc = new TextEncoder();
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
const unhex = (s) => new Uint8Array(s.match(/../g).map((h) => parseInt(h, 16)));
const b64url = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

async function pbkdf2(pw, salt, iter) {
  const key = await crypto.subtle.importKey('raw', enc.encode(pw), 'PBKDF2', false, ['deriveBits']);
  return crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: iter }, key, 256);
}
async function hashPw(pw) {
  const salt = crypto.getRandomValues(new Uint8Array(16));
  return `pbkdf2$${PBKDF2_ITER}$${hex(salt)}$${hex(await pbkdf2(pw, salt, PBKDF2_ITER))}`;
}
function timingSafeEq(a, b) {
  if (a.length !== b.length) return false;
  let r = 0;
  for (let i = 0; i < a.length; i++) r |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return r === 0;
}
async function checkPw(pw, stored) {
  try {
    const [kind, iter, salt, h] = String(stored).split('$');
    if (kind !== 'pbkdf2') return false;
    return timingSafeEq(hex(await pbkdf2(pw, unhex(salt), Number(iter))), h);
  } catch { return false; }
}
async function hmac(secret, msg) {
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  return b64url(await crypto.subtle.sign('HMAC', key, enc.encode(msg)));
}
async function makeToken(env, uid, epoch) {
  const exp = Math.floor(Date.now() / 1000) + MAX_AGE;
  const body = `${uid}.${epoch}.${exp}`;
  return `${body}.${await hmac(env.SESSION_SECRET, body)}`;
}
async function readToken(env, req) {
  const m = (req.headers.get('cookie') || '').match(new RegExp(`(?:^|;\\s*)${COOKIE}=([^;]+)`));
  if (!m) return null;
  const parts = m[1].split('.');
  if (parts.length !== 4) return null;
  const [uid, epoch, exp, sig] = parts;
  if (Number(exp) < Date.now() / 1000) return null;
  if (!timingSafeEq(await hmac(env.SESSION_SECRET, `${uid}.${epoch}.${exp}`), sig)) return null;
  return { uid: Number(uid), epoch: Number(epoch) };
}
const cookieHeader = (tok) => `${COOKIE}=${tok}; Path=/; Max-Age=${MAX_AGE}; HttpOnly; Secure; SameSite=Lax`;
const randomCode = (n) => { const b = crypto.getRandomValues(new Uint8Array(n)); return [...b].map((x) => INVITE_ALPHABET[x % INVITE_ALPHABET.length]).join(''); };
const randomToken = () => b64url(crypto.getRandomValues(new Uint8Array(16)));

// ---------- validation ----------
function str(body, key, max, { strip = true, required = false, label } = {}) {
  let v = body?.[key];
  if (v === undefined || v === null) v = '';
  if (typeof v !== 'string') throw bad(`${key} は文字列で指定してください`);
  if (strip) v = v.trim();
  if (v.length > max) throw bad(`${label || key} は ${max} 文字以内で入力してください`);
  if (required && !v) throw bad(`${label || key} を入力してください`);
  return v;
}
function int(v, name, dflt) {
  if (v === undefined || v === null || v === '') { if (dflt !== undefined) return dflt; throw bad(`${name} は必須です`); }
  const n = Number(v);
  if (!Number.isInteger(n)) throw bad(`${name} は整数で指定してください`);
  return n;
}
function password(body, key = 'password') {
  const pw = str(body, key, 200, { strip: false });
  if (pw.length < 8) throw bad('パスワードは8文字以上にしてください');
  return pw;
}
const USERNAME_RE = /^[A-Za-z0-9_.-]{3,32}$/;

// ---------- throttle (failed logins / invite codes) ----------
async function throttle(env, ...keys) {
  const now = Math.floor(Date.now() / 1000);
  for (const k of keys) {
    const r = await env.DB.prepare('SELECT n, first_at FROM login_fails WHERE key=?').bind(k).first();
    if (r && now - r.first_at < FAIL_WINDOW && r.n >= FAIL_LIMIT) throw new HttpError(429, '試行回数が多すぎます。15分ほど待ってからもう一度試してください');
  }
}
async function noteFail(env, ...keys) {
  const now = Math.floor(Date.now() / 1000);
  await env.DB.batch(keys.map((k) => env.DB.prepare(
    'INSERT INTO login_fails(key,n,first_at) VALUES(?,1,?) ON CONFLICT(key) DO UPDATE SET ' +
    'n=CASE WHEN ?-first_at>=? THEN 1 ELSE n+1 END, first_at=CASE WHEN ?-first_at>=? THEN ? ELSE first_at END').bind(k, now, now, FAIL_WINDOW, now, FAIL_WINDOW, now)));
}
const clearFails = (env, k) => env.DB.prepare('DELETE FROM login_fails WHERE key=?').bind(k).run();

// ---------- helpers ----------
const ip = (req) => req.headers.get('cf-connecting-ip') || '?';
const userOut = (u) => ({ id: u.id, username: u.username, display_name: u.display_name, role: u.role });
const all = async (stmt) => (await stmt.all()).results;
const INVITE_STATE = "CASE WHEN revoked=1 THEN 'revoked' WHEN expires_at <= datetime('now') THEN 'expired' WHEN uses >= max_uses THEN 'used_up' ELSE 'active' END";

async function currentUser(env, req) {
  const tok = await readToken(env, req);
  if (!tok) throw new HttpError(401, 'ログインしてください');
  const u = await env.DB.prepare('SELECT id, username, display_name, role, session_epoch FROM users WHERE id=?').bind(tok.uid).first();
  if (!u || (u.session_epoch || 0) !== tok.epoch) throw new HttpError(401, 'ログインしてください');
  await noteSeen(env, u.id);
  return u;
}
// at most one write a day + one every 10 minutes per member (no-op upserts write nothing)
const seenCache = new Map();
async function noteSeen(env, uid) {
  const now = Date.now();
  if (now - (seenCache.get(uid) || 0) < 600000) return;
  seenCache.set(uid, now);
  try {
    await env.DB.batch([
      env.DB.prepare("INSERT OR IGNORE INTO user_days(user_id, day) VALUES(?, date('now','+9 hours'))").bind(uid),
      env.DB.prepare("INSERT INTO user_seen(user_id, last_seen) VALUES(?, datetime('now')) ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen "
        + "WHERE last_seen IS NULL OR last_seen < datetime('now','-10 minutes')").bind(uid),
    ]);
  } catch { /* usage tracking never blocks a request */ }
}
function needAdmin(u) { if (u.role !== 'admin') throw new HttpError(403, '管理者のみ'); }
async function readBody(req) {
  if (req.method === 'GET' || req.method === 'HEAD') return {};
  const t = await req.text();
  if (!t) return {};
  try { return JSON.parse(t); } catch { throw bad('JSON が不正です'); }
}
function noteT(v, dflt = null) {
  if (v === undefined || v === null || v === '') return dflt;
  const t = int(v, 't');
  if (t < 0 || t > 86400) throw bad('t が範囲外です');
  return t;
}
function noteBody(body, dflt) {
  const v = body.body ?? dflt;
  if (typeof v !== 'string' || !v.trim()) throw bad('本文が空です');
  return v.trim().slice(0, 5000);
}
function playedOn(v) {
  if (v === undefined || v === null || v === '') return null;
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}/.test(v.trim())) throw bad('実施日は YYYY-MM-DD で指定してください');
  const d = v.trim().slice(0, 10);
  const y = Number(d.slice(0, 4));
  if (y < 1990 || y > new Date().getFullYear() + 1 || Number.isNaN(Date.parse(d))) throw bad('実施日が範囲外です');
  return d;
}
function ytId(url) {
  try {
    const u = new URL(url.trim());
    const h = u.hostname.replace(/^www\.|^m\./, '');
    let id = null;
    if (h === 'youtu.be') id = u.pathname.slice(1).split('/')[0];
    else if (h === 'youtube.com' || h === 'music.youtube.com') {
      if (u.pathname === '/watch') id = u.searchParams.get('v');
      else { const m = u.pathname.match(/^\/(shorts|live|embed)\/([^/?#]+)/); if (m) id = m[2]; }
    }
    return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
  } catch { return null; }
}

// ---------- route table ----------
const routes = [];
const route = (method, pattern, fn, { auth = true } = {}) => {
  const keys = [];
  const re = new RegExp('^' + pattern.replace(/:(\w+)/g, (_, k) => { keys.push(k); return '([^/]+)'; }) + '$');
  routes.push({ method, re, keys, fn, auth });
};

// auth
route('POST', '/api/login', async ({ env, req, body }) => {
  const username = String(body.username || ''), pw = String(body.password || '');
  const keys = ['ip:' + ip(req), 'user:' + username.trim().toLowerCase().slice(0, 100)];
  await throttle(env, ...keys);
  const u = await env.DB.prepare('SELECT * FROM users WHERE username=?').bind(username).first();
  if (!u || !(await checkPw(pw, u.pw_hash))) { await noteFail(env, ...keys); throw new HttpError(401, 'ユーザー名またはパスワードが違います'); }
  await clearFails(env, keys[1]);
  return json({ user: userOut(u) }, 200, { 'set-cookie': cookieHeader(await makeToken(env, u.id, u.session_epoch || 0)) });
}, { auth: false });

route('POST', '/api/register', async ({ env, req, body }) => {
  const key = 'reg:' + ip(req);
  await throttle(env, key);
  const code = str(body, 'code', 64).replace(/[\s-]/g, '').toUpperCase();
  const inv = code ? await env.DB.prepare(`SELECT ${INVITE_STATE} state FROM invites WHERE code=?`).bind(code).first() : null;
  if (!inv || inv.state !== 'active') {
    await noteFail(env, key);
    throw bad({ revoked: 'この招待コードは無効になっています', expired: 'この招待コードは期限切れです', used_up: 'この招待コードは使用回数の上限に達しました' }[inv?.state] || '招待コードが正しくありません');
  }
  const username = str(body, 'username', 32);
  if (!USERNAME_RE.test(username)) throw bad('ユーザー名は半角英数字と _ . - の3〜32文字にしてください');
  const pwHash = await hashPw(password(body));
  const display = str(body, 'display_name', 40) || username;
  if (await env.DB.prepare('SELECT 1 FROM users WHERE username=?').bind(username).first()) throw bad('そのユーザー名は使われています');
  const claim = await env.DB.prepare("UPDATE invites SET uses=uses+1 WHERE code=? AND revoked=0 AND uses<max_uses AND expires_at>datetime('now')").bind(code).run();
  if (claim.meta.changes !== 1) throw bad('招待コードが正しくありません');
  let uid;
  try {
    uid = (await env.DB.prepare("INSERT INTO users(username,display_name,pw_hash,role,invite_code) VALUES(?,?,?,'member',?)")
      .bind(username, display, pwHash, code).run()).meta.last_row_id;
  } catch {
    await env.DB.prepare('UPDATE invites SET uses=uses-1 WHERE code=?').bind(code).run();
    throw bad('そのユーザー名は使われています');
  }
  return json({ user: { id: uid, username, display_name: display, role: 'member' } }, 200, { 'set-cookie': cookieHeader(await makeToken(env, uid, 0)) });
}, { auth: false });

route('POST', '/api/logout', async ({ env, req }) => {
  const tok = await readToken(env, req);
  if (tok) await env.DB.prepare('UPDATE users SET session_epoch=session_epoch+1 WHERE id=? AND session_epoch=?').bind(tok.uid, tok.epoch).run();
  return json({ ok: true }, 200, { 'set-cookie': `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax` });
}, { auth: false });

route('GET', '/api/me', async ({ u }) => json({ user: userOut(u) }));
route('PATCH', '/api/me', async ({ env, u, body }) => {
  const display = str(body, 'display_name', 40, { required: true, label: '表示名' });
  await env.DB.prepare('UPDATE users SET display_name=? WHERE id=?').bind(display, u.id).run();
  return json({ user: { ...userOut(u), display_name: display } });
});
route('POST', '/api/me/password', async ({ env, u, body }) => {
  const key = `pwchange:${u.id}`;
  await throttle(env, key);
  const row = await env.DB.prepare('SELECT pw_hash FROM users WHERE id=?').bind(u.id).first();
  if (!(await checkPw(str(body, 'current_password', 200, { strip: false }), row.pw_hash))) { await noteFail(env, key); throw bad('現在のパスワードが違います'); }
  const h = await hashPw(password(body, 'new_password'));
  await clearFails(env, key);
  const epoch = (u.session_epoch || 0) + 1;
  await env.DB.prepare('UPDATE users SET pw_hash=?, session_epoch=? WHERE id=?').bind(h, epoch, u.id).run();
  return json({ ok: true }, 200, { 'set-cookie': cookieHeader(await makeToken(env, u.id, epoch)) });
});

// ---------- reports: "this video is not fencing" ----------
route('POST', '/api/videos/:id/report', async ({ env, u, p, body }) => {
  const vid = int(p.id, 'id');
  if (vid >= CLUB_BASE) throw bad('部内動画は報告の対象外です（削除は追加した人か管理者が行えます）');
  await env.DB.prepare("INSERT INTO video_reports(video_id,user_id,reason,title) VALUES(?,?,?,?) " +
    "ON CONFLICT(video_id) DO UPDATE SET status='hidden', user_id=excluded.user_id, reason=excluded.reason, created_at=datetime('now'), applied_at=NULL")
    .bind(vid, u.id, str(body, 'reason', 200), str(body, 'title', 300)).run();
  return json({ ok: true });
});
route('GET', '/api/reports/hidden', async ({ env }) =>
  json((await all(env.DB.prepare("SELECT video_id FROM video_reports WHERE status='hidden'"))).map((r) => r.video_id)));
route('GET', '/api/admin/reports', async ({ env, u }) => {
  needAdmin(u);
  return json(await all(env.DB.prepare('SELECT r.*, COALESCE(x.display_name,x.username) reporter FROM video_reports r ' +
    'LEFT JOIN users x ON x.id=r.user_id ORDER BY r.created_at DESC LIMIT 200')));
});
route('DELETE', '/api/admin/reports/:id', async ({ env, u, p }) => {
  needAdmin(u);
  await env.DB.prepare("UPDATE video_reports SET status='restored', applied_at=NULL WHERE video_id=?").bind(int(p.id, 'id')).run();
  return json({ ok: true });
});

// ---------- Discord: post a video (link + comment) to the member's own channel via its webhook ----------
const WEBHOOK_RE = /^https:\/\/(?:(?:ptb|canary)\.)?discord(?:app)?\.com\/api\/webhooks\/(\d{5,25})\/([\w-]{20,120})$/;
const YT_RE = /^https:\/\/(?:www\.|m\.)?(?:youtube\.com\/(?:watch\?v=|shorts\/|live\/)|youtu\.be\/)([\w-]{11})/;
route('GET', '/api/me/discord', async ({ env, u }) => {
  const r = await env.DB.prepare('SELECT channel_name, updated_at FROM user_discord WHERE user_id=?').bind(u.id).first();
  return json(r ? { set: true, channel_name: r.channel_name, updated_at: r.updated_at } : { set: false });
});
route('PUT', '/api/me/discord', async ({ env, u, body }) => {
  const url = str(body, 'url', 300, { required: true, label: 'Webhook URL' }).split('?')[0];
  if (!WEBHOOK_RE.test(url)) throw bad('Discord の Webhook URL（https://discord.com/api/webhooks/… ）を貼ってください');
  const r = await fetch(url);                       // GET with the token returns the webhook (and its channel id)
  if (!r.ok) throw bad('この Webhook URL は使えません（削除されたか、URL が途中で切れています）');
  const w = await r.json().catch(() => ({}));
  const name = String(w.name || '').slice(0, 80);
  await env.DB.prepare("INSERT INTO user_discord(user_id, webhook, channel_name, updated_at) VALUES(?,?,?,datetime('now')) " +
    "ON CONFLICT(user_id) DO UPDATE SET webhook=excluded.webhook, channel_name=excluded.channel_name, updated_at=excluded.updated_at")
    .bind(u.id, url, name).run();
  return json({ set: true, channel_name: name });
});
route('DELETE', '/api/me/discord', async ({ env, u }) => {
  await env.DB.prepare('DELETE FROM user_discord WHERE user_id=?').bind(u.id).run();
  return json({ set: false });
});
route('POST', '/api/discord/post', async ({ env, u, body }) => {
  const row = await env.DB.prepare('SELECT * FROM user_discord WHERE user_id=?').bind(u.id).first();
  if (!row) throw bad('先にメニューの「Discord 連携」で自分のチャンネルを登録してください');
  const m = YT_RE.exec(str(body, 'url', 500, { required: true }));
  if (!m) throw bad('YouTube の動画だけ投稿できます');
  const t = body.t === undefined || body.t === null || body.t === '' ? 0 : Math.max(0, int(body.t, 't'));
  const comment = str(body, 'comment', 1500);
  const title = str(body, 'title', 300);
  const page = str(body, 'page', 500);
  // flood guard: at most 20 posts per 10 minutes per member
  const recent = row.posted_at && Date.parse(row.posted_at.replace(' ', 'T') + 'Z') > Date.now() - 600e3 ? row.n_recent : 0;
  if (recent >= 20) throw new HttpError(429, '短い時間に投稿しすぎです。少し待ってからもう一度どうぞ');
  const yt = `https://www.youtube.com/watch?v=${m[1]}${t ? `&t=${t}s` : ''}`;
  // same shape members already use in their channels: the link (Discord shows the YouTube card), a blank line, the comment
  const lines = [yt, comment ? '\n' + comment : ''].filter(Boolean);
  let r;
  try {
    r = await fetch(row.webhook + '?wait=true', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ content: lines.join('\n').slice(0, 1990), username: String(u.display_name || u.username).slice(0, 80),
        allowed_mentions: { parse: [] } }),
    });
  } catch { throw new HttpError(502, 'Discord に接続できませんでした。少し待ってからもう一度どうぞ'); }
  if (r.status === 404 || r.status === 401) throw bad('登録した Webhook が使えなくなっています。「Discord 連携」で登録し直してください');
  if (!r.ok) throw new HttpError(502, `Discord に投稿できませんでした（${r.status}）`);
  await env.DB.prepare("UPDATE user_discord SET posted_at=datetime('now'), n_recent=? WHERE user_id=?").bind(recent + 1, u.id).run();
  return json({ ok: true });
});

// one round trip with everything personal the browser needs to render search / home / recommendations
route('GET', '/api/state', async ({ env, u }) => {
  const [fav, hidden, hist, saved, pop, replies, clubNew, myNotes] = await env.DB.batch([
    env.DB.prepare('SELECT video_id, created_at FROM favorites WHERE user_id=?').bind(u.id),
    env.DB.prepare("SELECT video_id FROM rec_feedback WHERE user_id=? AND kind='hide'").bind(u.id),
    env.DB.prepare('SELECT video_id, MAX(t) t, MAX(viewed_at) viewed_at, COUNT(*) n FROM history WHERE user_id=? GROUP BY video_id ORDER BY viewed_at DESC LIMIT 500').bind(u.id),
    env.DB.prepare('SELECT * FROM saved_searches WHERE user_id=? ORDER BY used_at DESC').bind(u.id),
    env.DB.prepare("SELECT video_id, SUM(w) w FROM (SELECT video_id, 2 w FROM favorites WHERE user_id!=? AND created_at > datetime('now','-90 days') " +
      "UNION ALL SELECT video_id, 1 FROM (SELECT DISTINCT user_id, video_id FROM history WHERE user_id!=? AND viewed_at > datetime('now','-60 days')) " +
      'UNION ALL SELECT video_id, 1.5 FROM notes WHERE shared=1 AND user_id!=?) GROUP BY video_id').bind(u.id, u.id, u.id),
    env.DB.prepare("SELECT COUNT(*) n FROM notes r JOIN notes p ON p.id=r.parent_id WHERE p.user_id=? AND r.user_id!=? AND r.created_at > datetime('now','-7 days')").bind(u.id, u.id),
    env.DB.prepare("SELECT COUNT(*) n FROM club_videos WHERE added_at > datetime('now','-7 days')"),
    env.DB.prepare('SELECT video_id, MAX(updated_at) updated_at, COUNT(*) n FROM notes WHERE user_id=? GROUP BY video_id').bind(u.id),
  ]);
  return json({
    favorites: fav.results, hidden: hidden.results.map((r) => r.video_id), history: hist.results, saved: saved.results,
    popular: Object.fromEntries(pop.results.map((r) => [r.video_id, r.w])),
    my_notes: myNotes.results, replies: replies.results[0].n, club_new: clubNew.results[0].n,
  });
});

// favourites / history / feedback
route('GET', '/api/favorites', async ({ env, u }) => json(await all(env.DB.prepare('SELECT video_id, created_at FROM favorites WHERE user_id=? ORDER BY created_at DESC').bind(u.id))));
route('POST', '/api/favorites/:id', async ({ env, u, p }) => {
  await env.DB.prepare('INSERT OR IGNORE INTO favorites(user_id,video_id) VALUES(?,?)').bind(u.id, int(p.id, 'id')).run();
  return json({ ok: true });
});
route('DELETE', '/api/favorites/:id', async ({ env, u, p }) => {
  await env.DB.prepare('DELETE FROM favorites WHERE user_id=? AND video_id=?').bind(u.id, int(p.id, 'id')).run();
  return json({ ok: true });
});
route('POST', '/api/history', async ({ env, u, body }) => {
  const vid = int(body.video_id, 'video_id'), t = Math.max(0, int(body.t, 't', 0));
  const r = await env.DB.prepare("SELECT id FROM history WHERE user_id=? AND video_id=? AND viewed_at > datetime('now','-3 hours') ORDER BY id DESC LIMIT 1").bind(u.id, vid).first();
  if (r) await env.DB.prepare("UPDATE history SET t=?, viewed_at=datetime('now') WHERE id=?").bind(t, r.id).run();
  else await env.DB.prepare('INSERT INTO history(user_id,video_id,t) VALUES(?,?,?)').bind(u.id, vid, t).run();
  return json({ ok: true });
});
route('GET', '/api/history', async ({ env, u, url }) => json(await all(env.DB.prepare(
  'SELECT video_id, t, viewed_at FROM history WHERE user_id=? ORDER BY viewed_at DESC LIMIT ?').bind(u.id, Math.min(int(url.searchParams.get('limit'), 'limit', 50), 300)))));
route('POST', '/api/recommend/hide/:id', async ({ env, u, p }) => {
  await env.DB.prepare("INSERT OR REPLACE INTO rec_feedback(user_id,video_id,kind) VALUES(?,?,'hide')").bind(u.id, int(p.id, 'id')).run();
  return json({ ok: true });
});
route('DELETE', '/api/recommend/hide/:id', async ({ env, u, p }) => {
  await env.DB.prepare('DELETE FROM rec_feedback WHERE user_id=? AND video_id=?').bind(u.id, int(p.id, 'id')).run();
  return json({ ok: true });
});

// saved searches (new-video counts are computed in the browser against the catalog)
const cleanQuery = (q) => {
  const sp = new URLSearchParams(String(q || '').replace(/^\?/, ''));
  const out = new URLSearchParams();
  let n = 0;
  for (const [k, v] of sp) if (/^[a-z_]{1,20}$/.test(k) && !['page', 'per', 'open'].includes(k) && v && n++ < 40) out.append(k, v);
  return out.toString().slice(0, 2000);
};
route('GET', '/api/saved', async ({ env, u }) => json(await all(env.DB.prepare('SELECT * FROM saved_searches WHERE user_id=? ORDER BY used_at DESC').bind(u.id))));
route('POST', '/api/saved', async ({ env, u, body }) => {
  const name = str(body, 'name', 60, { required: true, label: '名前' });
  const q = cleanQuery(body.query);
  if (!q) throw bad('保存する条件がありません');
  const n = await env.DB.prepare('SELECT COUNT(*) n FROM saved_searches WHERE user_id=?').bind(u.id).first('n');
  if (n >= 50) throw bad('保存できる条件は50件までです');
  const r = await env.DB.prepare('INSERT INTO saved_searches(user_id,name,query,seen_max_id) VALUES(?,?,?,?)').bind(u.id, name, q, int(body.max_id, 'max_id', 0)).run();
  return json({ id: r.meta.last_row_id, query: q });
});
route('POST', '/api/saved/:id/seen', async ({ env, u, p, body }) => {
  await env.DB.prepare("UPDATE saved_searches SET seen_max_id=MAX(seen_max_id, ?), used_at=datetime('now') WHERE id=? AND user_id=?").bind(int(body.max_id, 'max_id', 0), int(p.id, 'id'), u.id).run();
  return json({ ok: true });
});
route('PATCH', '/api/saved/:id', async ({ env, u, p, body }) => {
  await env.DB.prepare('UPDATE saved_searches SET name=? WHERE id=? AND user_id=?').bind(str(body, 'name', 60, { required: true, label: '名前' }), int(p.id, 'id'), u.id).run();
  return json({ ok: true });
});
route('DELETE', '/api/saved/:id', async ({ env, u, p }) => {
  await env.DB.prepare('DELETE FROM saved_searches WHERE id=? AND user_id=?').bind(int(p.id, 'id'), u.id).run();
  return json({ ok: true });
});

// notes
const NOTE_COLS = 'n.*, COALESCE(u.display_name,u.username) author';
async function videoNotes(env, vid, uid) {
  const top = await all(env.DB.prepare(`SELECT ${NOTE_COLS} FROM notes n JOIN users u ON u.id=n.user_id WHERE n.video_id=? AND n.parent_id IS NULL AND (n.user_id=? OR n.shared=1) ORDER BY n.t, n.id`).bind(vid, uid));
  const reps = await all(env.DB.prepare(`SELECT ${NOTE_COLS} FROM notes n JOIN users u ON u.id=n.user_id WHERE n.video_id=? AND n.parent_id IS NOT NULL AND (n.user_id=? OR n.shared=1) ORDER BY n.id`).bind(vid, uid));
  const by = new Map();
  for (const r of reps) { if (!by.has(r.parent_id)) by.set(r.parent_id, []); by.get(r.parent_id).push(r); }
  const out = [];
  for (const n of top) { out.push(n); out.push(...(by.get(n.id) || [])); }
  return out;
}
route('GET', '/api/notes', async ({ env, u, url }) => json(await videoNotes(env, int(url.searchParams.get('video_id'), 'video_id'), u.id)));
route('GET', '/api/notes/mine', async ({ env, u }) => json(await all(env.DB.prepare(
  `SELECT ${NOTE_COLS}, (SELECT COUNT(*) FROM notes r WHERE r.parent_id=n.id AND r.user_id!=n.user_id) n_replies FROM notes n JOIN users u ON u.id=n.user_id WHERE n.user_id=? ORDER BY n.updated_at DESC, n.id DESC`).bind(u.id))));
route('GET', '/api/notes/replies', async ({ env, u }) => json(await all(env.DB.prepare(
  'SELECT r.*, COALESCE(a.display_name,a.username) author, p.body parent_body FROM notes r JOIN notes p ON p.id=r.parent_id JOIN users a ON a.id=r.user_id ' +
  'WHERE p.user_id=? AND r.user_id!=? AND r.shared=1 ORDER BY r.created_at DESC, r.id DESC LIMIT 300').bind(u.id, u.id))));
route('POST', '/api/notes', async ({ env, u, body }) => {
  const text = noteBody(body);
  let id;
  if (body.parent_id !== undefined && body.parent_id !== null && body.parent_id !== '') {
    let p = await env.DB.prepare('SELECT * FROM notes WHERE id=?').bind(int(body.parent_id, 'parent_id')).first();
    if (p?.parent_id) p = await env.DB.prepare('SELECT * FROM notes WHERE id=?').bind(p.parent_id).first();
    if (!p || !(p.shared || p.user_id === u.id)) throw new HttpError(404, '返信先のメモが見つかりません');
    id = (await env.DB.prepare('INSERT INTO notes(user_id,video_id,t,body,shared,parent_id,video_title) VALUES(?,?,?,?,?,?,?)')
      .bind(u.id, p.video_id, p.t, text, p.shared, p.id, p.video_title).run()).meta.last_row_id;
  } else {
    const vid = int(body.video_id, 'video_id');
    id = (await env.DB.prepare('INSERT INTO notes(user_id,video_id,t,body,shared,video_title) VALUES(?,?,?,?,?,?)')
      .bind(u.id, vid, noteT(body.t), text, body.shared ? 1 : 0, str(body, 'video_title', 300)).run()).meta.last_row_id;
  }
  return json(await env.DB.prepare('SELECT * FROM notes WHERE id=?').bind(id).first());
});
async function ownNote(env, id, u) {
  const n = await env.DB.prepare('SELECT * FROM notes WHERE id=?').bind(id).first();
  if (!n || (n.user_id !== u.id && u.role !== 'admin')) throw new HttpError(404, 'メモが見つかりません');
  return n;
}
route('PUT', '/api/notes/:id', async ({ env, u, p, body }) => {
  const id = int(p.id, 'id'), n = await ownNote(env, id, u);
  const text = noteBody(body, n.body);
  if (n.parent_id) await env.DB.prepare("UPDATE notes SET body=?, updated_at=datetime('now') WHERE id=?").bind(text, id).run();
  else {
    const shared = (body.shared ?? n.shared) ? 1 : 0;
    const t = noteT(body.t === undefined ? n.t : body.t, n.t);
    await env.DB.batch([
      env.DB.prepare("UPDATE notes SET body=?, t=?, shared=?, updated_at=datetime('now') WHERE id=?").bind(text, t, shared, id),
      env.DB.prepare('UPDATE notes SET t=?, shared=? WHERE parent_id=?').bind(t, shared, id),
    ]);
  }
  return json({ ok: true });
});
route('DELETE', '/api/notes/:id', async ({ env, u, p }) => {
  const id = int(p.id, 'id');
  await ownNote(env, id, u);
  await env.DB.batch([env.DB.prepare('DELETE FROM notes WHERE parent_id=?').bind(id), env.DB.prepare('DELETE FROM notes WHERE id=?').bind(id)]);
  return json({ ok: true });
});

// playlists (items carry only video ids; the browser fills in cards from the catalog)
route('GET', '/api/playlists', async ({ env, u }) => {
  const out = await all(env.DB.prepare('SELECT p.*, COALESCE(u.display_name,u.username) owner, p.user_id=? mine, (SELECT COUNT(*) FROM playlist_items i WHERE i.playlist_id=p.id) n_items ' +
    'FROM playlists p JOIN users u ON u.id=p.user_id WHERE p.user_id=? OR p.shared=1 ORDER BY mine DESC, p.created_at DESC, p.id DESC').bind(u.id, u.id));
  for (const p of out) p.mine = !!p.mine;
  return json(out);
});
route('POST', '/api/playlists', async ({ env, u, body }) => {
  const r = await env.DB.prepare('INSERT INTO playlists(user_id,name,description,shared) VALUES(?,?,?,?)')
    .bind(u.id, String(body.name || '無題').slice(0, 200), body.description ?? null, body.shared ? 1 : 0).run();
  return json(await env.DB.prepare('SELECT * FROM playlists WHERE id=?').bind(r.meta.last_row_id).first());
});
async function pl(env, id, u, write = false) {
  const p = await env.DB.prepare('SELECT * FROM playlists WHERE id=?').bind(id).first();
  if (!p || (p.user_id !== u.id && !(p.shared && !write) && u.role !== 'admin')) throw new HttpError(404, 'プレイリストが見つかりません');
  return p;
}
const plItems = (env, id) => all(env.DB.prepare('SELECT id, video_id, t, comment, position, snap FROM playlist_items WHERE playlist_id=? ORDER BY position, id').bind(id));
route('GET', '/api/playlists/:id', async ({ env, u, p }) => {
  const pp = await pl(env, int(p.id, 'id'), u);
  return json({ playlist: { ...pp, mine: pp.user_id === u.id }, items: await plItems(env, pp.id) });
});
route('PUT', '/api/playlists/:id', async ({ env, u, p, body }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  const shared = (body.shared ?? pp.shared) ? 1 : 0;
  await env.DB.prepare('UPDATE playlists SET name=?, description=?, shared=?, share_token=CASE WHEN ? THEN share_token ELSE NULL END WHERE id=?')
    .bind(String(body.name || pp.name).slice(0, 200), body.description === undefined ? pp.description : body.description, shared, shared, pp.id).run();
  return json({ ok: true });
});
route('DELETE', '/api/playlists/:id', async ({ env, u, p }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  await env.DB.batch([env.DB.prepare('DELETE FROM playlist_items WHERE playlist_id=?').bind(pp.id), env.DB.prepare('DELETE FROM playlists WHERE id=?').bind(pp.id)]);
  return json({ ok: true });
});
route('POST', '/api/playlists/:id/items', async ({ env, u, p, body }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  const pos = await env.DB.prepare('SELECT COALESCE(MAX(position),0)+1 n FROM playlist_items WHERE playlist_id=?').bind(pp.id).first('n');
  const snap = body.snap && typeof body.snap === 'object' ? JSON.stringify(body.snap).slice(0, 2000) : null;
  await env.DB.prepare('INSERT INTO playlist_items(playlist_id,video_id,t,comment,position,snap) VALUES(?,?,?,?,?,?)')
    .bind(pp.id, int(body.video_id, 'video_id'), body.t ?? null, body.comment ?? null, pos, snap).run();
  return json({ ok: true });
});
route('DELETE', '/api/playlists/:id/items/:iid', async ({ env, u, p }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  await env.DB.prepare('DELETE FROM playlist_items WHERE id=? AND playlist_id=?').bind(int(p.iid, 'iid'), pp.id).run();
  return json({ ok: true });
});
route('POST', '/api/playlists/:id/share', async ({ env, u, p, body, url }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  if (body.revoke) { await env.DB.prepare('UPDATE playlists SET share_token=NULL WHERE id=?').bind(pp.id).run(); return json({ token: null, url: null }); }
  const tok = pp.share_token && pp.shared && !body.rotate ? pp.share_token : randomToken();
  await env.DB.prepare('UPDATE playlists SET share_token=?, shared=1 WHERE id=?').bind(tok, pp.id).run();
  return json({ token: tok, url: `${url.origin}/#/share/${tok}` });
});
route('DELETE', '/api/playlists/:id/share', async ({ env, u, p }) => {
  const pp = await pl(env, int(p.id, 'id'), u, true);
  await env.DB.prepare('UPDATE playlists SET share_token=NULL WHERE id=?').bind(pp.id).run();
  return json({ ok: true });
});
route('GET', '/api/share/:token', async ({ env, p }) => {
  const pp = p.token.length >= 16 ? await env.DB.prepare('SELECT id, name, description, created_at FROM playlists WHERE share_token=? AND shared=1').bind(p.token).first() : null;
  if (!pp) throw new HttpError(404, '共有リンクが見つかりません');
  const items = [];
  for (const it of await plItems(env, pp.id)) {
    if (it.video_id >= CLUB_BASE) continue;   // never expose club (practice) videos through a public link
    let v = null;
    try { v = JSON.parse(it.snap || 'null'); } catch { /* ignore */ }
    if (v) items.push({ id: it.id, t: it.t, comment: it.comment, position: it.position, video: { ...v, id: it.video_id } });
  }
  return json({ playlist: pp, items });
}, { auth: false });

// club videos from a Google Drive folder: members drop phone videos into it, the site lists them (platform 'drive').
// The folder is link-shared (view only); the API key is restricted to the Drive API and to this site's address.
const DRIVE_REFERER = 'https://epee-lab.utokyofencing.workers.dev/';
const DRIVE_FIELDS = 'nextPageToken,files(id,name,mimeType,createdTime,size,videoMediaMetadata(durationMillis))';
async function driveList(env, folder) {
  const out = [];
  let page = '';
  do {
    const q = encodeURIComponent(`'${folder}' in parents and trashed=false`);
    const r = await fetch(`https://www.googleapis.com/drive/v3/files?q=${q}&pageSize=1000&fields=${encodeURIComponent(DRIVE_FIELDS)}` +
      `&key=${env.DRIVE_API_KEY}${page ? '&pageToken=' + encodeURIComponent(page) : ''}`, { headers: { referer: DRIVE_REFERER } });
    if (!r.ok) throw new Error(`Drive ${r.status}`);
    const j = await r.json();
    out.push(...(j.files || []));
    page = j.nextPageToken;
  } while (page);
  return out;
}
const jst = (iso) => new Date(new Date(iso).getTime() + 9 * 3600e3).toISOString();   // "2026-12-14T18:05:..."
function driveTitle(name, created, folder) {
  const base = name.replace(/\.[A-Za-z0-9]{2,4}$/, '');
  // camera names (IMG_1234, VID_2026…, 2026-12-14 18.05.31) say nothing: use the date the video was added
  const plain = /^(IMG|VID|MOV|PXL|DSC|GOPR|GX|DJI|RPReplay|Screen ?Recording|画面収録)[_ -]?[\d_ -]*$|^[\d_. :-]+$/i.test(base);
  const t = jst(created);
  const when = `${Number(t.slice(5, 7))}/${Number(t.slice(8, 10))} ${t.slice(11, 16)}`;
  return ((folder ? folder + ' ' : '') + (plain ? `部内動画 ${when}` : base)).slice(0, 200);
}
async function syncDrive(env, force = false) {
  if (!env.DRIVE_API_KEY || !env.DRIVE_FOLDER_ID) return;
  const last = Number(await env.DB.prepare("SELECT v FROM app_state WHERE k='drive_sync'").first('v')) || 0;
  if (!force && Date.now() - last < 120000) return;
  await env.DB.prepare("INSERT INTO app_state(k,v) VALUES('drive_sync',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v").bind(String(Date.now())).run();
  const top = await driveList(env, env.DRIVE_FOLDER_ID);
  const files = top.map((f) => ({ ...f, folder: '' }));
  for (const d of top.filter((f) => f.mimeType === 'application/vnd.google-apps.folder').slice(0, 30)) {   // one level of sub-folders (e.g. per day)
    for (const f of await driveList(env, d.id)) files.push({ ...f, folder: d.name });
  }
  const vids = files.filter((f) => (f.mimeType || '').startsWith('video/'));
  const have = new Map((await all(env.DB.prepare("SELECT id, platform_id, status, duration_s FROM club_videos WHERE platform='drive'"))).map((r) => [r.platform_id, r]));
  const stmts = [];
  const seen = new Set();
  for (const f of vids) {
    seen.add(f.id);
    const dur = f.videoMediaMetadata?.durationMillis ? Math.round(Number(f.videoMediaMetadata.durationMillis) / 1000) : null;
    const h = have.get(f.id);
    if (!h) {
      stmts.push(env.DB.prepare("INSERT INTO club_videos(platform,platform_id,url,title,channel_title,duration_s,played_on) VALUES('drive',?,?,?,?,?,?)")
        .bind(f.id, `https://drive.google.com/file/d/${f.id}/view`, driveTitle(f.name || '', f.createdTime, f.folder), 'Google ドライブ', dur, jst(f.createdTime).slice(0, 10)));
    } else if (h.status === 'gone' || (dur && !h.duration_s)) {
      stmts.push(env.DB.prepare("UPDATE club_videos SET status=CASE WHEN status='gone' THEN 'ok' ELSE status END, duration_s=COALESCE(duration_s, ?) WHERE id=?").bind(dur, h.id));
    }
  }
  for (const [pid, h] of have) if (!seen.has(pid) && h.status === 'ok') stmts.push(env.DB.prepare("UPDATE club_videos SET status='gone' WHERE id=?").bind(h.id));
  if (stmts.length) await env.DB.batch(stmts);
}

// club videos (部内動画): YouTube links registered by members
const CLUB_COLS = "v.*, 'club' kind, COALESCE(a.display_name, a.username) added_by_name, " +
  '(SELECT COUNT(*) FROM notes n WHERE n.video_id=v.id AND n.shared=1) n_notes, (SELECT MAX(n.created_at) FROM notes n WHERE n.video_id=v.id AND n.shared=1) last_note_at';
async function clubRows(env, u, where = '', args = []) {
  const out = await all(env.DB.prepare(`SELECT ${CLUB_COLS} FROM club_videos v LEFT JOIN users a ON a.id=v.added_by WHERE v.status NOT IN ('gone','hidden') ${where} ` +
    'ORDER BY COALESCE(v.played_on, substr(v.added_at,1,10)) DESC, v.id DESC LIMIT 500').bind(...args));
  for (const r of out) {
    const drive = r.platform === 'drive';
    r.can_edit = u.role === 'admin' || r.added_by === u.id || drive;   // anyone may name / annotate a video from the folder
    r.can_delete = u.role === 'admin' || (!drive && r.added_by === u.id);
    if (drive) {
      r.added_by_name = 'ドライブ';
      r.stream = env.DRIVE_API_KEY ? `https://www.googleapis.com/drive/v3/files/${r.platform_id}?alt=media&key=${env.DRIVE_API_KEY}` : null;
    }
  }
  return out;
}
async function clubOwn(env, id, u, del = false) {
  const v = await env.DB.prepare('SELECT * FROM club_videos WHERE id=?').bind(id).first();
  if (!v) throw new HttpError(404, '部内動画が見つかりません');
  if (u.role !== 'admin' && v.added_by !== u.id && (del || v.platform !== 'drive')) throw new HttpError(403, '追加した本人か管理者だけが変更できます');
  return v;
}
route('GET', '/api/club/videos', async ({ env, u, url }) => {
  try { await syncDrive(env, url.searchParams.get('sync') === '1'); } catch (e) { console.error('drive sync', e); }
  const rows = await clubRows(env, u);
  return json(rows);
});
route('GET', '/api/club/drive', async ({ env }) => json({ folder: env.DRIVE_FOLDER_ID ? `https://drive.google.com/drive/folders/${env.DRIVE_FOLDER_ID}` : null }));
route('GET', '/api/club/videos/:id', async ({ env, u, p }) => {
  const r = (await clubRows(env, u, 'AND v.id=?', [int(p.id, 'id')]))[0];
  if (!r) throw new HttpError(404, '部内動画が見つかりません');
  return json(r);
});
route('POST', '/api/club/videos', async ({ env, u, body }) => {
  const url = str(body, 'url', 500, { required: true, label: 'YouTube の URL' });
  const id = ytId(url);
  if (!id) throw bad('YouTube の動画 URL を入力してください');
  const title = str(body, 'title', 200), memo = str(body, 'memo', 5000), played = playedOn(body.played_on);
  const recent = await env.DB.prepare("SELECT COUNT(*) n FROM club_videos WHERE added_by=? AND added_at > datetime('now','-1 hour')").bind(u.id).first('n');
  if (recent >= 30 && u.role !== 'admin') throw new HttpError(429, '短時間に追加しすぎです。しばらくしてからもう一度試してください');
  const dup = await env.DB.prepare('SELECT id FROM club_videos WHERE platform_id=?').bind(id).first();
  if (dup) return json({ detail: 'この動画はすでに部内動画に登録されています', video_id: dup.id }, 409);
  let oe = null;
  const r = await fetch(`https://www.youtube.com/oembed?format=json&url=${encodeURIComponent('https://www.youtube.com/watch?v=' + id)}`);
  if (r.ok) oe = await r.json();
  else if (r.status === 404 || r.status === 400) throw bad('動画が見つかりません（URL を確認してください）');
  else if (r.status === 401 || r.status === 403) throw bad('この動画は埋め込みが許可されていないか非公開です。YouTube で「限定公開」にして、埋め込みを許可してください');
  const res = await env.DB.prepare('INSERT INTO club_videos(platform_id,url,title,description,channel_title,played_on,added_by) VALUES(?,?,?,?,?,?,?)')
    .bind(id, `https://www.youtube.com/watch?v=${id}`, title || oe?.title || '部内動画', memo || null, oe?.author_name || null, played, u.id).run();
  return json((await clubRows(env, u, 'AND v.id=?', [res.meta.last_row_id]))[0]);
});
route('PATCH', '/api/club/videos/:id', async ({ env, u, p, body }) => {
  const id = int(p.id, 'id');
  await clubOwn(env, id, u);
  const sets = [], args = [];
  if ('title' in body) { sets.push('title=?'); args.push(str(body, 'title', 200, { required: true, label: 'タイトル' })); }
  if ('played_on' in body) { sets.push('played_on=?'); args.push(playedOn(body.played_on)); }
  if ('memo' in body) { sets.push('description=?'); args.push(str(body, 'memo', 5000) || null); }
  if (sets.length) await env.DB.prepare(`UPDATE club_videos SET ${sets.join(',')} WHERE id=?`).bind(...args, id).run();
  return json((await clubRows(env, u, 'AND v.id=?', [id]))[0]);
});
route('DELETE', '/api/club/videos/:id', async ({ env, u, p }) => {
  const id = int(p.id, 'id');
  const v = await clubOwn(env, id, u, true);
  if (v.platform === 'drive') {   // the file stays in the folder: hide it here so the next sync does not bring it back
    await env.DB.prepare("UPDATE club_videos SET status='hidden' WHERE id=?").bind(id).run();
    return json({ ok: true });
  }
  await env.DB.batch(['notes', 'favorites', 'history', 'playlist_items', 'rec_feedback'].map((t) => env.DB.prepare(`DELETE FROM ${t} WHERE video_id=?`).bind(id))
    .concat([env.DB.prepare('DELETE FROM club_videos WHERE id=?').bind(id)]));
  return json({ ok: true });
});

// admin
route('GET', '/api/admin/users', async ({ env, u }) => { needAdmin(u); return json(await all(env.DB.prepare('SELECT id, username, display_name, role, created_at FROM users ORDER BY id'))); });
route('POST', '/api/admin/users', async ({ env, u, body }) => {
  needAdmin(u);
  const username = str(body, 'username', 32);
  if (!USERNAME_RE.test(username)) throw bad('ユーザー名は半角英数字と _ . - の3〜32文字にしてください');
  try {
    await env.DB.prepare('INSERT INTO users(username,display_name,pw_hash,role) VALUES(?,?,?,?)')
      .bind(username, str(body, 'display_name', 40) || username, await hashPw(password(body)), body.role === 'admin' ? 'admin' : 'member').run();
  } catch { throw bad('そのユーザー名は使われています'); }
  return json({ ok: true });
});
route('DELETE', '/api/admin/users/:id', async ({ env, u, p }) => {
  needAdmin(u);
  const id = int(p.id, 'id');
  if (id === u.id) throw bad('自分自身は削除できません');
  await env.DB.batch(['favorites', 'history', 'saved_searches', 'rec_feedback'].map((t) => env.DB.prepare(`DELETE FROM ${t} WHERE user_id=?`).bind(id)).concat([
    env.DB.prepare('DELETE FROM notes WHERE parent_id IN (SELECT id FROM notes WHERE user_id=?)').bind(id),
    env.DB.prepare('DELETE FROM notes WHERE user_id=?').bind(id),
    env.DB.prepare('DELETE FROM playlist_items WHERE playlist_id IN (SELECT id FROM playlists WHERE user_id=?)').bind(id),
    env.DB.prepare('DELETE FROM playlists WHERE user_id=?').bind(id),
    env.DB.prepare('UPDATE club_videos SET added_by=NULL WHERE added_by=?').bind(id),
    env.DB.prepare('DELETE FROM users WHERE id=?').bind(id),
  ]));
  return json({ ok: true });
});
route('GET', '/api/admin/invites', async ({ env, u }) => {
  needAdmin(u);
  return json(await all(env.DB.prepare(`SELECT i.code, i.created_at, i.expires_at, i.max_uses, i.uses, i.revoked, ${INVITE_STATE} state, ` +
    'COALESCE(c.display_name, c.username) created_by_name FROM invites i LEFT JOIN users c ON c.id=i.created_by ORDER BY i.created_at DESC LIMIT 200')));
});
route('POST', '/api/admin/invites', async ({ env, u, body }) => {
  needAdmin(u);
  const days = int(body.days, 'days', 14), maxUses = int(body.max_uses, 'max_uses', 30);
  if (days < 1 || days > 365) throw bad('有効期間は 1〜365 日で指定してください');
  if (maxUses < 1 || maxUses > 1000) throw bad('使用回数は 1〜1000 で指定してください');
  const code = randomCode(10);
  await env.DB.prepare("INSERT INTO invites(code,created_by,expires_at,max_uses) VALUES(?,?,datetime('now',?),?)").bind(code, u.id, `+${days} days`, maxUses).run();
  return json(await env.DB.prepare(`SELECT code, created_at, expires_at, max_uses, uses, revoked, ${INVITE_STATE} state FROM invites WHERE code=?`).bind(code).first());
});
route('DELETE', '/api/admin/invites/:code', async ({ env, u, p }) => {
  needAdmin(u);
  const r = await env.DB.prepare('UPDATE invites SET revoked=1 WHERE code=?').bind(decodeURIComponent(p.code)).run();
  if (r.meta.changes !== 1) throw new HttpError(404, '招待コードが見つかりません');
  return json({ ok: true });
});
// how members use the site: activity per member, and one member's recent viewing (private notes stay private: counts only)
route('GET', '/api/admin/usage', async ({ env, u }) => {
  needAdmin(u);
  return json(await all(env.DB.prepare(`SELECT u.id, u.username, u.display_name, u.role, u.created_at, s.last_seen,
      (SELECT COUNT(*) FROM user_days d WHERE d.user_id=u.id AND d.day >= date('now','+9 hours','-6 days')) days_7,
      (SELECT COUNT(*) FROM user_days d WHERE d.user_id=u.id AND d.day >= date('now','+9 hours','-29 days')) days_30,
      (SELECT COUNT(*) FROM history h WHERE h.user_id=u.id AND h.viewed_at >= datetime('now','-7 days')) views_7,
      (SELECT COUNT(*) FROM history h WHERE h.user_id=u.id AND h.viewed_at >= datetime('now','-30 days')) views_30,
      (SELECT COALESCE(SUM(h.t),0) FROM history h WHERE h.user_id=u.id AND h.viewed_at >= datetime('now','-30 days')) secs_30,
      (SELECT COUNT(*) FROM history h WHERE h.user_id=u.id) views_all,
      (SELECT COUNT(*) FROM notes n WHERE n.user_id=u.id) notes,
      (SELECT COUNT(*) FROM notes n WHERE n.user_id=u.id AND n.created_at >= datetime('now','-30 days')) notes_30,
      (SELECT COUNT(*) FROM favorites f WHERE f.user_id=u.id) favorites,
      (SELECT COUNT(*) FROM playlists p WHERE p.user_id=u.id) playlists
    FROM users u LEFT JOIN user_seen s ON s.user_id=u.id ORDER BY COALESCE(s.last_seen, '') DESC, u.id`)));
});
route('GET', '/api/admin/usage/:id', async ({ env, u, p }) => {
  needAdmin(u);
  const uid = int(p.id, 'id');
  const who = await env.DB.prepare('SELECT id, username, display_name, role, created_at FROM users WHERE id=?').bind(uid).first();
  if (!who) throw new HttpError(404, 'ユーザーが見つかりません');
  const [hist, notes, days] = await env.DB.batch([
    env.DB.prepare('SELECT video_id, t, viewed_at FROM history WHERE user_id=? ORDER BY viewed_at DESC LIMIT 200').bind(uid),
    env.DB.prepare('SELECT id, video_id, t, video_title, shared, parent_id, created_at, CASE WHEN shared=1 THEN body END body FROM notes WHERE user_id=? ORDER BY id DESC LIMIT 100').bind(uid),
    env.DB.prepare("SELECT day FROM user_days WHERE user_id=? AND day >= date('now','+9 hours','-29 days') ORDER BY day").bind(uid),
  ]);
  return json({ user: who, history: hist.results, notes: notes.results, days: days.results.map((r) => r.day) });
});
route('GET', '/api/admin/stats', async ({ env, u }) => {
  needAdmin(u);
  const [users, notes, club, edits] = await env.DB.batch([
    env.DB.prepare('SELECT COUNT(*) n FROM users'), env.DB.prepare('SELECT COUNT(*) n FROM notes'),
    env.DB.prepare('SELECT COUNT(*) n FROM club_videos'),
    env.DB.prepare('SELECT id, op, body, created_at, applied_at, result FROM catalog_edits ORDER BY id DESC LIMIT 50'),
  ]);
  return json({ users: users.results[0].n, notes: notes.results[0].n, club_videos: club.results[0].n, edits: edits.results });
});
// catalog corrections (bouts, traits, touches, tags, video fields): queued here, applied by the daily batch
route('POST', '/api/admin/queue', async ({ env, u, body }) => {
  needAdmin(u);
  const op = str(body, 'op', 200, { required: true });
  if (!/^(POST|PATCH|PUT|DELETE) \/api\/admin\/(videos|bouts|traits|touches|tags)(\/\d+)?$/.test(op)) throw bad('op が不正です');
  const r = await env.DB.prepare('INSERT INTO catalog_edits(user_id,op,body) VALUES(?,?,?)').bind(u.id, op, JSON.stringify(body.body ?? {}).slice(0, 20000)).run();
  return json({ ok: true, id: r.meta.last_row_id, queued: true });
});

// ---------- entry ----------
export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    try {
      if (url.pathname.startsWith('/data/')) {
        // the catalog is for members only; a valid signature is enough (no DB read per file)
        if (!(await readToken(env, req))) return json({ detail: 'ログインしてください' }, 401);
        const r = await env.ASSETS.fetch(req);
        const h = new Headers(r.headers);
        h.set('cache-control', 'private, no-cache');   // always revalidate: the catalog is rebuilt several times a day
        return new Response(r.body, { status: r.status, headers: h });
      }
      if (url.pathname === '/healthz') return json({ ok: true });
      if (!url.pathname.startsWith('/api/')) return env.ASSETS.fetch(req);
      if (req.method !== 'GET' && req.method !== 'HEAD') {
        // CSRF: state-changing requests must come from our own pages
        const origin = req.headers.get('origin');
        if (origin && origin !== url.origin) throw new HttpError(403, 'origin が不正です');
      }
      for (const r of routes) {
        if (r.method !== req.method) continue;
        const m = url.pathname.match(r.re);
        if (!m) continue;
        const p = Object.fromEntries(r.keys.map((k, i) => [k, decodeURIComponent(m[i + 1])]));
        const body = await readBody(req);
        const u = r.auth ? await currentUser(env, req) : null;
        return await r.fn({ env, req, url, p, body, u });
      }
      return json({ detail: '見つかりません' }, 404);
    } catch (e) {
      if (e instanceof HttpError) return json({ detail: e.detail }, e.status);
      console.error(e);
      return json({ detail: 'サーバーでエラーが発生しました' }, 500);
    }
  },
};
