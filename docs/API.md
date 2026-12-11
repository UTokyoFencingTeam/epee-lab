# epee-lab Web API contract (v1)

All JSON. Auth = signed session cookie `epee_session` (set by POST /api/login). Every /api route
except /api/login, /api/register and /api/share/* requires login. `role` is `admin` or `member`.
Errors: `{"detail": "..."}` with 4xx status. Times are seconds (int). Dates ISO strings.

Provenance: every bout / trait / touch / tag has `source` in
`official | verified | manual | ai | rule` and `confidence` (0..1 or null) and optional `evidence`.
UI must visually distinguish these (公式 / 確認済み / 管理者 / AI推定 / タイトル解析) and show confidence for ai.

## Auth
- POST /api/login `{username, password}` → `{user:{id,username,display_name,role}}`
- POST /api/logout → `{ok:true}` (server-side: bumps the user's session epoch, so every cookie issued before — on any device — stops working)
- Login is throttled per client address (`request.client`, never a client-supplied X-Forwarded-For) and per username: 8 failures / 10 min → 429
- GET /api/me → `{user}` (401 if not logged in)
- POST /api/register `{code, username, password, display_name?}` → `{user}` and the same session cookie as /api/login (public).
  `code` is an invite code issued by an admin (case-insensitive; must not be expired / revoked / used up); `username` 3–32 chars of
  `[A-Za-z0-9_.-]`, unique (case-insensitive); `password` ≥ 8 chars; role is always `member`. Errors are 400 with a Japanese `detail`.
  One use of the code is claimed atomically with the user insert (validation failures do not consume it).
  Wrong / dead codes are throttled per client address like failed logins (8 per 10 min → 429; separate counter from /api/login).
- PATCH /api/me `{display_name}` (1–40 chars) → `{user}`
- POST /api/me/password `{current_password, new_password}` → `{ok:true}`; wrong current password → 400 (8 failures / 10 min → 429).
  Bumps the session epoch: every other session of the user stops working, this browser gets a fresh cookie.

## Reference
- GET /api/vocab → `{traits:{key:{label,values:{k:label}|null}}, actions:{k:label}, targets, lesson_topics, kinds, levels, rounds, sources}`
- GET /api/competitions → `[{id,name,level,year,city,country,n_videos}]`
- Bout objects (video detail, fencer page) carry `official`: `null` or the linked official FIE result
  `{id, source:'official', competition_name, season, date, city, country, level, category, round, score_a, score_b,
  winner:'A'|'B'|null, url, swapped, fencer_a_name, fencer_b_name}` — scores are oriented like the bout's A/B.
  `round_source` is `'official'` when the bout's round was filled from that result.
- GET /api/fencers/{id} additionally returns `official`: `null` or `{wins, losses, pool_wins, pool_losses,
  bouts:[{id,date,season,competition_name,city,country,level,category,round,opponent:{id|null,name,country,fie_id},
  score,opp_score,won,url,video_id|null,t_start|null}]}` (official elimination bouts, newest first, max 300).
- GET /api/fencers?q=&limit=30 → `[{id,name,name_ja,country,hand,fie_id,n_bouts}]`
- GET /api/fencers/{id} → `{fencer:{...}, traits:[{trait,value,detail_ja,source,confidence,evidence,bout_id,video_id}], summary:{trait:[{value,count,best_source}]}, bouts:[BoutSummary]}`
  - `summary[trait]` lists every observed value, most frequent first (`favorite_actions` is expanded to one entry per action key; free-text traits `attack_build`/`adaptation` are not summarised)

## Search
GET /api/videos — query params (all optional, combinable):
- `q` free text (title/description/summary/fencer names); whitespace-separated terms are ANDed
- `kind` match|lesson|tactics|other|unknown|club (comma list ok). Without `kind` the default view is
  match/lesson/tactics of men's épée; `scope=all` lifts that but still never returns `club` videos — they are only
  listed when `kind=club` is asked for explicitly (the app uses GET /api/club/videos instead)
- `level` OG,WCH,GP,WC,ZONAL,JR,NATIONAL,OTHER (comma list)
- `year_from`, `year_to`
- `fencer` (fencer id) or `fencer_q` (name text)
- `tag` lesson topic keys (comma list = AND)
- `action` touch action key (videos containing that touch action; `min_source` applies to the touch's source too)
- matchup filters (bout-level, both fencers must satisfy their side; sides are order-free):
  `a_hand` `a_grip` `a_style` `a_pommeling`, `b_hand` `b_grip` `b_style` `b_pommeling`
- `min_source` official|verified|ai (only use traits/touches at that trust or better — default ai).
  `official` = source `official` only; `verified` = `official|verified|manual`; `ai` = everything.
  The fencer-level hand (`fencers.hand`) is used only when its `hand_source` meets the same level.
- `fav=1` only my favorites
- `sort` new|old|relevance|duration (default new)
- `page` (1-based), `per` (default 20, max 100); non-numeric `page`/`per`/`year_from`/`year_to`/`fencer` → 400

→ `{total, page, per, items:[VideoCard]}`

VideoCard:
```
{id, platform:'youtube', platform_id, url, title, channel_title, published_at, duration_s,
 kind, kind_source, status, summary_ja, analysis_state,
 competition:{id,name,level,year}|null,
 tags:[{tag,source,confidence}],
 bouts:[BoutSummary],
 is_fav:bool}
```
BoutSummary:
```
{id, video_id, round, t_start, t_end, score_a, score_b, source, confidence,
 fencer_a:{id,name,country,hand}|null, fencer_b:{...}|null, fencer_a_raw, fencer_b_raw}
```

- VideoCard also carries `played_on` and `added_by` (club videos); the detail adds `added_by_name` and `can_edit`
  (club video and I am the member who added it or an admin). Related videos never mix club and research videos.
- GET /api/videos/{id} → `{video:VideoCard+{description}, bouts:[BoutSummary+{traits:[Trait], touches:[Touch]}], notes:[Note], related:[VideoCard]}`
  - Trait `{id,fencer_id,bout_id,trait,value,detail_ja,source,confidence,evidence}`
  - Touch `{id,bout_id,t,scorer,action,target,score_after,description_ja,source,confidence}`

## Personal
- GET /api/favorites → `[VideoCard]`; POST /api/favorites/{video_id}; DELETE /api/favorites/{video_id}
- POSTing a favorite / history entry / note / playlist item for a video id that does not exist → 404
- POST /api/history `{video_id, t}`; GET /api/history?limit=50 → `[{video:VideoCard, t, viewed_at}]`
- GET /api/notes?video_id= → `[Note]` (mine + shared ones of others) — same list as `notes` in the video detail:
  top-level notes ordered by `t`, each immediately followed by its replies (oldest first). Flat; group by `parent_id`.
  Note `{id,user_id,author,video_id,t,body,shared,parent_id,created_at,updated_at,video_title?}`
  (`shared` 1 = visible to every member, 0 = only me; `parent_id` null for a top-level note)
- POST /api/notes `{video_id,t,body,shared}` → Note (`t` seconds ≥ 0 or null; empty body → 400)
- POST /api/notes `{parent_id, body}` → Note: a reply. Replies are one level deep (replying to a reply attaches to the same
  top-level note) and take the video, `t` and `shared` of the note they answer. 404 unless that note is shared or mine.
- PUT /api/notes/{id} `{body?,t?,shared?}` (author or admin; for a reply only `body` is used; changing `t`/`shared` of a note
  carries over to its replies, so un-sharing hides the whole thread); DELETE /api/notes/{id} (author or admin; deletes its replies)
- GET /api/notes/mine → `[Note]` I wrote (notes and replies) with `video_title`, `n_replies` (replies by others)
- GET /api/notes/replies → `[Note]` replies other members wrote under my notes, newest first, with `video_title`, `parent_body`
- GET /api/playlists → `[{id,name,description,shared,share_token,n_items,owner,mine}]` (mine + shared by others; `mine` is a real boolean)
- POST /api/playlists `{name,description,shared}`; GET /api/playlists/{id} → `{playlist, items:[{id,video:VideoCard,t,comment,position}]}`
- PUT /api/playlists/{id} `{name,description,shared}`; DELETE /api/playlists/{id}
- POST /api/playlists/{id}/items `{video_id,t,comment}`; DELETE /api/playlists/{id}/items/{item_id}
- POST /api/playlists/{id}/share `{rotate?:true, revoke?:true}` (body optional) → `{token, url}` (read-only link usable without login).
  Issuing a link also sets `shared=1`. `rotate:true` issues a new token (the old link stops working);
  `revoke:true` (or DELETE /api/playlists/{id}/share) removes the link → `{token:null,url:null}`.
  PUT with `shared:false` also clears the token; re-sharing later issues a new one.
- GET /api/share/{token} → `{playlist, items}` (no auth; 404 unless the playlist is `shared` and the token is current)

## Club videos (部内動画)
Practice / club bouts that any member registers by pasting a YouTube URL (unlisted 限定公開 works; private does not).
Stored as `videos` rows with `kind='club'`, `kind_source='manual'`, `discovered_via='club:<user id>'`, `added_by`, `played_on`.
They are excluded from the research search, the rule classifier (no title parsing / rule bouts / tags / dedupe), the Gemini
queue (`analyze.gemini.candidates`) and public playlist links (/api/share). Notes, favourites, history and playlists work as usual.
- GET /api/club/videos → `[ClubVideo]` newest first (by `played_on`, else the day it was added)
  ClubVideo `{id, platform, platform_id, url, title, description, channel_title, duration_s, status, kind:'club', played_on,
  added_at, added_by, added_by_name, n_notes, last_note_at, can_edit}` — `n_notes`/`last_note_at` count shared notes incl. replies
- POST /api/club/videos `{url, title?, played_on?: 'YYYY-MM-DD', memo?}` → ClubVideo (any member). Title defaults to the YouTube
  title (oEmbed); `played_on` also sets `event_year`; `memo` (participants etc.) is stored in `description`.
  400 bad URL / date / private or missing video, 409 `{detail, video_id}` if the video is already registered, 502 YouTube unreachable.
- PATCH /api/club/videos/{id} `{title?, played_on?, memo?}` → ClubVideo; DELETE /api/club/videos/{id} → `{ok:true}`
  (the member who added it or an admin: 403 otherwise; 404 for anything that is not a club video — research videos cannot be
  deleted here). Deleting removes the video's notes, favourites, history and playlist items; changes are written to `edits`.
- PATCH /api/admin/videos/{id} refuses (400) to change `kind` to or from `club`.

## Export
- GET /api/export?format=csv|xlsx&<same filters as /api/videos> → file download (one row per bout; videos without bouts get one row).
  Text cells starting with `= + - @` or TAB/CR/LF are prefixed with `'` (formula-injection guard); empty cells stay empty.

## Admin (role=admin)
- GET /api/admin/dashboard → `{counts:{videos,by_kind:{},matches_epee_men,bouts,fencers,fencers_with_hand,traits_by_source:{},touches,dead_links},
   jobs:{kind:{status:n}}, cost:{month_usd,budget_usd,today_usd,by_model:{}}, recent_runs:[{task,started_at,finished_at,ok,summary}],
   pending_approvals:[{id,kind,estimate_usd,n_videos,created_at}]}`
- PATCH /api/admin/videos/{id} `{kind?, is_epee_men?, competition_id?, summary_ja?, status?}`
- POST /api/admin/bouts `{video_id, round, fencer_a_id, fencer_b_id, t_start, t_end, score_a, score_b}` (source=manual)
- PATCH /api/admin/bouts/{id} (any bout field; sets source=verified if `verify:true`)
- DELETE /api/admin/bouts/{id} (404 if missing; refreshes the search index for that video)
- POST /api/admin/traits `{fencer_id, bout_id|null, trait, value, detail_ja, source:'verified'|'manual'}`
  - `value` is validated (400 otherwise): enum traits (hand/grip/pommeling/style/distance) must be a vocab key;
    `favorite_actions` takes a list or comma-separated string of action keys (or their labels) and is stored as a JSON list of `vocab.actions` keys;
    free-text traits must be non-empty. The same validation applies to `value` in PATCH.
- PATCH /api/admin/traits/{id} `{value?, detail_ja?, verify?:true}`; DELETE /api/admin/traits/{id}
- PATCH /api/admin/touches/{id} `{action?, target?, scorer?, t?, verify?:true}`; DELETE
- POST /api/admin/tags `{video_id, tag}`; DELETE /api/admin/tags `{video_id, tag}`
- GET /api/admin/users; POST /api/admin/users `{username,password,display_name,role}`; DELETE /api/admin/users/{id} (the user's audit-log rows are kept with `user_id` NULL)
- GET /api/admin/invites → `[{code, created_at, expires_at, max_uses, uses, revoked, state, created_by_name}]`
  (`state` active|expired|used_up|revoked; times UTC); POST /api/admin/invites `{days?:14, max_uses?:30}` (1–365 days, 1–1000 uses)
  → the new invite; DELETE /api/admin/invites/{code} revokes it (existing users are unaffected).
  The registration link is `<origin>/#/register?code=<code>` (built client-side from `location.origin`).
- POST /api/admin/import `{text}` → `{found, added, already, failed:[ids]}` (paste any text containing YouTube URLs)
- POST /api/admin/budget `{monthly_usd}`
- POST /api/admin/approvals/{id} `{approve:true|false}`

## Video playback
Use the YouTube IFrame Player API (`https://www.youtube.com/iframe_api`), `playsinline:1`,
seek with `player.seekTo(t, true)`. Every timestamp in the UI (bout start, touch t, note t)
is tappable and seeks the player. Periodically (every 15s while playing) POST /api/history with current t.
Videos with status != ok show a "リンク切れ" badge and an outbound link.
