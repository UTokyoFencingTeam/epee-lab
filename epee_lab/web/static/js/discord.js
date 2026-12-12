// Discord: share a video (link + comment) to the member's own channel through its webhook,
// or with any app via the phone's share sheet. The webhook URL stays on the server.
import { html, toast, errToast, formSheet, openSheet, copyText, fmtT } from './util.js';
import { api } from './api.js';

let cached = null;
/** {set, channel_name} — set:false also when this server has no Discord support. */
export async function discordStatus(force = false) {
  if (cached && !force) return cached;
  try { cached = await api('/api/me/discord', { noAuthRedirect: true }); } catch { cached = { set: false, unavailable: true }; }
  return cached;
}

export async function postToDiscord({ url, title, comment, t, page }) {
  await api('/api/discord/post', { method: 'POST', body: { url, title, comment, t: t || 0, page } });
}

const ytWithT = (url, t) => {
  const m = /(?:v=|youtu\.be\/|shorts\/|live\/)([\w-]{11})/.exec(url || '');
  return m ? `https://www.youtube.com/watch?v=${m[1]}${t ? `&t=${t}s` : ''}` : url;
};

/** Menu → Discord 連携: register / remove the webhook of one's own channel. */
export async function discordSettingsSheet() {
  const st = await discordStatus(true);
  if (st.unavailable) { toast('この環境では Discord 連携は使えません', 'error'); return; }
  formSheet({
    title: 'Discord 連携',
    submitLabel: st.set ? '登録し直す' : '登録',
    fields: html`<p>${st.set ? html`登録済み：<strong>${st.channel_name || 'Webhook'}</strong>` : '自分のチャンネルを登録すると、動画とコメントをボタン1つで投稿できます。'}</p>
      <div class="field"><label for="dc-u">チャンネルの Webhook URL</label>
        <input id="dc-u" name="url" type="url" inputmode="url" autocomplete="off" placeholder="https://discord.com/api/webhooks/…" ${st.set ? '' : 'required'}>
        <p class="hint">作り方：Discord で自分のチャンネルの ⚙ 設定 → 連携サービス → ウェブフック → 新しいウェブフック → 「ウェブフックURLをコピー」。
          ボタンが無いときは、サーバーの管理者に作ってもらってください。URL は他の人には見えません。</p></div>
      ${st.set ? html`<p><button type="button" class="btn small danger" data-act="dc-del">登録を解除</button></p>` : ''}`,
    async onSubmit(fd) {
      const url = String(fd.get('url') || '').trim();
      if (!url) throw new Error('Webhook URL を貼ってください');
      const r = await api('/api/me/discord', { method: 'PUT', body: { url } });
      cached = r;
      toast(`登録しました${r.channel_name ? `（${r.channel_name}）` : ''}`);
    },
    onMount(el, close) {
      el.querySelector('[data-act="dc-del"]')?.addEventListener('click', async () => {
        try { cached = await api('/api/me/discord', { method: 'DELETE' }); toast('登録を解除しました'); close(); } catch (e) { errToast(e); }
      });
    },
  });
}

/** Video page → 共有: comment + (optionally) the current position; Discord / other apps / copy. */
export async function shareSheet({ title, url, page, t }) {
  const st = await discordStatus();
  openSheet({
    title: '共有',
    body: html`<form class="form" novalidate>
        <div class="field"><label for="sh-c">コメント</label>
          <textarea id="sh-c" name="comment" rows="3" placeholder="例：自信のある方に流れが移ってるように思えた"></textarea></div>
        ${t ? html`<label class="check"><input type="checkbox" name="witht" checked> ${fmtT(t)} から再生するリンクにする</label>` : ''}
        <div class="form-actions">
          ${st.set ? html`<button type="button" class="btn primary" data-act="sh-dc">Discord に投稿${st.channel_name ? `（${st.channel_name}）` : ''}</button>` : ''}
          ${navigator.share ? html`<button type="button" class="btn" data-act="sh-native">ほかのアプリで共有…</button>` : ''}
          <button type="button" class="btn" data-act="sh-copy">コピー</button>
        </div>
        ${st.set || st.unavailable ? '' : html`<p class="hint">メニューの「Discord 連携」で自分のチャンネルを登録すると、ここから直接投稿できます。</p>`}
      </form>`,
    onMount(el, close) {
      const form = el.querySelector('form');
      const val = () => {
        const fd = new FormData(form);
        const tt = fd.get('witht') ? t : 0;
        return { comment: String(fd.get('comment') || '').trim(), t: tt, yt: ytWithT(url, tt) };
      };
      const text = (v) => [v.comment, title, v.yt].filter(Boolean).join('\n');
      el.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-act]');
        if (!b) return;
        const v = val();
        b.disabled = true;
        try {
          if (b.dataset.act === 'sh-dc') {
            await postToDiscord({ url, title, comment: v.comment, t: v.t, page });
            toast('Discord に投稿しました'); close();
          } else if (b.dataset.act === 'sh-native') {
            try { await navigator.share({ title, text: [v.comment, title].filter(Boolean).join('\n'), url: v.yt }); close(); }
            catch (err) { if (err?.name !== 'AbortError') throw err; }
          } else if (b.dataset.act === 'sh-copy') {
            if (await copyText(text(v))) { toast('コピーしました。Discord に貼り付けてください'); close(); }
            else window.prompt('コピーしてください', text(v));
          }
        } catch (err) { errToast(err); } finally { b.disabled = false; }
      });
      el.querySelector('textarea')?.focus();
    },
  });
}

/** Checkbox for note forms (only when the member registered a channel). */
export const discordCheck = (st, on = false) => (st?.set
  ? html`<label class="check"><input type="checkbox" name="discord" ${on ? 'checked' : ''}> Discord にも投稿${st.channel_name ? `（${st.channel_name}）` : ''}</label>`
  : '');
