# Social Publishing Audit — YouTube, Instagram, TikTok

Phase E deliverable. Audited commit `7367508`.
**No live account was connected and nothing was published.** Evidence is source review plus the
repository's own mocked tests, which were executed (results at the end).

Primary files: `studio/accounts.py` (810 lines), `studio/posting.py` (554), `studio/server.py`
(OAuth callback routes), `tests/test_connect.py`, `tests/test_yt_limits.py`,
`tests/test_youtube_processing.py`, `tests/test_post_schedule.py`, `tests/test_campaign_autopost.py`.

---

## 1. OAuth flow structure

| Platform | Authorize | Scopes | Token model |
|---|---|---|---|
| YouTube | `https://accounts.google.com/o/oauth2/v2/auth` with `access_type=offline`, `prompt=consent` (`accounts.py:connect_url`) | `youtube.upload`, `youtube.readonly` (`YT_SCOPES`) | refresh token + access token cached with `expires`; refresh via `oauth2.googleapis.com/token` (`_yt_token`) |
| Instagram (native) | `https://www.instagram.com/oauth/authorize` (`IG_SCOPES`) | `instagram_business_basic`, `instagram_business_content_publish` | long-lived token, refreshed weekly with `ig_refresh_token` |
| Instagram (Facebook login) | `https://www.facebook.com/dialog/oauth` with `config_id` (used when `PEAKCUT_IG_CONFIG_ID` is set) | same, via Meta configuration | 60-day token, renewed weekly via `fb_exchange_token`; every shared IG account connected |
| TikTok | `https://www.tiktok.com/v2/auth/authorize/` | `user.info.basic`, `video.publish` | access token + rotating refresh token; the new refresh token is persisted on every refresh |

**State validation — good.** `accounts._new_state` creates a `secrets.token_urlsafe(16)`, stored in
memory with `(user id, timestamp, platform)`; `_take_state` pops it and rejects mismatched user,
mismatched platform, or age > 900 s. `auth.google_url` does the same for sign-in. Covered by
`tests/test_connect.py` (68 checks, passing).

**Weakness.** State lives in a process-local dict. A restart during a connect loses the flow, and a
multi-worker deployment would randomly fail (requests land on another worker). Acceptable for the
current single-process personal use; a blocker for horizontal scaling.

## 2. Token storage

Connected accounts are stored at `users/<uid>/accounts/accounts.json` (`accounts.py:_dir/_read/_write`),
including YouTube `refresh_token`, Instagram `token`, TikTok refresh token. The file is written
atomically and `chmod(0o600)` is attempted — **on Windows this has no effect**, so tokens are readable
by any process running as the same user. Server-level app secrets live in `DATA_DIR/apps.json`
(same treatment) or in `.env` via `*_FILE` settings.

Token refresh is implemented for all three platforms, and rotation is handled correctly for TikTok
(`acc["refresh_token"]` replaced from each refresh response, `accounts.py:735-741`).

Token expiry/removal handling: a missing/removed account makes the queue fail the post with
"That account was disconnected." (`posting._post`), and Instagram/YouTube refresh failures fall back
to the current token rather than crashing.

## 3. Upload request construction

### YouTube (`accounts.youtube_upload`)
1. `POST /upload/youtube/v3/videos?uploadType=resumable&part=snippet,status` with title (sanitised,
   100 chars), description (4,900 chars), 15 tags, `categoryId=20`, `privacyStatus`,
   `selfDeclaredMadeForKids=False`, `containsSyntheticMedia=False`.
2. `PUT` the entire file to the returned `Location`:
   `content=f.read()` — **the whole video is read into memory**, with a 900 s timeout.

Ordering: `posting._post` appends `#Shorts` for YouTube and uses the creator's privacy setting.
Publication URL is stored as `https://www.youtube.com/shorts/<id>`, remote id as `remote_id`.

**Upload progress:** none. A single blocking PUT means no progress, no resumable continuation after a
network drop, and peak RAM equal to clip size (clips are ~10–60 s, so this is small in practice, but
it is not a resumable upload despite using the resumable *session*).

### Instagram (`accounts.instagram_upload`, `accounts.py:643`)
Two paths:
- If `PEAKCUT_PUBLIC_URL` is reachable, the server creates a **signed, one-hour, single-clip URL**
  (`accounts.clip_link` → `/pub/<payload>.<hmac>.mp4`, HMAC-SHA256 with `DATA_DIR/link.key`), then
  `POST /{ig-user}/media {media_type: REELS, video_url}` and `POST /media_publish`.
- Otherwise, resumable upload to `rupload.facebook.com/ig-api-upload/...`.

**Blocker for personal/LAN use:** Instagram cannot fetch a clip from `http://127.0.0.1`. Publishing
to Instagram therefore requires a publicly reachable HTTPS URL (tunnel or server). This is a platform
constraint, not a code defect, but it must be planned for.

### TikTok (`accounts.tiktok_upload`, `accounts.py:764`)
1. `POST /post/publish/creator_info/query/` to read allowed privacy levels.
2. `POST /post/publish/video/init/` with `source=FILE_UPLOAD`, size, chunk size, chunk count.
3. Chunked PUT: one piece up to 64 MB, else 10 MB pieces with `Content-Range`.
4. Poll `POST /post/publish/status/fetch/` every 5 s, up to 120 times.
5. If the app is unaudited, TikTok refuses public posting: the code retries as `SELF_ONLY` and records
   a note on the account ("Posts are private until this server's TikTok app is reviewed").

This is the most complete of the three uploaders (chunking + progress polling).

## 4. Queue, scheduling, limits

`posting.py`:

- Loop every 3 s; each due post uploads on its own thread.
- Per-account gap (`creator.post_gap_min`, default 45 min) and per-account daily cap
  (`creator.daily_cap`, default 6), plus a per-platform day limit from settings (`day_limit`, default 3).
- **Duplicate prevention:** refuses to enqueue the same `(job, clip, account)` while it is
  `scheduled`, `posting` or `posted` (`posting.enqueue`).
- `paused` stops scheduled posts; a manual "Post now" still goes.
- Reschedule with optimistic concurrency: `reschedule(pid, due_at, expected_due_at)` refuses if the
  stored time changed.
- Statuses: `scheduled` → `posting` → `posted` / `failed`; `cancelled`; `deleted` on account removal.

## 5. Failure, retry and rate limiting

| Case | Handling |
|---|---|
| Generic failure | `tries += 1`, retry in 600 s, after 3 tries → `failed` + notification (`posting._post`) |
| YouTube `quotaExceeded` / `dailyLimitExceeded` | global pause until next midnight **America/Los_Angeles**, posts rescheduled (`_pacific_midnight`) |
| YouTube `uploadLimitExceeded` | retry next day at 09:00, up to 3 times |
| YouTube processing | status polled every 20 s; `PROCESSING_MAX` 3 h then counted as posted |
| Video removed on YouTube | `check_gone` every 6 h for posts < 14 days old → `failed` with reason |
| App restart mid-upload | on `posting.start`, `posting` without `processing` → `failed` with "The studio closed during this upload" |
| TikTok publish `FAILED` | raises with `fail_reason`; generic retry applies |
| Instagram / TikTok rate limits | **no specific handling**; only the generic 3-try retry |

## 6. Status, URL and ID storage

Each post record holds `url`, `remote_id`, `status`, `posted_at`, `processing`, `error`, `views`.
The state is mirrored onto the clip (`posting._mirror`) so the clip card shows it. Views are polled
every 30 min for 14 days (YouTube + Instagram only; **TikTok views are never fetched**).

## 7. Account-to-creator mapping

Accounts belong to the user (`users/<uid>/accounts/accounts.json`), not to a creator. A creator
references account ids in `creators.DEFAULTS["accounts"]`; campaigns carry their own
`autopost.accounts` list. There is no database-level ownership link and no uniqueness constraint on
`(platform, remote user id)` beyond the constructed `id`.

## 8. Outstanding platform approvals and permissions

| Platform | Requirement | Status in this repo |
|---|---|---|
| YouTube | Google OAuth app verification + **YouTube API compliance audit** for uploads by non-test users; unverified apps are limited to test users and uploads may be private-only | Not evidenced; `app_open()` toggle exists to hide Connect until approved |
| Instagram | Meta app review for `instagram_business_content_publish`, professional (Business/Creator) account, linked Page if using Facebook login | Code paths exist; approval not evidenced |
| TikTok | App audit required for public posting; unaudited apps are forced to `SELF_ONLY` | Handled defensively in code |
| All | HTTPS public URL for Instagram media fetch | Required |

## 9. Test evidence (executed)

| Suite | Result |
|---|---|
| `test_connect.py` — "connecting YouTube, Instagram and TikTok" | **68 checks passed** |
| `test_yt_limits.py` — quota wait, removed videos | **failed** first run (`ZoneInfoNotFoundError`), **passed** after installing `tzdata` |
| `test_youtube_processing.py` | 5 checks passed |
| `test_youtube_routes.py` | 13 checks passed |
| `test_post_schedule.py` | 1 check passed |
| `test_schedule.py` | 24 checks passed |
| `test_campaign_autopost.py` | 10 checks passed |

All of these use mocked/patched HTTP. **No real upload was attempted.**

## 10. Findings

| # | Severity | Finding |
|---|---|---|
| P1 | High | OAuth state is in-process only; restart or multi-worker breaks connect (and a second app process cannot share it) |
| P2 | **Mandatory prerequisite** | Refresh/access tokens stored unencrypted in JSON; `chmod` is ineffective on Windows. **Phase 1 P1.4 (approved)** encrypts `refresh_token`/`access_token`/`token` with Fernet, DPAPI-wraps the key on Windows (env/mounted secret on Linux), never falls back to plaintext, backs up and atomically migrates, and forbids any agent from reading `accounts.json`, raw tokens or the owner's session — see `ENCRYPTION_DESIGN_P1_4.md` |
| P3 | High | Instagram publishing requires a public HTTPS origin; on a personal LAN setup it will always fail |
| P4 | Medium | YouTube upload reads the whole file into memory and cannot resume an interrupted PUT |
| P5 | Medium | TikTok view counts are never collected, so earnings/analytics are incomplete for that platform |
| P6 | Medium | No platform-level rate-limit handling for Instagram/TikTok beyond a blunt 3-try/10-min retry |
| P7 | Medium | `zoneinfo` requires `tzdata` on Windows; `requirements.txt` does not include it (real crash on quota recovery) |
| P8 | Low | No upload-progress UI (queue shows only scheduled/posting/posted) |
| P9 | Low | Account records are per user, not per creator; a creator can reference an account the same user disconnected (handled at post time, not at enqueue) |
