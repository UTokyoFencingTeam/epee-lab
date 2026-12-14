// #/playlists, #/playlist/{id}, #/share/{token}
import { html, setHTML, fmtT, toast, errToast, formSheet, openSheet, copyText } from './util.js';
import { api, state } from './api.js';
import { thumbUrl, compMeta, errorHtml, loadingHtml, emptyState, statusBadge, kindBadge } from './components.js';
import { createPlayer, destroyPlayer } from './player.js';

const shareUrlFor = (token) => `${location.origin}${location.pathname}#/share/${encodeURIComponent(token)}`;

function isMine(p) {
  if (p.mine != null) return !!p.mine;
  const me = state.me;
  return !!me && (p.owner === me.username || p.owner === me.display_name || p.owner_id === me.id);
}

function plFields(p = {}) {
  return html`<div class="field"><label for="pl-n">名前</label><input id="pl-n" name="name" required value="${p.name || ''}"></div>
    <div class="field"><label for="pl-d">説明</label><textarea id="pl-d" name="description" rows="2">${p.description || ''}</textarea></div>
    <label class="check"><input type="checkbox" name="shared" ${p.shared ? 'checked' : ''}> 他のメンバーに公開する</label>`;
}
const plBody = (fd) => {
  const name = String(fd.get('name') || '').trim();
  if (!name) throw new Error('名前を入力してください');
  return { name, description: String(fd.get('description') || ''), shared: !!fd.get('shared') };
};

export async function playlistsView(root, p, q, ctx) {
  const render = (pls) => {
    const mine = pls.filter(isMine), others = pls.filter((x) => !isMine(x));
    const row = (x) => html`<li><a class="pl-row" href="#/playlist/${x.id}">
      <span class="pl-name">${x.name}</span>
      <span class="muted small">${x.n_items ?? 0}件${x.owner && !isMine(x) ? ' · ' + x.owner : ''}</span>
      ${x.shared ? html`<span class="badge">公開</span>` : ''}${x.share_token ? html`<span class="badge">リンク共有</span>` : ''}</a></li>`;
    setHTML(root, html`<section><div class="page-head"><h1>プレイリスト</h1>
      <button type="button" class="btn primary" data-act="new">＋ 新規作成</button></div>
      <h2>自分のプレイリスト</h2>
      ${mine.length ? html`<ul class="pl-list">${mine.map(row)}</ul>` : emptyState('まだありません。動画ページの「＋ プレイリスト」からも作れます。')}
      <h2>共有されたプレイリスト</h2>
      ${others.length ? html`<ul class="pl-list">${others.map(row)}</ul>` : emptyState('共有されたプレイリストはありません。')}</section>`);
  };
  setHTML(root, loadingHtml());
  let pls;
  try { pls = await api('/api/playlists'); } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  render(pls);
  root.addEventListener('click', (e) => {
    if (!e.target.closest('[data-act="new"]')) return;
    formSheet({
      title: '新しいプレイリスト', fields: plFields(), submitLabel: '作成',
      async onSubmit(fd) {
        const r = await api('/api/playlists', { method: 'POST', body: plBody(fd) });
        const nid = r?.id ?? r?.playlist?.id;
        toast('作成しました');
        if (nid != null) location.hash = `#/playlist/${nid}`;
        else { pls = await api('/api/playlists'); if (ctx.alive) render(pls); }
      },
    });
  });
}

function itemRow(it, { mine, share }) {
  const v = it.video || {};
  const th = thumbUrl(v);
  const open = share
    ? html`<button type="button" class="pl-item-link" data-act="play" data-id="${it.id}">`
    : html`<a class="pl-item-link" href="#/video/${v.id}?t=${it.t ?? 0}">`;
  const close = share ? html`</button>` : html`</a>`;
  return html`<li class="pl-item">${open}
      ${th ? html`<img loading="lazy" src="${th}" alt="" width="160" height="90">` : ''}
      <span class="pl-item-text"><span class="title">${v.title || '動画'}</span>
        <span class="muted small">${compMeta(v)}</span>
        <span class="ts">▶ ${fmtT(it.t)}</span></span>${close}
    ${it.comment ? html`<p class="comment">${it.comment}</p>` : ''}
    <div class="meta">${kindBadge(v.kind)} ${statusBadge(v)}</div>
    ${mine ? html`<div class="adm"><button type="button" class="btn tiny danger" data-act="rm" data-id="${it.id}">削除</button></div>` : ''}
  </li>`;
}

export async function playlistView(root, { id }, q, ctx) {
  let d;
  const load = async () => { d = await api(`/api/playlists/${encodeURIComponent(id)}`); };
  const render = () => {
    const p = d.playlist || {};
    const mine = isMine(p);
    const items = [...(d.items || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
    setHTML(root, html`<section>
      <div class="page-head"><h1>${p.name}</h1></div>
      ${p.description ? html`<p>${p.description}</p>` : ''}
      <p class="muted small">${items.length}件${p.owner ? ' · 作成: ' + p.owner : ''} ${p.shared ? html`<span class="badge">公開</span>` : ''}</p>
      <div class="actions">
        ${mine ? html`<button type="button" class="btn" data-act="edit">名前・説明を編集</button>
          <button type="button" class="btn" data-act="share">共有リンク</button>
          <button type="button" class="btn danger" data-act="del">削除</button>` : ''}
        ${!mine && p.share_token ? html`<button type="button" class="btn" data-act="copy">共有リンクをコピー</button>` : ''}
      </div>
      ${items.length ? html`<ol class="pl-items">${items.map((it) => itemRow(it, { mine }))}</ol>` : emptyState('まだ動画がありません。動画ページの「＋ プレイリスト」から追加できます。')}
    </section>`);
  };
  setHTML(root, loadingHtml());
  try { await load(); } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  render();
  const reload = async () => { try { await load(); if (ctx.alive) render(); } catch (e) { errToast(e); } };

  root.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const p = d.playlist;
    try {
      switch (b.dataset.act) {
        case 'edit':
          formSheet({
            title: 'プレイリストを編集', fields: plFields(p),
            async onSubmit(fd) { await api(`/api/playlists/${p.id}`, { method: 'PUT', body: plBody(fd) }); toast('保存しました'); reload(); },
          });
          break;
        case 'del':
          if (!window.confirm(`「${p.name}」を削除しますか？`)) return;
          await api(`/api/playlists/${p.id}`, { method: 'DELETE' });
          toast('削除しました');
          location.hash = '#/playlists';
          break;
        case 'rm':
          if (!window.confirm('この項目を削除しますか？')) return;
          await api(`/api/playlists/${p.id}/items/${b.dataset.id}`, { method: 'DELETE' });
          reload();
          break;
        case 'copy': {
          const url = shareUrlFor(p.share_token);
          toast((await copyText(url)) ? 'リンクをコピーしました' : url);
          break;
        }
        case 'share': {
          const r = await api(`/api/playlists/${p.id}/share`, { method: 'POST' });
          let url = shareUrlFor(r.token);
          const copied = await copyText(url);
          openSheet({
            title: '共有リンク',
            body: html`<p>ログインなしで閲覧できる読み取り専用リンクです${copied ? '（コピーしました）' : ''}。</p>
              <div class="field"><label for="sh-url">URL</label><input id="sh-url" readonly value="${url}"></div>
              <div class="form-actions"><button type="button" class="btn primary" data-copy>コピー</button>
              ${navigator.share ? html`<button type="button" class="btn" data-native>共有…</button>` : ''}</div>
              <p class="muted small">リンク共有中はメンバーにも公開されます。「公開」を外すとリンクも無効になります。</p>
              <div class="form-actions"><button type="button" class="btn" data-rotate>リンクを再発行</button>
              <button type="button" class="btn danger" data-revoke>リンクを無効化</button></div>`,
            onMount(el) {
              const inp = el.querySelector('#sh-url');
              inp.addEventListener('focus', () => inp.select());
              el.querySelector('[data-copy]').addEventListener('click', async () => toast((await copyText(url)) ? 'コピーしました' : 'コピーできませんでした'));
              el.querySelector('[data-native]')?.addEventListener('click', () => navigator.share({ title: p.name, url: inp.value }).catch(() => {}));
              el.querySelector('[data-rotate]').addEventListener('click', async () => {
                if (!window.confirm('新しいリンクを発行します。今までのリンクは使えなくなります。')) return;
                try {
                  const r2 = await api(`/api/playlists/${p.id}/share`, { method: 'POST', body: { rotate: true } });
                  url = shareUrlFor(r2.token); inp.value = url; d.playlist.share_token = r2.token;
                  toast('新しいリンクを発行しました');
                } catch (err) { errToast(err); }
              });
              el.querySelector('[data-revoke]').addEventListener('click', async () => {
                if (!window.confirm('共有リンクを無効にしますか？')) return;
                try {
                  await api(`/api/playlists/${p.id}/share`, { method: 'POST', body: { revoke: true } });
                  d.playlist.share_token = null; inp.value = '';
                  toast('リンクを無効にしました'); reload();
                } catch (err) { errToast(err); }
              });
            },
          });
          d.playlist.share_token = r.token;
          d.playlist.shared = 1;
          break;
        }
        default: break;
      }
    } catch (err) { errToast(err); }
  });
}

/** Public read-only shared playlist with its own embedded player. */
export async function shareView(root, { token }, q, ctx) {
  setHTML(root, loadingHtml());
  let d;
  try { d = await api(`/api/share/${encodeURIComponent(token)}`, { noAuthRedirect: true }); }
  catch (e) { if (ctx.alive) setHTML(root, errorHtml(e.status === 404 ? { message: 'このリンクは無効か、削除されています。' } : e)); return; }
  if (!ctx.alive) return;
  const p = d.playlist || {};
  const items = [...(d.items || [])].sort((a, b) => (a.position ?? 0) - (b.position ?? 0));
  document.title = `${p.name} - Épée Lab`;
  setHTML(root, html`<div class="video-page share-page">
    <div class="player-sticky"><div class="player-box" id="pbox">${items.length ? '' : html`<div class="player-err">動画がありません</div>`}</div></div>
    <section class="vbody">
      <p class="muted small">共有プレイリスト（閲覧のみ）</p>
      <h1>${p.name}</h1>
      ${p.description ? html`<p>${p.description}</p>` : ''}
      <ol class="pl-items">${items.map((it) => itemRow(it, { mine: false, share: true }))}</ol>
      ${state.me ? '' : html`<p class="muted small"><a href="#/login">メンバーはログイン</a></p>`}
    </section></div>`);
  const pbox = root.querySelector('#pbox');
  const play = (it) => {
    if (!it?.video?.platform_id) return;
    createPlayer(pbox, it.video.platform === 'drive' ? it.video : it.video.platform_id, it.t || 0);
    root.querySelectorAll('.pl-item').forEach((li) => li.classList.toggle('current', li.contains(root.querySelector(`[data-id="${it.id}"]`))));
  };
  ctx.onCleanup(destroyPlayer);
  if (items.length) play(items[0]);
  root.addEventListener('click', (e) => {
    const b = e.target.closest('[data-act="play"]');
    if (!b) return;
    play(items.find((x) => String(x.id) === b.dataset.id));
    window.scrollTo({ top: 0, behavior: 'smooth' });
  });
}
