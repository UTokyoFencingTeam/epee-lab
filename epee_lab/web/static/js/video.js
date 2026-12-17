// #/video/{id}  — sticky YouTube player, bouts, traits, touches, notes, admin inline editing.
import {
  html, setHTML, fmtT, fmtDur, fmtDate, fmtDateTime, parseT, toast, errToast, formSheet,
  shareLink, numOrNull, safeUrl,
} from './util.js';
import {
  api, state, isAdmin, entries, actionLabel, targetLabel, traitLabel, traitValueLabel, topicLabel,
} from './api.js';
import {
  kindBadge, statusBadge, favBtn, srcBadge, fencerHtml, scoreHtml, officialLine, tagChips, compMeta, videoCard,
  attachPickers, fencerPicker, errorHtml, loadingHtml, outLink,
} from './components.js';
import { reasonLine } from './home.js';
import { createPlayer, destroyPlayer, curTime, muteWanted } from './player.js';
import { discordStatus, shareSheet, postToDiscord, discordCheck } from './discord.js';

const HISTORY_EVERY_MS = 10000;   // D1 writes are free up to 100k/day: plenty at this rate

export async function videoView(root, { id }, query, ctx) {
  const start = Math.max(0, parseInt(query.get('t'), 10) || 0);
  setHTML(root, html`<div class="video-page">
    <div class="player-sticky"><div class="player-box" id="pbox" aria-label="動画プレイヤー"></div>
      <div class="player-bar">
        <button type="button" class="btn small primary" data-act="note-here">⏱ ここにメモ</button>
        <button type="button" class="btn small" data-act="notes-jump">メモ一覧 <span id="note-count" class="muted"></span></button>
        <button type="button" class="btn small" data-act="mute" id="mute-btn" aria-pressed="${muteWanted() ? 'true' : 'false'}" aria-label="${muteWanted() ? '消音中' : '音あり'}">${muteWanted() ? '🔇' : '🔊'}</button>
        <button type="button" class="btn small" data-act="slow" id="slow-btn" aria-expanded="false" aria-controls="slow-panel">🐢 スロー</button>
      </div>
      <button type="button" class="slow-fab" data-act="slow-fab" id="slow-fab" aria-label="直前5秒をスローでくり返す">↺<small>5秒<br>スロー</small></button>
      <div class="slow-panel" id="slow-panel" hidden>
        <div class="seg slow-rates" role="group" aria-label="再生の速さ">
          <button type="button" data-act="rate" data-r="0.25">0.25倍</button>
          <button type="button" data-act="rate" data-r="0.5">0.5倍</button>
          <button type="button" data-act="rate" data-r="1" class="on" aria-pressed="true">等速</button>
        </div>
        <div class="slow-tools">
          <button type="button" class="btn small" data-act="step" data-d="-0.1" aria-label="0.1秒戻る">◀ 0.1秒</button>
          <button type="button" class="btn small primary" data-act="loop5" id="loop-btn">↺ 直前5秒をくり返す</button>
          <button type="button" class="btn small" data-act="step" data-d="0.1" aria-label="0.1秒進む">0.1秒 ▶</button>
        </div>
      </div></div>
    <div class="vbody">${loadingHtml()}</div></div>`);
  const pbox = root.querySelector('#pbox');
  const body = root.querySelector('.vbody');

  let d;
  let dst = { set: false };
  try { [d, dst] = await Promise.all([api(`/api/videos/${encodeURIComponent(id)}`), discordStatus()]); }
  catch (e) { if (ctx.alive) setHTML(body, errorHtml(e)); return; }
  if (!ctx.alive) return;
  document.title = `${d.video.title} - Épée Lab`;

  const vid = d.video.id;
  // the watched position feeds 「続きから見る」: saved every few seconds while playing, on pause, and when the
  // page is left or the phone switches to another app (keepalive: the request survives the page going away)
  let lastSent = null;
  const postHistory = (t, keepalive = false) => {
    t = Math.max(0, Math.floor(Number(t) || 0));
    if (t === lastSent) return;
    lastSent = t;
    api('/api/history', { method: 'POST', body: { video_id: vid, t }, keepalive }).catch(() => {});
  };
  const saveNow = (keepalive = false) => { if (player?.ready && player.time() > 0) postHistory(player.time(), keepalive); };
  const player = createPlayer(pbox, d.video.platform === 'drive' ? d.video : d.video.platform_id, start,
    { onState: (s) => { if (s === 2 || s === 0) saveNow(); } });
  postHistory(start);
  const iv = setInterval(() => { if (player.playing()) postHistory(player.time()); }, HISTORY_EVERY_MS);
  const onHide = () => { if (document.visibilityState === 'hidden') saveNow(true); };
  const onPageHide = () => saveNow(true);
  document.addEventListener('visibilitychange', onHide);
  window.addEventListener('pagehide', onPageHide);
  ctx.onCleanup(() => {
    clearInterval(iv);
    document.removeEventListener('visibilitychange', onHide);
    window.removeEventListener('pagehide', onPageHide);
    saveNow();
    destroyPlayer();
  });
  ctx.onSeek = (t) => history.replaceState(null, '', `#/video/${vid}?t=${t}`);

  // ---------- slow motion: speed, a repeating section, 0.1 s steps ----------
  const slowPanel = root.querySelector('#slow-panel');
  const slowBtn = root.querySelector('#slow-btn');
  const loopBtn = root.querySelector('#loop-btn');
  let loop = null;          // { a, b } seconds
  const LOOP_LABEL = '↺ 直前5秒をくり返す';
  const showRate = (r) => slowPanel.querySelectorAll('[data-act="rate"]').forEach((x) => {
    const on = Number(x.dataset.r) === r; x.classList.toggle('on', on); x.setAttribute('aria-pressed', String(on));
  });
  const setRate = (r) => { player.setRate?.(r); showRate(r); };
  const openSlow = (open) => {
    slowPanel.hidden = !open; slowBtn.setAttribute('aria-expanded', String(open)); slowBtn.classList.toggle('on', open);
  };
  const fab = root.querySelector('#slow-fab');
  const FAB_IDLE = fab.innerHTML;
  const stopLoop = () => {
    loop = null; loopBtn.textContent = LOOP_LABEL; loopBtn.classList.add('primary');
    fab.innerHTML = FAB_IDLE; fab.classList.remove('on'); fab.setAttribute('aria-label', '直前5秒をスローでくり返す');
  };
  const startLoop = (a, b) => {
    if (!player.canSlow) { toast('この動画はスロー再生に対応していません'); return; }
    loop = { a: Math.max(0, a), b };
    loopBtn.textContent = '■ くり返しを止める';
    loopBtn.title = `${fmtT(Math.floor(loop.a))}〜${fmtT(Math.ceil(b))} を0.25倍でくり返し中`;
    loopBtn.classList.remove('primary');
    fab.innerHTML = '■<small>止める</small>'; fab.classList.add('on'); fab.setAttribute('aria-label', 'くり返しを止める');
    openSlow(true);
    setRate(0.25);
    player.seekF(loop.a, true);
  };
  const loopIv = setInterval(() => {
    if (!loop || !player.ready) return;
    const t = player.timeF();
    if (t > loop.b + 3 || t < loop.a - 3) stopLoop();          // the user jumped elsewhere
    else if (t >= loop.b) player.seekF(loop.a, true);
  }, 120);
  ctx.onCleanup(() => clearInterval(loopIv));
  // keyboard (PC): S = repeat the last 5 s slowly / stop, , and . = 0.1 s steps
  const onKey = (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.target.closest?.('input, textarea, select, [contenteditable]')) return;
    const k = e.key.toLowerCase();
    if (k === 's') slowAct.loop5();
    else if (k === ',' || k === '.') slowAct.step({ dataset: { d: k === ',' ? '-0.1' : '0.1' } });
    else return;
    e.preventDefault();
  };
  document.addEventListener('keydown', onKey);
  ctx.onCleanup(() => document.removeEventListener('keydown', onKey));
  const slowAct = {
    slow: () => openSlow(slowPanel.hidden),
    rate: (b) => { if (!player.canSlow) { toast('この動画はスロー再生に対応していません'); return; } setRate(Number(b.dataset.r)); },
    loop5: () => { if (loop) { stopLoop(); setRate(1); return; } const t = player.timeF(); startLoop(t - 5, Math.max(t, 1)); },
    'slow-fab': () => slowAct.loop5(),
    step: (b) => {
      if (!player.canSlow) return;
      stopLoop(); player.pause();
      player.seekF(player.timeF() + Number(b.dataset.d), false);
    },
    // a scoring action: from 4 s before to 2 s after, at quarter speed
    'slow-at': (b) => { const t = Number(b.dataset.t) || 0; startLoop(t - 4, t + 2); root.querySelector('.player-sticky')?.scrollIntoView({ block: 'nearest' }); },
  };

  let noteT = null;
  // club videos are reviewed as a team → notes default to 「みんなに公開」; research videos default to private
  const isClub = d.video.kind === 'club';
  if (isClub) {   // a club video belongs to the 「部内」 tab, not 「検索」
    document.querySelectorAll('.tabbar a').forEach((a) => {
      if (a.dataset.tab === 'club') a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
  }
  let sharedOn = isClub;

  const reload = async () => {
    try {
      d = await api(`/api/videos/${encodeURIComponent(id)}`);
      if (ctx.alive) render();
    } catch (e) { errToast(e); }
  };

  function render() {
    const v = d.video;
    const admin = isAdmin();
    const bouts = d.bouts || [];
    const club = v.kind === 'club';
    const { tops, replies } = noteTree();
    const nc = root.querySelector('#note-count');
    if (nc) nc.textContent = tops.length ? String(tops.length) : '';
    setHTML(body, html`
      <header class="vhead">
        <h1 class="vtitle">${v.title}</h1>
        <div class="meta">${kindBadge(v.kind, v.kind_source)} ${statusBadge(v)}
          ${club ? html`${v.played_on ? html`<span>実施日 ${v.played_on.replaceAll('-', '/')}</span>` : ''}
            <span class="muted">追加: ${v.added_by_name || '（退会したメンバー）'}</span>` : html`<span>${compMeta(v)}</span>`}
          ${v.duration_s ? html`<span class="muted">${fmtDur(v.duration_s)}</span>` : ''}
          ${v.channel_title ? html`<span class="muted">${v.channel_title}</span>` : ''}
          ${v.epee_source === 'ai' && v.is_epee_men != null ? html`<span class="badge" title="${v.epee_note || ''}">${v.is_epee_men ? '男子エペ' : '男子エペ以外'}（AI推定）</span>` : ''}
          ${v.published_at && !club ? html`<span class="muted">公開 ${fmtDate(v.published_at)}</span>` : ''}</div>
        ${v.status && v.status !== 'ok' ? html`<p class="dead-note">この動画は再生できない可能性があります（${v.status}）。 ${outLink(v.url, 'YouTube で開く ↗')}</p>` : ''}
        <div class="actions">
          ${favBtn(v)}
          <button type="button" class="btn" data-act="share">共有</button>
          <button type="button" class="btn" data-act="addpl">＋ プレイリスト</button>
          <a class="btn" href="${safeUrl(v.url)}" target="_blank" rel="noopener noreferrer">${v.platform === 'drive' ? 'ドライブ ↗' : 'YouTube ↗'}</a>
          ${club ? html`<a class="btn" href="#/club">部内動画一覧</a>` : ''}
        </div>
        ${club ? '' : html`<p class="report-line"><button type="button" class="btn tiny" data-act="report">フェンシングと関係ない動画を報告</button></p>`}
        ${club && v.description ? html`<p class="desc club-memo">${v.description}</p>` : ''}
      </header>

      ${admin && !club ? adminVideoPanel(v) : ''}

      ${v.summary_ja || (admin && !club) ? html`<section class="block"><h2>要約</h2>
        ${v.summary_ja ? html`<p class="summary">${v.summary_ja}</p>` : html`<p class="muted">要約はまだありません。</p>`}
        ${admin ? html`<button type="button" class="btn small" data-act="summary-edit">要約を編集</button>` : ''}</section>` : ''}

      ${(v.tags?.length || (admin && !club)) ? html`<section class="block"><h2>タグ</h2>
        ${tagChips(v.tags, { removable: admin })}
        ${admin ? html`<form class="inline-form" data-form="tag-add">
          <label class="sr-only" for="tag-add">タグを追加</label>
          <select id="tag-add" name="tag" required><option value="">タグを追加…</option>
            ${entries(state.vocab?.lesson_topics).filter(([k]) => !(v.tags || []).some((t) => t.tag === k)).map(([k, l]) => html`<option value="${k}">${l}</option>`)}</select>
          <button class="btn small">追加</button></form>` : ''}</section>` : ''}

      ${bouts.length || !club ? html`<section class="block"><h2>試合 <span class="muted small">${bouts.length}</span></h2>
        ${bouts.length ? html`<ol class="bout-list">${bouts.map((b) => boutBlock(b, admin))}</ol>` : html`<p class="muted">試合情報はありません。</p>`}
        ${admin ? html`<button type="button" class="btn" data-act="bout-add">＋ 試合を追加（現在位置から）</button>` : ''}
      </section>` : ''}

      <section class="block" id="notes-sec"><h2>${club ? 'レビュー・アドバイス' : 'メモ'} <span class="muted small">${tops.length}</span></h2>
        <p class="muted small">時間をタップするとその場面から再生します。「みんなに公開」のメモは部員全員に表示され、返信できます。</p>
        ${tops.length ? html`<ul class="notes">${tops.map((n) => noteItem(n, replies.get(n.id) || []))}</ul>`
    : html`<p class="muted">${club ? 'まだメモはありません。気づいた場面で「⏱ ここにメモ」を押してください。' : 'メモはまだありません。'}</p>`}
        <form class="note-form" data-form="note-add">
          <label for="note-body">再生位置にメモを追加</label>
          <textarea id="note-body" name="body" rows="3" required placeholder="${club ? 'アドバイスや気づいたことを書く' : '気づいたことを書く'}"></textarea>
          <div class="row">
            <button type="button" class="btn small" data-act="note-t" aria-label="メモの位置を現在位置に更新">位置 ${fmtT(noteT ?? curTime())}</button>
            ${sharedCheck(sharedOn)}
            ${discordCheck(dst)}
            <span class="spacer"></span>
            <button class="btn primary">メモを追加</button>
          </div>
        </form>
      </section>

      ${v.description && !club ? html`<section class="block"><details><summary>動画の説明</summary><p class="desc">${v.description}</p></details></section>` : ''}

      ${(d.related || []).length ? html`<section class="block"><h2>似た動画</h2><div class="cards compact">${d.related.map((r) => videoCard(r, { extra: reasonLine(r) }))}</div></section>` : ''}
    `);
  }

  function adminVideoPanel(v) {
    const ep = v.is_epee_men;
    return html`<section class="block admin-panel" aria-label="管理">
      <h2>管理</h2>
      <div class="row wrap">
        <label for="adm-kind">種別</label>
        <select id="adm-kind" data-change="kind">${entries(state.vocab?.kinds).filter(([k]) => k !== 'club').map(([k, l]) => html`<option value="${k}" ${v.kind === k ? 'selected' : ''}>${l}</option>`)}</select>
        <span class="label">男子エペ</span>
        <button type="button" class="btn small${ep === true || ep === 1 ? ' on' : ''}" data-act="epee" data-val="1" aria-pressed="${ep === true || ep === 1}">はい</button>
        <button type="button" class="btn small${ep === false || ep === 0 ? ' on' : ''}" data-act="epee" data-val="0" aria-pressed="${ep === false || ep === 0}">いいえ</button>
      </div>
      <p class="muted small">分析状態: ${v.analysis_state || '-'}</p>
    </section>`;
  }

  function sideName(b, side) {
    const f = side === 'a' ? b.fencer_a : b.fencer_b;
    return f?.name || (side === 'a' ? b.fencer_a_raw : b.fencer_b_raw) || side.toUpperCase();
  }

  function scorerName(t, b) {
    const s = String(t.scorer ?? '').toLowerCase();
    if (s === 'a') return sideName(b, 'a');
    if (s === 'b') return sideName(b, 'b');
    if (s === 'double') return '両者（ダブル）';
    if (s === 'none' || !s) return '—';
    return String(t.scorer);
  }

  function traitRow(t, admin) {
    return html`<li class="trait">
      <span class="tk">${traitLabel(t.trait)}</span>
      <span class="tv">${traitValueLabel(t.trait, t.value)}</span>
      ${srcBadge(t.source, t.confidence, t.evidence)}
      ${t.detail_ja ? html`<div class="detail">${t.detail_ja}</div>` : ''}
      ${admin ? html`<div class="adm">
        ${t.source !== 'verified' && t.source !== 'official' ? html`<button type="button" class="btn tiny ok" data-act="trait-verify" data-id="${t.id}">確認済みにする</button>` : ''}
        <button type="button" class="btn tiny" data-act="trait-edit" data-id="${t.id}">編集</button>
        <button type="button" class="btn tiny danger" data-act="trait-del" data-id="${t.id}">削除</button></div>` : ''}
    </li>`;
  }

  function heightLine(b) {
    const ha = b.fencer_a?.height, hb = b.fencer_b?.height;
    if (!ha || !hb) return '';
    const src = [b.fencer_a.height_source, b.fencer_b.height_source].includes('wikidata') ? 'FIE・Wikidata' : 'FIE';
    return html`<div class="muted small">身長 ${ha}cm vs ${hb}cm（差 ${Math.abs(ha - hb)}cm・${src}）</div>`;
  }

  function boutBlock(b, admin) {
    const traits = b.traits || [];
    const groups = [];
    for (const side of ['a', 'b']) {
      const f = side === 'a' ? b.fencer_a : b.fencer_b;
      // traits carry side A/B (works even when the fencer name is unresolved); fall back to fencer_id
      const S = side.toUpperCase();
      const ts = traits.filter((t) => (t.side ? t.side === S : (f && t.fencer_id === f.id)));
      groups.push({ side, f, ts });
    }
    const grouped = new Set(groups.flatMap((g) => g.ts));
    const other = traits.filter((t) => !grouped.has(t));
    const touches = [...(b.touches || [])].sort((x, y) => (x.t ?? 0) - (y.t ?? 0));
    return html`<li class="bout" id="bout-${b.id}">
      <div class="bout-head">
        <button type="button" class="ts" data-seek="${b.t_start ?? 0}" aria-label="${fmtT(b.t_start)} へ移動">▶ ${fmtT(b.t_start)}</button>
        ${b.round ? html`<span class="round">${b.round}</span>` : ''}
        ${srcBadge(b.source, b.confidence, b.evidence)}
        ${b.needs_review ? html`<span class="badge dead" title="${b.review_note || ''}">要確認</span>` : ''}
      </div>
      ${b.needs_review && b.review_note ? html`<div class="muted small">⚠ ${b.review_note}</div>` : ''}
      <div class="bout-line big">${fencerHtml(b.fencer_a, b.fencer_a_raw)} ${scoreHtml(b)} ${fencerHtml(b.fencer_b, b.fencer_b_raw)}</div>
      ${officialLine(b.official)}
      ${heightLine(b)}
      ${b.t_end != null ? html`<div class="muted small">${fmtT(b.t_start)} 〜 ${fmtT(b.t_end)}</div>` : ''}
      ${admin ? html`<div class="adm">
        ${b.source !== 'verified' && b.source !== 'official' ? html`<button type="button" class="btn tiny ok" data-act="bout-verify" data-id="${b.id}">確認済みにする</button>` : ''}
        <button type="button" class="btn tiny" data-act="bout-edit" data-id="${b.id}">編集</button>
        <button type="button" class="btn tiny danger" data-act="bout-del" data-id="${b.id}">削除</button></div>` : ''}

      ${traits.length || admin ? html`<div class="traits">
        ${groups.map((g) => (g.ts.length || (admin && g.f)) ? html`<div class="trait-group">
          <h3>${g.f ? g.f.name : sideName(b, g.side)} の特徴</h3>
          <ul>${g.ts.map((t) => traitRow(t, admin))}</ul>
          ${admin && g.f ? html`<button type="button" class="btn tiny" data-act="trait-add" data-bout="${b.id}" data-fencer="${g.f.id}">＋ 特徴を追加</button>` : ''}
        </div>` : '')}
        ${other.length ? html`<div class="trait-group"><h3>その他の特徴</h3><ul>${other.map((t) => traitRow(t, admin))}</ul></div>` : ''}
      </div>` : ''}

      ${touches.length ? html`<details class="touches" open><summary>得点場面 ${touches.length}</summary>
        <ol class="timeline">${touches.map((t) => html`<li class="touch">
          <span class="ts-col"><button type="button" class="ts" data-seek="${t.t ?? 0}" aria-label="${fmtT(t.t)} へ移動">▶ ${fmtT(t.t)}</button>
            ${t.t != null ? html`<button type="button" class="ts slow-ts" data-act="slow-at" data-t="${t.t}" aria-label="${fmtT(t.t)} の場面をスローでくり返す">🐢 スロー</button>` : ''}</span>
          <div class="touch-main">
            <div><strong>${scorerName(t, b)}</strong>
              ${t.action ? html`<span class="act">${actionLabel(t.action)}</span>` : ''}
              ${t.target ? html`<span class="muted">→ ${targetLabel(t.target)}</span>` : ''}
              ${t.score_after ? html`<span class="score small">${t.score_after}</span>` : ''}
              ${srcBadge(t.source, t.confidence, t.evidence)}</div>
            ${t.description_ja ? html`<div class="detail">${t.description_ja}</div>` : ''}
            ${admin ? html`<div class="adm">
              ${t.source !== 'verified' && t.source !== 'official' ? html`<button type="button" class="btn tiny ok" data-act="touch-verify" data-id="${t.id}">確認済みにする</button>` : ''}
              <button type="button" class="btn tiny" data-act="touch-edit" data-id="${t.id}" data-bout="${b.id}">編集</button>
              <button type="button" class="btn tiny danger" data-act="touch-del" data-id="${t.id}">削除</button></div>` : ''}
          </div></li>`)}</ol></details>` : ''}
    </li>`;
  }

  /** d.notes is flat (replies carry parent_id) → top-level notes by position + replies per note. */
  function noteTree() {
    const all = d.notes || [];
    const tops = all.filter((n) => !n.parent_id).sort((a, b) => (a.t ?? 0) - (b.t ?? 0) || a.id - b.id);
    const replies = new Map();
    for (const n of all) {
      if (!n.parent_id) continue;
      if (!replies.has(n.parent_id)) replies.set(n.parent_id, []);
      replies.get(n.parent_id).push(n);
    }
    for (const rs of replies.values()) rs.sort((a, b) => a.id - b.id);
    return { tops, replies };
  }

  const sharedCheck = (on) => html`<label class="check share-check"><input type="checkbox" name="shared" ${on ? 'checked' : ''}>
    <span>みんなに公開<small class="muted">（オフ＝自分だけのメモ）</small></span></label>`;

  const noteMeta = (n) => html`<div class="note-meta"><strong>${n.author || ''}</strong>
    <span class="muted small">${fmtDateTime(n.created_at)}${n.updated_at && n.updated_at !== n.created_at ? '（編集済み）' : ''}</span></div>`;

  function noteActions(n, { reply = false } = {}) {
    const mine = n.user_id === state.me?.id;
    if (!reply && !mine && !isAdmin()) return '';
    return html`<div class="adm">
      ${reply ? html`<button type="button" class="btn tiny" data-act="note-reply" data-id="${n.id}">↩ 返信</button>` : ''}
      ${mine ? html`<button type="button" class="btn tiny" data-act="note-edit" data-id="${n.id}">編集</button>` : ''}
      ${mine || isAdmin() ? html`<button type="button" class="btn tiny danger" data-act="note-del" data-id="${n.id}">削除</button>` : ''}</div>`;
  }

  function noteItem(n, reps) {
    return html`<li class="note${n.shared ? '' : ' private'}" id="note-${n.id}">
      <button type="button" class="ts" data-seek="${n.t ?? 0}" aria-label="${fmtT(n.t)} へ移動">▶ ${fmtT(n.t)}</button>
      <div class="note-main">
        ${noteMeta(n)}
        <div class="note-body">${n.body}</div>
        <div class="note-vis">${n.shared ? html`<span class="badge ok">みんなに公開</span>` : html`<span class="badge">自分だけ</span>`}</div>
        ${noteActions(n, { reply: true })}
        ${reps.length ? html`<ul class="replies" aria-label="返信">${reps.map((r) => html`<li class="reply" id="note-${r.id}">
          ${noteMeta(r)}
          <div class="note-body">${r.body}</div>
          ${noteActions(r)}</li>`)}</ul>` : ''}
      </div></li>`;
  }

  // ---------- admin forms ----------
  const findBout = (bid) => (d.bouts || []).find((b) => String(b.id) === String(bid));
  const findTrait = (tid) => (d.bouts || []).flatMap((b) => b.traits || []).find((t) => String(t.id) === String(tid));
  const findTouch = (tid) => (d.bouts || []).flatMap((b) => b.touches || []).find((t) => String(t.id) === String(tid));

  function timeField(name, label, val) {
    return html`<div class="field"><label for="tf-${name}">${label}</label>
      <div class="row"><input id="tf-${name}" name="${name}" value="${val == null ? '' : fmtT(val)}" inputmode="numeric" placeholder="0:00:00">
      <button type="button" class="btn small" data-now="${name}">現在位置</button></div></div>`;
  }
  const wireNow = (el) => el.addEventListener('click', (e) => {
    const b = e.target.closest('[data-now]');
    if (b) el.querySelector(`[name="${b.dataset.now}"]`).value = fmtT(curTime());
  });
  const timeOf = (fd, k, required) => {
    const t = parseT(fd.get(k));
    if (Number.isNaN(t) || (required && t == null)) throw new Error('時刻は 1:02:03 または秒数で入力してください');
    return t;
  };

  function boutForm(b) {
    const rounds = state.vocab?.rounds || [];
    formSheet({
      title: b ? '試合を編集' : '試合を追加',
      fields: html`
        <div class="field"><label for="bf-round">ラウンド</label><select id="bf-round" name="round"><option value="">-</option>
          ${rounds.map((r) => html`<option value="${r}" ${b?.round === r ? 'selected' : ''}>${r}</option>`)}</select></div>
        ${fencerPicker('fencer_a_id', '選手A', b?.fencer_a)}
        ${b && !b.fencer_a && b.fencer_a_raw ? html`<p class="hint">元の表記: ${b.fencer_a_raw}</p>` : ''}
        ${fencerPicker('fencer_b_id', '選手B', b?.fencer_b)}
        ${b && !b.fencer_b && b.fencer_b_raw ? html`<p class="hint">元の表記: ${b.fencer_b_raw}</p>` : ''}
        <div class="row2">${timeField('t_start', '開始', b ? b.t_start : curTime())}${timeField('t_end', '終了', b?.t_end)}</div>
        <div class="row2">
          <div class="field"><label for="bf-sa">スコアA</label><input id="bf-sa" type="number" inputmode="numeric" name="score_a" min="0" max="45" value="${b?.score_a ?? ''}"></div>
          <div class="field"><label for="bf-sb">スコアB</label><input id="bf-sb" type="number" inputmode="numeric" name="score_b" min="0" max="45" value="${b?.score_b ?? ''}"></div>
        </div>
        ${b ? html`<label class="check"><input type="checkbox" name="verify" checked> 確認済みにする</label>` : ''}`,
      onMount(el) { attachPickers(el); wireNow(el); },
      async onSubmit(fd) {
        const payload = {
          round: fd.get('round') || null,
          fencer_a_id: numOrNull(fd.get('fencer_a_id')),
          fencer_b_id: numOrNull(fd.get('fencer_b_id')),
          t_start: timeOf(fd, 't_start', true),
          t_end: timeOf(fd, 't_end', false),
          score_a: numOrNull(fd.get('score_a')),
          score_b: numOrNull(fd.get('score_b')),
        };
        if (b) {
          if (fd.get('verify')) payload.verify = true;
          await api(`/api/admin/bouts/${b.id}`, { method: 'PATCH', body: payload });
        } else {
          await api('/api/admin/bouts', { method: 'POST', body: { video_id: vid, ...payload } });
        }
        toast('保存しました');
        reload();
      },
    });
  }

  function traitValueField(trait, value) {
    const vals = state.vocab?.traits?.[trait]?.values;
    if (vals) {
      return html`<div class="field"><label for="tv">値</label><select id="tv" name="value" required>
        ${entries(vals).map(([k, l]) => html`<option value="${k}" ${value === k ? 'selected' : ''}>${l}</option>`)}</select></div>`;
    }
    if (trait === 'favorite_actions') {
      // stored as a JSON list of action keys; edit as a comma-separated list (keys or Japanese labels)
      let cur = value ?? '';
      try { const arr = JSON.parse(cur); if (Array.isArray(arr)) cur = arr.join(', '); } catch { /* plain text */ }
      return html`<div class="field"><label for="tv">値（技をカンマ区切りで）</label><input id="tv" name="value" required value="${cur}" list="tv-actions">
        <datalist id="tv-actions">${entries(state.vocab?.actions).map(([k, l]) => html`<option value="${k}">${l}</option>`)}</datalist>
        <p class="muted small">例: foot_touch, fleche（${entries(state.vocab?.actions).map(([k]) => k).join(' / ')}）</p></div>`;
    }
    return html`<div class="field"><label for="tv">値</label><input id="tv" name="value" required value="${value ?? ''}"></div>`;
  }

  function traitEditForm(t) {
    formSheet({
      title: `${traitLabel(t.trait)} を編集`,
      fields: html`${traitValueField(t.trait, t.value)}
        <div class="field"><label for="td">詳細</label><textarea id="td" name="detail_ja" rows="3">${t.detail_ja || ''}</textarea></div>
        <label class="check"><input type="checkbox" name="verify" checked> 確認済みにする</label>`,
      async onSubmit(fd) {
        const payload = { value: fd.get('value'), detail_ja: fd.get('detail_ja') || null };
        if (fd.get('verify')) payload.verify = true;
        await api(`/api/admin/traits/${t.id}`, { method: 'PATCH', body: payload });
        toast('保存しました');
        reload();
      },
    });
  }

  function traitAddForm(boutId, fencerId) {
    const traits = state.vocab?.traits || {};
    const first = Object.keys(traits)[0];
    formSheet({
      title: '特徴を追加',
      fields: html`<div class="field"><label for="ta-trait">項目</label><select id="ta-trait" name="trait">
          ${entries(traits).map(([k, o]) => html`<option value="${k}">${o.label}</option>`)}</select></div>
        <div class="tv-wrap">${traitValueField(first, null)}</div>
        <div class="field"><label for="td">詳細</label><textarea id="td" name="detail_ja" rows="3"></textarea></div>
        <div class="field"><label for="ta-src">情報源</label><select id="ta-src" name="source">
          <option value="verified">${state.vocab?.sources?.verified || 'verified'}</option>
          <option value="manual">${state.vocab?.sources?.manual || 'manual'}</option></select></div>`,
      submitLabel: '追加',
      onMount(el) {
        el.querySelector('#ta-trait').addEventListener('change', (e) => {
          setHTML(el.querySelector('.tv-wrap'), traitValueField(e.target.value, null));
        });
      },
      async onSubmit(fd) {
        await api('/api/admin/traits', {
          method: 'POST',
          body: {
            fencer_id: Number(fencerId), bout_id: boutId ? Number(boutId) : null, trait: fd.get('trait'),
            value: fd.get('value'), detail_ja: fd.get('detail_ja') || null, source: fd.get('source'),
          },
        });
        toast('追加しました');
        reload();
      },
    });
  }

  function touchEditForm(t, b) {
    const sc = String(t.scorer ?? '');
    const scorers = [['A', `A: ${sideName(b, 'a')}`], ['B', `B: ${sideName(b, 'b')}`], ['double', '両者（ダブル）'], ['none', 'なし']];
    if (sc && !scorers.some(([k]) => k.toLowerCase() === sc.toLowerCase())) scorers.push([sc, sc]);
    formSheet({
      title: '得点場面を編集',
      fields: html`${timeField('t', '時刻', t.t)}
        <div class="field"><label for="te-s">得点者</label><select id="te-s" name="scorer">
          ${scorers.map(([k, l]) => html`<option value="${k}" ${sc.toLowerCase() === k.toLowerCase() ? 'selected' : ''}>${l}</option>`)}</select></div>
        <div class="field"><label for="te-a">技術</label><select id="te-a" name="action"><option value="">-</option>
          ${entries(state.vocab?.actions).map(([k, l]) => html`<option value="${k}" ${t.action === k ? 'selected' : ''}>${l}</option>`)}</select></div>
        <div class="field"><label for="te-t">部位</label><select id="te-t" name="target"><option value="">-</option>
          ${entries(state.vocab?.targets).map(([k, l]) => html`<option value="${k}" ${t.target === k ? 'selected' : ''}>${l}</option>`)}</select></div>
        <label class="check"><input type="checkbox" name="verify" checked> 確認済みにする</label>`,
      onMount: wireNow,
      async onSubmit(fd) {
        const payload = {
          t: timeOf(fd, 't', true), scorer: fd.get('scorer') || null,
          action: fd.get('action') || null, target: fd.get('target') || null,
        };
        if (fd.get('verify')) payload.verify = true;
        await api(`/api/admin/touches/${t.id}`, { method: 'PATCH', body: payload });
        toast('保存しました');
        reload();
      },
    });
  }

  function summaryForm() {
    formSheet({
      title: '要約を編集',
      fields: html`<div class="field"><label for="sum">要約（日本語）</label><textarea id="sum" name="summary_ja" rows="8">${d.video.summary_ja || ''}</textarea></div>`,
      async onSubmit(fd) {
        await api(`/api/admin/videos/${vid}`, { method: 'PATCH', body: { summary_ja: fd.get('summary_ja') } });
        toast('保存しました');
        reload();
      },
    });
  }

  function noteEditForm(n) {
    const isReply = !!n.parent_id;
    formSheet({
      title: isReply ? '返信を編集' : 'メモを編集',
      fields: html`${isReply ? '' : timeField('t', '位置', n.t)}
        <div class="field"><label for="ne-b">内容</label><textarea id="ne-b" name="body" rows="4" required>${n.body}</textarea></div>
        ${isReply ? '' : sharedCheck(n.shared)}`,
      onMount: wireNow,
      async onSubmit(fd) {
        const text = String(fd.get('body') || '').trim();
        if (!text) throw new Error('内容を入力してください');
        const payload = isReply ? { body: text } : { body: text, t: timeOf(fd, 't', true), shared: !!fd.get('shared') };
        await api(`/api/notes/${n.id}`, { method: 'PUT', body: payload });
        toast('保存しました');
        reload();
      },
    });
  }

  /** Quick note at the moment the button was tapped (the video keeps playing while typing). */
  function noteHereForm() {
    const t = curTime();
    formSheet({
      title: `${fmtT(t)} にメモ`,
      submitLabel: 'メモを追加',
      fields: html`<div class="field"><label for="nh-b">${isClub ? 'アドバイス・気づいたこと' : '気づいたこと'}</label>
          <textarea id="nh-b" name="body" rows="4" required></textarea></div>
        ${sharedCheck(sharedOn)}
        ${discordCheck(dst)}`,
      async onSubmit(fd) {
        const text = String(fd.get('body') || '').trim();
        if (!text) throw new Error('メモを入力してください');
        sharedOn = !!fd.get('shared');
        await api('/api/notes', { method: 'POST', body: { video_id: vid, t, body: text, shared: sharedOn } });
        if (fd.get('discord')) await noteToDiscord(text, t);
        toast(sharedOn ? 'メモを追加しました（みんなに公開）' : 'メモを追加しました（自分だけ）');
        reload();
      },
    });
  }

  function noteReplyForm(n) {
    formSheet({
      title: `${n.author || ''} さんのメモに返信`,
      submitLabel: '返信する',
      fields: html`<blockquote class="quote"><span class="muted small">▶ ${fmtT(n.t)}</span> ${String(n.body).slice(0, 200)}</blockquote>
        <div class="field"><label for="nr-b">返信</label><textarea id="nr-b" name="body" rows="3" required></textarea></div>
        <p class="hint">${n.shared ? 'この返信は部員全員に表示されます。' : '自分だけのメモへの返信です（ほかの人には見えません）。'}</p>`,
      async onSubmit(fd) {
        const text = String(fd.get('body') || '').trim();
        if (!text) throw new Error('返信を入力してください');
        await api('/api/notes', { method: 'POST', body: { parent_id: n.id, body: text } });
        toast('返信しました');
        reload();
      },
    });
  }

  async function playlistSheet() {
    const t = curTime();
    let pls;
    try { pls = (await api('/api/playlists')).filter((p) => p.mine === true || p.mine === 1); } catch (e) { errToast(e); return; }
    formSheet({
      title: 'プレイリストに追加',
      submitLabel: '追加',
      fields: html`<fieldset class="field"><legend>プレイリスト</legend>
          ${pls.map((p, i) => html`<label class="radio"><input type="radio" name="pl" value="${p.id}" ${i === 0 ? 'checked' : ''}> ${p.name} <span class="muted small">${p.n_items ?? 0}件</span></label>`)}
          <label class="radio"><input type="radio" name="pl" value="new" ${pls.length ? '' : 'checked'}> 新しいプレイリスト:</label>
          <input name="newname" aria-label="新しいプレイリスト名" placeholder="名前"></fieldset>
        <label class="check"><input type="checkbox" name="use_t" ${t > 0 ? 'checked' : ''}> 現在位置 ${fmtT(t)} から</label>
        <div class="field"><label for="pl-c">コメント</label><textarea id="pl-c" name="comment" rows="2"></textarea></div>`,
      async onSubmit(fd) {
        let plId = fd.get('pl');
        if (plId === 'new' || !plId) {
          const name = String(fd.get('newname') || '').trim();
          if (!name) throw new Error('プレイリスト名を入力してください');
          const r = await api('/api/playlists', { method: 'POST', body: { name, description: '', shared: false } });
          plId = r?.id ?? r?.playlist?.id;
          if (plId == null) throw new Error('プレイリストの作成結果に id がありません');
        }
        await api(`/api/playlists/${plId}/items`, {
          method: 'POST', body: { video_id: vid, t: fd.get('use_t') ? t : 0, comment: fd.get('comment') || '' },
        });
        toast('プレイリストに追加しました');
      },
    });
  }

  // ---------- events ----------
  const confirmDel = (what) => window.confirm(`${what}を削除しますか？`);
  const act = async (fn) => { try { await fn(); } catch (e) { errToast(e); } };
  const noteToDiscord = async (text, t) => {
    try {
      await postToDiscord({ url: d.video.url, title: d.video.title, comment: text, t,
        page: `${location.origin}${location.pathname}#/video/${vid}${t ? '?t=' + t : ''}` });
      toast('Discord にも投稿しました');
    } catch (e) { errToast(e); }
  };

  root.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act]');
    if (!b || !root.contains(b)) return;
    const a = b.dataset.act;
    const bid = b.dataset.id;
    if (slowAct[a]) { slowAct[a](b); return; }
    switch (a) {
      case 'share': {
        const t = curTime();
        const page = `${location.origin}${location.pathname}#/video/${vid}${t ? '?t=' + t : ''}`;
        if (/youtu/.test(d.video.url || '')) shareSheet({ title: d.video.title, url: d.video.url, page, t });
        else shareLink(d.video.title, page);
        break;
      }
      case 'addpl': playlistSheet(); break;
      case 'report':
        formSheet({
          title: '関係ない動画を報告',
          submitLabel: '報告して一覧から消す',
          fields: html`<p>「${d.video.title}」を全員の一覧から消します。管理者があとで確認し、間違いなら戻します。</p>
            <div class="field"><label for="rp-r">理由（任意）</label>
              <select id="rp-r" name="reason"><option value="">選ばない</option><option>フェンシングではない（ゲーム・他の競技など）</option>
                <option>男子エペではない（女子・フルーレ・サーブル）</option><option>その他</option></select></div>`,
          async onSubmit(fd) {
            await api(`/api/videos/${vid}/report`, { method: 'POST', body: { reason: String(fd.get('reason') || ''), title: d.video.title } });
            toast('報告しました。一覧から消えます');
            history.back();
          },
        });
        break;
      case 'note-t': noteT = curTime(); b.textContent = `位置 ${fmtT(noteT)}`; break;
      case 'note-here': noteHereForm(); break;
      case 'mute': { const m = player.toggleMute(); b.textContent = m ? '🔇' : '🔊'; b.setAttribute('aria-pressed', String(m)); b.setAttribute('aria-label', m ? '消音中' : '音あり'); break; }
      case 'notes-jump': root.querySelector('#notes-sec')?.scrollIntoView({ behavior: 'smooth', block: 'start' }); break;
      case 'note-reply': { const n = d.notes.find((x) => String(x.id) === bid); if (n) noteReplyForm(n); break; }
      case 'note-edit': { const n = d.notes.find((x) => String(x.id) === bid); if (n) noteEditForm(n); break; }
      case 'note-del': if (confirmDel(d.notes.some((x) => String(x.parent_id) === bid) ? 'このメモ（返信も含む）' : 'このメモ')) act(async () => { await api(`/api/notes/${bid}`, { method: 'DELETE' }); reload(); }); break;
      case 'epee': act(async () => { await api(`/api/admin/videos/${vid}`, { method: 'PATCH', body: { is_epee_men: b.dataset.val === '1' } }); toast('保存しました'); reload(); }); break;
      case 'summary-edit': summaryForm(); break;
      case 'tag-del': act(async () => { await api('/api/admin/tags', { method: 'DELETE', body: { video_id: vid, tag: b.dataset.tag } }); reload(); }); break;
      case 'bout-add': boutForm(null); break;
      case 'bout-edit': { const x = findBout(bid); if (x) boutForm(x); break; }
      case 'bout-verify': act(async () => { await api(`/api/admin/bouts/${bid}`, { method: 'PATCH', body: { verify: true } }); toast('確認済みにしました'); reload(); }); break;
      case 'bout-del': if (confirmDel('この試合（特徴・得点場面を含む）')) act(async () => { await api(`/api/admin/bouts/${bid}`, { method: 'DELETE' }); reload(); }); break;
      case 'trait-add': traitAddForm(b.dataset.bout, b.dataset.fencer); break;
      case 'trait-edit': { const x = findTrait(bid); if (x) traitEditForm(x); break; }
      case 'trait-verify': act(async () => { await api(`/api/admin/traits/${bid}`, { method: 'PATCH', body: { verify: true } }); toast('確認済みにしました'); reload(); }); break;
      case 'trait-del': if (confirmDel('この特徴')) act(async () => { await api(`/api/admin/traits/${bid}`, { method: 'DELETE' }); reload(); }); break;
      case 'touch-edit': { const x = findTouch(bid); const bt = findBout(b.dataset.bout); if (x && bt) touchEditForm(x, bt); break; }
      case 'touch-verify': act(async () => { await api(`/api/admin/touches/${bid}`, { method: 'PATCH', body: { verify: true } }); toast('確認済みにしました'); reload(); }); break;
      case 'touch-del': if (confirmDel('この得点場面')) act(async () => { await api(`/api/admin/touches/${bid}`, { method: 'DELETE' }); reload(); }); break;
      default: break;
    }
  });

  root.addEventListener('focusin', (e) => {
    if (e.target.id === 'note-body' && noteT == null) {
      noteT = curTime();
      const btn = root.querySelector('[data-act="note-t"]');
      if (btn) btn.textContent = `位置 ${fmtT(noteT)}`;
    }
  });

  root.addEventListener('change', (e) => {
    if (e.target.name === 'shared' && e.target.closest('[data-form="note-add"]')) sharedOn = e.target.checked;
    if (e.target.dataset.change === 'kind') {
      act(async () => { await api(`/api/admin/videos/${vid}`, { method: 'PATCH', body: { kind: e.target.value } }); toast('種別を変更しました'); reload(); });
    }
  });

  root.addEventListener('submit', (e) => {
    const form = e.target.closest('[data-form]');
    if (!form) return;
    e.preventDefault();
    const fd = new FormData(form);
    if (form.dataset.form === 'note-add') {
      const bodyText = String(fd.get('body') || '').trim();
      if (!bodyText) { toast('メモを入力してください', 'error'); return; }
      act(async () => {
        sharedOn = !!fd.get('shared');
        const nt = noteT ?? curTime();
        await api('/api/notes', { method: 'POST', body: { video_id: vid, t: nt, body: bodyText, shared: sharedOn } });
        if (fd.get('discord')) await noteToDiscord(bodyText, nt);
        noteT = null;
        toast(sharedOn ? 'メモを追加しました（みんなに公開）' : 'メモを追加しました（自分だけ）');
        reload();
      });
    } else if (form.dataset.form === 'tag-add') {
      const tag = fd.get('tag');
      if (!tag) return;
      act(async () => { await api('/api/admin/tags', { method: 'POST', body: { video_id: vid, tag } }); toast(`${topicLabel(tag)} を追加しました`); reload(); });
    }
  });

  render();
}

