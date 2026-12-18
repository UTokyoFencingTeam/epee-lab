// Cloudflare build only: answers catalog requests in the browser.
// The daily batch publishes /data/catalog.json (+ per-video / per-fencer shards and rec.json);
// this module implements the read-only FastAPI endpoints on top of it (same response shapes),
// and decorates member-data calls that go to the Worker (D1). Ported from epee_lab/web/app.py
// (build_query, SORTS, video detail, export) and epee_lab/recommend.py.
import { hooks, rawApi, ApiError } from './api.js';
import { toast } from './util.js';

const CLUB_BASE = 10_000_000;
const SHARDS = 64;

// ---------- data loading ----------
let catP = null, recP = null, stateP = null;
const shardP = new Map();
const getJSON = async (url) => {
  const r = await fetch(url, { credentials: 'same-origin', cache: 'no-cache' });
  if (r.status === 401) throw new ApiError(401, 'ログインが必要です');
  if (!r.ok) throw new ApiError(r.status, `データを読み込めませんでした (${r.status})`);
  return r.json();
};
// the catalog changes several times a day: a page left open (home-screen app) reloads it when shown again after a while
let loadedAt = 0;
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && loadedAt && Date.now() - loadedAt > 20 * 60e3) {
    catP = null; recP = null; shardP.clear(); loadedAt = 0;
    window.dispatchEvent(new HashChangeEvent('hashchange'));   // re-render the current view with the fresh data
  }
});
function catalog() {
  if (!catP) {
    loadedAt = Date.now();
    catP = Promise.all([getJSON('/data/catalog.json'), getJSON('/api/reports/hidden').catch(() => [])]).then(async ([c, hidden]) => {
      // the video cards come in parts (videos-0.json, …) loaded side by side
      if (!c.videos) {
        const parts = await Promise.all(Array.from({ length: c.video_parts || 0 }, (_, i) => getJSON(`/data/videos-${i}.json`)));
        c.videos = parts.flat();
      }
      // videos members reported as not fencing disappear at once (the batch removes them for good later)
      const hid = new Set(hidden);
      if (hid.size) c.videos = c.videos.filter((v) => !hid.has(v.id));
      c.byId = new Map(c.videos.map((v) => [v.id, v]));
      c.fencerById = new Map(c.fencers.map((f) => [f.id, f]));
      c.maxId = c.videos.reduce((m, v) => Math.max(m, v.id), 0);
      return c;
    }).catch((e) => { catP = null; throw e; });
  }
  return catP;
}
function rec() {
  if (!recP) recP = getJSON('/data/rec.json').catch((e) => { recP = null; throw e; });
  return recP;
}
function shard(kind, id) {
  const key = `${kind}/${id % SHARDS}`;
  if (!shardP.has(key)) shardP.set(key, getJSON(`/data/${key}.json`).catch((e) => { shardP.delete(key); throw e; }));
  return shardP.get(key).then((s) => s[id]);
}
// writes still on their way (e.g. the position saved while leaving a video): read the state after them
let writing = Promise.resolve();
function personal() {
  if (!stateP) {
    stateP = writing.then(() => rawApi('/api/state')).then((s) => {
      s.favSet = new Set(s.favorites.map((f) => f.video_id));
      s.hiddenSet = new Set(s.hidden);
      return s;
    }).catch((e) => { stateP = null; throw e; });
  }
  return stateP;
}
const invalidate = () => { stateP = null; };

// ---------- search (build_query + SORTS) ----------
const SRC_SETS = { official: ['official'], verified: ['official', 'verified', 'manual'], ai: ['official', 'verified', 'manual', 'ai', 'rule'] };
const list = (s) => String(s || '').split(',').filter(Boolean);

function sideOk(side, filt, srcs) {
  for (const [trait, val] of Object.entries(filt)) {
    if (!val) continue;
    const vals = side.t[trait] || [];
    if (!vals.some(([v, s]) => v === val && srcs.includes(s))) return false;
  }
  return true;
}

// 身長差: registered heights (FIE / Wikidata, source 'official') first, else the video analysis' comparison
const HREL = { much_taller: 'big', much_shorter: 'big', taller: 'some', shorter: 'some', similar: 'same' };
function heightOk(b, want, srcs) {
  let cls = null;
  if (b.hd != null && srcs.includes('official')) {
    const d = Math.abs(b.hd);
    cls = d >= 10 ? 'big' : d >= 5 ? 'some' : 'same';
  } else {
    const r = (b.A.t.height_rel || []).find(([, s]) => srcs.includes(s));
    cls = r ? HREL[r[0]] : null;
  }
  if (!cls) return false;
  return want === 'some' ? cls !== 'same' : cls === want;
}

function matcher(p, st) {
  const terms = String(p.q || '').toLowerCase().split(/\s+/).filter(Boolean).slice(0, 12);
  const kinds = list(p.kind), levels = list(p.level), ages = list(p.age), tags = list(p.tag);
  // 種目: 'MF' also takes videos that name the weapon without a gender ('F'); other weapons' bouts are kind 'other'
  const evs = list(p.ev).filter((e) => /^[MW][EFS]$/.test(e));
  const evOk = (x) => evs.some((e) => x.ev === e || x.ev === e[1]);
  const countries = list(p.country).slice(0, 10), langs = list(p.lang).slice(0, 10);
  const yf = p.year_from ? Number(p.year_from) : null, yt = p.year_to ? Number(p.year_to) : null;
  const fencer = p.fencer ? Number(p.fencer) : null, fq = String(p.fencer_q || '').toLowerCase();
  const srcs = SRC_SETS[p.min_source] || SRC_SETS.ai;
  const fa = {}, fb = {};
  for (const k of ['hand', 'grip', 'style', 'pommeling']) { fa[k] = p[`a_${k}`] || p[`any_${k}`] || ''; fb[k] = p[`b_${k}`] || ''; }
  const traitF = Object.values(fa).some(Boolean) || Object.values(fb).some(Boolean);
  return (v) => {
    const x = v._x;
    for (const t of terms) if (!x.txt.includes(t)) return false;
    if (evs.length) {
      if (!evOk(x)) return false;
      const k = v.kind === 'other' ? (x.k2 || 'other') : v.kind;
      if (kinds.length ? !kinds.includes(k) : !['match', 'lesson', 'tactics'].includes(k)) return false;
    } else if (kinds.length) {
      if (!kinds.includes(v.kind)) return false;
      if (kinds.every((k) => k === 'match') && v.is_epee_men === 0) return false;
    } else if (p.scope !== 'all') {
      if (!['match', 'lesson', 'tactics'].includes(v.kind) || v.is_epee_men === 0) return false;
    }
    if (levels.length && !levels.includes(x.lvl)) return false;
    if (ages.length && !ages.includes(v.age_cat)) return false;
    if (yf != null && !(x.yr >= yf)) return false;
    if (yt != null && !(x.yr != null && x.yr <= yt)) return false;
    if (countries.length && !countries.some((c) => x.cty.includes(c))) return false;
    if (langs.length) {
      const ok = langs.includes(v.lang_main) || (langs.includes('none') && !v.lang_main);
      if (!ok) return false;
    }
    if (fencer && !x.b.some((b) => b.A.f === fencer || b.B.f === fencer)) return false;
    if (fq && !x.txt.includes(fq)) return false;
    if (tags.length && !tags.every((t) => (v.tags || []).some((g) => g.tag === t))) return false;
    if (p.action && !x.b.some((b) => b.act.some(([a, s]) => a === p.action && srcs.includes(s)))) return false;
    if (['big', 'some', 'same'].includes(p.hdiff) && !x.b.some((b) => heightOk(b, p.hdiff, srcs))) return false;
    if (traitF && !x.b.some((b) => (sideOk(b.A, fa, srcs) && sideOk(b.B, fb, srcs)) || (sideOk(b.B, fa, srcs) && sideOk(b.A, fb, srcs)))) return false;
    if ((p.fav === '1' || p.fav === 1) && !st?.favSet.has(v.id)) return false;
    if (p.needs_review === '1' && !x.b.some((b) => b.nr)) return false;
    if (p.status && v.status !== p.status) return false;
    return true;
  };
}

const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const nz = (x) => (x == null ? -Infinity : x);
const SORTS = {
  new: (a, b) => cmp(nz(b._x.yr), nz(a._x.yr)) || cmp(b.published_at || '', a.published_at || '') || b.id - a.id,
  old: (a, b) => cmp(nz(a._x.yr), nz(b._x.yr)) || cmp(a.published_at || '', b.published_at || '') || a.id - b.id,
  duration: (a, b) => cmp(nz(b.duration_s), nz(a.duration_s)) || b.id - a.id,
  // default: analyzed first, then confirmed men's épée, then known events, newest within each
  relevance: (a, b) => cmp(b.analysis_state === 'done', a.analysis_state === 'done') || cmp(b.is_epee_men === 1, a.is_epee_men === 1)
    || cmp(!a.competition?.level && !a._x.lvl, !b.competition?.level && !b._x.lvl)
    || cmp(nz(b._x.yr), nz(a._x.yr)) || cmp(b.published_at || '', a.published_at || '') || b.id - a.id,
};

function card(v, st) {
  if (!v) return null;
  const { _x, ...c } = v;
  if (c.kind === 'other' && ['match', 'lesson', 'tactics'].includes(_x?.k2) && _x?.ev) c.kind = _x.k2;   // another event's bout / lesson
  c.is_fav = !!st?.favSet.has(v.id);
  return c;
}

async function search(p) {
  const [cat, st] = await Promise.all([catalog(), personal()]);
  const m = matcher(p, st);
  const hits = cat.videos.filter(m);
  if (p.sort === 'random') {   // same formula as the server: stable for one seed, so paging is consistent
    const seed = BigInt((Number(p.seed) || 1) % 1000003);
    const key = (id) => (BigInt(id) * 2654435761n + seed * 40503n) % 4294967291n;
    const k = new Map(hits.map((v) => [v.id, key(v.id)]));
    hits.sort((a, b) => (k.get(a.id) < k.get(b.id) ? -1 : k.get(a.id) > k.get(b.id) ? 1 : a.id - b.id));
  } else hits.sort(SORTS[p.sort] || SORTS.relevance);
  const per = Math.max(1, Math.min(100, Number(p.per) || 20)), page = Math.max(1, Number(p.page) || 1);
  return { total: hits.length, page, per, items: hits.slice((page - 1) * per, page * per).map((v) => card(v, st)), _all: hits };
}

// ---------- recommendations (recommend.py) ----------
const TOP_LEVELS = new Set(['OG', 'WCH', 'GP', 'WC']);
const HALF_LIFE = 45;
let recIdx = null;
async function index() {
  if (recIdx) return recIdx;
  const r = await rec();
  const feats = new Map(Object.entries(r.feats).map(([k, v]) => [Number(k), v]));
  const df = new Map(), inv = new Map();
  for (const [vid, fs] of feats) for (const f of fs) { df.set(f, (df.get(f) || 0) + 1); if (!inv.has(f)) inv.set(f, []); inv.get(f).push(vid); }
  const n = Math.max(feats.size, 1);
  const idf = new Map([...df].map(([f, c]) => [f, Math.log((n + 1) / (c + 0.5))]));
  const w = (f) => (r.type_w[f.split(':', 1)[0]] ?? 0.5) * (idf.get(f) || 0);
  recIdx = { feats, inv, w, meta: r.meta, names: r.names };
  return recIdx;
}
function label(idx, voc, f) {
  const i = f.indexOf(':'), t = f.slice(0, i), k = f.slice(i + 1);
  switch (t) {
    case 'fen': return `${idx.names[f] || '選手'} 選手`;
    case 'comp': return idx.names[f] || '同じ大会';
    case 'ch': return `チャンネル「${idx.names[f] || k}」`;
    case 'lang': return voc.langs?.[k] || k;
    case 'cty': return (voc.countries?.[k] || k) + 'の選手';
    case 'lvl': return voc.levels?.[k] || k;
    case 'age': return voc.ages?.[k] || k;
    case 'kind': return voc.kinds?.[k] || k;
    case 'tag': return voc.lesson_topics?.[k] || voc.actions?.[k] || k;
    default: return k;
  }
}
const decay = (ts) => {
  if (!ts) return 1;
  const t = Date.parse(ts.replace(' ', 'T') + (ts.includes('Z') || ts.includes('+') ? '' : 'Z'));
  if (Number.isNaN(t)) return 1;
  return 0.5 ** (Math.max((Date.now() - t) / 864e5, 0) / HALF_LIFE);
};
function savedFeats(query) {
  const q = new URLSearchParams(query), out = [];
  for (const [key, pre] of [['kind', 'kind'], ['level', 'lvl'], ['age', 'age'], ['tag', 'tag']]) for (const k of list(q.get(key))) out.push(`${pre}:${k}`);
  if (q.get('lang') && q.get('lang') !== 'none') out.push(`lang:${q.get('lang')}`);
  for (const c of list(q.get('country'))) out.push(`cty:${c}`);
  if (/^\d+$/.test(q.get('fencer') || '')) out.push(`fen:${q.get('fencer')}`);
  return out;
}
function profileOf(idx, st) {
  const inter = new Map();
  const add = (vid, x) => inter.set(vid, (inter.get(vid) || 0) + x);
  for (const f of st.favorites) add(f.video_id, 4 * decay(f.created_at));
  for (const n of st.my_notes || []) add(n.video_id, Math.min(3 + 0.5 * (n.n - 1), 5) * decay(n.updated_at));
  for (const h of st.history) add(h.video_id, (1 + Math.min((h.t || 0) / 300, 1) + Math.min(0.3 * (h.n - 1), 1)) * decay(h.viewed_at));
  const prof = new Map();
  const bump = (f, x) => prof.set(f, (prof.get(f) || 0) + x);
  for (const [vid, wt] of inter) {
    const fs = idx.feats.get(vid);
    if (!fs) continue;
    for (const f of fs) bump(f, wt / Math.sqrt(fs.length));
  }
  for (const s of st.saved) for (const f of savedFeats(s.query)) bump(f, 1.5);
  for (const vid of st.hidden) { const fs = idx.feats.get(vid); if (fs) for (const f of fs) bump(f, -1 / Math.sqrt(fs.length)); }
  const out = new Map();
  for (const [f, v] of prof) { const x = v * idx.w(f); if (x) out.set(f, x); }
  return { prof: out, signals: inter.size + st.saved.length };
}
function jitter(uid, vid) {
  const s = `${uid}:${vid}:${new Date().toISOString().slice(0, 10)}`;
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); }
  return (h >>> 0) / 2 ** 32;
}
function prior(idx, vid, pop, year) {
  const m = idx.meta[vid];
  let p = 0.25 * Math.min(Math.log1p(pop[vid] || 0), 2);
  if (m.done) p += 0.2;
  if (TOP_LEVELS.has(m.lvl)) p += 0.15;
  if (m.yr) p += 0.1 * Math.max(0, 1 - (year - m.yr) / 10);
  return p;
}
function reason(idx, voc, vid, prof, pop, personalOn) {
  if (personalOn) {
    const best = idx.feats.get(vid).map((f) => [prof.get(f) || 0, f]).sort((a, b) => b[0] - a[0]).slice(0, 2).filter(([v]) => v > 0).map(([, f]) => f);
    if (best.length) return 'よく見る: ' + best.map((f) => label(idx, voc, f)).join('・');
  }
  if ((pop[vid] || 0) > 0) return '部内でよく見られています';
  const m = idx.meta[vid];
  if (TOP_LEVELS.has(m.lvl)) return `${voc.levels?.[m.lvl]}の注目動画`;
  return m.done ? 'AI 解析済みの動画' : '新しく集めた動画';
}
async function recommend(limit, kind) {
  const [cat, idx, st] = await Promise.all([catalog(), index(), personal()]);
  const voc = cat.vocab, me = (await rawApiMe())?.id || 0;
  const { prof, signals } = profileOf(idx, st);
  const personalOn = prof.size > 0;
  const exclude = new Set([...st.favSet, ...st.history.map((h) => h.video_id), ...st.hiddenSet]);
  const scores = new Map();
  if (personalOn) {
    const top = [...prof].filter(([, v]) => v > 0).sort((a, b) => b[1] - a[1]).slice(0, 60);
    for (const [f, v] of top) for (const vid of idx.inv.get(f) || []) scores.set(vid, (scores.get(vid) || 0) + v);
    for (const [vid, s] of scores) {
      const fs = idx.feats.get(vid);
      let x = s / Math.sqrt(fs.length);
      for (const f of fs) if ((prof.get(f) || 0) < 0) x += prof.get(f) / Math.sqrt(fs.length);
      scores.set(vid, x);
    }
  } else for (const vid of idx.feats.keys()) scores.set(vid, 0);
  if (kind) for (const vid of [...scores.keys()]) if (!idx.feats.get(vid).includes(`kind:${kind}`)) scores.delete(vid);
  let mx = 0;
  for (const s of scores.values()) mx = Math.max(mx, s);
  mx = mx || 1;
  const year = new Date().getFullYear();
  const ranked = [];
  for (const [vid, s] of scores) {
    if (exclude.has(vid)) continue;
    ranked.push([(personalOn ? 0.75 * Math.max(s, 0) / mx : 0) + 0.25 * prior(idx, vid, st.popular, year) + 0.06 * jitter(me, vid), vid]);
  }
  ranked.sort((a, b) => b[0] - a[0]);
  const picks = [], per = new Map();
  for (const [, vid] of ranked) {
    const m = idx.meta[vid];
    const g1 = 'c' + m.comp, g2 = 'h' + m.ch;
    if ((m.comp && (per.get(g1) || 0) >= 2) || (m.ch && (per.get(g2) || 0) >= 3)) continue;
    per.set(g1, (per.get(g1) || 0) + 1); per.set(g2, (per.get(g2) || 0) + 1);
    const c = card(cat.byId.get(vid), st);
    if (!c) continue;
    c.reason = reason(idx, voc, vid, prof, st.popular, personalOn);
    picks.push(c);
    if (picks.length >= limit) break;
  }
  return { personal: personalOn, signals, items: picks };
}
async function similar(vid, limit) {
  const [cat, idx, st] = await Promise.all([catalog(), index(), personal()]);
  const fs = idx.feats.get(vid);
  if (!fs) return [];
  const scores = new Map(), hits = new Map();
  for (const f of fs) {
    const wf = idx.w(f), inv = idx.inv.get(f) || [];
    if (wf <= 0 || inv.length > 3000) continue;
    for (const o of inv) {
      if (o === vid) continue;
      scores.set(o, (scores.get(o) || 0) + wf);
      if (!hits.has(o)) hits.set(o, []);
      hits.get(o).push(f);
    }
  }
  const out = [];
  for (const [o] of [...scores].sort((a, b) => b[1] / Math.sqrt(idx.feats.get(b[0]).length) - a[1] / Math.sqrt(idx.feats.get(a[0]).length))) {
    if (st.hiddenSet.has(o)) continue;
    const c = card(cat.byId.get(o), st);
    if (!c) continue;
    const top = (hits.get(o) || []).sort((a, b) => idx.w(b) - idx.w(a)).slice(0, 2);
    c.reason = top.length ? '共通: ' + top.map((f) => label(idx, cat.vocab, f)).join('・') : '似ている動画';
    out.push(c);
    if (out.length >= limit) break;
  }
  return out;
}
let meP = null;
const rawApiMe = () => { if (!meP) meP = rawApi('/api/me', { noAuthRedirect: true }).then((r) => r.user).catch(() => { meP = null; return null; }); return meP; };

// ---------- saved searches ----------
async function savedWithCounts() {
  const [cat, st] = await Promise.all([catalog(), personal()]);
  return st.saved.map((s) => {
    const p = Object.fromEntries(new URLSearchParams(s.query));
    const m = matcher(p, st);
    let total = 0, nnew = 0;
    for (const v of cat.videos) if (m(v)) { total++; if (v.id > s.seen_max_id) nnew++; }
    return { id: s.id, name: s.name, query: s.query, total, new: nnew, created_at: s.created_at, used_at: s.used_at };
  });
}

// ---------- club video as a card ----------
const clubCard = (r) => ({
  ...r, kind: 'club', kind_source: 'manual', tags: [], bouts: [], is_epee_men: null, analysis_state: null, summary_ja: null,
  published_at: r.added_at, event_year: r.played_on ? Number(r.played_on.slice(0, 4)) : null,
});

// ---------- export (CSV in the browser) ----------
const EXPORT_COLS = ['video_id', 'title', 'url_at_bout', 'kind', 'competition', 'level', 'year', 'age', 'countries', 'round', 'fencer_a', 'country_a', 'hand_a',
  'fencer_b', 'country_b', 'hand_b', 'score_a', 'score_b', 't_start', 't_end', 'bout_source', 'bout_confidence', 'tags', 'channel', 'published_at', 'duration_s', 'status', 'summary_ja'];
const cell = (v) => {
  if (v == null) return '';
  let s = String(v);
  if (/^[=+\-@\t\r\n]/.test(s)) s = "'" + s;
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};
async function exportCsv(params) {
  const r = await search({ ...params, page: 1, per: 100 });
  const rows = [EXPORT_COLS.join(',')];
  for (const v of r._all.slice(0, 20000)) {
    const base = { video_id: v.id, title: v.title, kind: v.kind, competition: v.event_name || v.competition?.name, level: v._x.lvl, year: v.event_year || v.competition?.year,
      age: v.age_cat, countries: v.countries, tags: (v.tags || []).map((t) => t.tag).join(','), channel: v.channel_title, published_at: v.published_at,
      duration_s: v.duration_s, status: v.status, summary_ja: v.summary_ja };
    const bs = v.bouts || [];
    const lines = bs.length ? bs.map((b) => ({ ...base, url_at_bout: v.url + (b.t_start ? `&t=${b.t_start}s` : ''), round: b.round,
      fencer_a: b.fencer_a?.name || b.fencer_a_raw, country_a: b.fencer_a?.country, hand_a: b.fencer_a?.hand,
      fencer_b: b.fencer_b?.name || b.fencer_b_raw, country_b: b.fencer_b?.country, hand_b: b.fencer_b?.hand,
      score_a: b.score_a, score_b: b.score_b, t_start: b.t_start, t_end: b.t_end, bout_source: b.source, bout_confidence: b.confidence }))
      : [{ ...base, url_at_bout: v.url }];
    for (const l of lines) rows.push(EXPORT_COLS.map((k) => cell(l[k])).join(','));
  }
  const blob = new Blob(['﻿' + rows.join('\r\n')], { type: 'text/csv;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `epee-lab-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
document.addEventListener('click', (e) => {
  const a = e.target.closest('a[href^="/api/export"]');
  if (!a) return;
  e.preventDefault();
  const p = Object.fromEntries(new URL(a.href, location.origin).searchParams);
  exportCsv(p).catch((err) => toast(err.message || '書き出しに失敗しました', 'error'));
});

// ---------- router ----------
const H = [];
const on = (method, re, fn) => H.push({ method, re, fn });
const qp = (path) => Object.fromEntries(new URL(path, location.origin).searchParams);

on('GET', /^\/api\/vocab$/, async () => (await catalog()).vocab);
on('GET', /^\/api\/competitions$/, async () => (await catalog()).competitions);
on('GET', /^\/api\/fencers(\?.*)?$/, async (m, path) => {
  const { q = '', limit = 30 } = qp(path);
  const s = q.trim().toLowerCase(), cu = q.trim().toUpperCase();
  const fs = (await catalog()).fencers.filter((f) => !s || (f.name || '').toLowerCase().includes(s) || (f.name_ja || '').toLowerCase().includes(s) || f.country === cu);
  fs.sort((a, b) => b.n_bouts - a.n_bouts || cmp(a.rank == null, b.rank == null) || (a.rank ?? 0) - (b.rank ?? 0) || cmp(a.name || '', b.name || ''));
  return fs.slice(0, Math.min(Number(limit) || 30, 100)).map(({ rank, ...f }) => f);
});
on('GET', /^\/api\/fencers\/(\d+)$/, async (m) => {
  const f = await shard('f', Number(m[1]));
  if (!f) throw new ApiError(404, '選手が見つかりません');
  return f;
});
on('GET', /^\/api\/videos(\?.*)?$/, async (m, path) => { const { _all, ...r } = await search(qp(path)); return r; });
on('GET', /^\/api\/videos\/(\d+)\/(related|similar)(\?.*)?$/, async (m, path) => similar(Number(m[1]), Math.min(Number(qp(path).limit) || 20, 30)));
on('GET', /^\/api\/videos\/(\d+)$/, async (m) => {
  const vid = Number(m[1]);
  const notes = rawApi(`/api/notes?video_id=${vid}`);
  if (vid >= CLUB_BASE) {
    const r = await rawApi(`/api/club/videos/${vid}`);
    const st = await personal();
    const c = clubCard(r);
    c.is_fav = st.favSet.has(vid);
    return { video: c, bouts: [], notes: await notes, related: [] };
  }
  const [cat, st, sh] = await Promise.all([catalog(), personal(), shard('v', vid)]);
  const c = card(cat.byId.get(vid), st);
  if (!c) throw new ApiError(404, '動画が見つかりません');
  c.description = sh?.description || null;
  c.can_edit = false;
  return { video: c, bouts: sh?.bouts || [], notes: await notes, related: await similar(vid, 10) };
});
on('GET', /^\/api\/recommend(\?.*)?$/, async (m, path) => {
  const { limit = 20, kind } = qp(path);
  return recommend(Math.max(1, Math.min(Number(limit) || 20, 60)), ['match', 'lesson', 'tactics'].includes(kind) ? kind : null);
});
const CONT_MIN_S = 5;   // a few seconds watched is enough to offer 「続きから見る」
on('GET', /^\/api\/home$/, async () => {
  const [cat, st] = await Promise.all([catalog(), personal()]);
  const cont = [];
  // videos the user removed from 「続きから見る」 (this device): they come back only after being watched again
  let gone = {};
  try { gone = JSON.parse(localStorage.getItem('epee.contHide') || '{}'); } catch { /* ignore */ }
  for (const h of st.history) {
    const v = cat.byId.get(h.video_id);
    if (!v || (h.t || 0) < CONT_MIN_S || (v.duration_s && h.t >= v.duration_s - 30)) continue;
    if (gone[h.video_id] === h.t) continue;
    const c = card(v, st);
    c.resume_t = h.t;
    cont.push(c);
    if (cont.length >= 6) break;
  }
  return { continue: cont, saved: await savedWithCounts(), club_new: st.club_new, replies: st.replies };
});
on('GET', /^\/api\/saved$/, async () => savedWithCounts());
on('GET', /^\/api\/favorites$/, async () => {
  const [cat, st] = await Promise.all([catalog(), personal()]);
  const out = [];
  for (const f of await rawApi('/api/favorites')) {
    if (f.video_id >= CLUB_BASE) { try { const c = clubCard(await rawApi(`/api/club/videos/${f.video_id}`)); c.is_fav = true; out.push(c); } catch { /* deleted */ } }
    else { const c = card(cat.byId.get(f.video_id), st); if (c) out.push(c); }
  }
  return out;
});
on('GET', /^\/api\/history(\?.*)?$/, async (m, path) => {
  const [cat, st] = await Promise.all([catalog(), personal()]);
  const rows = await rawApi(`/api/history?limit=${Number(qp(path).limit) || 50}`);
  return rows.map((h) => ({ video: card(cat.byId.get(h.video_id), st), t: h.t, viewed_at: h.viewed_at })).filter((h) => h.video);
});
on('GET', /^\/api\/playlists\/(\d+)$/, async (m) => {
  const [cat, st, r] = await Promise.all([catalog(), personal(), rawApi(`/api/playlists/${m[1]}`)]);
  r.items = r.items.map((it) => {
    let c = card(cat.byId.get(it.video_id), st);
    if (!c && it.snap) { try { c = { ...JSON.parse(it.snap), id: it.video_id, tags: [], bouts: [] }; } catch { /* ignore */ } }
    return c ? { id: it.id, video: c, t: it.t, comment: it.comment, position: it.position } : null;
  }).filter(Boolean);
  return r;
});
on('GET', /^\/api\/admin\/usage\/(\d+)$/, async (m) => {
  const [cat, r] = await Promise.all([catalog(), rawApi(`/api/admin/usage/${m[1]}`)]);
  r.history = r.history.map((h) => {
    const v = cat.byId.get(h.video_id);
    return { ...h, title: v ? v.title : h.video_id >= CLUB_BASE ? '部内動画' : null, duration_s: v?.duration_s };
  });
  return r;
});
on('GET', /^\/api\/admin\/dashboard$/, async () => {
  const [cat, s] = await Promise.all([catalog(), rawApi('/api/admin/stats')]);
  return { ...(cat.dashboard || {}), cloudflare: true, catalog_generated_at: cat.generated_at, d1: s };
});

// writes: add what the Worker cannot know (catalog max id, titles, snapshots), refresh personal state
const snapOf = (v) => v && { title: v.title, platform: v.platform, platform_id: v.platform_id, url: v.url, duration_s: v.duration_s, kind: v.kind, channel_title: v.channel_title };
on('POST', /^\/api\/videos\/(\d+)\/report$/, async (m, path, o) => { const r = await rawApi(path, o); catP = null; recP = null; return r; });
on('DELETE', /^\/api\/admin\/reports\/(\d+)$/, async (m, path, o) => { const r = await rawApi(path, o); catP = null; return r; });
on('POST', /^\/api\/saved$/, async (m, path, o) => { const r = await rawApi(path, { ...o, body: { ...o.body, max_id: (await catalog()).maxId } }); invalidate(); return r; });
on('POST', /^\/api\/saved\/(\d+)\/seen$/, async (m, path, o) => { const r = await rawApi(path, { ...o, body: { max_id: (await catalog()).maxId } }); invalidate(); return r; });
on('POST', /^\/api\/notes$/, async (m, path, o) => {
  const vid = Number(o.body?.video_id);
  let title = '';
  if (vid && vid < CLUB_BASE) title = (await catalog()).byId.get(vid)?.title || '';
  else if (vid) { try { title = (await rawApi(`/api/club/videos/${vid}`)).title; } catch { /* ignore */ } }
  const r = await rawApi(path, { ...o, body: { ...o.body, video_title: title } });
  invalidate();
  return r;
});
on('POST', /^\/api\/playlists\/(\d+)\/items$/, async (m, path, o) => {
  const v = (await catalog()).byId.get(Number(o.body?.video_id));
  return rawApi(path, { ...o, body: { ...o.body, snap: snapOf(v) } });
});
let queuedNotice = false;
for (const method of ['POST', 'PATCH', 'PUT', 'DELETE']) {
  on(method, /^\/api\/admin\/(videos|bouts|traits|touches|tags)(\/\d+)?$/, async (m, path, o) => {
    const r = await rawApi('/api/admin/queue', { method: 'POST', body: { op: `${method} ${path}`, body: o.body ?? {} } });
    if (!queuedNotice) { toast('修正を受け付けました。翌朝の更新で反映されます'); queuedNotice = true; }
    return { ok: true, queued: true, id: r.id };
  });
  on(method, /^\/api\/admin\/(budget|approvals|import)/, async () => { throw new ApiError(400, 'この操作は Cloudflare 版では使えません（GitHub Actions の設定で行います）'); });
}

hooks.local = async (path, opts = {}) => {
  const method = (opts.method || 'GET').toUpperCase();
  const bare = path.split('?')[0];
  for (const h of H) {
    if (h.method !== method) continue;
    const m = (h.re.source.includes('\\?') ? path : bare).match(h.re);
    if (m) return h.fn(m, path, opts);
  }
  if (method !== 'GET') {
    // favourites, history, hide, notes, playlists, club...: straight to the Worker, then refresh personal state
    const w = rawApi(path, opts);
    writing = w.catch(() => {});
    invalidate();
    const r = await w;
    invalidate();
    if (bare === '/api/logout' || bare === '/api/login' || bare === '/api/register') meP = null;
    return r;
  }
  return undefined;   // other GETs (me, notes, playlists list, club, admin users/invites, share) go to the Worker
};
