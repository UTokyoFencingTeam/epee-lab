# epee-lab — 男子エペ動画研究データベース

男子エペの試合・レッスン・戦術解説動画を集め、分類・AI 解析して、部員向けの Web アプリで検索・研究できるようにするものです。

- サイト本体: Cloudflare Workers + D1（`cf/`）。動画カタログは静的 JSON で、ログインした部員だけが読めます。
- 毎日の収集・解析・更新: GitHub Actions（`.github/workflows/daily.yml`）
- 収集・分類・解析のコード: `epee_lab/`（Python）、`python cli.py --help`
- 運用・引き継ぎ: [docs/OPERATIONS.md](docs/OPERATIONS.md)

## データの出どころと規約

| 情報 | 取得方法 | 備考 |
|---|---|---|
| 動画メタデータ | **YouTube Data API v3**（公式） | YouTube の robots.txt は検索結果ページ・フィードを禁止しているため、スクレイピングはしない。動画はダウンロードせず、公式埋め込みプレーヤーで再生 |
| 手動登録 | YouTube **oEmbed**（公式エンドポイント） | 管理者が URL を貼り付けて登録。キー不要 |
| 選手・公式の利き手 | **fie.org** 選手ページ | robots.txt は全許可。1.5秒に1件の間隔で取得 |
| 公式試合結果（個人・団体） | **fie.org** の公開 JSON API（サイト自身が呼ぶ `/api/fie/...`） | 男子エペのトーナメント表・プール。認証なし・1.5秒に1件。`official_bouts` に保存（下記） |
| 選手 ID 一覧 | **fency.events** のサイトマップのみ | 個別ページはボット対策（Cloudflare）があるため取得しない・回避しない |
| 映像解析 | **Gemini API**（YouTube URL を直接解析） | 承認済みのバッチのみ実行。月間予算の上限を超える呼び出しは止まる |

## 情報の信頼度（全データに保存）

`official`（公式：FIE 等）> `verified`（映像確認済み：管理者が確認）> `manual`（管理者入力）> `ai`（AI推定・信頼度0〜1付き）> `rule`（タイトル解析）。
AI には「確認できないことは unknown にする」と指示しており、unknown は保存しません（捏造しない）。
検索の「信頼度」フィルタで AI 推定を除外できます。

## よく使うコマンド

```bash
cd ~/epee-lab
.venv/bin/python cli.py status                 # 件数・ジョブ・費用
.venv/bin/python cli.py yt-plan                # YouTube 収集を計画（キー必要）
.venv/bin/python cli.py worker --minutes 60    # キューを処理（中断しても続きから再開）
.venv/bin/python cli.py classify               # タイトルから分類
.venv/bin/python cli.py import-urls urls.txt   # URL 一括登録
.venv/bin/python cli.py estimate --limit 100   # AI 解析の費用試算（API は呼ばない）
.venv/bin/python cli.py request-analysis --limit 100   # 承認待ちバッチを作成
.venv/bin/python cli.py approve <ID>           # 承認 → 解析キューへ
.venv/bin/python cli.py budget 20              # 月間予算（USD）。0 = 有料 API 停止
.venv/bin/python cli.py adduser NAME [--admin] # ユーザー作成（初期パスワードは data/ に 600 で保存）
```

## FIE 公式結果との照合

```bash
.venv/bin/python cli.py fie-results --seasons 2010-2026   # 公式結果を取得（中断しても続きから）→ 動画の試合と紐づけ
.venv/bin/python cli.py fie-results --seasons current --refresh   # 今シーズンだけ更新（毎日の自動実行と同じ）
.venv/bin/python cli.py fie-link                          # 紐づけと検証だけやり直す
```

- 取得元: `GET https://fie.org/api/fie/competitions?season=&weapon=E&gender=M`（大会一覧）、
  `/api/fie/competition/{season}/{id}`（詳細）、`.../results/tableau`（トーナメント表）、`.../results/pools`（プール）。
  トーナメント表があるのは概ね 2015〜2017 年以降の大会です（それ以前は最終順位のみ公開）。
- 動画の試合は「両選手の FIE ID が一致する公式試合」が、年・大会名・都市・公開日・ラウンド・スコアの手がかりで
  **1 件に絞れたときだけ** 紐づけます（曖昧なら紐づけない）。
- 紐づいた試合には「公式」バッジ（FIE のページへのリンク）で公式スコアとラウンドを表示。動画側のスコアは書き換えません。
  ラウンドが空のときだけ公式のラウンドを補います（確認済み・管理者入力は上書きしない）。
- AI が読んだ最終スコアが公式と違う場合は「要確認」（`公式結果(FIE)と最終スコアが不一致: 公式 15-12`）になります。
- 団体戦は国同士の対戦スコアのみ公開されているため保存のみ（動画との自動紐づけはしません）。

## 部員の登録・部内動画・レビュー

- **新規登録（招待コード）**: 管理画面の「招待コード」で発行（既定: 14日・30回）し、表示されるリンク
  `…/#/register?code=XXXX` を部員に送ります。各自がユーザー名・パスワードを決めて登録します（権限はメンバー）。
  コードは途中で無効にできます。表示名・パスワードは各自メニュー（右上 ≡）から変更できます。
- **部内動画**（下のタブ「部内」）: 部員が YouTube の URL（限定公開で可）を貼って練習・部内戦の動画を登録します。
  研究用の検索・タイトル解析・AI 解析（Gemini）・公開プレイリストリンクには一切出ません。編集・削除は追加した本人か管理者。
- **レビュー**: 動画ページの「⏱ ここにメモ」で再生位置にメモを追加。「みんなに公開」にすると部員全員に表示され、
  時間をタップでその場面を再生、「返信」でやり取りできます（部内動画は公開が既定、研究用動画は自分だけが既定）。
  「メモ」タブの「自分宛ての返信」で返信をまとめて確認できます。

## 中断・再開・再試行

すべての処理は `jobs` テーブルのキューで動きます。同じ作業は二重登録されません（kind+key 一意）。
失敗すると 1分→4分→16分…（最大6時間）の間隔で再試行し、上限回数で `dead` になります。
YouTube のクォータ切れ・Gemini の 429 は失敗に数えず、時間を置いて再開します。
長い動画の解析は 45 分ごとに区切り、区切りごとに保存するため、途中で止まっても続きから再開します。
キーが無い・予算が 0 のときは `held`（保留）になり、API は呼ばれません。

## 費用の管理

- `api_usage` に全呼び出しのトークン数と金額（USD）を記録。
- 単価は `epee_lab/config.py` の既定値か `.env` の `PRICE_<MODEL>=入力,出力`（100万トークンあたり USD）。**最新の単価を確認して設定してください。**
- 月間予算 (`cli.py budget` / 管理画面) を超える呼び出しは実行前に止まります。
- 解析は「試算 → 承認 → 実行」の順でしか動きません。

## 秘密情報

`.env`（chmod 600、git 管理外）に置きます。`.env.example` を参照。キーはログ・画面・エラーメッセージに出しません。


## 外部公開

Tailscale の設定は変更しない方針のため、外部公開は Cloudflare Tunnel など別経路で行います（`docs/PUBLISHING.md`）。
アプリは 127.0.0.1 のみで待ち受け、ログイン必須（共有プレイリストのリンクだけは閲覧専用で公開）。

## テスト

```bash
.venv/bin/python -m pytest -q tests
```
