// #/favorites, #/history, #/notes
import { html, setHTML, fmtT, fmtDateTime, parseT, toast, errToast, formSheet } from './util.js';
import { api } from './api.js';
import { videoCard, errorHtml, loadingHtml, emptyState } from './components.js';

async function load(root, ctx, url) {
  setHTML(root, loadingHtml());
  try {
    const r = await api(url);
    return ctx.alive ? r : null;
  } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return null; }
}

export async function favoritesView(root, p, q, ctx) {
  const items = await load(root, ctx, '/api/favorites');
  if (!items) return;
  setHTML(root, html`<section><h1>お気に入り <span class="muted small">${items.length}</span></h1>
    ${items.length ? html`<div class="cards">${items.map((v) => videoCard(v))}</div>` : emptyState('☆ をタップするとお気に入りに追加されます。')}</section>`);
}

export async function historyView(root, p, q, ctx) {
  const items = await load(root, ctx, '/api/history?limit=50');
  if (!items) return;
  setHTML(root, html`<section><h1>履歴</h1>
    ${items.length ? html`<div class="cards">${items.map((h) => videoCard(h.video, {
      extra: html`<div class="hist"><a class="ts" href="#/video/${h.video.id}?t=${h.t ?? 0}">▶ ${fmtT(h.t)} から再開</a>
        <span class="muted small">${fmtDateTime(h.viewed_at)}</span></div>`,
    }))}</div>` : emptyState('まだ視聴履歴はありません。')}
    <p class="muted small">視聴履歴とメモの件数は、部の管理者も見られます（非公開のメモの中身は見られません）。</p></section>`);
}

export async function notesView(root, p, q, ctx) {
  // tab 'mine' = everything I wrote (notes and replies); 'replies' = what others answered under my notes
  let tab = q.get('tab') === 'replies' ? 'replies' : 'mine';
  let notes = [];
  let replies = [];
  const link = (n) => `#/video/${n.video_id}?t=${n.t ?? 0}`;
  const tabs = () => html`<div class="chips seg" role="tablist" aria-label="表示するメモ">
    <button type="button" class="chip${tab === 'mine' ? ' on' : ''}" role="tab" aria-selected="${tab === 'mine'}" data-tab="mine">自分のメモ <span class="muted">${notes.length}</span></button>
    <button type="button" class="chip${tab === 'replies' ? ' on' : ''}" role="tab" aria-selected="${tab === 'replies'}" data-tab="replies">自分宛ての返信 <span class="muted">${replies.length}</span></button></div>`;
  const mineItem = (n) => html`<li class="note">
      <a class="ts" href="${link(n)}">▶ ${fmtT(n.t)}</a>
      <div class="note-main">
        <a class="note-video" href="${link(n)}">${n.video_title || '動画 #' + n.video_id}</a>
        <div class="note-body">${n.body}</div>
        <div class="muted small">${fmtDateTime(n.updated_at || n.created_at)}
          ${n.parent_id ? html`<span class="badge">返信</span>` : n.shared ? html`<span class="badge ok">みんなに公開</span>` : html`<span class="badge">自分だけ</span>`}
          ${n.n_replies ? html`<span class="badge ok">返信 ${n.n_replies}</span>` : ''}</div>
        <div class="adm"><button type="button" class="btn tiny" data-act="edit" data-id="${n.id}">編集</button>
          <button type="button" class="btn tiny danger" data-act="del" data-id="${n.id}">削除</button></div>
      </div></li>`;
  const replyItem = (n) => html`<li class="note">
      <a class="ts" href="${link(n)}">▶ ${fmtT(n.t)}</a>
      <div class="note-main">
        <a class="note-video" href="${link(n)}">${n.video_title || '動画 #' + n.video_id}</a>
        <blockquote class="quote"><span class="muted small">自分のメモ:</span> ${String(n.parent_body || '').slice(0, 120)}</blockquote>
        <div class="note-meta"><strong>${n.author || ''}</strong> <span class="muted small">${fmtDateTime(n.created_at)}</span></div>
        <div class="note-body">${n.body}</div>
      </div></li>`;
  const render = () => {
    const list = tab === 'mine' ? notes : replies;
    setHTML(root, html`<section><h1>メモ</h1>${tabs()}
      ${list.length ? html`<ul class="notes">${list.map(tab === 'mine' ? mineItem : replyItem)}</ul>`
    : emptyState(tab === 'mine' ? '動画ページの「⏱ ここにメモ」で再生位置にメモを追加できます。' : 'あなたのメモへの返信はまだありません。')}</section>`);
  };

  const fetchAll = async () => {
    [notes, replies] = await Promise.all([api('/api/notes/mine'), api('/api/notes/replies').catch(() => [])]);
  };
  setHTML(root, loadingHtml());
  try { await fetchAll(); } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  render();
  const reload = async () => { try { await fetchAll(); if (ctx.alive) render(); } catch (e) { errToast(e); } };

  root.addEventListener('click', async (e) => {
    const tb = e.target.closest('[data-tab]');
    if (tb) {
      tab = tb.dataset.tab;
      history.replaceState(null, '', tab === 'replies' ? '#/notes?tab=replies' : '#/notes');
      render();
      return;
    }
    const b = e.target.closest('[data-act]');
    if (!b) return;
    const n = notes.find((x) => String(x.id) === b.dataset.id);
    if (!n) return;
    if (b.dataset.act === 'del') {
      if (!window.confirm(n.n_replies ? 'このメモを削除しますか？（返信も一緒に消えます）' : 'このメモを削除しますか？')) return;
      try { await api(`/api/notes/${n.id}`, { method: 'DELETE' }); toast('削除しました'); reload(); } catch (err) { errToast(err); }
    } else if (b.dataset.act === 'edit') {
      const isReply = !!n.parent_id;
      formSheet({
        title: isReply ? '返信を編集' : 'メモを編集',
        fields: html`${isReply ? '' : html`<div class="field"><label for="ne-t">位置</label><input id="ne-t" name="t" value="${fmtT(n.t)}" inputmode="numeric"></div>`}
          <div class="field"><label for="ne-b">内容</label><textarea id="ne-b" name="body" rows="4" required>${n.body}</textarea></div>
          ${isReply ? '' : html`<label class="check share-check"><input type="checkbox" name="shared" ${n.shared ? 'checked' : ''}>
            <span>みんなに公開<small class="muted">（オフ＝自分だけのメモ）</small></span></label>`}`,
        async onSubmit(fd) {
          const text = String(fd.get('body') || '').trim();
          if (!text) throw new Error('内容を入力してください');
          if (isReply) {
            await api(`/api/notes/${n.id}`, { method: 'PUT', body: { body: text } });
          } else {
            const t = parseT(fd.get('t'));
            if (t == null || Number.isNaN(t)) throw new Error('位置は 1:02:03 または秒数で入力してください');
            await api(`/api/notes/${n.id}`, { method: 'PUT', body: { body: text, t, shared: !!fd.get('shared') } });
          }
          toast('保存しました');
          reload();
        },
      });
    }
  });
}
