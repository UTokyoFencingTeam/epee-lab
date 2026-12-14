// #/admin dashboard
import { html, setHTML, fmtDateTime, fmtT, toast, errToast, formSheet, copyText, shareLink } from './util.js';
import { api, state, isAdmin, kindLabel, sourceLabel } from './api.js';
import { errorHtml, loadingHtml, emptyState } from './components.js';

const usd = (n) => (n == null || isNaN(Number(n)) ? '-' : '$' + Number(n).toFixed(2));
const num = (n) => (n == null ? '-' : Number(n).toLocaleString());

const hours = (s) => (!s ? '0分' : s < 3600 ? `${Math.round(s / 60)}分` : `${(s / 3600).toFixed(1)}時間`);
function ago(ts) {
  const t = new Date(ts.replace(' ', 'T') + 'Z').getTime();
  const m = Math.round((Date.now() - t) / 60000);
  if (m < 60) return m <= 10 ? 'いま' : `${m}分前`;
  if (m < 24 * 60) return `${Math.round(m / 60)}時間前`;
  if (m < 14 * 24 * 60) return `${Math.round(m / 1440)}日前`;
  return fmtDateTime(ts);
}

/** #/admin/usage/{id}: one member's recent viewing and notes. */
export async function adminUsageView(root, { id }, q, ctx) {
  if (!isAdmin()) { setHTML(root, errorHtml({ message: '管理者のみ利用できます。' })); return; }
  setHTML(root, loadingHtml());
  let r;
  try { r = await api(`/api/admin/usage/${encodeURIComponent(id)}`); } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;
  const name = r.user.display_name || r.user.username;
  const byDay = new Map();
  for (const h of r.history) {
    const day = fmtDateTime(h.viewed_at).split(' ')[0];
    if (!byDay.has(day)) byDay.set(day, []);
    byDay.get(day).push(h);
  }
  setHTML(root, html`<section class="admin">
    <div class="page-head"><h1>${name} の利用状況</h1><a class="btn" href="#/admin">管理に戻る</a></div>
    <p class="muted small">@${r.user.username} · 登録 ${fmtDateTime(r.user.created_at)} · 直近30日の利用 ${r.days.length}日</p>
    <h2>視聴履歴 <span class="muted small">${r.history.length}件（最新200件まで）</span></h2>
    ${r.history.length ? [...byDay].map(([day, hs]) => html`<h3 class="small">${day}</h3><ul class="users">${hs.map((h) => html`<li><span>
        <a href="#/video/${h.video_id}?t=${h.t ?? 0}">${h.title || `#${h.video_id}`}</a>
        <span class="muted small">${fmtDateTime(h.viewed_at).split(' ')[1] || ''} · ${fmtT(h.t || 0)} まで${h.duration_s ? ` / ${fmtT(h.duration_s)}` : ''}</span></span></li>`)}</ul>`)
    : emptyState('視聴履歴はありません。')}
    <h2>メモ <span class="muted small">${r.notes.length}件</span></h2>
    ${r.notes.length ? html`<ul class="users">${r.notes.map((n) => html`<li><span>
        <a href="#/video/${n.video_id}?t=${n.t ?? 0}">${n.video_title || `#${n.video_id}`}</a>
        <span class="muted small">${fmtDateTime(n.created_at)} · ${n.parent_id ? '返信' : 'メモ'} · ${n.shared ? '共有' : '非公開'}</span>
        ${n.shared && n.body ? html`<div class="small">${n.body}</div>` : ''}</span></li>`)}</ul>` : emptyState('メモはありません。')}
  </section>`);
}

export async function adminView(root, p, q, ctx) {
  if (!isAdmin()) { setHTML(root, errorHtml({ message: '管理者のみ利用できます。' })); return; }
  let d, users = [], invites = [], reports = [], usage = [];
  const load = async () => {
    const [dash, us, inv, rep, use] = await Promise.all([
      api('/api/admin/dashboard'),
      api('/api/admin/users').catch(() => []),
      api('/api/admin/invites').catch(() => []),
      api('/api/admin/reports').catch(() => []),
      api('/api/admin/usage').catch(() => []),
    ]);
    usage = Array.isArray(use) ? use : [];
    d = dash;
    users = Array.isArray(us) ? us : (us?.users || []);
    invites = Array.isArray(inv) ? inv : [];
    reports = Array.isArray(rep) ? rep : [];
  };
  const inviteUrl = (code) => `${location.origin}/#/register?code=${encodeURIComponent(code)}`;
  const INVITE_STATE = { active: ['有効', ' ok'], expired: ['期限切れ', ''], used_up: ['上限に到達', ''], revoked: ['無効', ' dead'] };
  const inviteItem = (i) => {
    const [label, cls] = INVITE_STATE[i.state] || [i.state, ''];
    return html`<li class="invite${i.state === 'active' ? '' : ' off'}">
      <div class="invite-main"><code class="invite-code">${i.code}</code> <span class="badge${cls}">${label}</span>
        <div class="muted small">使用 ${i.uses} / ${i.max_uses} 回 · 期限 ${fmtDateTime(i.expires_at)}${i.created_by_name ? ` · 発行 ${i.created_by_name}` : ''}</div>
        ${i.state === 'active' ? html`<input class="invite-url" readonly value="${inviteUrl(i.code)}" aria-label="登録用リンク" data-select>` : ''}</div>
      ${i.state === 'active' ? html`<div class="adm">
        <button type="button" class="btn tiny primary" data-act="invite-copy" data-code="${i.code}">リンクをコピー</button>
        <button type="button" class="btn tiny" data-act="invite-share" data-code="${i.code}">送る</button>
        <button type="button" class="btn tiny danger" data-act="invite-revoke" data-code="${i.code}">無効にする</button></div>` : ''}
    </li>`;
  };
  setHTML(root, loadingHtml());
  try { await load(); } catch (e) { if (ctx.alive) setHTML(root, errorHtml(e)); return; }
  if (!ctx.alive) return;

  function render() {
    const c = d.counts || {};
    const cost = d.cost || {};
    const pct = cost.budget_usd ? Math.min(100, (Number(cost.month_usd || 0) / Number(cost.budget_usd)) * 100) : 0;
    const over = cost.budget_usd && Number(cost.month_usd) >= Number(cost.budget_usd);
    const jobs = d.jobs || {};
    const statuses = [...new Set(Object.values(jobs).flatMap((x) => Object.keys(x || {})))];
    const stat = (label, val, sub = '') => html`<div class="stat"><div class="stat-v">${num(val)}</div><div class="stat-l">${label}</div>${sub ? html`<div class="muted small">${sub}</div>` : ''}</div>`;

    setHTML(root, html`<section class="admin">
      <div class="page-head"><h1>管理</h1><button type="button" class="btn" data-act="refresh">更新</button></div>

      <h2>件数</h2>
      <div class="stats">
        ${stat('動画', c.videos)}
        ${stat('男子エペ試合', c.matches_epee_men)}
        ${stat('試合', c.bouts)}
        ${stat('選手', c.fencers, c.fencers_with_hand != null ? `利き手判明 ${num(c.fencers_with_hand)}` : '')}
        ${stat('得点場面', c.touches)}
        ${stat('要確認の試合', c.bouts_needs_review ?? 0, 'AI結果の矛盾を自動検出')}
        ${stat('仮登録の選手', c.fencers_provisional ?? 0, 'FIE取得後に自動統合')}
        ${stat('FIE公式の対戦結果', c.official_bouts ?? 0, '個人・プール・団体')}
        ${stat('公式結果と紐付いた試合', c.bouts_official_linked ?? 0, '動画内の試合')}
        ${stat('リンク切れ', c.dead_links)}
      </div>
      <div class="row2">
        <div><h3>種別</h3><table class="table"><tbody>${Object.entries(c.by_kind || {}).map(([k, n]) => html`<tr><th scope="row">${kindLabel(k)}</th><td class="num">${num(n)}</td></tr>`)}</tbody></table></div>
        <div><h3>特徴（情報源別）</h3><table class="table"><tbody>${Object.entries(c.traits_by_source || {}).map(([k, n]) => html`<tr><th scope="row"><span class="src src-${k} static">${sourceLabel(k)}</span></th><td class="num">${num(n)}</td></tr>`)}</tbody></table></div>
      </div>

      <h2>API コスト（今月）</h2>
      <div class="cost">
        <div class="cost-line"><strong>${usd(cost.month_usd)}</strong> / 予算 ${usd(cost.budget_usd)} <span class="muted small">本日 ${usd(cost.today_usd)}</span></div>
        <div class="progress${over ? ' over' : pct > 80 ? ' warn' : ''}" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}" aria-label="予算消化率">
          <span style="width:${pct.toFixed(1)}%"></span></div>
        <div class="muted small">${pct.toFixed(1)}%</div>
        ${Object.keys(cost.by_model || {}).length ? html`<table class="table"><thead><tr><th>モデル</th><th class="num">今月</th></tr></thead>
          <tbody>${Object.entries(cost.by_model).map(([m, v]) => html`<tr><td>${m}</td><td class="num">${typeof v === 'object' && v ? usd(v.usd ?? v.month_usd) : usd(v)}</td></tr>`)}</tbody></table>` : ''}
        <form class="inline-form" data-form="budget">
          <label for="budget">月間予算 (USD)</label>
          <input id="budget" name="monthly_usd" type="number" inputmode="decimal" min="0" step="0.01" value="${cost.budget_usd ?? ''}" required>
          <button class="btn small primary">保存</button></form>
      </div>

      <h2>承認待ち</h2>
      ${(d.pending_approvals || []).length ? html`<ul class="approvals">${d.pending_approvals.map((a) => html`<li>
        <div><strong>${a.model || 'AI解析'}</strong> 見積 ${usd(a.estimate_usd)} · ${num(a.n_videos)} 本${a.video_hours != null ? ` · ${a.video_hours} 時間` : ''}
          <div class="muted small">${fmtDateTime(a.created_at)}</div></div>
        <div class="adm"><button type="button" class="btn small ok" data-act="approve" data-id="${a.id}" data-val="1">承認</button>
          <button type="button" class="btn small danger" data-act="approve" data-id="${a.id}" data-val="0">却下</button></div></li>`)}</ul>` : emptyState('承認待ちはありません。')}

      <h2>動画URLの一括登録</h2>
      <form data-form="import" class="card">
        <label for="imp" class="small muted">YouTube のURLを貼り付け（複数可・改行区切り）。公式 oEmbed でタイトルを確認して登録します。</label>
        <textarea id="imp" name="text" rows="4" placeholder="https://www.youtube.com/watch?v=..."></textarea>
        <button class="btn small primary">登録</button>
        <div class="small muted">APIキー: YouTube ${d.keys?.youtube ? '設定済み' : '未設定'} / Gemini ${d.keys?.gemini ? '設定済み' : '未設定'}</div>
      </form>

      <h2>ジョブ</h2>
      ${Object.keys(jobs).length ? html`<div class="table-wrap"><table class="table"><thead><tr><th>種類</th>${statuses.map((s) => html`<th class="num">${s}</th>`)}</tr></thead>
        <tbody>${Object.entries(jobs).map(([k, m]) => html`<tr><th scope="row">${k}</th>${statuses.map((s) => html`<td class="num">${m?.[s] ? num(m[s]) : ''}</td>`)}</tr>`)}</tbody></table></div>` : emptyState('ジョブはありません。')}

      <h2>最近の実行</h2>
      ${(d.recent_runs || []).length ? html`<div class="table-wrap"><table class="table"><thead><tr><th>タスク</th><th>開始</th><th>終了</th><th>結果</th><th>概要</th></tr></thead>
        <tbody>${d.recent_runs.map((r) => html`<tr><td>${r.task}</td><td class="nowrap">${fmtDateTime(r.started_at)}</td><td class="nowrap">${fmtDateTime(r.finished_at)}</td>
          <td>${r.ok == null ? html`<span class="badge">実行中</span>` : r.ok ? html`<span class="badge ok">成功</span>` : html`<span class="badge dead">失敗</span>`}</td>
          <td class="small">${typeof r.summary === 'object' && r.summary ? JSON.stringify(r.summary) : r.summary || ''}</td></tr>`)}</tbody></table></div>` : emptyState('実行履歴はありません。')}

      <h2>メンバーの利用状況</h2>
      <p class="muted small">名前を押すと、その人の視聴履歴を見られます。非公開のメモは件数だけで、中身は表示しません。</p>
      ${usage.length ? html`<ul class="users usage">${usage.map((m) => html`<li><span>
          <a href="#/admin/usage/${m.id}"><strong>${m.display_name || m.username}</strong></a>
          <span class="muted small">最終利用 ${m.last_seen ? ago(m.last_seen) : '記録なし'}</span>
          <div class="small">7日：${m.days_7}日利用・${m.views_7}本 ／ 30日：${m.days_30}日利用・${m.views_30}本・約${hours(m.secs_30)}</div>
          <div class="muted small">メモ ${m.notes}（30日で ${m.notes_30}）· お気に入り ${m.favorites} · プレイリスト ${m.playlists}</div></span>
          <a class="btn tiny" href="#/admin/usage/${m.id}">履歴</a></li>`)}</ul>`
    : emptyState('まだ記録がありません。')}

      <h2>「関係ない動画」の報告</h2>
      <p class="muted small">部員が報告した動画は、すぐに全員の一覧から消えます。間違いなら「戻す」を押してください。</p>
      ${reports.length ? html`<ul class="users">${reports.slice(0, 50).map((r) => html`<li><span>
          <a href="https://www.youtube.com/results?search_query=${encodeURIComponent(r.title || '')}" target="_blank" rel="noopener noreferrer">${r.title || `#${r.video_id}`}</a>
          <span class="muted small">${r.reporter || ''} · ${fmtDateTime(r.created_at)}${r.reason ? ' · ' + r.reason : ''}</span></span>
          ${r.status === 'hidden' ? html`<button type="button" class="btn tiny" data-act="report-undo" data-id="${r.video_id}">戻す</button>` : html`<span class="muted small">戻し済み</span>`}</li>`)}</ul>`
    : emptyState('報告はまだありません。')}

      <h2>招待コード（新規登録）</h2>
      <p class="muted small">リンクを部員に送ると、各自でユーザー名とパスワードを決めて登録できます（権限はメンバー）。</p>
      <button type="button" class="btn" data-act="invite-add">＋ 招待コードを発行</button>
      ${invites.length ? html`<ul class="invites">${invites.map(inviteItem)}</ul>` : emptyState('招待コードはまだありません。')}

      <h2>ユーザー</h2>
      <ul class="users">${users.map((u) => html`<li><span><strong>${u.display_name || u.username}</strong> <span class="muted small">@${u.username}</span>
        <span class="badge${u.role === 'admin' ? ' ok' : ''}">${u.role === 'admin' ? '管理者' : 'メンバー'}</span></span>
        ${u.id !== state.me?.id ? html`<button type="button" class="btn tiny danger" data-act="user-del" data-id="${u.id}" data-name="${u.username}">削除</button>` : html`<span class="muted small">（自分）</span>`}</li>`)}</ul>
      <button type="button" class="btn" data-act="user-add">＋ ユーザーを追加</button>
    </section>`);
  }
  render();
  const reload = async () => { try { await load(); if (ctx.alive) render(); } catch (e) { errToast(e); } };

  root.addEventListener('click', async (e) => {
    const b = e.target.closest('[data-act]');
    if (!b) return;
    try {
      switch (b.dataset.act) {
        case 'refresh': await reload(); toast('更新しました'); break;
        case 'approve': {
          const ok = b.dataset.val === '1';
          if (!window.confirm(ok ? 'このコストを承認しますか？' : '却下しますか？')) return;
          await api(`/api/admin/approvals/${b.dataset.id}`, { method: 'POST', body: { approve: ok } });
          toast(ok ? '承認しました' : '却下しました');
          reload();
          break;
        }
        case 'invite-add':
          formSheet({
            title: '招待コードを発行', submitLabel: '発行',
            fields: html`<div class="row2">
              <div class="field"><label for="iv-d">有効期間（日）</label><input id="iv-d" name="days" type="number" inputmode="numeric" min="1" max="365" value="14" required></div>
              <div class="field"><label for="iv-m">使える回数（人数）</label><input id="iv-m" name="max_uses" type="number" inputmode="numeric" min="1" max="1000" value="30" required></div></div>
              <p class="hint">期限か回数のどちらかに達すると使えなくなります。途中で「無効にする」こともできます。</p>`,
            async onSubmit(fd) {
              const days = Number(fd.get('days')), max_uses = Number(fd.get('max_uses'));
              if (!Number.isInteger(days) || days < 1 || days > 365) throw new Error('有効期間は 1〜365 日で入力してください');
              if (!Number.isInteger(max_uses) || max_uses < 1 || max_uses > 1000) throw new Error('回数は 1〜1000 で入力してください');
              const r = await api('/api/admin/invites', { method: 'POST', body: { days, max_uses } });
              const ok = await copyText(inviteUrl(r.code));
              toast(ok ? '発行しました（リンクをコピーしました）' : '発行しました');
              reload();
            },
          });
          break;
        case 'invite-copy':
          if (await copyText(inviteUrl(b.dataset.code))) toast('登録用リンクをコピーしました');
          else window.prompt('このリンクをコピーしてください', inviteUrl(b.dataset.code));
          break;
        case 'report-undo':
          await api(`/api/admin/reports/${b.dataset.id}`, { method: 'DELETE' });
          toast('一覧に戻しました'); await reload();
          break;
        case 'invite-share':
          await shareLink('Épée Lab 新規登録', inviteUrl(b.dataset.code));
          break;
        case 'invite-revoke':
          if (!window.confirm(`招待コード ${b.dataset.code} を無効にしますか？（登録済みのユーザーには影響しません）`)) return;
          await api(`/api/admin/invites/${encodeURIComponent(b.dataset.code)}`, { method: 'DELETE' });
          toast('無効にしました');
          reload();
          break;
        case 'user-del':
          if (!window.confirm(`ユーザー ${b.dataset.name} を削除しますか？`)) return;
          await api(`/api/admin/users/${b.dataset.id}`, { method: 'DELETE' });
          toast('削除しました');
          reload();
          break;
        case 'user-add':
          formSheet({
            title: 'ユーザーを追加', submitLabel: '追加',
            fields: html`<div class="field"><label for="u-n">ユーザー名</label><input id="u-n" name="username" required autocomplete="off" autocapitalize="none"></div>
              <div class="field"><label for="u-d">表示名</label><input id="u-d" name="display_name"></div>
              <div class="field"><label for="u-p">初期パスワード</label><input id="u-p" name="password" type="password" required autocomplete="new-password" minlength="8"></div>
              <div class="field"><label for="u-r">権限</label><select id="u-r" name="role"><option value="member">メンバー</option><option value="admin">管理者</option></select></div>`,
            async onSubmit(fd) {
              const body = Object.fromEntries(['username', 'password', 'display_name', 'role'].map((k) => [k, String(fd.get(k) || '').trim()]));
              if (!body.username || !body.password) throw new Error('ユーザー名とパスワードは必須です');
              if (!body.display_name) body.display_name = body.username;
              await api('/api/admin/users', { method: 'POST', body });
              toast('追加しました');
              reload();
            },
          });
          break;
        default: break;
      }
    } catch (err) { errToast(err); }
  });

  root.addEventListener('focusin', (e) => { if (e.target.matches?.('[data-select]')) e.target.select(); });

  root.addEventListener('submit', async (e) => {
    if (e.target.closest('[data-form="import"]')) {
      e.preventDefault();
      const text = String(new FormData(e.target).get('text') || '');
      if (!text.trim()) return;
      try {
        const r = await api('/api/admin/import', { method: 'POST', body: { text } });
        toast(`登録 ${r.added} 件 / 既存 ${r.already} 件 / 失敗 ${r.failed.length} 件`);
        reload();
      } catch (err) { errToast(err); }
      return;
    }
    if (!e.target.closest('[data-form="budget"]')) return;
    e.preventDefault();
    const v = Number(new FormData(e.target).get('monthly_usd'));
    if (!Number.isFinite(v) || v < 0) { toast('金額が不正です', 'error'); return; }
    try { await api('/api/admin/budget', { method: 'POST', body: { monthly_usd: v } }); toast('予算を保存しました'); reload(); }
    catch (err) { errToast(err); }
  });
}
