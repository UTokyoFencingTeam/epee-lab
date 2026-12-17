// fetch wrapper, session state, vocab label lookups.

export const state = { me: null, vocab: null };

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function detailText(d) {
  if (!d) return '';
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((x) => x?.msg || JSON.stringify(x)).join(' / ');
  return JSON.stringify(d);
}

export function isPublicRoute(hash = location.hash) {
  return hash.startsWith('#/share/') || hash.startsWith('#/login') || hash.startsWith('#/register');
}

function on401() {
  state.me = null;
  if (isPublicRoute()) return;
  const cur = location.hash.replace(/^#/, '') || '/search';
  location.hash = '#/login?next=' + encodeURIComponent(cur);
}

/**
 * api(path, {method, body, noAuthRedirect})
 * On 401 redirects to #/login unless noAuthRedirect or on a public route.
 */
export const hooks = { local: null };   // Cloudflare build: js/local.js answers catalog requests in the browser

export async function api(path, opts = {}) {
  if (hooks.local) {
    const r = await hooks.local(path, opts);
    if (r !== undefined) return r;
  }
  return rawApi(path, opts);
}

export async function rawApi(path, { method = 'GET', body, noAuthRedirect = false, keepalive = false } = {}) {
  const opt = { method, credentials: 'same-origin', headers: { Accept: 'application/json' } };
  if (keepalive) opt.keepalive = true;   // still delivered when the page is being closed / the app sent to background
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let res;
  try { res = await fetch(path, opt); }
  catch { throw new ApiError(0, 'ネットワークエラー（サーバーに接続できません）'); }
  if (res.status === 401) {
    if (!noAuthRedirect) on401();
    throw new ApiError(401, 'ログインが必要です');
  }
  let data = null;
  const ct = res.headers.get('content-type') || '';
  if (ct.includes('json')) data = await res.json().catch(() => null);
  if (!res.ok) {
    const msg = detailText(data?.detail) || `エラー (${res.status})`;
    throw new ApiError(res.status, res.status === 403 ? `権限がありません: ${msg}` : msg);
  }
  return data;
}

export async function loadVocab() {
  if (!state.vocab) state.vocab = await api('/api/vocab', { noAuthRedirect: true });
  return state.vocab;
}

export const isAdmin = () => state.me?.role === 'admin';

// ---- label lookups (fall back to the raw key when vocab is unavailable) ----
const V = () => state.vocab || {};
const pick = (m, k) => (k == null || k === '' ? '' : (m && m[k]) || String(k));

export const kindLabel = (k) => pick(V().kinds, k);
export const levelLabel = (k) => pick(V().levels, k);
export const ageLabel = (k) => pick(V().ages, k);
export const countryLabel = (k) => pick(V().countries, k);
export const actionLabel = (k) => pick(V().actions, k);
export const targetLabel = (k) => pick(V().targets, k);
export const topicLabel = (k) => pick(V().lesson_topics, k);
export const sourceLabel = (k) => pick(V().sources, k);
export const traitLabel = (k) => (V().traits?.[k]?.label) || String(k ?? '');
export function traitValueLabel(trait, value) {
  if (value == null) return '';
  const vals = V().traits?.[trait]?.values;
  if (vals && vals[value]) return vals[value];
  // free-text traits may hold a JSON list of action keys
  if (typeof value === 'string' && value.startsWith('[')) {
    try {
      const arr = JSON.parse(value);
      if (Array.isArray(arr)) return arr.map((a) => actionLabel(a)).join('、');
    } catch { /* plain text */ }
  }
  return String(value);
}
export const handLabel = (h) => (h ? traitValueLabel('hand', h) : '');

/** entries of a {key:label} vocab map, or [] */
export const entries = (m) => (m ? Object.entries(m) : []);
