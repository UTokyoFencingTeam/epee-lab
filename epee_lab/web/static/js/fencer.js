// #/fencer/{id}
import { html, setHTML, fmtT, safeUrl } from './util.js';
import { api, state, entries, actionLabel, traitLabel, traitValueLabel, handLabel } from './api.js';
import { ccBadge, srcBadge, fencerHtml, scoreHtml, officialLine, errorHtml, loadingHtml, emptyState } from './components.js';

export async function fencerView(root, { id }, query, ctx) {
  setHTML(root, loadingHtml());
  let d;
  try { d = await api(`/api/fencers/${encodeURIComponent(id)}`); }
  catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  const f = d.fencer || {};
  document.title = `${f.name} - Épée Lab`;
  const summary = d.summary || {};
  // summary[trait] = [{value,count,best_source}] sorted by count (most frequent first)
  const rowsOf = (k) => (Array.isArray(summary[k]) ? summary[k] : []);
  const traitKeys = [...entries(state.vocab?.traits).map(([k]) => k), ...Object.keys(summary)]
    .filter((k, i, a) => a.indexOf(k) === i && rowsOf(k).length);
  const bouts = d.bouts || [];
  const boutById = new Map(bouts.map((b) => [b.id, b]));
  // official FIE results (elimination bouts, newest first) + head-to-head per opponent
  const off = d.official || null;
  const obouts = off?.bouts || [];
  const h2hMap = new Map();
  for (const o of obouts) {
    if (o.won == null) continue;
    const key = o.opponent?.fie_id ?? o.opponent?.name;
    const x = h2hMap.get(key) || { opp: o.opponent || {}, w: 0, l: 0 };
    if (o.won) x.w += 1; else x.l += 1;
    h2hMap.set(key, x);
  }
  const h2h = [...h2hMap.values()].sort((a, b) => (b.w + b.l) - (a.w + a.l) || String(a.opp.name).localeCompare(String(b.opp.name)));
  const handOfficial = f.hand && (!f.hand_source || f.hand_source === 'official' || f.hand_source === 'fie');

  setHTML(root, html`<section class="fencer-page">
    <header class="block">
      <h1>${f.name}</h1>
      ${f.name_ja ? html`<p class="muted">${f.name_ja}</p>` : ''}
      <dl class="profile">
        <dt>国</dt><dd>${ccBadge(f.country) || '-'}</dd>
        <dt>利き手</dt><dd>${f.hand ? html`<span class="hand hand-${f.hand}">${handLabel(f.hand)}</span>
          ${handOfficial ? html`<span class="src src-official static">FIE公式</span>` : srcBadge(f.hand_source)}` : html`<span class="muted">未登録</span>`}</dd>
        ${f.height >= 150 && f.height <= 215 ? html`<dt>身長</dt><dd>${f.height}cm <span class="muted small">（${f.height_source === 'wikidata' ? 'Wikidata' : 'FIE'}）</span></dd>` : ''}
        ${f.fie_id ? html`<dt>FIE</dt><dd><a href="${safeUrl('https://fie.org/athletes/' + encodeURIComponent(f.fie_id))}" target="_blank" rel="noopener noreferrer">FIE ID ${f.fie_id} ↗</a></dd>` : ''}
        ${f.rank ? html`<dt>ランキング</dt><dd>${f.rank}</dd>` : ''}
        <dt>試合数</dt><dd>${f.n_bouts ?? bouts.length}</dd>
      </dl>
      <a class="btn" href="#/search?fencer=${encodeURIComponent(f.id)}&fn=${encodeURIComponent(f.name || '')}">この選手の動画を検索</a>
    </header>

    <section class="block"><h2>特徴のまとめ</h2>
      ${traitKeys.length ? html`<table class="table"><thead><tr><th>項目</th><th>値</th><th>件数</th><th>最良の情報源</th></tr></thead>
        <tbody>${traitKeys.flatMap((k) => rowsOf(k).map((s, i, a) => html`<tr>
          ${i === 0 ? html`<th scope="row" rowspan="${a.length}">${traitLabel(k)}</th>` : ''}
          <td>${k === 'favorite_actions' ? actionLabel(s.value) : traitValueLabel(k, s.value)}</td><td>${s.count ?? ''}</td>
          <td>${srcBadge(s.best_source)}</td></tr>`))}</tbody></table>` : emptyState('特徴データはまだありません。')}
      ${(d.traits || []).length ? html`<details><summary>観察記録（${d.traits.length}件）</summary>
        <ul class="trait-obs">${d.traits.map((t) => {
          const b = boutById.get(t.bout_id);
          return html`<li><strong>${traitLabel(t.trait)}</strong>: ${traitValueLabel(t.trait, t.value)} ${srcBadge(t.source, t.confidence, t.evidence)}
            ${t.video_id ? html`<a class="ts" href="#/video/${t.video_id}${b ? '?t=' + (b.t_start ?? 0) : ''}">▶ ${b ? fmtT(b.t_start) : '動画'}</a>` : ''}
            ${t.detail_ja ? html`<div class="detail">${t.detail_ja}</div>` : ''}</li>`;
        })}</ul></details>` : ''}
    </section>

    <section class="block"><h2>試合 <span class="muted small">${bouts.length}</span></h2>
      ${bouts.length ? html`<ul class="fbouts">${bouts.map((b) => html`<li>
        <a class="ts" href="#/video/${b.video_id}?t=${b.t_start ?? 0}">▶ ${fmtT(b.t_start)}</a>
        ${b.round ? html`<span class="round">${b.round}</span>` : ''}
        <span class="bout-line">${fencerHtml(b.fencer_a, b.fencer_a_raw)} ${scoreHtml(b)} ${fencerHtml(b.fencer_b, b.fencer_b_raw)}</span>
        ${srcBadge(b.source, b.confidence, b.evidence)}
        ${officialLine(b.official)}
        ${b.video_title ? html`<div class="muted small">${b.video_title}</div>` : ''}</li>`)}</ul>` : emptyState('試合はまだありません。')}
    </section>

    ${off ? html`<section class="block"><h2>公式戦績 <span class="src src-official static">FIE公式</span></h2>
      <p class="official-rec"><strong>${off.wins}勝 ${off.losses}敗</strong><span class="muted small">（トーナメント）</span>
        ${off.pool_wins + off.pool_losses ? html`<span class="muted small">プール ${off.pool_wins}勝 ${off.pool_losses}敗</span>` : ''}</p>
      ${h2h.length ? html`<details><summary>対戦成績（相手別・${h2h.length}人）</summary>
        <ul class="fbouts h2h">${h2h.map((x) => html`<li>
          ${x.opp.id ? html`<a href="#/fencer/${x.opp.id}">${x.opp.name}</a>` : html`<span>${x.opp.name}</span>`} ${ccBadge(x.opp.country)}
          <span class="score small">${x.w}勝 ${x.l}敗</span></li>`)}</ul></details>` : ''}
      ${obouts.length ? html`<details ${obouts.length <= 12 ? 'open' : ''}><summary>試合結果（新しい順・${obouts.length}件）</summary>
        <ul class="fbouts obouts">${obouts.map((o) => html`<li>
          <span class="wl ${o.won == null ? '' : (o.won ? 'win' : 'loss')}">${o.won == null ? '-' : (o.won ? '勝' : '負')}</span>
          ${o.round ? html`<span class="round">${o.round}</span>` : ''}
          <span class="score small">${o.score ?? '-'}–${o.opp_score ?? '-'}</span>
          <span>vs ${o.opponent?.id ? html`<a href="#/fencer/${o.opponent.id}">${o.opponent.name}</a>` : html`<span>${o.opponent?.name || '不明'}</span>`} ${ccBadge(o.opponent?.country)}</span>
          ${o.video_id ? html`<a class="ts" href="#/video/${o.video_id}?t=${o.t_start ?? 0}">▶ 動画</a>` : ''}
          <a class="muted small" href="${safeUrl(o.url)}" target="_blank" rel="noopener noreferrer">${[o.competition_name, o.city, o.date].filter(Boolean).join(' · ')} ↗</a>
        </li>`)}</ul></details>` : ''}
    </section>` : ''}
  </section>`);
}
