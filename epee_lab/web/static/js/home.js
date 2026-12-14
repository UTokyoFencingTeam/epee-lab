// #/home — the personal start page: saved searches (with new-video counts), continue watching,
// recommendations with reasons and a "not interested" button.
import { html, setHTML, fmtT, toast, errToast } from './util.js';
import { api, state } from './api.js';
import { videoCard, errorHtml, loadingHtml, emptyState } from './components.js';

export const reasonLine = (v) => (v.reason ? html`<div class="reason small">💡 ${v.reason}</div>` : '');

function recCard(v) {
  return videoCard(v, {
    extra: html`<div class="rec-foot">${reasonLine(v)}
      <button type="button" class="btn small ghost" data-act="hide-rec" data-id="${v.id}" aria-label="この動画に興味なし">興味なし</button></div>`,
  });
}

function savedItem(s) {
  return html`<li class="saved-item">
    <a href="#/search?${s.query}" data-saved="${s.id}"><span class="name">${s.name}</span>
      <span class="muted small">${s.total != null ? `${s.total.toLocaleString()} 件` : ''}</span>
      ${s.new ? html`<span class="badge new">新着 ${s.new}</span>` : ''}</a>
    <button type="button" class="btn small ghost" data-act="del-saved" data-id="${s.id}" aria-label="「${s.name}」を削除">×</button>
  </li>`;
}

const CONT_OPEN = 'epee.contOpen', CONT_HIDE = 'epee.contHide';
const KIND_TABS = { '': 'すべて', match: '試合', lesson: 'レッスン', tactics: '戦術' };

export async function homeView(root, p, query, ctx) {
  let kind = query.get('k') || '';
  setHTML(root, html`<section class="home">
    <h1 class="page-title">${state.me?.display_name || state.me?.username || ''} さんのホーム</h1>
    <div id="h-top">${loadingHtml()}</div>
    <section class="block"><h2>あなたへのおすすめ</h2>
      <div class="seg" role="tablist">${Object.entries(KIND_TABS).map(([k, l]) => html`<a role="tab" href="#/home${k ? '?k=' + k : ''}"
        data-tab="${k}" aria-selected="${k === kind}" class="${k === kind ? 'on' : ''}">${l}</a>`)}</div>
      <p class="muted small" id="rec-note"></p>
      <div class="cards" id="recs">${loadingHtml()}</div>
      <div class="more-wrap"><button type="button" class="btn more" data-act="more-rec">もっと見る</button></div>
    </section>
  </section>`);

  const top = root.querySelector('#h-top');
  const recs = root.querySelector('#recs');
  let limit = 20;

  async function loadTop() {
    try {
      const h = await api('/api/home');
      if (!ctx.alive) return;
      const notices = [];
      if (h.replies) notices.push(html`<a class="notice" href="#/notes">あなたのメモに返信が ${h.replies} 件あります</a>`);
      if (h.club_new) notices.push(html`<a class="notice" href="#/club">部内動画が今週 ${h.club_new} 本追加されました</a>`);
      setHTML(top, html`${notices}
        <section class="block"><h2>保存した検索条件</h2>
          ${h.saved.length ? html`<ul class="saved-list">${h.saved.map(savedItem)}</ul>`
            : html`<p class="muted small">検索画面の「条件を保存」で、よく使う絞り込みをここに置けます。新しい動画が増えると「新着」が付きます。</p>`}
        </section>
        ${h.continue.length ? html`<section class="block cont-block"><details id="cont" ${localStorage.getItem(CONT_OPEN) === '0' ? '' : 'open'}>
          <summary><h2>続きから見る <span class="muted small">${h.continue.length}</span></h2></summary>
          <div class="cards compact">
          ${h.continue.map((v) => videoCard(v, { extra: html`<div class="row wrap cont-acts"><a class="btn small primary" href="#/video/${v.id}?t=${v.resume_t}">▶ ${fmtT(v.resume_t)} から再生</a>
            <button type="button" class="btn small ghost" data-act="cont-del" data-id="${v.id}" data-t="${v.resume_t}" aria-label="「続きから見る」から外す">外す</button></div>` }))}
        </div></details></section>` : ''}`);
      top.querySelector('#cont')?.addEventListener('toggle', (ev) => localStorage.setItem(CONT_OPEN, ev.target.open ? '1' : '0'));
    } catch (e) { if (ctx.alive) setHTML(top, errorHtml(e)); }
  }

  async function loadRecs() {
    try {
      const r = await api(`/api/recommend?limit=${limit}${kind ? '&kind=' + kind : ''}`);
      if (!ctx.alive) return;
      root.querySelector('#rec-note').textContent = r.personal
        ? 'お気に入り・メモ・視聴履歴・保存した条件から選んでいます。「興味なし」を押すと次から似た動画が減ります。'
        : 'まだ好みのデータがないので、部内で人気の動画や上位大会の動画を出しています。見たりお気に入りにしたりするほど、あなた向けになります。';
      setHTML(recs, r.items.length ? html`${r.items.map(recCard)}` : emptyState('おすすめできる動画がまだありません。'));
      root.querySelector('[data-act="more-rec"]').hidden = r.items.length < limit || limit >= 60;
    } catch (e) { if (ctx.alive) setHTML(recs, errorHtml(e)); }
  }

  root.addEventListener('click', async (e) => {
    const tab = e.target.closest('[data-tab]');
    if (tab && root.contains(tab)) {   // switch recommendations in place: keep the scroll position
      e.preventDefault();
      kind = tab.dataset.tab;
      root.querySelectorAll('[data-tab]').forEach((t) => { const on = t === tab; t.classList.toggle('on', on); t.setAttribute('aria-selected', String(on)); });
      history.replaceState(null, '', `#/home${kind ? '?k=' + kind : ''}`);
      limit = 20;
      recs.style.minHeight = `${recs.offsetHeight}px`;   // no jump while the new list loads
      await loadRecs();
      recs.style.minHeight = '';
      return;
    }
    const b = e.target.closest('[data-act],[data-saved]');
    if (!b || !root.contains(b)) return;
    if (b.dataset.saved) { api(`/api/saved/${b.dataset.saved}/seen`, { method: 'POST' }).catch(() => {}); return; }
    const act = b.dataset.act;
    if (act === 'hide-rec') {
      b.disabled = true;
      try {
        await api(`/api/recommend/hide/${b.dataset.id}`, { method: 'POST' });
        b.closest('.card')?.remove();
        toast('この動画と似たものを減らします');
      } catch (err) { errToast(err); b.disabled = false; }
    } else if (act === 'del-saved') {
      if (!confirm('この保存条件を削除しますか？')) return;
      try { await api(`/api/saved/${b.dataset.id}`, { method: 'DELETE' }); b.closest('li')?.remove(); } catch (err) { errToast(err); }
    } else if (act === 'cont-del') {
      let gone = {};
      try { gone = JSON.parse(localStorage.getItem(CONT_HIDE) || '{}'); } catch { /* ignore */ }
      gone[b.dataset.id] = Number(b.dataset.t);
      localStorage.setItem(CONT_HIDE, JSON.stringify(gone));
      const sec = b.closest('.cont-block');
      b.closest('.card')?.remove();
      if (sec && !sec.querySelector('.card')) sec.remove();
      toast('「続きから見る」から外しました（もう一度見るとまた出ます）');
    } else if (act === 'more-rec') {
      limit = Math.min(limit + 20, 60);
      loadRecs();
    }
  });

  await Promise.all([loadTop(), loadRecs()]);
}
