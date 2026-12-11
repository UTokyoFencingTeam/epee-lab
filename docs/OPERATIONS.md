# Épée Lab 運用・引き継ぎ手順書

部員向けの男子エペ映像研究サイトです。**Mac mini も特定の個人も不要**で、毎日自動で動きます。
すべて無料枠（クレジットカード登録なし）で運用しています。上限を超えても請求は来ず、その日だけ止まります。

- サイト: https://epee-lab.utokyofencing.workers.dev
- コード: https://github.com/UTokyoFencingTeam/epee-lab （公開。秘密情報は Secrets、データベースは暗号化して保存）
- `UTokyoFencingTeam/epee-lab-archive`（非公開）は作り直す前の旧リポジトリです。使っていません。
- アカウント: 部の Gmail で Cloudflare と GitHub にログイン（アドレスとパスワードは幹部で引き継ぎ）

## 全体の仕組み

| 役割 | 場所 | 無料枠 |
|---|---|---|
| サイト（画面・ログイン・メモなど） | Cloudflare Workers `epee-lab` | 1日10万アクセス |
| 部員のデータ（アカウント・メモ・お気に入り・履歴・プレイリスト・部内動画） | Cloudflare D1 `epee-lab` | 読み取り 1日500万行 / 書き込み 10万行 |
| 動画カタログ（検索・おすすめはブラウザ内で計算） | サイトの静的ファイル `/data/` | 無制限 |
| 毎日の収集・AI 解析・サイト更新 | GitHub Actions `daily`（毎朝 4:40、最長約5時間半） | 公開リポジトリなので無制限 |
| 収集用データベース | GitHub のリリース `db`（毎日更新、日付つきで7日分、`BACKUP_PASSPHRASE` で暗号化） | — |
| 部員データのバックアップ | GitHub のリリース `members`（毎週日曜、暗号化、8週分） | — |
| 動画の AI 解析 | Gemini API 無料枠（1日8時間分の動画） | — |
| 新しい動画の検索 | YouTube Data API（1日1万ユニット） | — |

## 普段やること

何もしなくて大丈夫です。新入部員には、管理者が **管理 → 招待コードを発行** で作ったリンクを LINE などで送ります。

管理者が動画ページで試合・特徴・タグ・要約などを直すと、いったん保存され、翌朝の自動更新で反映されます。反映結果（成功・失敗）は D1 の `catalog_edits` 表の `applied_at` / `result` に残ります。

## 止まったとき

1. GitHub の **Actions → daily** を開き、赤い × の回を見る。失敗すると部の Gmail に通知メールが届きます。
2. よくある原因
   - **API キーの期限切れ・無効化**: Settings → Secrets and variables → Actions で `YOUTUBE_API_KEY` / `GEMINI_API_KEY` を作り直したキーに更新。
   - **Cloudflare のトークン切れ**: Cloudflare → My Profile → API Tokens で「Edit Cloudflare Workers」テンプレート＋ D1 編集権限のトークンを作り、`CLOUDFLARE_API_TOKEN` を更新。
   - **無料枠の上限**: 翌日には自然に戻ります。毎日続くなら `.github/workflows/daily.yml` の `EPEE_*_MIN`（各段階の分数）を調整する。
   - **リポジトリは公開のままにする**こと。非公開に戻すと Actions が月2,000分までになり、今の設定では足りません（戻すなら `EPEE_ANALYSIS_MIN` を 25 程度に下げる）。
3. 直したら Actions → daily → **Run workflow** で手動実行。

## 秘密情報（GitHub の Secrets）

| 名前 | 中身 |
|---|---|
| `YOUTUBE_API_KEY` | 部の Gmail の Google Cloud プロジェクト「epee-lab」（gen-lang-client-0978740459）の「epee-lab YouTube」キー（YouTube Data API v3 のみ） |
| `GEMINI_API_KEY` | 部の Gmail の Google AI Studio、プロジェクト「epee-lab」の「epee-lab」キー（無料枠。請求先は未設定のままにする） |
| `CLOUDFLARE_API_TOKEN` | 部の Cloudflare の「epee-lab GitHub Actions deploy」トークン（Workers Scripts 編集・D1 編集・Account Settings 閲覧のみ、期限なし） |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare のアカウント ID |
| `BACKUP_PASSPHRASE` | 部員データのバックアップを暗号化するパスフレーズ（**幹部で別に保管**。なくすと復元できません） |

サイトのログイン用署名キー `SESSION_SECRET` は Cloudflare 側（Workers → epee-lab → Settings → Variables）にあります。変えると全員ログアウトされます。

## 復元

- **部員データ**: リリース `members` から最新の `members-YYYYMMDD.sql.gz.enc` を取得し、
  `openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass pass:<BACKUP_PASSPHRASE> -in members-....enc | gunzip > d1.sql`
  → `cd cf && npx wrangler d1 execute epee-lab --remote --file ../d1.sql`。
  直近7日以内なら Cloudflare の D1 → epee-lab → Time Travel でも戻せます。
- **収集用データベース**: リリース `db` の日付つきファイル `epee-YYYYMMDD.db.gz.enc` を `epee.db.gz.enc` という名前で上げ直す（中身を見るときは上と同じ `openssl enc -d ...` で復号）。

## 開発

- 手元で動かす: `cd cf && npm ci && sh build.sh && npx wrangler dev --local`（カタログは `python cli.py build-catalog --out cf/public/data`）
- テスト: `pip install -r requirements.txt && python -m pytest -q`（daily の最初にも毎回実行されます）
- 画面: `epee_lab/web/static/`、ブラウザ内の検索・おすすめ: `cf/web/local.js`、サーバー: `cf/src/worker.js`、D1 の表: `cf/schema.sql`
- 収集・分類・解析: `epee_lab/`（Python）。`python cli.py --help`

## 代替わりのとき

1. 部の Gmail のパスワードと2段階認証を次の幹部に引き継ぐ。
2. サイトの管理者アカウントを次の幹部に作る（管理 → ユーザーを追加、権限「管理者」）。
3. `BACKUP_PASSPHRASE` を引き継ぐ。
4. 部の Gmail 内のほかのプロジェクト（Default Gemini Project など）は別の部のツール用なので、epee-lab 以外は触らない。
