// Entry: hash router, app shell, login, global delegated actions.
import { html, setHTML, toast, errToast, openSheet, formSheet } from './js/util.js';
import { api, state, loadVocab, isAdmin, sourceLabel } from './js/api.js';
import { errorHtml } from './js/components.js';
import { seek as playerSeek } from './js/player.js';
import { searchView } from './js/search.js';
import { videoView } from './js/video.js';
import { fencerView } from './js/fencer.js';
import { favoritesView, historyView, notesView } from './js/personal.js';
import { playlistsView, playlistView, shareView } from './js/playlists.js';
import { adminView, adminUsageView } from './js/admin.js';
import { clubView } from './js/club.js';
import { homeView } from './js/home.js';
import { discordSettingsSheet } from './js/discord.js';

const TITLE = 'Épée Lab';

const ROUTES = [
  { re: /^\/home$/, view: homeView, tab: 'home', title: 'ホーム' },
  { re: /^\/search$/, view: searchView, tab: 'search', title: '検索' },
  { re: /^\/video\/([^/]+)$/, keys: ['id'], view: videoView, tab: 'search', title: '動画' },
  { re: /^\/fencer\/([^/]+)$/, keys: ['id'], view: fencerView, tab: 'search', title: '選手' },
  { re: /^\/favorites$/, view: favoritesView, tab: 'favorites', title: 'お気に入り' },
  { re: /^\/club$/, view: clubView, tab: 'club', title: '部内動画' },
  { re: /^\/history$/, view: historyView, tab: '', title: '履歴' },
  { re: /^\/playlists$/, view: playlistsView, tab: 'playlists', title: 'プレイリスト' },
  { re: /^\/playlist\/([^/]+)$/, keys: ['id'], view: playlistView, tab: 'playlists', title: 'プレイリスト' },
  { re: /^\/notes$/, view: notesView, tab: 'notes', title: 'メモ' },
  { re: /^\/admin$/, view: adminView, tab: '', title: '管理' },
  { re: /^\/admin\/usage\/(\d+)$/, keys: ['id'], view: adminUsageView, tab: '', title: '利用状況' },
  { re: /^\/share\/([^/]+)$/, keys: ['token'], view: shareView, tab: '', title: '共有', public: true },
  { re: /^\/login$/, view: loginView, tab: '', title: 'ログイン', public: true },
  { re: /^\/register$/, view: registerView, tab: '', title: '新規登録', public: true },
];

function parseHash() {
  const h = location.hash.replace(/^#/, '') || '/home';
  const i = h.indexOf('?');
  const path = i >= 0 ? h.slice(0, i) : h;
  return { path: path || '/home', query: new URLSearchParams(i >= 0 ? h.slice(i + 1) : ''), full: h };
}

let ctx = null;
let routeSeq = 0;
const viewEl = () => document.getElementById('view');

function leave() {
  document.querySelectorAll('dialog.sheet[open]').forEach((d) => d.close());
  if (!ctx) return;
  ctx.alive = false;
  for (const fn of ctx.cleanups.splice(0)) { try { fn(); } catch { /* ignore */ } }
  ctx = null;
}

async function route() {
  const my = ++routeSeq;
  const { path, query, full } = parseHash();
  const r = ROUTES.find((x) => x.re.test(path));
  if (!r) { location.replace('#/home'); return; }
  if (!r.public && !state.me) {
    location.replace('#/login?next=' + encodeURIComponent(full));
    return;
  }
  if (state.me && !state.vocab) { try { await loadVocab(); } catch { /* labels fall back to keys */ } }
  if (my !== routeSeq) return;

  leave();
  const m = path.match(r.re);
  const params = {};
  (r.keys || []).forEach((k, i) => { params[k] = decodeURIComponent(m[i + 1]); });

  // fresh element per view so per-view listeners die with it
  const old = viewEl();
  const fresh = old.cloneNode(false); // keeps id="view" and tabindex
  old.replaceWith(fresh);
  ctx = { alive: true, cleanups: [], onCleanup(fn) { this.cleanups.push(fn); }, onSeek: null };
  document.title = `${r.title} - ${TITLE}`;
  updateShell(r);
  window.scrollTo(0, 0);
  try {
    const cleanup = await r.view(fresh, params, query, ctx);
    if (typeof cleanup === 'function') ctx?.onCleanup(cleanup);
  } catch (e) {
    console.error(e);
    if (ctx?.alive) setHTML(fresh, errorHtml(e));
  }
}

function updateShell(r) {
  const showNav = !!state.me && r.view !== loginView && r.view !== registerView;
  document.body.classList.toggle('no-nav', !showNav);
  document.querySelectorAll('.tabbar a').forEach((a) => {
    if (a.dataset.tab === r.tab) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  });
  const mb = document.getElementById('menu-btn');
  if (mb) mb.hidden = !state.me;
}

// ---------- login ----------
function loginView(root, params, query) {
  const next = query.get('next') || '/home';
  setHTML(root, html`<section class="login">
    <div class="login-card">
      <img src="/static/icon.svg" alt="" width="64" height="64">
      <h1>${TITLE}</h1>
      <p class="muted">男子エペ 映像研究</p>
      <form class="form" novalidate>
        <div class="field"><label for="lg-u">ユーザー名</label><input id="lg-u" name="username" autocomplete="username" autocapitalize="none" required></div>
        <div class="field"><label for="lg-p">パスワード</label><input id="lg-p" name="password" type="password" autocomplete="current-password" required></div>
        <p class="error-text" role="alert" hidden></p>
        <button type="submit" class="btn primary block">ログイン</button>
      </form>
      <p class="login-alt"><a href="#/register">招待コードで新規登録</a></p></div></section>`);
  const form = root.querySelector('form');
  const err = root.querySelector('.error-text');
  form.querySelector('input').focus();
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const username = String(fd.get('username') || '').trim();
    const password = String(fd.get('password') || '');
    if (!username || !password) { err.textContent = 'ユーザー名とパスワードを入力してください'; err.hidden = false; return; }
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
      const r = await api('/api/login', { method: 'POST', body: { username, password }, noAuthRedirect: true });
      state.me = r.user;
      state.vocab = null;
      await loadVocab().catch(() => {});
      const dest = next.startsWith('/') && !next.startsWith('/login') ? next : '/home';
      location.hash = '#' + dest;
    } catch (ex) {
      err.textContent = ex.status === 401 || ex.status === 400 ? 'ユーザー名またはパスワードが違います' : ex.message;
      err.hidden = false;
    } finally { btn.disabled = false; }
  });
}

// ---------- self sign-up with an invite code ----------
function registerView(root, params, query) {
  if (state.me) { location.replace('#/club'); return; }
  setHTML(root, html`<section class="login">
    <div class="login-card">
      <img src="/static/icon.svg" alt="" width="64" height="64">
      <h1>新規登録</h1>
      <p class="muted">管理者から受け取った招待コードで登録します</p>
      <form class="form" novalidate>
        <div class="field"><label for="rg-c">招待コード</label>
          <input id="rg-c" name="code" value="${query.get('code') || ''}" autocomplete="off" autocapitalize="characters" autocorrect="off" spellcheck="false" required></div>
        <div class="field"><label for="rg-u">ユーザー名（ログインに使います）</label>
          <input id="rg-u" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" minlength="3" maxlength="32" required>
          <p class="hint">半角英数字と _ . - の3〜32文字</p></div>
        <div class="field"><label for="rg-d">表示名（メモなどに表示されます）</label>
          <input id="rg-d" name="display_name" autocomplete="nickname" maxlength="40" placeholder="例: 山田 太郎"></div>
        <div class="field"><label for="rg-p">パスワード</label>
          <input id="rg-p" name="password" type="password" autocomplete="new-password" minlength="8" required>
          <p class="hint">8文字以上</p></div>
        <div class="field"><label for="rg-p2">パスワード（確認）</label>
          <input id="rg-p2" name="password2" type="password" autocomplete="new-password" minlength="8" required></div>
        <p class="error-text" role="alert" hidden></p>
        <button type="submit" class="btn primary block">登録してはじめる</button>
      </form>
      <p class="login-alt"><a href="#/login">ログインはこちら</a></p></div></section>`);
  const form = root.querySelector('form');
  const err = root.querySelector('.error-text');
  const fail = (msg) => { err.textContent = msg; err.hidden = false; };
  (form.code.value ? form.username : form.code).focus();
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(form);
    const body = {
      code: String(fd.get('code') || '').trim(),
      username: String(fd.get('username') || '').trim(),
      display_name: String(fd.get('display_name') || '').trim(),
      password: String(fd.get('password') || ''),
    };
    if (!body.code) return fail('招待コードを入力してください');
    if (!/^[A-Za-z0-9_.-]{3,32}$/.test(body.username)) return fail('ユーザー名は半角英数字と _ . - の3〜32文字にしてください');
    if (body.password.length < 8) return fail('パスワードは8文字以上にしてください');
    if (body.password !== String(fd.get('password2') || '')) return fail('確認用のパスワードが一致しません');
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
      const r = await api('/api/register', { method: 'POST', body, noAuthRedirect: true });
      state.me = r.user;
      state.vocab = null;
      await loadVocab().catch(() => {});
      toast('登録しました');
      location.hash = '#/club';
    } catch (ex) { fail(ex.message); } finally { btn.disabled = false; }
    return undefined;
  });
}

async function logout() {
  try { await api('/api/logout', { method: 'POST', noAuthRedirect: true }); } catch { /* ignore */ }
  state.me = null;
  state.vocab = null;
  location.hash = '#/login';
}

function openMenu() {
  const me = state.me;
  openSheet({
    title: 'メニュー',
    body: html`<p><strong>${me?.display_name || me?.username || ''}</strong>
        <span class="badge${isAdmin() ? ' ok' : ''}">${isAdmin() ? '管理者' : 'メンバー'}</span></p>
      <nav class="menu-list" aria-label="メニュー">
        <a class="btn block" href="#/history" data-sheet-close>視聴履歴</a>
        <button type="button" class="btn block" data-act="profile">表示名を変更</button>
        <button type="button" class="btn block" data-act="password">パスワードを変更</button>
        <button type="button" class="btn block" data-act="discord">Discord 連携</button>
        ${isAdmin() ? html`<a class="btn block" href="#/admin" data-sheet-close>管理</a>` : ''}
        <button type="button" class="btn block" data-act="logout">ログアウト</button>
        <button type="button" class="btn block" data-act="update">最新版に更新 <span class="muted small" id="app-ver"></span></button>
      </nav>`,
    onMount(el, close) {
      el.querySelector('[data-act="logout"]').addEventListener('click', () => { close(); logout(); });
      el.querySelector('[data-act="profile"]').addEventListener('click', () => { close(); profileSheet(); });
      el.querySelector('[data-act="password"]').addEventListener('click', () => { close(); passwordSheet(); });
      el.querySelector('[data-act="discord"]').addEventListener('click', () => { close(); discordSettingsSheet(); });
      el.querySelector('#app-ver').textContent = `（版 ${window.__APP_VER || '?'}）`;
      el.querySelector('[data-act="update"]').addEventListener('click', hardUpdate);
    },
  });
}

function profileSheet() {
  formSheet({
    title: '表示名を変更',
    fields: html`<div class="field"><label for="pf-d">表示名</label>
        <input id="pf-d" name="display_name" value="${state.me?.display_name || state.me?.username || ''}" maxlength="40" autocomplete="nickname" required>
        <p class="hint">メモや部内動画の「追加した人」、Discord に投稿したときの名前に使われます。ユーザー名（@${state.me?.username || ''}）は変わりません。</p></div>`,
    async onSubmit(fd) {
      const display_name = String(fd.get('display_name') || '').trim();
      if (!display_name) throw new Error('表示名を入力してください');
      const r = await api('/api/me', { method: 'PATCH', body: { display_name } });
      state.me = r.user;
      toast('表示名を変更しました');
      window.dispatchEvent(new HashChangeEvent('hashchange')); // re-render the current view with the new name
    },
  });
}

function passwordSheet() {
  formSheet({
    title: 'パスワードを変更',
    submitLabel: '変更',
    fields: html`<div class="field"><label for="pw-c">現在のパスワード</label><input id="pw-c" name="current_password" type="password" autocomplete="current-password" required></div>
      <div class="field"><label for="pw-n">新しいパスワード（8文字以上）</label><input id="pw-n" name="new_password" type="password" autocomplete="new-password" minlength="8" required></div>
      <div class="field"><label for="pw-n2">新しいパスワード（確認）</label><input id="pw-n2" name="new_password2" type="password" autocomplete="new-password" minlength="8" required></div>
      <p class="hint">変更すると、ほかの端末はログアウトされます（この端末はそのまま使えます）。</p>`,
    async onSubmit(fd) {
      const current_password = String(fd.get('current_password') || '');
      const new_password = String(fd.get('new_password') || '');
      if (new_password.length < 8) throw new Error('新しいパスワードは8文字以上にしてください');
      if (new_password !== String(fd.get('new_password2') || '')) throw new Error('確認用のパスワードが一致しません');
      await api('/api/me/password', { method: 'POST', body: { current_password, new_password }, noAuthRedirect: true });
      toast('パスワードを変更しました');
    },
  });
}

// ---------- global delegated actions ----------
document.addEventListener('click', async (e) => {
  const seekBtn = e.target.closest('[data-seek]');
  if (seekBtn) {
    const t = Number(seekBtn.dataset.seek) || 0;
    if (playerSeek(t)) { ctx?.onSeek?.(t); e.preventDefault(); }
    return;
  }
  const b = e.target.closest('[data-act]');
  if (!b) return;
  if (b.dataset.act === 'fav') {
    e.preventDefault();
    const id = b.dataset.id;
    const on = b.getAttribute('aria-pressed') === 'true';
    b.disabled = true;
    try {
      await api(`/api/favorites/${encodeURIComponent(id)}`, { method: on ? 'DELETE' : 'POST' });
      document.querySelectorAll(`[data-act="fav"][data-id="${CSS.escape(id)}"]`).forEach((x) => {
        x.setAttribute('aria-pressed', String(!on));
        x.classList.toggle('on', !on);
        x.textContent = on ? '☆' : '★';
        x.setAttribute('aria-label', on ? 'お気に入りに追加' : 'お気に入りから外す');
      });
      toast(on ? 'お気に入りから外しました' : 'お気に入りに追加しました');
    } catch (err) { errToast(err); } finally { b.disabled = false; }
  } else if (b.dataset.act === 'evidence') {
    e.preventDefault();
    const src = b.dataset.src;
    const conf = b.dataset.conf;
    const ev = b.dataset.ev;
    openSheet({
      title: '情報源',
      body: html`<p><span class="src src-${src} static">${sourceLabel(src)}</span>
          ${conf !== '' && conf != null ? html` 信頼度 <strong>${Math.round(Number(conf) * 100)}%</strong>` : ''}</p>
        <h3>根拠</h3>
        ${ev ? html`<pre class="evidence">${ev}</pre>` : html`<p class="muted">根拠の記録はありません。</p>`}`,
    });
  } else if (b.dataset.act === 'skip') {
    document.getElementById('view')?.focus();
  } else if (b.dataset.act === 'menu') {
    openMenu();
  }
});

async function boot() {
  window.addEventListener('hashchange', route);
  try {
    const r = await api('/api/me', { noAuthRedirect: true });
    state.me = r?.user || null;
  } catch { state.me = null; }
  if (!location.hash || location.hash === '#' || location.hash === '#/') history.replaceState(null, '', '#/home');
  route();
}

boot();

/** Fetch every app file past the browser cache, then reload (home-screen apps on iPhone keep old files). */
async function hardUpdate() {
  const files = ['/', '/static/app.js', '/static/app.css', ...['api', 'util', 'components', 'player', 'video', 'search', 'home', 'club', 'personal',
    'playlists', 'fencer', 'admin', 'discord', 'local'].map((n) => `/static/js/${n}.js`)];
  await Promise.all(files.map((f) => fetch(f, { cache: 'reload' }).catch(() => {})));
  try { for (const k of await caches.keys()) await caches.delete(k); } catch { /* no Cache API */ }
  location.reload();
}

// The app stays open for days on phones (home-screen app): when a new version is deployed, reload once on return
// so the screens never run old code against the new server (e.g. Drive videos opened by the old YouTube-only player).
{
  const probe = () => fetch('/static/version.txt', { cache: 'no-cache' }).then((r) => (r.ok ? r.text() : null)).catch(() => null);
  let tag = null;
  probe().then((t) => { tag = t; window.__APP_VER = (t || '').trim(); });
  document.addEventListener('visibilitychange', async () => {
    if (document.visibilityState !== 'visible' || !tag) return;
    const now = await probe();
    if (now && now !== tag && !document.querySelector('.sheet, dialog[open]')) location.reload();
  });
}
