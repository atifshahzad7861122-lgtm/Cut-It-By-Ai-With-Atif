# PeakCut Current State (Phase 0 Discovery)

Date: 2026-12-17. Discovery was read-only. No production data folder, connected account, AI key, social platform
or Google account was used or changed. No dependency was installed.

Source snapshot:

- Branch: `feat/phase1-correctness`; commit `e747ab3` ("fix: let upload-finish free its disk reservation").
- Working tree is dirty with the uncommitted Phase 1–4 work from the earlier directive (57 changed/untracked
  paths before these Phase 0 docs were added, 60 with them; `git diff --stat`: 15 tracked files changed, 2144
  insertions, 35 deletions).
- Application release string in code: `config.RELEASE = "2026-11-26"`.
- The code and UI call the product **"Cut it by Ai With Atif"**; this specification calls it **PeakCut**. The
  repository name and folder use both names.

## 1. Project layout and entry points

| Area | Path | Notes |
|---|---|---|
| Backend package | `studio/` | 69 Python modules; FastAPI app, workers, media pipeline, data access |
| Web app | `web/index.html` | One 8,529-line HTML/CSS/JS app; no build step for the main app |
| Public/legal pages | `web/*.html`, `web/brand/` | Landing, auth, reset, legal pages, static assets |
| Remotion assets | `remotion/`, `package.json` | Separate Remotion preview/render scripts; not part of the Python test harness |
| Hermes bridge | `hermes/peakcut_mcp.py`, `hermes/README.md` | MCP stdio bridge; its own venv in `hermes/.venv` |
| Tests | `tests/run.py`, `tests/test_*.py` | 91 registered suites; hand-written harness |
| Docs | `docs/`, `docs/audit/`, `docs/implementation/` | Audit and earlier phase reports |
| Tools/scripts | `tools/agent_token.py`, `tools/export_arabic_model.py`, `tools/audit_orphans.py`, `scripts/export-logo.mjs` | Token CLI, model export, audit helper, logo export |
| Ops files | `Dockerfile`, `docker-compose.yml`, `deploy/`, `start.bat`, `AGENTS.md` | Container and local start files |

Entry points:

| Command / file | Purpose |
|---|---|
| `python -m studio.server` | Main FastAPI app; `studio/server.py:main()` runs `uvicorn.run(app, ...)`; host/port from `PEAKCUT_HOST`/`PEAKCUT_PORT` |
| `python -m studio.launch` | Starts the server in a subprocess and opens the browser (writes `data/peakcut.log`) |
| `python -m studio.admin ...` | Admin CLI (`grant`, `revoke`, `list`) |
| `python -m studio.fetch_model [lang]` | Downloads speech models |
| `python -m studio.recorder` | Separate recorder service for live recordings (`PEAKCUT_RECORDER=1`) |
| `python -m studio.asr_worker` | Optional FastAPI ASR worker on a second machine with a GPU |
| `python tools/agent_token.py new/list/off` | Creates, lists and revokes agent tokens |
| `python tests/run.py` | Official test command |
| `hermes/start_hermes.cmd` | Starts Hermes with `HERMES_HOME=hermes/home`; `hermes mcp test peakcut` checks the bridge |
| `start.bat` | Windows local start helper |

## 2. Versions and runtime (this discovery machine)

| Item | Value |
|---|---|
| OS | Windows 10 (`Windows-10-10.0.19045-SP0`), x86_64, 4 logical processors |
| Disk | `F:` had about 15 GB free of 140 GB at discovery |
| Python (project venv) | 3.14.8 (`./.venv/Scripts/python.exe`) |
| Python (PATH `python`) | 3.14.8 (system Python; use the venv executable for tests) |
| Node | v22.16.0 |
| FFmpeg / FFprobe | 9.0.2-essentials_build (gyan.dev) |
| Local database | SQLite (`DATABASE_URL` empty; WAL mode and foreign keys enabled) |
| Deployment target | `Dockerfile` uses `python:3.11-slim`; `docker-compose.yml` uses `postgres:16-alpine` |
| Hermes | Hermes Agent v0.15.2 in Python 3.14.8 venv; `mcp==1.26.0`; 32 `@mcp.tool()` functions |
| Test runner | Hand-written `tests/run.py`; no CI configuration found (`.github` absent) |

Installed Python packages differ from `requirements.txt` in this workspace:

| Package | `requirements.txt` | Installed in `.venv` |
|---|---|---|
| fastapi | `==0.162.5` | `0.142.2` |
| SQLAlchemy | `==2.0.57` | `2.1.6` |
| uvicorn | `==0.54.0` | `0.54.0` |
| httpx | `==0.28.1` | `0.28.1` |
| pydantic | transitive | `2.13.5` |
| cryptography | `>=43` | `51.0.1` |
| pillow | `==11.3.0` | `12.3.0` |
| numpy | `>=2.2.6` | `2.5.3` |
| opencv | `opencv-python-headless...` | `opencv-python==5.0.0.93` |
| sherpa-onnx | `==2.0.1` | `2.0.1` |
| yt-dlp | `==2026.10.26` | `2026.10.26` |
| soundfile | `==0.14.0` | `0.14.0` |
| psycopg | `==3.3.9` | `3.3.9` |
| tzdata | `>=2024.1` | `2026.6` |

Other installed packages that are not declared in `requirements.txt` and are not used by current code paths:
`faster-whisper==1.2.1`, `alembic==1.20.1`, `pytest==9.1.1`, `pytest-asyncio==1.4.1`. They are environment
drift, not implemented features. See the Phase 0 report.

`package.json`: Remotion 4.0.543, React 19.3.1, sharp 0.35.5. No Node test command is defined.

## 3. FastAPI routes and background workers

### Routes

`studio/server.py` has **213 route decorators** (some decorators share one handler): 96 GET, 86 POST, 15 PUT,
15 DELETE, 1 PATCH. `studio/asr_worker.py` has 2 more routes (`GET /healthz`, `POST /decode`). The app disables
OpenAPI docs (`docs_url=None`, `redoc_url=None`, `openapi_url=None`).

Main route groups in `studio/server.py`:

| Group | Examples |
|---|---|
| Public pages, static, health | `/`, `/login`, `/signup`, `/reset`, legal pages, `/app`, `/admin`, `/whats-new`, `/healthz`, `/brand/{name}`, `/assets/{name}`, `/favicon.*`, `/manifest.json`, `/robots.txt`, `/sitemap.xml` |
| Auth and public config | `/api/public`, `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout`, `/api/auth/me`, `/api/auth/password`, `/api/auth/forgot`, `/api/auth/reset`, `/api/auth/resend-verification`, `/auth/verify`, `/auth/google/start`, `/auth/google/callback` |
| App status and sync | `/api/status`, `/api/sync`, `/api/overview`, `/api/usage`, `/api/notifications`, `/api/settings`, `/api/feedback`, `/api/rating`, `/api/me/photo`, `/api/account/delete` |
| Videos, clips, uploads, templates | `/api/jobs`, `/api/jobs/{jid}`, `/api/jobs/{jid}/cancel`, `/api/jobs/{jid}/stop`, `/api/jobs/{jid}/retry`, `/api/jobs/{jid}/clip-anyway`, `/api/jobs/{jid}/clips/{cid}`, `/api/jobs/{jid}/clips/{cid}/render`, `/api/jobs/{jid}/clips/{cid}/text`, `/api/jobs/{jid}/clips/{cid}/write`, `/api/jobs/{jid}/clips/{cid}/subtitles`, `/api/jobs/{jid}/clips/{cid}/copy`, `/api/preview`, `/api/channel-preview`, `/api/upload`, `/api/upload/start`, `/api/upload/{upid}`, `/api/upload/{upid}/{n}`, `/api/upload/{upid}/finish`, `/api/upload/{upid}` (DELETE), `/api/layouts`, `/api/brands`, `/api/templates*`, `/api/clips.zip`, `/api/bulk/delete`, `/api/facecam/detect`, `/media/{jid}/{name}` |
| Creators, campaigns, branding | `/api/creators*` (CRUD, avatar, campaigns, logos, live, cam frame/find), `/api/campaigns*` (public list/detail/intelligence/refresh), `/api/my-campaigns*`, `/api/branding` (GET/PUT/DELETE), `/api/branding/check`, `/api/whop*`, `/api/earnings*`, `/api/sources/discover` |
| Live and discovery | `/api/live/active`, `/api/live/watch`, `/api/live/{jid}/clip`, `/api/live/{jid}/stop`, `/api/live/autopost` (GET/POST), `/api/live/post-all`, `/api/live/stop-all`, `/api/discover/*` |
| Approvals, schedule, posts | `/api/approvals`, `/api/approvals/{aid}/approve`, `/reject`, `/withdraw`, `/api/schedule`, `/api/posts`, `/api/posts/{pid}/move`, `/api/posts/{pid}/{action}` (cancel/retry/now), `/api/posts/{pid}/schedule` |
| Agent door and Agents page | `/api/agent/v1/tools`, `/api/agent/v1/call`, `/api/agent/v1/runs`, `/api/agents/tokens*`, `/api/agents/runs`, `/api/agent-overview`, `/api/agent-loop`, `/api/agent-loop/policy/{account}`, `/api/agent-loop/runs*` (create, finished, stop, pause, resume, approve-start) |
| Storage, Drive, apps, update | `/api/storage*`, `/api/drive`, `/api/drive/sync`, `/api/drive/disconnect`, `/oauth/drive/start`, `/oauth/drive/callback`, `/api/apps`, `/api/update*`, `/api/app/*` |
| Social OAuth, webhooks, public clip link | `/oauth/{platform}/start`, `/oauth/{platform}/callback`, `/pub/{token}.mp4`, `/webhooks/meta/deauthorize`, `/webhooks/meta/data-deletion` |
| Admin | `/api/admin/overview`, `/api/admin/users*`, `/api/admin/feedback*`, `/api/admin/email-preview`, `/api/admin/test-email` |

`Gate` middleware (`server.py`) runs before every request: resolves the signed-in user or local owner, enforces
same-origin writes, request size caps (256 KB normal; upload caps from config), admin-area hiding, email
verification, security headers, and routes agent tokens only to `/api/agent/v1/`.

### Background workers and loops

Started in `server._startup()`:

| Worker / loop | Where | Behavior |
|---|---|---|
| Release notice | `server._tell_release` | One-time bell notice 20 s after startup |
| Speech model fetch | `fetch_model` | Background download if missing and `PEAKCUT_FETCH_MODEL!=0` |
| Load monitor | `load.start` via `jobs.start` | Samples CPU/RAM every second, disk every 15 s |
| Video workers | `jobs.start` | `PEAKCUT_JOB_WORKERS` threads consuming a fair queue; 1 quick-clip worker; `PEAKCUT_LIVE_RENDER_WORKERS` live-render workers; housekeeping loop (starts after 120 s, then every 6 h) |
| Live recording | `live.start` | Recording sessions, stream watch loop every 2 min (after 20 s), chat/AI threads, optional separate recorder process |
| Posting queue | `posting.start` | Single-instance lock (`posts.lock`); queue loop every 3 s; YouTube processing loop every 20 s; views loop every 1800 s; alert digest every 60 s; keep-awake loop every 30 s; one upload thread per due post |
| AgentLoop | `agentloop.start` | Wakes every 3 s or on event; advances active/waiting runs one stage at a time |
| Campaign refresh | `campaigns.start` | Public campaign list refresh every 30 min unless `PEAKCUT_CAMPAIGN_REFRESH=0` |
| Drive sync and clip upload | `drive.start` | Registers `on_clip_ready`; loop every `PEAKCUT_DRIVE_SYNC_EVERY` (min 30 s, default 300 s) unless `PEAKCUT_DRIVE_SYNC=0`; per-clip upload thread |
| Discovery cache warm-up | `discover.warm_up` | Background warmers for live/discovery caches |
| Update check | `updates.start` | Every minute unless `PEAKCUT_UPDATE_CHECK=0`; optional auto-install |
| Alerts | `alerts.digest_loop`, `alerts.keep_awake_loop` | Daily digest per user; keep Windows awake while busy |
| Mailer | `mailer.py` | Background thread sends email |
| Separate services | `studio/recorder.py`, `studio/asr_worker.py` | Optional recorder process; optional remote ASR FastAPI service |

## 4. AgentLoop entry points and state handling

Module: `studio/agentloop.py` (1,103 lines). Database tables: `agent_runs`, `agent_steps`, `agent_policies`.

- **Stages:** fixed order `check -> choose -> make -> selfcheck -> approve -> schedule -> review`.
- **Run states:** `running`, `waiting`, `paused`, `done`, `stopped`, `failed`; active states are running, waiting,
  paused. One active run per owner. A run can process up to 3 videos (`target.batch`, `target.video_no`).
- **Step states:** `in_progress`, `completed`, `awaiting_human`, `failed`; each stage attempt is a new
  `agent_steps` row with `attempt`, `tools`, `approval_id`, `note`, `result` JSON (truncated to 20,000 chars).
- **Persistence:** run state and targets live in SQL rows; restart recovery is done by the loop selecting
  `running`/`waiting` runs from the database. There is no separate checkpoint table beyond `agent_steps`.
- **Start gate:** stage `make` cannot run until the owner calls `approve_start` (`/api/agent-loop/runs/{id}/approve-start`);
  `save_policy` always writes `ask_before_start=True` and ignores attempts to disable it. A policy cannot approve
  a start. Auto-approve in `_stage_approve` requires owner start (`start_approved_by == "you"`), policy enabled,
  score threshold, campaign allow-list, daily cap and no prior rejection.
- **Tool calls:** every stage tool call goes through the agent door (`agenttools.call_builtin`) with a built-in
  token (`In-app agent`, scopes `read,jobs:write`) and an idempotency key derived from
  `run_id:stage:tool:extra` (`agent_calls.idem_key`). This is the only idempotency mechanism in the workflow.
- **Waiting/approval:** `_Waiting` writes an `awaiting_human` step and sets run state `waiting`; `_resumable`
  checks the newest approval state for waiting schedule steps. Approval decisions wake the loop.
- **Pause/resume/stop:** owner or token with `runs:write`; waiting/paused stop at once; running pause is
  cooperative after the current step; resume restores previous state and paused reason; stop is final.
- **Retries/errors:** temporary `_Fail(retry=True)` and unexpected exceptions retry up to `MAX_TRIES=3` with
  `RETRY_DELAY=10 s`; permanent `_Fail` fails the run with a plain reason. `_Wait` means the video is still
  being made. No error code taxonomy is stored.
- **Self-check stage:** computes `clipcheck` on clips missing a `checks` list, saves to job JSON, then calls
  `production_review`; passes only clips with decision `pass` and `can_post`. If no clips or a stopped job, fails.
- **Owner-only routes:** policy edit, run create/stop/pause/resume/approve-start, approvals. Agent door tools:
  `runs_list`, `run_get` (read) and `run_start`, `run_pause`, `run_resume`, `run_stop` (`runs:write`).

There is **no** unified workflow state machine with `run_id`, `source_id`, `artifact_id`, `attempt_id`,
`state_version`, `config_snapshot` or `provenance`. The existing identifiers are job ID (timestamp + random),
clip ID (`clip01`... within a job), agent run ID (`secrets.token_hex(8)`), step ID (autoincrement), approval ID
and post ID (`token_hex(8)`).

## 5. Hermes MCP tools, authentication, scopes and approval gates

- **Bridge:** `hermes/peakcut_mcp.py` exposes 32 tools (`@mcp.tool()`), each calling
  `POST /api/agent/v1/call` with JSON `{tool, args, idempotency_key?}` and header `X-Agent-Token`. It reads the
  token from `PEAKCUT_AGENT_TOKEN` or the file named by `PEAKCUT_AGENT_TOKEN_FILE`. Base URL is `PEAKCUT_URL`
  (default `http://127.0.0.1:8765`); request timeout is `PEAKCUT_TIMEOUT` (default 60 s). The bridge holds no
  account tokens and cannot read saved sign-ins.
- **Agent doors:** `/api/agent/v1/tools`, `/api/agent/v1/call`, `/api/agent/v1/runs`. `Gate` accepts an agent
  token only on paths starting `/api/agent/v1/`; any other path with an agent token header is refused (403) when
  `PEAKCUT_AGENT_ACCESS` is off, and an agent token cannot reach dashboard routes at all.
- **Authentication:** agent tokens start with `pk_`, are at least 24 chars, stored only as SHA-256 hash in
  `agent_tokens`, and must be unrevoked. A built-in per-owner token is created for AgentLoop and appears as
  `In-app agent`; revoking it stops the loop.
- **Scopes:** `read`, `jobs:write`, `runs:write`. Tools map to one required scope; `call()` refuses missing
  scopes with 403. Rate limit: 240 calls per 60 s per token; idempotency keys are per token (same key replays
  the recorded result, or returns 409 if the recorded call failed). Every call is written to `agent_calls`
  (tool, args, key, ok, error, ms, result; args truncated 1000, result 20000).
- **What agents can do:** inspect status/jobs/campaigns/videos/production/branding/approvals/posts/analytics/
  earnings/live streams; start/cancel/retry jobs; start production; ask for approval; schedule an
  already-approved clip; start/pause/resume/stop in-app runs.
- **What agents cannot do:** approve their own approval request, approve a run start, change policy, edit
  branding, delete data, change settings, read saved sign-ins, or publish directly. Approvals and
  approve-start are owner-only routes guarded by session auth and same-origin checks.
- **Owner approval mechanism:** `approvals.py` stores requests in SQL table `approvals` with a snapshot hash
  (`sha256` of job, clip, title, description, hashtags, heading, start, end). Owner decides approved/rejected;
  auto-approve creates an approval row with `asked_by="Auto policy"` and can be withdrawn by the owner. Waiting
  requests expire after 14 days (`KEEP_DAYS`); approved requests have no time expiry.
- **Hermes setup:** `hermes/README.md` documents the tool table, token creation, `hermes/home/.env`, MCP
  config, and `hermes mcp test peakcut`. Hermes uses its own Gemini key in `hermes/home/.env`; it is not
  PeakCut's key.

## 6. Current media download, transcription, clipping, rendering, storage and publishing flow

### End-to-end flow

1. **Input:** owner uploads a file (`/api/upload` or `/api/upload/start` + pieces + finish) or submits a link
   (`/api/jobs`, allowed hosts from `PEAKCUT_ALLOWED_SITES`: YouTube, Twitch, Kick). `jobs.create` writes
   `job.json` and queues it; uploads keep a disk reservation.
2. **Download and preparation (`jobs._run_job`):**
   - URL jobs call `media.info` (yt-dlp metadata), then `media.download_audio` (audio only, with download range
     for partial videos) and, for short videos, `media.download` in the background; long videos / >1080p fetch
     per-clip sections instead (`media.download_section`).
   - File jobs call `media.probe` (ffprobe: width, height, duration; rejects no video, no audio, >4K).
   - `media.extract_audio` makes 16 kHz mono WAV; `media.load_audio` and `media.loudness_per_second` compute
     loudness.
3. **Transcript:**
   - YouTube borrow: `media.youtube_words` (auto captions in spoken language) or
     `media.youtube_english_words`; stored as word dicts in `job["transcript_from"]` and `words.json`.
   - Local/remote speech-to-text: `transcribe.transcribe` via `sherpa-onnx` (`OfflineRecognizer.from_transducer`,
     model from `fetch_model`; English Parakeet 0.6B int8 default, Arabic FastConformer model, GPU/provider options).
     If `PEAKCUT_ASR_URL` is set, chunks go to `studio/asr_worker.py` on a second machine and fall back locally.
   - Output adds word timestamps; transcript saved to `users/<uid>/jobs/<jid>/words.json`.
4. **Clip selection:** `brain.find_clips` asks the configured AI provider (Gemini/OpenAI-compatible/Anthropic/
   local) for moments using transcript, loudness, optional chat/heatmap/excite/focus; optional `PEAKCUT_LISTEN`
   audio pass; optional ad/static filtering (`quality.static_ranges`); optional moments/heatmap windows. Clips
   are appended to `job["clips"]` with `id`, `start`, `end`, `style`, `layout`, captions, status `queued`.
   Manual/agent-selected clips and hand-made clips are separate paths in `live.py`/server routes.
5. **Rendering:** `jobs.render_one` fetches needed source piece if missing, optionally gets local transcript for
   clip, calls `render.render_clip` (FFmpeg + Pillow; templates, layouts, captions, watermark; each ffmpeg encode
   timeout 600 s via `RENDER_SECONDS`; hardware encoder fallback), writes `clips/<cid>.mp4` and sidecar JSON.
6. **Post-render checks:** `clipcheck.check` runs one ffmpeg pass (ebur128 loudness/peak, blackdetect,
   freezedetect against source stretch; 120 s timeout); writes `clip["checks"]` list of `{code, text}`; empty list
   means no warnings **or** check failure (the function returns `[]` when ffmpeg cannot read it). `version`
   increments on re-render; `on_clip_ready` callbacks fire once at version 1 (posting queue auto-enqueue and
   Drive upload).
7. **Job end:** `jobs._set` marks status `done` (or `error`/`stopped`), creates a notice, logs to creator log.
   Resuming after restart uses `words.json` and saved clips. `KEEP_SOURCE`/`TIDY` control source retention.
8. **QC/review:** `production.review` / `video_intel` are read-only assessments saved to `production_records`;
   `clipcheck` warnings and campaign length/hashtag rules become "needs a look". They do not block approval or
   publish by themselves.
9. **Approval:** owner or policy creates an approval snapshot row (`approvals`); `approvals.can_publish` checks
   state approved, still-matching metadata hash, and optional account coverage.
10. **Post queue and upload:** `posting.enqueue` writes a scheduled entry to `posts.json` (dedupe in memory/JSON
    for same job+clip+account in open/posted states). `posting._run` picks due scheduled posts every 3 s and
    starts one thread each; `_post` checks `approvals.can_publish` immediately before upload, then calls the
    platform upload function; success stores `posted` (or `posting`+`processing` for YouTube) with `remote_id`
    and URL; failures retry up to 3 tries with 600 s wait, with special waits for YouTube quota/upload limits.
11. **Storage and Drive:** local copies live under the data folder/builder job dirs. If Drive is connected and
    sync is on, finished clips are uploaded to Google Drive under `PeakCut/<date>/clips/` with cover, caption
    and subtitles; daily Excel/data sync runs in background or via `/api/drive/sync`. If a local clip is missing
    when posting, `drive.ensure_local` tries to download it from Drive first.
12. **Analytics/earnings:** `posting._stats` polls views every 30 min (YouTube/Instagram only); `analytics.py`,
    `earnings.py`, `whop.py` summarize without changing published posts.

### Real publishing code paths (social platforms)

All social publishing goes through `posting._post` and `studio/accounts.py`:

| Path | Function / lines | Trigger | Timeouts and behavior |
|---|---|---|---|
| Post queue worker | `posting._run` -> `_go` -> `_post` (`posting.py:354`) | Every 3 s for due scheduled posts, including `post_now` (`now=True`) and retries | Upload thread per post; checks approval first; broad exception retry logic |
| YouTube upload | `accounts.youtube_upload` (`accounts.py:607`) | `_post` when platform `youtube` | Start resumable session timeout 60 s; whole-file PUT timeout 900 s; no chunk/resume; no idempotency key |
| Instagram upload | `accounts.instagram_upload` (`accounts.py:880`) | `_post` when platform `instagram` | Container create timeout 60 s; resumable upload or signed public link; poll up to 90 × 6 s; publish timeout 60 s; permalink timeout 30 s |
| TikTok upload | `accounts.tiktok_upload` (`accounts.py:1004`) | `_post` when platform `tiktok` | Creator info/init/poll via HTTP timeout 60 s; chunks 64 MB or 10 MB; PUT timeout 900 s; poll up to 120 × 5 s |
| Approvals gate | `approvals.can_publish` called in `_post` | Before every upload | Only approval state + metadata snapshot match; no media hash, no QC gate |
| Queue entry points | `posting.enqueue` callers | `POST /api/posts`; `POST /api/posts/{pid}/now|retry`; `POST /api/live/post-all`; `posting.on_clip_ready` for campaign/creator autopost; AgentLoop `_stage_schedule` -> agent tool `posts_schedule`; Hermes `peakcut_posts_schedule` | Queue only; no direct upload route found |
| Auto-post config | `posting.on_clip_ready`, `live.set_live_autopost`, `start_stream_url` | Clip finished at version 1; campaign/creator `autopost` enabled | Enqueues scheduled posts; still requires approval in `_post`; no publish without approval |
| Restart behavior | `posting.start` | Server start | Read-only copy disables posting if lock exists; any `posting` entry without `processing` is marked `failed` with "studio closed during this upload"; no remote reconciliation |

There is **no** mock publishing adapter in production code. Tests that hit upload code replace
`accounts.youtube_upload`, `instagram_upload`, `tiktok_upload` or `accounts.httpx` with fakes, and
`tests/run.py` uses a fresh temporary data folder with blank OAuth/SMTP/AI keys and `PEAKCUT_DRIVE_SYNC=0`.

### Other external write operations (not social publishing)

- **Google Drive:** `drive.on_clip_ready` -> `drive.upload_clip`; `drive.start` -> `sync_due`; `POST /api/drive/sync`
  -> `drive.sync_day`; `_put`/`_upload_new`/`_upload_update` write files and folders via Drive API. OAuth token
  refresh writes `drive.json`. Disconnecting deletes local `drive.json`/DB rows but does not delete Drive files.
- **OAuth connect/exchange:** `/oauth/{platform}/start|callback`, `/oauth/drive/*` exchange codes and write
  account records (not publishing).
- **Alerts/email:** Discord webhook/Telegram send in `alerts.send`; SMTP send in `mailer.send` (both behind user
  configuration; blank in tests).
- **AI APIs:** `ai.py` httpx POSTs to configured provider; defaults timeouts 120/180 s; retries in `brain.ask_ai`.
- **Whop:** `WHOP_API_KEY` for live campaigns/earnings (no key present in tests).
- **Updates/self-update:** `updates.py` checks GitHub and can run git/pip restart on explicit owner action.
- **Downloads:** yt-dlp/Twitch/Kick/YouTube metadata and media; YouTube `oembed`; Content Rewards public page;
  discovery APIs (Twitch GQL, Kick, YouTube, Twitch profile). These are network reads/downloads.

## 7. Database tables and migration mechanism

`studio/db.py` defines 18 SQLAlchemy Core tables:

`users`, `sessions`, `usage`, `email_ok`, `email_tokens`, `feedback`, `notices`, `admin_log`, `agent_tokens`,
`agent_calls`, `campaign_records`, `drive_files`, `media_records`, `production_records`, `approvals`,
`agent_policies`, `agent_runs`, `agent_steps`.

- Engine selection: `DATABASE_URL` if set (`postgresql+psycopg://...`), else SQLite file
  `users/../peakcut.db` in the data folder. SQLite uses WAL, `PRAGMA foreign_keys=ON`, `busy_timeout=30000`.
- Schema creation: `db.init()` calls `meta.create_all(engine)` at startup. There is **no migration framework
  in use** (Alembic is installed in the venv but not wired, not in `requirements.txt`, and not imported).
- Only one column migration exists: a try/except block in `db.init()` inspects `agent_steps` and runs
  `ALTER TABLE agent_steps ADD COLUMN video INTEGER NOT NULL DEFAULT 1`. Exceptions are swallowed.
- No down migrations, no schema version table, no rollback mechanism. `tests/test_upgrade.py` covers an older
  database upgrade path for existing fields only.
- PostgreSQL runtime behavior was not tested in this Phase 0 discovery; SQLite is the local database.

File-based stores (JSON/JSONL) in the data folder:

| Location | Contents |
|---|---|
| `data/peakcut.db` (or PostgreSQL) | Tables above |
| `data/posts.json`, `data/posts.lock` | Post queue and single-instance lock |
| `data/ai.json` | Saved AI provider, models, base URL and **plain-text API key** (mode 600) |
| `data/apps.json` | Server OAuth app IDs/secrets (secrets encrypted) |
| `data/link.key` | Key for signed public clip links |
| `data/campaigns_refresh.json`, `data/whop.json`, `data/update.json`, `data/version.json` | Refresh state, Whop settings, update state |
| `data/preferences/` | Caption brand profiles (`caption-brands.json`) |
| `data/logs/ops.jsonl` (+ `.1` rotation) | Operational log for agent run lifecycle and refused agent calls |
| `data/tmp/`, `data/models/`, `data/fonts/` | Chunk uploads/temp, speech models, caption fonts |
| `data/recorder/` | Recorder job control and state files |
| `users/<uid>/accounts/accounts.json`, `settings.json` (+ `.enc` backups) | Connected social accounts (tokens encrypted), per-user settings/alerts (secret keys encrypted) |
| `users/<uid>/creators/<cid>/creator.json`, `log.jsonl`, `videos/`, `live/` | Streamer records and logs |
| `users/<uid>/creators/_campaigns/campaigns.json` | Saved My campaigns |
| `users/<uid>/jobs/<jid>/job.json`, `words.json`, `source.*`, `clips/*` | Video job state, transcript, media, clip files (`clip.json` sidecars, covers, subtitles) |
| `users/<uid>/drive.json` | Drive OAuth tokens (encrypted), settings, folders, last sync/error |
| `users/<uid>/branding.json` | Branding profiles |
| `users/<uid>/earnings.json`, `live_autopost.json`, `photo.img` | Earnings evidence, live auto-post preference, profile photo |
| `storage.json` (project root) | Owner-chosen data folder location |

## 8. Test commands and baseline result

Official command (from `AGENTS.md`): `python tests/run.py`. Executed baseline on this machine:

```
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py
```

The extra `PEAKCUT_STORAGE_RESERVE_GB=3` matches earlier gates on this machine because `F:` has only about 15 GB
free (default reserve is 15 GB). The harness starts a throwaway server on `127.0.0.1:8799` (or
`PEAKCUT_TEST_PORT`) with a temporary `PEAKCUT_DATA`, `PEAKCUT_ACCOUNTS=1`, `PEAKCUT_VERIFY_EMAIL=1`,
`PEAKCUT_DRIVE_SYNC=0`, `PEAKCUT_CAMPAIGN_REFRESH=0`, `PEAKCUT_FETCH_MODEL=0`, `PEAKCUT_UPDATE_CHECK=0`, blank
Google/SMTP/AI keys, empty `DATABASE_URL`, and a dead AI address (`http://127.0.0.1:9/v1`). It deletes the
temp folder afterward.

Baseline result:

- **Full gate, first run:** 91 suites; 2,245 PASS checks counted (one check failed); 101 unittest cases;
  harness summary 0 failures / 0 errors / 0 skipped; suite failure `a live recording carries on through an app
  restart`; duration 1104 s; exit code 1. The failed check was "app 2: it started from where the transcript
  had got to" (got `30.2926875`; expected within 8 s of the phase 1 endpoint). This is the known timing/load
  flake recorded in `docs/implementation/KNOWN_LIMITATIONS.md` lines 83–85. It was not modified or skipped.
- **Isolated rerun of that suite** (`tests/test_recorder_restart.py`): 19/19 PASS, exit code 0, 61 s.
- **Full gate, repeat run:** 91 suites; 2,246 checks passed; 101 unittest cases; failures 0, errors 0, skipped
  0; duration 1052 s; exit code 0.

Exact summary lines:

```
First full run:
Suites run: 91   (checks passed: 2245; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
FAILED: a live recording carries on through an app restart
PHASE0_BASELINE_DURATION_SECONDS=1104 EXIT_CODE=1

Repeat full run:
Suites run: 91   (checks passed: 2246; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
All tests passed.
PHASE0_BASELINE_RERUN_DURATION_SECONDS=1052 EXIT_CODE=0
```

- Test files: 91 `tests/test_*.py` files; all 91 are registered in `tests/run.py` (plus `tests/run.py` and
  `tests/__init__.py`).
- Suites: 91; checks (PASS lines): 2,246 on the clean repeat run (2,245 on the first run because one check
  failed); unittest cases: 101; failures/errors/skipped: 0/0/0 on the repeat run, with the one known flake on
  the first run.
- Some suites use `unittest` (they report `Ran N tests ... OK` and contribute the 101 cases); the rest print
  `PASS` lines. `tests/run.py` counts both separately.
- No pytest, tox or CI pipeline is configured. No test touched a real social account, AI key, Google app
  credential or production data folder. Several upload tests replace upload functions or `accounts.httpx` with
  fakes; `test_drive.py` uses a mock transport (`drive._transport`).

## 9. Environment variables and secret management

Settings come from environment variables and an optional `.env` in the project root (`.env` is git-ignored;
`.env.example` is the template). `config._load_dotenv()` uses `setdefault`, so real environment variables win.
The local `.env` currently declares only the key name `PEAKCUT_AGENT_TOKEN` (value not inspected or printed).

Main groups (full reference in `.env.example` and module docstrings):

- **Core/data/security:** `PEAKCUT_DATA`, `PEAKCUT_STORAGE_FILE`, `PEAKCUT_PORT`, `PEAKCUT_HOST`,
  `PEAKCUT_PUBLIC_URL`, `PEAKCUT_TRUST_PROXY`, `PEAKCUT_AUTO_RELOAD`, `PEAKCUT_CLIENT_IP_HEADER`,
  `DATABASE_URL`, `PEAKCUT_ACCOUNTS`, `PEAKCUT_AGENT_ACCESS`, `PEAKCUT_STORAGE_RESERVE_GB`,
  `PEAKCUT_REQUEST_THREADS`, `PEAKCUT_POST_LOCK`, `PEAKCUT_SESSION_DAYS`, `PEAKCUT_SSL_CERT`, `PEAKCUT_SSL_KEY`,
  `PEAKCUT_RELEASE_NOTICE`, `PEAKCUT_REPO_URL`, `PEAKCUT_FOLLOW_URL`.
- **Limits/load:** `PEAKCUT_MAX_UPLOAD_MB`, `PEAKCUT_UPLOAD_PART_MB`, `PEAKCUT_JOB_WORKERS`,
  `PEAKCUT_MAX_JOBS_PER_USER`, `PEAKCUT_MAX_LIVE`, `PEAKCUT_MAX_LIVE_PER_USER`, `PEAKCUT_LIVE_RENDER_WORKERS`,
  `PEAKCUT_MAX_VIDEO_HOURS`, `PEAKCUT_MAX_LIVE_HOURS`, `PEAKCUT_MAX_USER_GB`, `PEAKCUT_MAX_CREATORS`,
  `PEAKCUT_KEEP_SOURCE`, `PEAKCUT_TIDY`, `PEAKCUT_RECORDER`, `PEAKCUT_ALLOWED_SITES`, `PEAKCUT_BUSY_CPU`,
  `PEAKCUT_MIN_FREE_RAM_GB`, `PEAKCUT_MIN_FREE_DISK_GB`, `PEAKCUT_LIVE_AI_TIMEOUT`, `PEAKCUT_CLIP_MINUTES`,
  `PEAKCUT_CLIP_CHECKS`, `PEAKCUT_HW_ENCODE`, `PEAKCUT_FFMPEG_DIR`.
- **AI:** `PEAKCUT_AI_PROVIDER`, `PEAKCUT_AI_MODELS`, `PEAKCUT_AI_KEY`, `PEAKCUT_AI_KEY_FILE`,
  `PEAKCUT_AI_BASE_URL`, `PEAKCUT_LISTEN`, `PEAKCUT_AI_AUDIO_MODELS`, `PEAKCUT_AI_FIX_MODELS`,
  `PEAKCUT_AI_FIX_THINKING`, `PEAKCUT_AI_TIMING_MODEL`, `PEAKCUT_AI_INTERACTIONS`, `PEAKCUT_YT_TRANSCRIPT`,
  `PEAKCUT_YT_PROXIES`.
- **Speech/media:** `PEAKCUT_SKIP_STATIC`, `PEAKCUT_STATIC_THRESHOLD`, `PEAKCUT_STATIC_MIN_SECONDS`,
  `PEAKCUT_FETCH_MODEL`, `PEAKCUT_MODELS`, `PEAKCUT_ASR_MODEL`, `PEAKCUT_ASR_MODEL_AR`,
  `PEAKCUT_ASR_MODEL_AR_URL`, `PEAKCUT_ASR_MODEL_AR_SHA256`, `PEAKCUT_ASR_IDLE_MINUTES`, `PEAKCUT_ASR_PROVIDER`,
  `PEAKCUT_ASR_THREADS`, `PEAKCUT_ASR_COPIES`, `PEAKCUT_ASR_BATCH`, `PEAKCUT_ASR_URL`, `PEAKCUT_ASR_TOKEN`,
  `PEAKCUT_ASR_REMOTE_BATCH`, `PEAKCUT_ASR_REMOTE_PARALLEL`, `PEAKCUT_ASR_REMOTE_INFLIGHT`,
  `PEAKCUT_EMOJI_DIR`.
- **OAuth/apps/secrets:** `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_CLIENT_FILE`,
  `PEAKCUT_IG_APP_ID`, `PEAKCUT_IG_APP_SECRET`, `PEAKCUT_IG_CONFIG_ID`, `PEAKCUT_TIKTOK_CLIENT_KEY`,
  `PEAKCUT_TIKTOK_CLIENT_SECRET`, `PEAKCUT_TOKEN_KEY`, `PEAKCUT_TOKEN_KEY_FILE`, `PEAKCUT_KEY_DIR`.
- **Email/legal:** `PEAKCUT_SMTP_HOST`, `PEAKCUT_SMTP_PORT`, `PEAKCUT_SMTP_USER`, `PEAKCUT_SMTP_PASSWORD`,
  `PEAKCUT_SMTP_PASSWORD_FILE`, `PEAKCUT_MAIL_FROM`, `PEAKCUT_VERIFY_EMAIL`, `PEAKCUT_CONTACT_EMAIL`,
  `PEAKCUT_LEGAL_NAME`, `PEAKCUT_LEGAL_COUNTRY`.
- **Drive/campaigns/updates/Whop/misc:** `PEAKCUT_DRIVE_SYNC`, `PEAKCUT_DRIVE_SYNC_EVERY`,
  `PEAKCUT_DRIVE_RECENT_DAYS`, `PEAKCUT_CAMPAIGN_REFRESH`, `PEAKCUT_UPDATE_CHECK`, `WHOP_API_KEY`,
  `PEAKCUT_TEST_PORT` (test harness), `POSTGRES_PASSWORD`, `PEAKCUT_DOMAIN` (compose).
- **Test harness additions:** temporary `PEAKCUT_DATA`, `PEAKCUT_PUBLIC_URL`, `PEAKCUT_HOST`, `PEAKCUT_AUTO_RELOAD`,
  `DATABASE_URL=""`, `PEAKCUT_ACCOUNTS=1`, `PEAKCUT_VERIFY_EMAIL=1`, `PEAKCUT_TOKEN_KEY` (fixed test key),
  `PEAKCUT_UPLOAD_PART_MB`, `PEAKCUT_MAX_UPLOAD_MB`, and the AI stand-in variables.

Secret management approach:

- Env or `*_FILE` settings are read through `config._secret()`/`config.google_client()`; files hold a single
  secret and are re-read at most once per minute.
- Social OAuth tokens and Drive tokens are encrypted at rest with `crypto.py` (Fernet, prefix `fernet:v1:<kid>:`).
  On Windows the key is a random key protected by Windows DPAPI under `%LOCALAPPDATA%\CutItByAiWithAtif\keys\`;
  on Linux/Docker it must come from `PEAKCUT_TOKEN_KEY` or `PEAKCUT_TOKEN_KEY_FILE`. There is no plaintext
  fallback; old plaintext account/app files are migrated once with encrypted backups.
- Server OAuth app secrets in `apps.json`, notification credentials (Discord webhook, Telegram token) and
  account tokens in `accounts.json`/`drive.json` are encrypted. Agent tokens are stored only as SHA-256 hashes.
- **Plain-text gap found:** the dashboard-saved AI key is stored in `data/ai.json` as JSON text (file permissions
  `0600`, not encrypted). The key is never returned by the API (only `has_key` and last 4 characters).
- Hermes secrets live in `hermes/home/` (not in git). Agent tokens are passed to Hermes in
  `hermes/home/.env`; the bridge reads the token per call.
- `opslog._safe()` drops field names containing token/secret/password/authorization/cookie/api_key/apikey and
  truncates values; agent call records store tool args/results truncated. Job logs/transcripts (`words.json`)
  and `job.json` are plain local files under the data folder.
- No dependency vulnerability scanner is configured or was run in Phase 0 (`docs/audit/SECURITY_AUDIT.md` also
  notes no `pip-audit` CVE scan). No secret-value scan of existing logs was run in Phase 0.

## 10. Current retry, timeout, cancellation and recovery behavior

| Area | Timeout / retry / recovery facts |
|---|---|
| yt-dlp downloads | `media.run` subprocess timeout default 3600 s; `_ydl` `socket_timeout=20`; YouTube route fallback `media._yt` tries routes/proxies with 3 s pause and 600 s refusal backoff; `download_audio` retries `yt_dlp.utils.DownloadError` up to 4 attempts with waits 5/10/15 s; download progress checks `_check_stop` |
| ffprobe / ffmpeg | `media.probe` uses `media.run` 3600 s; `clipcheck` ffmpeg timeout 120 s (failure returns `[]`); clip render encode timeout `RENDER_SECONDS=600` with hardware fallback; other ffmpeg calls in jobs use explicit timeouts 900 s/1800 s or default 3600 s |
| ASR | Local Sherpa pool with queue; remote ASR HTTP timeout 120 s connect 4 s; remote failure falls back locally for 60 s; missing language fallback 600 s |
| AI provider | httpx timeouts 120 s/180 s (model list 10–20 s); `brain.ask_ai` retries rate limits/5xx up to `TRIES` using `retry_wait` (`RATE_WAIT`/`BUSY_WAIT`, asked wait capped to MAX_WAIT or LIVE_MAX_WAIT); breaks to next model on 5xx or non-retryable; daily limit not waited |
| AgentLoop | Stage `_Fail(retry=True)`/unexpected exception up to 3 tries with 10 s delay; `_Wait` loops on next tick; pause/stop cooperative; checkpoints in SQL; one active run per owner |
| Video jobs | Jobs queue persists `job.json`; startup re-queues `queued` jobs with `resume` and re-queues `remake` clips; `resume` carries on from `words.json`/saved clips; cancellation sets stop flags checked in download/render loops; errors become status `error` with friendly message; `error.log` in job folder |
| Live | Buffer/recorder restart recovery, reconnect logic, ad-skip relay; `PEAKCUT_MAX_LIVE_HOURS`; stream recovery functions in `live.py`; optional separate recorder survives app restart |
| Posting | Queue worker retries general failures 3 times with 600 s wait then `failed`; YouTube `quotaExceeded`/`dailyLimitExceeded` waits until Pacific midnight, `uploadLimitExceeded` waits next day up to 3 times; processing poll every 20 s with 3 h max `PROCESSING_MAX`; startup marks interrupted `posting` posts `failed`; **no publish idempotency key and no remote reconciliation** |
| Drive | httpx client timeouts 40–60 s; `_call` retries HTTP errors/429/500/503 up to 3 tries with 0.3 s/0.6 s backoff (no jitter); 404 during `_put` recreates folders once; no range resume, checksum or quota handler; per-clip upload and sync errors saved to `drive.json` and retried by later sync |
| Update check | httpx timeouts 15–20 s; git commands default 300 s (specific calls 30/60 s); startup import smoke test 180 s; `pip install -r requirements.txt` 1800 s |
| Agent door | Per-token rate limit 240/60 s; idempotency key replays existing result (or 409 on failed recorded call); tool functions still generally not idempotent behind the door |

Cancellation/recovery summary: jobs and live have file/SQL-backed resume paths; AgentLoop has SQL checkpoints;
posting only marks interrupted uploads failed; there is no durable artifact/publish attempt ledger, no
`attempt_id`, no structured retry classification, and no state-transition validation.

## 11. Current logging and observability

- **stdout/stderr:** server startup and errors print to console; `studio/launch.py` redirects to
  `data/peakcut.log` when started that way. `traceback.print_exc()` appears in several worker catches.
- **Ops log:** `studio/opslog.py` appends JSON lines to `data/logs/ops.jsonl` (max 1 MB, rotates to `.1`); current
  events are agent run lifecycle (`run_created`, `run_step`, `run_paused`, `run_pause_requested`, `run_resumed`,
  `run_start_approved`, `run_finished`) and `agent_call_refused`. No events for external calls, artifacts,
  retries, approvals generally, or terminal job failures.
- **Agent calls:** SQL `agent_calls` records every agent-door call with tool, args, idempotency key, ok, error,
  duration and result (truncated); owner UI reads via `/api/agents/runs`.
- **Creator logs:** `users/<uid>/creators/<cid>/log.jsonl` records clip/post activity.
- **Job errors:** failed jobs write `error.log` in the job folder; `job.json` stores stage/progress/error.
- **Drive:** `drive.json` stores last sync, last error, folder IDs; `drive_files` table stores uploaded files.
- **Notifications:** `notices` table for bell notices; `alerts.py` sends Discord/Telegram daily digest and failure
  alerts; admin alerts for AI provider refusal.
- **Not present:** no structured logging library config, no metrics endpoint, no tracing, no correlation IDs
  across job/clip/artifact/attempt, no central log shipping, no automatic secret scan.

## 12. Known open issues and TODOs

- Code search for `TODO|FIXME|XXX|HACK` in source and pre-existing docs returned **0 matches** (the new Phase 0 documents naturally mention the words).
- Documented limitations live in `docs/implementation/KNOWN_LIMITATIONS.md` (Phases 1–4) and earlier
  `docs/audit/*` reports. Key open items relevant to this specification:
  - No hard development/test publish guard or dry-run mode; test safety depends on temp data, blank keys and
    mocked uploads.
  - No unified workflow state machine, IDs, state version, provenance or config snapshot.
  - No database migration framework; only `create_all` plus one swallowed `ALTER TABLE`.
  - Approval snapshots do not include output media hash; approved approvals do not expire; QC is advisory and
    not enforced at approval/publish.
  - Publish retries are not idempotent and worker restart marks in-flight posts failed; timeout after remote
    success can cause a duplicate post on retry.
  - No scene detection, no optional Whisper fallback (despite an unused `faster-whisper` install), no artifact
    duplicate detection, no storage interface, no resumable Drive upload resume/checksum, no structured error
    codes or structured workflow events.
  - Native local backend is the only tested deployment here; PostgreSQL and live OAuth/publishing are not
    verified in this workspace.
  - Required documents for the new specification do not exist yet: `docs/peakcut-current-state.md` and
    `docs/peakcut-architecture-decisions.md` are created in this Phase 0; `docs/peakcut-workflow-state-machine.md`,
    `docs/peakcut-storage.md`, `docs/peakcut-qc-rules.md`, `docs/peakcut-security.md`,
    `docs/peakcut-benchmark-results.md`, `docs/peakcut-operations-runbook.md` and `CHANGELOG.md` are not created.
- Working tree is dirty from the earlier directive; baseline results are for this uncommitted tree, not commit
  `e747ab3` alone.

## 13. Unknowns recorded as UNKNOWN

- Whether the real (non-test) data folder currently has connected social/Drive accounts: **UNKNOWN** (not
  inspected; production data was not touched).
- Real live OAuth, social upload, Drive upload, AI, Whop and SMTP behavior on this machine: **UNKNOWN** (not
  attempted; no live keys or connected accounts used).
- PostgreSQL runtime behavior and Docker deployment state: **UNKNOWN** (not run in discovery; SQLite only).
- Hermes live model behavior in this Phase 0: **UNKNOWN** (bridge static tool count checked; no model call made).
- Whether any existing logs contain secrets: **UNKNOWN** (no log secret scan was run).
