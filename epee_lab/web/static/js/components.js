// Shared render helpers (all return Safe html).
import { html, setHTML, fmtDur, fmtT, fmtDate, debounce, safeUrl } from './util.js';
import {
  api, state, kindLabel, levelLabel, ageLabel, topicLabel, sourceLabel, handLabel,
} from './api.js';

export function thumbUrl(v) {
  if (v?.platform === 'drive' && v.platform_id) return `https://drive.google.com/thumbnail?id=${encodeURIComponent(v.platform_id)}&sz=w320`;
  if (!v?.platform_id || (v.platform && v.platform !== 'youtube')) return '';
  return `https://i.ytimg.com/vi/${encodeURIComponent(v.platform_id)}/mqdefault.jpg`;
}

export const kindBadge = (k, src) => (k ? html`<span class="badge kind kind-${k}" title="${src ? '判定: ' + sourceLabel(src) : ''}">${kindLabel(k)}</span>` : '');

export const statusBadge = (v) => (v?.status && v.status !== 'ok'
  ? html`<span class="badge dead" title="${v.status}">リンク切れ</span>` : '');

export const handBadge = (h) => (h ? html`<span class="hand hand-${h}" title="利き手">${handLabel(h)}</span>` : '');

export const ccBadge = (c) => (c ? html`<span class="cc">${c}</span>` : '');

function evText(ev) {
  if (ev == null || ev === '') return '';
  if (typeof ev === 'string') return ev;
  try { return JSON.stringify(ev, null, 1); } catch { return String(ev); }
}

/** Provenance badge. Tapping shows the evidence sheet (handled globally in app.js). */
export function srcBadge(source, confidence, evidence) {
  if (!source) return '';
  const conf = source === 'ai' && confidence != null ? ` ${Math.round(Number(confidence) * 100)}%` : '';
  return html`<button type="button" class="src src-${source}" data-act="evidence"
    data-src="${source}" data-conf="${confidence ?? ''}" data-ev="${evText(evidence).slice(0, 4000)}"
    aria-label="${sourceLabel(source)}${conf}（根拠を表示）">${sourceLabel(source)}${conf}</button>`;
}

export function favBtn(v) {
  const on = !!v.is_fav;
  return html`<button type="button" class="star${on ? ' on' : ''}" data-act="fav" data-id="${v.id}"
    aria-pressed="${on}" aria-label="${on ? 'お気に入りから外す' : 'お気に入りに追加'}">${on ? '★' : '☆'}</button>`;
}

export function fencerHtml(f, rawName, { link = true } = {}) {
  if (f && f.id != null) {
    const name = link ? html`<a href="#/fencer/${f.id}">${f.name}</a>` : html`<span>${f.name}</span>`;
    return html`<span class="fencer">${name} ${ccBadge(f.country)} ${handBadge(f.hand)}</span>`;
  }
  return html`<span class="fencer raw">${rawName || '不明'}</span>`;
}

export function scoreHtml(b) {
  if (b.score_a == null && b.score_b == null) return html`<span class="score">vs</span>`;
  return html`<span class="score">${b.score_a ?? '-'}–${b.score_b ?? '-'}</span>`;
}

/** Official FIE result of a linked bout: 「公式」 badge + score/round/competition, linking to the FIE page. */
export function officialLine(o) {
  if (!o) return '';
  const score = o.score_a != null && o.score_b != null ? `${o.score_a}–${o.score_b}` : '';
  const where = [o.competition_name, o.city, o.date ? String(o.date).slice(0, 10) : (o.season || '')].filter(Boolean).join(' · ');
  const inner = html`<span class="src src-official static">公式</span>
    ${score ? html`<span class="score small">${score}</span>` : ''}
    ${o.round ? html`<span class="round">${o.round}</span>` : ''}
    <span class="official-where">${where}</span>`;
  return o.url
    ? html`<a class="official-line" href="${safeUrl(o.url)}" target="_blank" rel="noopener noreferrer"
        aria-label="FIE公式結果 ${score} ${where}（FIEのページを開く）">${inner}<span aria-hidden="true">↗</span></a>`
    : html`<div class="official-line">${inner}</div>`;
}

export function boutLine(b, { linkFencers = true } = {}) {
  return html`<div class="bout-line">
    ${b.round ? html`<span class="round">${b.round}</span>` : ''}
    ${fencerHtml(b.fencer_a, b.fencer_a_raw, { link: linkFencers })}
    ${scoreHtml(b)}
    ${fencerHtml(b.fencer_b, b.fencer_b_raw, { link: linkFencers })}
    ${b.t_start ? html`<a class="ts" href="#/video/${b.video_id}?t=${b.t_start}" aria-label="${fmtT(b.t_start)} から再生">▶ ${fmtT(b.t_start)}</a>` : ''}
  </div>`;
}

export function tagChips(tags, { removable = false } = {}) {
  if (!tags?.length) return '';
  return html`<div class="tags">${tags.map((t) => html`<span class="tag src-${t.source}" title="${sourceLabel(t.source)}${t.confidence != null ? ' ' + Math.round(t.confidence * 100) + '%' : ''}">${topicLabel(t.tag)}${removable ? html`<button type="button" class="tag-x" data-act="tag-del" data-tag="${t.tag}" aria-label="${topicLabel(t.tag)} を削除">×</button>` : ''}</span>`)}</div>`;
}

export function compMeta(v) {
  const c = v.competition || {};
  const parts = [];
  const name = v.event_name || c.name;
  const level = v.event_level || (c.level !== 'JR' ? c.level : null);
  const year = v.event_year || c.year;
  if (name) parts.push(name);
  if (level) parts.push(levelLabel(level));
  if (v.age_cat && v.age_cat !== 'SENIOR') parts.push(ageLabel(v.age_cat));
  if (year) parts.push(`${year}年`);
  else if (v.published_at) parts.push(`投稿 ${fmtDate(v.published_at)}`);
  return parts.join(' · ');
}

export function videoCard(v, { extra = '' } = {}) {
  const th = thumbUrl(v);
  const bouts = v.bouts || [];
  return html`<article class="card">
    <a class="thumb" href="#/video/${v.id}" tabindex="-1" aria-hidden="true">
      ${th ? html`<img loading="lazy" decoding="async" src="${th}" alt="" width="320" height="180">` : ''}
      ${v.duration_s ? html`<span class="dur">${fmtDur(v.duration_s)}</span>` : ''}
    </a>
    <div class="card-body">
      <div class="card-top"><a class="title" href="#/video/${v.id}">${v.title}</a>${favBtn(v)}</div>
      <div class="meta">${kindBadge(v.kind, v.kind_source)} ${statusBadge(v)} <span>${compMeta(v)}</span>
        ${v.channel_title ? html`<span class="muted">${v.channel_title}</span>` : ''}</div>
      ${bouts.length ? html`<div class="bouts">${bouts.slice(0, 3).map((b) => boutLine(b))}
        ${bouts.length > 3 ? html`<div class="muted small">他 ${bouts.length - 3} 試合</div>` : ''}</div>` : ''}
      ${tagChips(v.tags)}
      ${extra}
    </div>
  </article>`;
}

export const emptyState = (msg) => html`<p class="empty">${msg}</p>`;
export const loadingHtml = () => html`<div class="loading" role="status">読み込み中…</div>`;
export const errorHtml = (e) => html`<div class="error-box" role="alert">${e?.message || 'エラーが発生しました'}</div>`;
export const outLink = (url, label) => html`<a href="${safeUrl(url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;

// ---------- fencer autocomplete ----------
let acSeq = 0;
/** name: hidden input name for the fencer id; textName: optional name for the visible text input */
export function fencerPicker(name, label, f = null, { textName = '', textValue = '' } = {}) {
  const id = `ac${++acSeq}`;
  return html`<div class="field"><label for="${id}">${label}</label>
    <div class="ac">
      <input id="${id}" type="text" autocomplete="off" role="combobox" aria-autocomplete="list"
        aria-expanded="false" aria-controls="${id}-l" data-ac-text ${textName ? html`name="${textName}"` : ''}
        value="${f?.name ?? textValue ?? ''}" placeholder="選手名を入力（例: KANO）">
      <input type="hidden" name="${name}" value="${f?.id ?? ''}">
      <ul class="ac-list" id="${id}-l" role="listbox" hidden></ul>
    </div></div>`;
}

export function attachPickers(root) {
  root.querySelectorAll('.ac').forEach(attachPicker);
}

function attachPicker(box) {
  const input = box.querySelector('[data-ac-text]');
  const hidden = box.querySelector('input[type=hidden]');
  const list = box.querySelector('.ac-list');
  let seq = 0, items = [], active = -1;
  const close = () => { list.hidden = true; input.setAttribute('aria-expanded', 'false'); active = -1; };
  const render = () => {
    setHTML(list, html`${items.map((f, i) => html`<li role="option" id="${list.id}-${i}" data-i="${i}" aria-selected="${i === active}">
      <span>${f.name}</span>${f.name_ja ? html` <small>${f.name_ja}</small>` : ''} ${ccBadge(f.country)} ${handBadge(f.hand)}
      ${f.n_bouts != null ? html`<small class="muted">${f.n_bouts}試合</small>` : ''}</li>`)}`);
    list.hidden = !items.length;
    input.setAttribute('aria-expanded', String(!!items.length));
    if (active >= 0) input.setAttribute('aria-activedescendant', `${list.id}-${active}`);
    else input.removeAttribute('aria-activedescendant');
  };
  const pick = (i) => {
    const f = items[i];
    if (!f) return;
    input.value = f.name;
    hidden.value = f.id;
    close();
    hidden.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const search = debounce(async () => {
    const q = input.value.trim();
    const my = ++seq;
    if (!q) { items = []; render(); return; }
    try {
      const r = await api('/api/fencers?' + new URLSearchParams({ q, limit: 10 }));
      if (my !== seq) return;
      items = Array.isArray(r) ? r : [];
      active = -1;
      render();
    } catch { /* ignore */ }
  }, 200);
  input.addEventListener('input', () => { hidden.value = ''; search(); });
  input.addEventListener('keydown', (e) => {
    if (list.hidden) return;
    if (e.key === 'ArrowDown') { active = Math.min(items.length - 1, active + 1); render(); e.preventDefault(); }
    else if (e.key === 'ArrowUp') { active = Math.max(0, active - 1); render(); e.preventDefault(); }
    else if (e.key === 'Enter' && active >= 0) { pick(active); e.preventDefault(); }
    else if (e.key === 'Escape') { close(); e.stopPropagation(); e.preventDefault(); }
  });
  list.addEventListener('mousedown', (e) => e.preventDefault());
  list.addEventListener('click', (e) => { const li = e.target.closest('li'); if (li) pick(Number(li.dataset.i)); });
  input.addEventListener('blur', () => setTimeout(close, 150));
}

export const meName = () => state.me?.display_name || state.me?.username || '';
