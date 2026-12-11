// Small helpers: safe HTML templating, formatting, sheets, toasts.
// Every interpolation inside html`` is HTML-escaped unless it is itself a Safe value.

export class Safe {
  constructor(s) { this.s = s; }
  toString() { return this.s; }
}

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;', '`': '&#96;' };
export const esc = (s) => String(s ?? '').replace(/[&<>"'`]/g, (c) => ESC[c]);

function flat(v) {
  if (v == null || v === false) return '';
  if (v instanceof Safe) return v.s;
  if (Array.isArray(v)) return v.map(flat).join('');
  return esc(v);
}

export function html(strings, ...vals) {
  let out = strings[0];
  for (let i = 0; i < vals.length; i++) out += flat(vals[i]) + strings[i + 1];
  return new Safe(out);
}

/** Only for trusted static strings written in this codebase. */
export const raw = (s) => new Safe(String(s));

export function setHTML(el, content) {
  el.innerHTML = content instanceof Safe ? content.s : esc(content);
}

/** Allow only http(s) URLs (for outbound links coming from remote data). */
export function safeUrl(u) {
  try {
    const url = new URL(String(u), location.href);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : '#';
  } catch { return '#'; }
}

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

export function fmtT(s) {
  s = Math.max(0, Math.floor(Number(s) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}`;
}

export function fmtDur(s) {
  if (s == null || s === '') return '';
  s = Math.max(0, Math.floor(Number(s) || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
  return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`;
}

/** "1:02:03" | "2:03" | "123" -> seconds; '' -> null; invalid -> NaN */
export function parseT(str) {
  str = String(str ?? '').trim();
  if (!str) return null;
  if (!/^\d+(:\d{1,2}){0,2}$/.test(str)) return NaN;
  return str.split(':').reduce((acc, p) => acc * 60 + Number(p), 0);
}

export function fmtDate(iso) {
  return iso ? String(iso).slice(0, 10) : '';
}

export function fmtDateTime(iso) {
  if (!iso) return '';
  const d = new Date(String(iso).includes('T') || String(iso).endsWith('Z') ? iso : String(iso).replace(' ', 'T') + 'Z');
  if (isNaN(d)) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}/${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

export function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/** Build a query string, skipping empty values. */
export function qs(obj) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(obj)) {
    if (v == null || v === '' || (Array.isArray(v) && !v.length)) continue;
    p.set(k, Array.isArray(v) ? v.join(',') : String(v));
  }
  return p.toString();
}

let toastTimer;
export function toast(msg, kind = '') {
  let el = document.getElementById('toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'toast';
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.className = 'show ' + kind;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.className = ''; }, 2600);
}

export function errToast(e) {
  toast(e?.message || 'エラーが発生しました', 'error');
}

/**
 * Bottom sheet built on <dialog>. body is a Safe html value.
 * onMount(contentEl, close) is called after it is shown.
 */
export function openSheet({ title, body, onMount, onClose }) {
  const dlg = document.createElement('dialog');
  dlg.className = 'sheet';
  dlg.setAttribute('aria-label', title || '');
  setHTML(dlg, html`<div class="sheet-inner">
      <div class="sheet-head"><h2>${title}</h2>
        <button type="button" class="icon-btn" data-sheet-close aria-label="閉じる">×</button></div>
      <div class="sheet-body">${body}</div></div>`);
  document.body.appendChild(dlg);
  const close = () => { if (dlg.open) dlg.close(); };
  dlg.addEventListener('close', () => { dlg.remove(); onClose?.(); });
  dlg.addEventListener('click', (e) => {
    if (e.target === dlg || e.target.closest('[data-sheet-close]')) close();
  });
  dlg.showModal();
  onMount?.(dlg.querySelector('.sheet-body'), close);
  return { el: dlg, close };
}

/** Sheet containing a form; onSubmit(FormData, formEl) may return a promise; closes on success. */
export function formSheet({ title, fields, submitLabel = '保存', onSubmit, onMount }) {
  return openSheet({
    title,
    body: html`<form class="form" novalidate>${fields}
      <div class="form-actions"><button type="submit" class="btn primary">${submitLabel}</button></div></form>`,
    onMount(el, close) {
      const form = el.querySelector('form');
      form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = form.querySelector('[type=submit]');
        btn.disabled = true;
        try {
          const r = await onSubmit(new FormData(form), form);
          if (r !== false) close();
        } catch (err) { errToast(err); } finally { btn.disabled = false; }
      });
      onMount?.(el, close);
      const first = form.querySelector('input:not([type=hidden]),select,textarea');
      first?.focus();
    },
  });
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { /* ignore */ }
    ta.remove();
    return ok;
  }
}

export async function shareLink(title, url) {
  if (navigator.share) {
    try { await navigator.share({ title, url }); return; }
    catch (e) { if (e?.name === 'AbortError') return; }
  }
  if (await copyText(url)) toast('リンクをコピーしました');
  else window.prompt('このリンクをコピーしてください', url);
}

export function numOrNull(v) {
  if (v == null || String(v).trim() === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}
