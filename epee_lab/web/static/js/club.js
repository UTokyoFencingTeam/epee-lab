// #/club — 部内動画: practice / club bouts that members add by pasting a YouTube URL (限定公開 is fine).
import { html, setHTML, fmtDur, fmtDateTime, toast, errToast, formSheet } from './util.js';
import { api, ApiError } from './api.js';
import { thumbUrl, errorHtml, loadingHtml, emptyState } from './components.js';

const today = () => {
  const d = new Date();
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
};

function clubCard(v) {
  const th = thumbUrl(v);
  return html`<article class="card club-card">
    <a class="thumb" href="#/video/${v.id}" tabindex="-1" aria-hidden="true">
      ${th ? html`<img loading="lazy" decoding="async" src="${th}" alt="" width="320" height="180">` : ''}
      ${v.duration_s ? html`<span class="dur">${fmtDur(v.duration_s)}</span>` : ''}
    </a>
    <div class="card-body">
      <a class="title" href="#/video/${v.id}">${v.title}</a>
      <div class="meta">
        ${v.played_on ? html`<span>${v.played_on.replaceAll('-', '/')}</span>` : ''}
        <span class="muted">追加: ${v.added_by_name || '（退会したメンバー）'}</span>
        ${v.status && v.status !== 'ok' ? html`<span class="badge dead">再生不可</span>` : ''}
      </div>
      ${v.description ? html`<div class="club-memo">${v.description}</div>` : ''}
      <div class="meta">
        ${v.n_notes ? html`<a class="badge ok" href="#/video/${v.id}">みんなのメモ ${v.n_notes}</a>
          <span class="muted small">最新 ${fmtDateTime(v.last_note_at)}</span>`
    : html`<span class="muted small">メモはまだありません</span>`}
      </div>
      ${v.can_edit ? html`<div class="adm">
        <button type="button" class="btn tiny" data-act="edit" data-id="${v.id}">編集</button>
        <button type="button" class="btn tiny danger" data-act="del" data-id="${v.id}">削除</button></div>` : ''}
    </div>
  </article>`;
}

function videoForm(v, onDone) {
  formSheet({
    title: v ? '部内動画を編集' : '部内動画を追加',
    submitLabel: v ? '保存' : '追加',
    fields: html`
      ${v ? '' : html`<div class="field"><label for="cv-u">YouTube の URL</label>
        <input id="cv-u" name="url" type="url" inputmode="url" autocomplete="off" autocapitalize="none" required placeholder="https://youtu.be/...">
        <p class="hint">YouTube に「限定公開」でアップロードした動画の URL を貼り付けます（「非公開」は再生できません）。動画はログインした部員だけに表示されます。</p></div>`}
      <div class="field"><label for="cv-t">タイトル${v ? '' : '（空欄なら YouTube のタイトル）'}</label>
        <input id="cv-t" name="title" maxlength="200" value="${v?.title || ''}" placeholder="例: 山田 vs 佐藤 15本" ${v ? 'required' : ''}></div>
      <div class="field"><label for="cv-d">実施日</label>
        <input id="cv-d" name="played_on" type="date" value="${v ? (v.played_on || '') : today()}" max="${today()}"></div>
      <div class="field"><label for="cv-m">メモ・出場者（任意）</label>
        <textarea id="cv-m" name="memo" rows="3" maxlength="5000" placeholder="例: 山田（右）vs 佐藤（左）。見てほしいところ: 後半の距離">${v?.description || ''}</textarea></div>`,
    async onSubmit(fd) {
      const body = {
        title: String(fd.get('title') || '').trim(),
        played_on: String(fd.get('played_on') || '') || null,
        memo: String(fd.get('memo') || '').trim(),
      };
      if (v) {
        if (!body.title) throw new Error('タイトルを入力してください');
        await api(`/api/club/videos/${v.id}`, { method: 'PATCH', body });
        toast('保存しました');
        onDone(null);
        return;
      }
      body.url = String(fd.get('url') || '').trim();
      if (!body.url) throw new Error('YouTube の URL を入力してください');
      const r = await api('/api/club/videos', { method: 'POST', body });
      toast('追加しました');
      onDone(r);
    },
  });
}

export async function clubView(root, p, q, ctx) {
  let items = [];
  const render = () => setHTML(root, html`<section class="club">
    <div class="page-head"><h1>部内動画 <span class="muted small">${items.length}</span></h1>
      <button type="button" class="btn primary" data-act="add">＋ 動画を追加</button></div>
    <p class="muted small">練習や部内戦の動画を共有して、時間つきのメモでアドバイスし合えます。部員だけが見られます。</p>
    ${items.length ? html`<div class="cards">${items.map(clubCard)}</div>`
    : emptyState('まだ動画がありません。「＋ 動画を追加」から YouTube（限定公開）の URL を登録してください。')}</section>`);

  setHTML(root, loadingHtml());
  try { items = await api('/api/club/videos'); }
  catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  render();
  const reload = async () => {
    try { items = await api('/api/club/videos'); if (ctx.alive) render(); } catch (e) { errToast(e); }
  };

  root.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-act]');
    if (!b || !root.contains(b)) return;
    const v = items.find((x) => String(x.id) === b.dataset.id);
    if (b.dataset.act === 'add') {
      videoForm(null, (r) => { if (r?.id != null) location.hash = `#/video/${r.id}`; else reload(); });
    } else if (b.dataset.act === 'edit' && v) {
      videoForm(v, reload);
    } else if (b.dataset.act === 'del' && v) {
      const warn = v.n_notes ? `\nみんなのメモ ${v.n_notes} 件も一緒に消えます。` : '';
      if (!window.confirm(`「${v.title}」を部内動画から削除しますか？${warn}\n（YouTube 上の動画は消えません。元に戻せません）`)) return;
      try {
        await api(`/api/club/videos/${v.id}`, { method: 'DELETE' });
        toast('削除しました');
        reload();
      } catch (err) { errToast(err instanceof ApiError ? err : new Error('削除に失敗しました')); }
    }
  });
}
