// #/search
import { html, setHTML, qs, errToast, toast, formSheet, openSheet } from './util.js';
import {
  api, state, entries, traitLabel, kindLabel, levelLabel, ageLabel, countryLabel, topicLabel, actionLabel, sourceLabel, traitValueLabel,
} from './api.js';
import { videoCard, attachPickers, fencerPicker, emptyState, errorHtml } from './components.js';

// Keys kept in the hash. `fn` is the fencer display name (hash only, never sent as-is).
const MULTI = ['ev', 'kind', 'level', 'age', 'tag'];
const EVENTS = { ME: '男子エペ', WE: '女子エペ', MF: '男子フルーレ', WF: '女子フルーレ', MS: '男子サーブル', WS: '女子サーブル' };
const SINGLE = ['q', 'year_from', 'year_to', 'country', 'lang', 'any_hand', 'any_grip', 'fencer', 'fn', 'action', 'hdiff', 'min_source', 'fav', 'sort', 'seed',
  'a_hand', 'a_grip', 'a_style', 'a_pommeling', 'b_hand', 'b_grip', 'b_style', 'b_pommeling'];
const SIDE_TRAITS = ['hand', 'grip', 'style', 'pommeling'];
const PER = 20;
const HDIFF = { big: '大きい（10cm以上）', some: 'ある（5cm以上）', same: 'ほぼ同じ（5cm未満）' };

function readFilters(query) {
  const f = {};
  for (const k of SINGLE) f[k] = query.get(k) || '';
  for (const k of MULTI) f[k] = (query.get(k) || '').split(',').filter(Boolean);
  return f;
}

/** Filters -> /api/videos query (without page/per). */
export function apiQuery(f) {
  const o = {};
  for (const k of SINGLE) if (k !== 'fn' && k !== 'fencer') o[k] = f[k];
  for (const k of MULTI) o[k] = f[k];
  if (f.fencer) o.fencer = f.fencer;
  else if (f.fn) o.fencer_q = f.fn;
  return qs(o);
}

const hashQuery = (f) => qs(f);
const newSeed = () => String(1 + Math.floor(Math.random() * 999999));

function countActive(f) {
  let n = 0;
  for (const k of SINGLE) if (f[k] && !['q', 'sort', 'fn', 'seed'].includes(k)) n++;
  if (!f.fencer && f.fn) n++;
  for (const k of MULTI) if (f[k].length) n++;
  return n;
}

function chipChecks(name, map, selected) {
  return html`<div class="chips" role="group">${entries(map).map(([k, label]) => html`<label class="chip-check">
    <input type="checkbox" name="${name}" value="${k}" ${selected.includes(k) ? 'checked' : ''}><span>${label}</span></label>`)}</div>`;
}

function select(name, map, value, { empty = '指定なし', label } = {}) {
  const id = 'f-' + name;
  return html`<div class="field"><label for="${id}">${label}</label>
    <select id="${id}" name="${name}"><option value="">${empty}</option>
    ${entries(map).map(([k, l]) => html`<option value="${k}" ${value === k ? 'selected' : ''}>${l}</option>`)}</select></div>`;
}

/** Japanese-named countries first (日本 at the top), the rest by code. */
const v_langs = () => state.vocab?.langs || {};

function countryOpts(v) {
  const c = v.countries || {};
  const keys = Object.keys(c).sort((a, b) => (a === 'JPN' ? -1 : b === 'JPN' ? 1 : c[a].localeCompare(c[b], 'ja')));
  return Object.fromEntries(keys.map((k) => [k, `${c[k]}（${k}）`]));
}

function sideFields(side, f) {
  const tr = state.vocab?.traits || {};
  return html`<fieldset class="side side-${side}"><legend>選手${side.toUpperCase()}</legend>
    ${SIDE_TRAITS.map((t) => select(`${side}_${t}`, tr[t]?.values, f[`${side}_${t}`], { label: traitLabel(t) }))}
  </fieldset>`;
}

function activeChips(f) {
  const chips = [];
  const add = (key, label, val) => chips.push(html`<button type="button" class="chip on" data-act="rm" data-key="${key}" data-val="${val ?? ''}" aria-label="${label} を解除">${label} ×</button>`);
  for (const k of MULTI) for (const v of f[k]) add(k, k === 'ev' ? EVENTS[v] || v : k === 'kind' ? kindLabel(v) : k === 'level' ? levelLabel(v) : k === 'age' ? ageLabel(v) : topicLabel(v), v);
  if (f.year_from || f.year_to) add('year', `${f.year_from || ''}〜${f.year_to || ''}年`);
  if (f.country) add('country', `国籍: ${countryLabel(f.country)}`);
  if (f.lang) add('lang', `言語: ${(v_langs()[f.lang]) || f.lang}`);
  if (f.any_hand) add('any_hand', `利き手: ${traitValueLabel('hand', f.any_hand)}`);
  if (f.any_grip) add('any_grip', `グリップ: ${traitValueLabel('grip', f.any_grip)}`);
  if (f.fencer || f.fn) add('fencer', `選手: ${f.fn || '#' + f.fencer}`);
  if (f.action) add('action', `技術: ${actionLabel(f.action)}`);
  if (HDIFF[f.hdiff]) add('hdiff', `身長差: ${HDIFF[f.hdiff]}`);
  for (const s of ['a', 'b']) {
    const parts = SIDE_TRAITS.filter((t) => f[`${s}_${t}`]).map((t) => traitValueLabel(t, f[`${s}_${t}`]));
    if (parts.length) add(`side_${s}`, `${s.toUpperCase()}: ${parts.join('・')}`);
  }
  if (f.min_source) add('min_source', `信頼度: ${sourceLabel(f.min_source)}以上`);
  if (f.fav) add('fav', 'お気に入りのみ');
  return chips;
}

export async function searchView(root, params, query, ctx) {
  const v = state.vocab || {};
  const f = readFilters(query);
  const nActive = countActive(f);
  const open = query.get('open') === '1';
  const aq = apiQuery(f);
  const srcMap = {};
  for (const k of ['official', 'verified', 'ai']) if (v.sources?.[k]) srcMap[k] = `${v.sources[k]}以上`;
  const sortMap = { relevance: 'おすすめ順', new: '新しい順', old: '古い順', duration: '長さ順', random: 'ランダム' };

  setHTML(root, html`<section class="search">
    <form class="search-form" role="search">
      <div class="search-bar">
        <input type="search" name="q" value="${f.q}" aria-label="キーワード" placeholder="タイトル・選手名・要約で検索" enterkeyhint="search">
        <button type="submit" class="btn primary">検索</button>
      </div>
      <div class="toolbar">
        <button type="button" class="btn" data-act="toggle" aria-expanded="${open}" aria-controls="filters">絞り込み${nActive ? html` <span class="count">${nActive}</span>` : ''}</button>
        <label class="sr-only" for="f-sort">並び順</label>
        <select id="f-sort" name="sort" data-autosubmit>${Object.entries(sortMap).map(([k, l]) => html`<option value="${k}" ${(f.sort || 'relevance') === k ? 'selected' : ''}>${l}</option>`)}</select>
        <input type="hidden" name="seed" value="${f.seed}">
        ${f.sort === 'random' ? html`<button type="button" class="btn small" data-act="reshuffle" aria-label="ランダムの順番を混ぜ直す">🎲 混ぜ直す</button>` : ''}
        ${nActive || f.q ? html`<button type="button" class="btn small" data-act="save-search">☆ 条件を保存</button>` : ''}
        <span class="spacer"></span>
        <button type="button" class="btn small ghost" data-act="export" aria-label="この結果を書き出す">書き出し</button>
      </div>
      <div class="saved-chips" id="saved-chips"></div>
      <div class="active-filters">${activeChips(f)}</div>
      <div id="filters" class="filters" ${open ? '' : 'hidden'}>
        <div class="fgroup"><h3>種別</h3>${chipChecks('kind', Object.fromEntries(Object.entries(v.kinds || {}).filter(([k]) => k !== 'club')), f.kind)}</div>
        <div class="fgroup"><h3>大会の規模</h3>${chipChecks('level', Object.fromEntries(Object.entries(v.levels || {}).filter(([k]) => k !== 'JR')), f.level)}</div>
        <div class="fgroup"><h3>種目 <span class="muted small">（指定なし＝男子エペ）</span></h3>${chipChecks('ev', EVENTS, f.ev)}</div>
        <div class="fgroup"><h3>年齢区分</h3>${chipChecks('age', v.ages, f.age)}</div>
        <div class="fgroup row2">
          ${select('country', countryOpts(v), f.country, { label: '国籍（どちらかの選手）' })}
          ${select('any_hand', v.traits?.hand?.values, f.any_hand, { label: '利き手（どちらかの選手）' })}
        </div>
        <div class="fgroup row2">
          ${select('any_grip', v.traits?.grip?.values, f.any_grip, { label: 'グリップ（どちらかの選手）' })}
          ${select('lang', v.langs, f.lang, { label: '言語（タイトル・音声）' })}
        </div>
        <div class="fgroup">
          <span class="hint">グリップは AI 解析済みの試合のみ。言語はタイトルの文字や YouTube の設定からの推定です。</span>
        </div>
        <div class="fgroup row2">
          <div class="field"><label for="f-yf">年（から）</label><input id="f-yf" type="number" inputmode="numeric" name="year_from" min="1950" max="2100" value="${f.year_from}"></div>
          <div class="field"><label for="f-yt">年（まで）</label><input id="f-yt" type="number" inputmode="numeric" name="year_to" min="1950" max="2100" value="${f.year_to}"></div>
        </div>
        <div class="fgroup">${fencerPicker('fencer', '選手', f.fencer ? { id: f.fencer, name: f.fn || '' } : null, { textName: 'fn', textValue: f.fn })}</div>
        <div class="fgroup"><h3>レッスン・解説テーマ</h3>${chipChecks('tag', v.lesson_topics, f.tag)}</div>
        <div class="fgroup">${select('action', v.actions, f.action, { label: '技術（得点場面）' })}</div>
        <div class="fgroup">${select('hdiff', HDIFF, f.hdiff, { label: '身長差' })}
          <span class="hint">登録された身長（FIE・Wikidata）がある試合はその差で、ない試合は AI が映像で比べた結果で判定します。</span></div>
        <div class="fgroup matchup"><h3>組み合わせ検索</h3>
          <p class="hint">例: 左利き・フレンチ vs 右利き・ピストル（A/B の順は問いません）</p>
          <div class="sides">${sideFields('a', f)}<div class="vs" aria-hidden="true">vs</div>${sideFields('b', f)}</div>
        </div>
        <div class="fgroup row2">
          ${select('min_source', srcMap, f.min_source, { label: '信頼度', empty: '指定なし（AI推定を含む）' })}
          <div class="field"><span class="label">&nbsp;</span><label class="check"><input type="checkbox" name="fav" value="1" ${f.fav ? 'checked' : ''}> お気に入りのみ</label></div>
        </div>
        <div class="form-actions sticky-actions">
          <button type="button" class="btn" data-act="clear">クリア</button>
          <button type="submit" class="btn primary">この条件で検索</button>
        </div>
      </div>
    </form>
    <div class="results-meta" aria-live="polite"></div>
    <div class="cards"></div>
    <div class="more-wrap"><button type="button" class="btn more" data-act="more" hidden>もっと見る</button></div>
  </section>`);

  const form = root.querySelector('form');
  const cards = root.querySelector('.cards');
  const meta = root.querySelector('.results-meta');
  const moreBtn = root.querySelector('.more');
  const filters = root.querySelector('#filters');
  attachPickers(root);

  const go = (nf, keepOpen = false) => {
    const q = hashQuery(nf);
    location.hash = '#/search' + (q || keepOpen ? '?' + q + (keepOpen ? (q ? '&' : '') + 'open=1' : '') : '');
  };

  const collect = () => {
    const fd = new FormData(form);
    const nf = {};
    for (const k of SINGLE) nf[k] = (fd.get(k) || '').toString().trim();
    for (const k of MULTI) nf[k] = fd.getAll(k).map(String);
    if (nf.sort === 'relevance') nf.sort = '';
    if (nf.sort !== 'random') nf.seed = '';
    else if (!nf.seed) nf.seed = newSeed();
    return nf;
  };

  form.addEventListener('submit', (e) => { e.preventDefault(); go(collect()); });
  form.querySelector('[data-autosubmit]').addEventListener('change', () => go(collect(), !filters.hidden));

  root.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]');
    if (!b || !root.contains(b)) return;
    const act = b.dataset.act;
    if (act === 'toggle') {
      filters.hidden = !filters.hidden;
      b.setAttribute('aria-expanded', String(!filters.hidden));
      if (!filters.hidden) filters.querySelector('input,select')?.focus();
    } else if (act === 'clear') {
      go({ q: f.q }, true);
    } else if (act === 'rm') {
      const nf = { ...f, ev: [...f.ev], kind: [...f.kind], level: [...f.level], age: [...f.age], tag: [...f.tag] };
      const key = b.dataset.key;
      if (MULTI.includes(key)) nf[key] = nf[key].filter((x) => x !== b.dataset.val);
      else if (key === 'year') { nf.year_from = ''; nf.year_to = ''; }
      else if (key === 'fencer') { nf.fencer = ''; nf.fn = ''; }
      else if (key.startsWith('side_')) { const s = key.slice(5); for (const t of SIDE_TRAITS) nf[`${s}_${t}`] = ''; }
      else nf[key] = '';
      go(nf);
    } else if (act === 'more') {
      loadPage();
    } else if (act === 'export') {
      const q = aq ? '&' + aq : '';
      openSheet({ title: '検索結果を書き出す', body: html`<p class="hint">今の条件で見つかった動画の一覧をダウンロードします。</p>
        <a class="btn block primary" href="/api/export?format=xlsx${q}" download data-sheet-close>Excel（.xlsx）</a>
        <a class="btn block" href="/api/export?format=csv${q}" download data-sheet-close>CSV</a>` });
    } else if (act === 'reshuffle') {
      go({ ...f, seed: newSeed() });
    } else if (act === 'save-search') {
      const chipsText = [...root.querySelectorAll('.active-filters .chip')].map((c) => c.textContent.replace(/\s*×\s*$/, '').trim());
      const guess = [f.q, ...chipsText].filter(Boolean).join(' / ').slice(0, 60);
      formSheet({
        title: '検索条件を保存',
        fields: html`<div class="field"><label for="ss-name">名前</label>
          <input id="ss-name" name="name" maxlength="60" required value="${guess}"></div>
          <p class="hint">ホーム画面に並び、新しい動画が増えると「新着」の数が出ます。保存した条件はおすすめにも使われます。</p>`,
        submitLabel: '保存',
        async onSubmit(fd) {
          const nq = { ...f };
          delete nq.sort;
          await api('/api/saved', { method: 'POST', body: { name: String(fd.get('name') || '').trim(), query: hashQuery(nq) } });
          toast('保存しました（ホームに表示されます）');
          loadSaved();
        },
      });
    }
  });

  // ---- results ----
  let page = 0, total = 0, loaded = 0, loading = false;
  async function loadPage() {
    if (loading) return;
    loading = true;
    moreBtn.disabled = true;
    moreBtn.textContent = '読み込み中…';
    try {
      const r = await api(`/api/videos?${aq ? aq + '&' : ''}page=${page + 1}&per=${PER}`);
      if (!ctx.alive) return;
      page += 1;
      total = r.total ?? 0;
      const items = r.items || [];
      loaded += items.length;
      cards.insertAdjacentHTML('beforeend', html`${items.map((it) => videoCard(it))}`.s);
      meta.textContent = `${total.toLocaleString()} 件`;
      if (!loaded) setHTML(cards, emptyState('条件に一致する動画はありません。'));
      moreBtn.hidden = loaded >= total || !items.length;
    } catch (err) {
      if (!ctx.alive) return;
      if (page === 0) setHTML(cards, errorHtml(err)); else errToast(err);
    } finally {
      loading = false;
      moreBtn.disabled = false;
      moreBtn.textContent = 'もっと見る';
    }
  }

  if ('IntersectionObserver' in window) {
    const io = new IntersectionObserver((ents) => {
      if (ents.some((x) => x.isIntersecting) && !moreBtn.hidden) loadPage();
    }, { rootMargin: '400px' });
    io.observe(moreBtn);
    ctx.onCleanup(() => io.disconnect());
  }
  async function loadSaved() {
    try {
      const list = await api('/api/saved');
      if (!ctx.alive || !list.length) return;
      const box = root.querySelector('#saved-chips');
      setHTML(box, html`<span class="muted small">保存:</span>${list.slice(0, 12).map((s) => html`<a class="chip" href="#/search?${s.query}"
        data-saved="${s.id}">${s.name}${s.new ? html` <span class="badge new">${s.new}</span>` : ''}</a>`)}`);
      box.onclick = (e) => {
        const a = e.target.closest('[data-saved]');
        if (a) api(`/api/saved/${a.dataset.saved}/seen`, { method: 'POST' }).catch(() => {});
      };
    } catch { /* optional */ }
  }
  loadSaved();
  meta.textContent = '検索中…';
  await loadPage();
}
