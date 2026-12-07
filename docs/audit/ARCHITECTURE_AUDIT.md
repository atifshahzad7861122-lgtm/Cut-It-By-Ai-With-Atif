# Architecture Audit — Cut it by Ai With Atif (PeakCut)

Phase A deliverable. Repository: `atifshahzad7861122-lgtm/Cut-It-By-Ai-With-Atif`
Commit audited: `7367508` (`main`), working tree clean at audit start.
Audit date: 2026-12-07. Host: Windows 10, Python 3.14.8, FFmpeg 9.0.2, Node 22.16.0, Docker 29.8.2.

> Method: the repository was cloned locally (the workspace was empty), every module under `studio/`
> was read or searched, and the real test suite was executed. Statements below are tied to file and
> line evidence. Anything not verified is marked **NOT VERIFIED**.

---

## 1. Verdict

The system is a **single-process Python monolith** (FastAPI + a large in-process thread pool) with a
**build-free vanilla-JS front end** and **two parallel persistence layers**:

1. **SQLAlchemy** (SQLite or PostgreSQL) holding only identity and telemetry: 8 tables.
2. **JSON files on disk** holding everything operational: jobs, clips, creators, campaigns,
   connected accounts, OAuth tokens, the publish queue, AI settings.

That split is the single most important architectural fact for the planned agentic upgrade. Any agent
that reasons about campaigns, clips, publications or earnings must read the filesystem, not SQL, and
those reads are not transactional across users.

The code itself is unusually careful on security and recovery (see `SECURITY_AUDIT.md`), but it was
built as a personal/small-team tool: **one process, globals in memory, no external queue**.

---

## 2. Inventory (measured)

| Area | Evidence |
|---|---|
| Python application | 49 modules, **20,233 lines** under `studio/` (`wc -l studio/*.py`) |
| Web routes | **174** route decorators in `studio/server.py` |
| Largest modules | `server.py` 2,935 · `jobs.py` 1,886 · `live.py` 1,696 · `brain.py` 1,221 · `render.py` 878 · `accounts.py` 810 · `ai.py` 731 · `facecam.py` 708 · `creators.py` 685 · `whop.py` 611 · `posting.py` 554 |
| Tests | **74** `test_*.py` suites + `run.py` harness |
| Front end | `web/index.html` **689 KB**, single file, no build step; plus `auth.html`, `admin.html`, `reset.html`, `legal.html`, `landing.html` |
| Optional animation | `remotion/` (React/Remotion), `package.json` scripts only; `node_modules/` absent in this clone |
| Database | `studio/db.py`, 120 lines, 8 tables |
| Config | `studio/config.py` 300 lines, env-driven; `.env.example` 12 KB |
| Containers | `Dockerfile` (python:3.11-slim + ffmpeg + deno), `docker-compose.yml` (app, postgres:16, optional `recorder`, optional `caddy`) |

### Module map

| Module | Responsibility |
|---|---|
| `server.py` | All HTTP routes, the `Gate` middleware (identity, CSRF, limits, security headers), uploads, static pages |
| `config.py` | Every setting from env/`.env`; data-folder resolution and relocation |
| `db.py` | Engine, 8 tables, SQLite WAL pragmas |
| `auth.py`, `account.py`, `admin.py` | Passwords (scrypt), sessions, Google sign-in, email links, deletion, admin console |
| `jobs.py` | Video pipeline, fair queue, clip render dispatch, restart recovery |
| `media.py` | yt-dlp ingest, ffprobe, audio extraction, loudness, thumbnails |
| `transcribe.py`, `asr_worker.py`, `fetch_model.py` | sherpa-onnx speech-to-text, model pool, model download |
| `brain.py` | All prompts: moment selection, hooks, captions, live judging |
| `ai.py` | 17 AI providers behind one interface; token accounting |
| `render.py` | FFmpeg/Pillow cutting, layouts, ASS karaoke captions, watermark, facecam compositing |
| `live.py`, `capture.py`, `recorder.py` | Live recording, segment buffer, audio alignment, optional separate recorder service |
| `posting.py` | Queue, scheduling, retries, quota back-off, view polling |
| `accounts.py` | YouTube / Instagram / TikTok OAuth and upload APIs |
| `campaigns.py` | Content Rewards discovery (scrape) |
| `whop.py` | "Whop" campaign directory (hard-coded) + optional API attempt |
| `discover.py` | Twitch/Kick/YouTube "live now", famous streamers, search, image proxy |
| `creators.py` | Creator workspaces, per-campaign rules, clips library |
| `templates.py`, `profiles.py`, `styling.py`, `layouts.py` | Look/template presets, render profiles, styling |
| `quality.py`, `clipcheck.py` | Render quality checks |
| `storage.py`, `load.py` | Data-folder management, machine load gating |
| `usage.py`, `alerts.py`, `mailer.py`, `notices.py`, `feedback.py`, `updates.py` | Telemetry, notifications, email, release notices |

---

## 3. Request path

`server.py` mounts the app, then `Gate` (`studio/server.py:105-256`). Every request passes:

1. **Non-GET/HEAD/OPTIONS**: origin check `_from_here` (403 if cross-site), body cap (256 KB for
   normal calls, upload cap for `/api/upload*`), streaming byte counter.
2. **Identity**: with `PEAKCUT_ACCOUNTS=1` a session cookie (sha256 of token) resolves the user;
   with the default `ACCOUNTS=0` every request is the single local owner, and the `Host` header must
   be a local/own address (DNS-rebinding guard).
3. **Admin area** answers 404 (not 403) to non-admins.
4. **Email confirmation** gate when `PEAKCUT_VERIFY_EMAIL=1`.
5. **Upload pre-flight**: verification, free job slot, disk space — before a byte is accepted.
6. **Security headers** on every response: `nosniff`, `X-Frame-Options: DENY`,
   `Referrer-Policy`, CSP, `Permissions-Policy`, HSTS when HTTPS, `no-store` for `/api/*`.
7. **ETag/304** short-circuit, and a memory-only fast path for `/api/sync` polling.

User identity inside handlers comes from `ctx.uid()` (a `ContextVar`), never from the request body.
Background threads re-bind it with `ctx.as_user(uid)` (`studio/ctx.py`).

### Route groups (174 total)

| Group | Examples |
|---|---|
| Pages | `/`, `/app`, `/login`, `/signup`, `/admin`, `/legal`, `/healthz`, `/robots.txt` |
| Auth | `/api/auth/signup|login|logout|me|password`, `/auth/google/start|callback`, reset, verify |
| Jobs | `POST /api/jobs`, `GET /api/jobs`, cancel, stop, retry, clip-anyway, per-clip render/text/copy/delete |
| Uploads | `/api/upload`, `/api/upload/start`, `PUT /api/upload/{upid}/{n}`, `/finish`, `DELETE` |
| Media | `/media/{jid}/{name}`, `/pub/{token}.mp4` (signed IG delivery), `/api/clips.zip` |
| Creators | CRUD, avatars, cam-frame, auto-record, channel links |
| Campaigns | `/api/campaigns`, `/api/campaigns/{id}`, `/api/my-campaigns*`, `/api/whop/campaigns`, `/api/whop/earnings` |
| Templates | CRUD, default, sample media |
| Live | `/api/live/*`, `/api/multistream/*` |
| Schedule | `/api/schedule`, `/api/posts/*` |
| Admin | `/api/admin/overview|users|feedback|speech|…` |

---

## 4. Persistence map

### SQL (authoritative for identity only)

`studio/db.py`: `users`, `sessions`, `usage`, `email_ok`, `email_tokens`, `feedback`, `notices`,
`admin_log`. SQLite runs with `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=30000`
(`db.py:19-27`). PostgreSQL URL normalisation (`postgres://` / `postgresql://` →
`postgresql+psycopg://`) is in `config.py:190-197`.

### JSON / filesystem (authoritative for operations)

| Data | Location | Writer |
|---|---|---|
| Publish queue (all users) | `DATA_DIR/posts.json` | `posting.py:13`, `_save()` |
| AI provider settings | `DATA_DIR/ai.json` | `ai.py:62` |
| Server OAuth app credentials | `DATA_DIR/apps.json` | `accounts.py:80` |
| Whop settings + custom campaigns | `DATA_DIR/whop.json` | `whop.py:_whop_file` |
| Data-folder choice | `ROOT/storage.json` | `config.py:58` |
| Instagram link signing key | `DATA_DIR/link.key` | `accounts.py:_link_key` |
| Per user: connected accounts + tokens | `users/<uid>/accounts/accounts.json` | `accounts.py:_write` |
| Per user: posting/alerts settings | `users/<uid>/accounts/settings.json` | same |
| Per user: campaign library | `users/<uid>/creators/_campaigns/campaigns.json` | `creators.py:_lib_write` |
| Per creator | `users/<uid>/creators/<cid>/creator.json`, `log.jsonl`, `videos/`, `live/` | `creators.py:549` |
| Per job | `…/videos/<jid>/job.json`, `words.json`, `clips/*.json`, `clips/*.mp4` | `jobs.py:211`, `jobs.py:870` |
| Live capture state | `…/<jid>.json`, `<jid>.state.json` | `capture.py:105-148` |
| Live autopost settings | `users/<uid>/live_autopost.json` | `live.py:1396` |

Writes are **atomic per file** (`tmp` + `replace`) — correct for crash safety of one file, but
**there is no transaction spanning files**. `posts.json` is a single global array guarded by one
`threading.RLock` and loaded once at import (`posting.py:11-18`).

### Caches held only in memory

`auth._sess` (20 s session cache), `auth._states` (Google state), `accounts._states` (OAuth states),
`accounts._settings_mem`, `creators._lib_mem`, `discover._cache` / `_imgs`, `posting._posts`,
`posting._yt_pause`, `storage._used`. Consequences are listed in §9.

---

## 5. Video pipeline

```
source (URL | upload | live recording)
   └─ media.download / upload chunks  ──► DATA_DIR/users/<uid>/…/<jid>/source.mp4
        └─ media.probe (ffprobe: geometry, duration, audio required)
             └─ media.extract_audio → 16 kHz mono WAV
                  └─ transcribe (sherpa-onnx pool | remote ASR worker | YouTube transcript)
                       └─ brain.find_clips (AI: moments, hooks, scores)
                            └─ per clip: audio slice → optional Gemini "listen" → exact cut + words
                                 └─ render.render_clip (FFmpeg + Pillow: 1080×1920, layout, ASS captions)
                                      └─ quality checks (quality.py, clipcheck.py)
                                           └─ clip done → posting.on_clip_ready
```

Evidence: `jobs._run_job` stages (`jobs.py:1486-1778`), `render.render_clip` (`render.py:738`),
`media.probe` (`media.py:422`), `transcribe` pool, `brain` prompts. Job status values observed:
`queued`, `running`, `live`, `done`, `stopped`, `error`; clip statuses: `queued`, `rendering`,
`done`, `error`, `dropped` (`jobs.py` throughout).

Concurrency: a `_FairQueue` (`jobs.py:23`) balances users; N worker threads
(`config.JOB_WORKERS`, default `max(2, cpu_count)`), a dedicated single-clip worker, and
`LIVE_RENDER_WORKERS` for live clips. Machine load gating lives in `load.py` (CPU/RAM/disk).

Restart recovery: `jobs._pick_up_after_restart` requeues `status=queued` jobs with `resume`, requeues
`remake` clip ids, and `load_user` repairs files whose paths moved (`jobs.py:271-320`).

## 6. Live pipeline

`live.py` (1,696 lines) + `capture.py` (ffmpeg subprocess, state files) + optional `recorder.py`
service (`docker compose --profile recorder`) so an app restart does not cut a recording. Ads are
skipped (`adskip.py`), frozen frames detected (`static`), chat spikes read (`pytchat`), clips are cut
from a rolling buffer and rendered by the live workers. Recovery after restart is tested
(`tests/test_recorder_restart.py`, `test_recorder_resume.py`).

## 7. AI layer

`ai.py` exposes one interface over 17 providers (Gemini, OpenAI, xAI, Groq, OpenRouter, Anthropic,
DeepSeek, Mistral, Together, Fireworks, Cerebras, NVIDIA, Moonshot, Qwen, LM Studio, Ollama,
custom). `brain.py` owns every prompt and escapes untrusted video text via `_safe`/`_text`.
`usage.py` records tokens per user per purpose. `can_listen()` restricts audio-listening to Gemini.

## 8. Campaign and publishing layers

- `campaigns.py` scrapes Content Rewards' Next.js payload (`contentrewards.com/c/discover/clipping`),
  30-minute shared cache with stale-while-revalidate (`discover._shared`).
- `whop.py` ships **23 hard-coded campaigns** with invented budgets and `verified: True`, and
  optionally calls `https://api.whop.com/api/v2/campaigns` with a user key (failures swallowed).
- `posting.py` schedules per account with gap + daily cap, dedupes (job, clip, account), retries 3×
  at 10 min, parks YouTube posts until the Pacific-midnight quota reset, polls processing and
  disappearance.
- `accounts.py` implements Google OAuth (upload + readonly), Instagram (native or Facebook login) and
  TikTok (chunked upload, publish polling, private fallback for unaudited apps).

Details and findings: `CAMPAIGN_DISCOVERY_AUDIT.md`, `PUBLISHING_AUDIT.md`.

## 9. Architectural risks (ranked)

| # | Risk | Evidence | Impact |
|---|---|---|---|
| A1 | **Global JSON stores, single process** | `posts.json` global array; `posting._posts` loaded at import; one `RLock` | Two app processes (e.g. blue/green, or a second container) will overwrite each other's posts; no cross-process locking |
| A2 | **Operational data outside SQL** | `jobs.py` job.json, `creators.py` creator.json, `accounts.py` accounts.json | No joins, no referential integrity, no cross-creator analytics; agents must crawl the FS |
| A3 | **God modules** | `server.py` 2,935 lines / 174 routes; `jobs.py` 1,886; `live.py` 1,696 | High change risk; every new agent tool needs a new route or a bypass |
| A4 | **In-memory OAuth state** | `accounts._states`, `auth._states` | A restart mid-connect loses the flow; multi-worker deployment impossible without a shared store |
| A5 | **Token files unencrypted** | `accounts.json`, `apps.json`; `chmod(0o600)` is a no-op on Windows | Any local process/user can read social refresh tokens |
| A6 | **Windows path/locale assumptions** | 260-char workaround in `render._safe_path`; `zoneinfo` needs `tzdata` (missing from `requirements.txt`) | YouTube quota recovery crashes on Windows without `tzdata` (confirmed failure) |
| A7 | **Whop data is fictional** | `whop.py` 23 static campaigns, `verified: True` | Decisions and "earnings" based on non-existent campaigns |
| A8 | **No inter-process job queue** | threads only | An agent cannot enqueue work from outside the process except via HTTP |
| A9 | **No schema migration system** | `meta.create_all` only | Adding tables is fine; changing/backfilling existing tables has no path |
| A10 | **Front end is one 689 KB file** | `web/index.html` | Agent UI surfaces and approvals will be hard to add without refactoring |

## 10. Duplicate / overlapping functionality

- **Two campaign concepts**: `campaigns.py` (live Content Rewards) and `whop.py` (static). The SPA
  presents them as separate pages (`Campaigns` vs `Whop`). They share no model.
- **Two campaign storages per creator**: legacy flattened fields (`campaign_name`, `campaign_url`,
  `rate_per_1k`) kept in sync with the campaign library (`creators.DEFAULTS` comment, `creators.py:20-24`).
- **Three "live" sources**: `live.py` (recording), `discover.py` (who is live), `capture.py`
  (ffmpeg subprocess) — intentional separation, not duplication, but easy to confuse.
- **Two post paths**: creator auto-post and campaign auto-post (`posting.on_clip_ready`), same queue.

## 11. Deployment

`Dockerfile`: `python:3.11-slim`, installs ffmpeg/fonts, copies `studio/` and `web/`, healthcheck on
`/healthz`, `PEAKCUT_DATA=/data`.
`docker-compose.yml`: `db` (postgres:16), `app` (127.0.0.1-bound port), optional `recorder`, optional
`caddy`. `deploy/` holds Caddyfiles and an nginx vhost.
`docker compose config` validated once a `.env` is supplied (it fails only because `.env` is absent
in this clone — expected).

## 12. What agents can reuse (no rewrite needed)

Existing, test-covered service functions that should become agent tools **as-is**:

| Capability | Function |
|---|---|
| Create a clipping job | `jobs.create` + `jobs.enqueue` |
| Campaign list / detail | `campaigns.listing`, `campaigns.detail` |
| Add campaign to a creator | `creators.lib_add`, `creators.add_campaign` |
| Enqueue a post | `posting.enqueue` |
| Schedule view | `posting.schedule`, `posting.overview` |
| Earnings estimate | `posting.overview` (`earnings`), `whop.earnings_summary` |
| Connected accounts | `accounts.list_accounts` |
| Live status | `live.active`, `live.active_mine` |
| AI spend | `usage` module |

The recommendation (detail in `AGENTIC_READINESS_REPORT.md`) is to expose exactly these as narrow
internal tools over HTTP, and **not** to re-implement pipeline logic inside agents.

---

## 13. Limitations of this audit

- PostgreSQL path was **not executed**: no server available; every test runs SQLite. The psycopg3
  URL normalisation was read, not exercised. **BLOCKED**.
- Remotion/animation build was **not run** (`node_modules` absent; `npm ci` is a large install and was
  not authorised). `package.json` scripts are optional to the product.
- Docker image was **not built** (not required for the audit; `docker compose config` only).
- No live social account was connected and nothing was published.
- No real campaign application was submitted; Content Rewards was read from **fixtures** in tests, and
  the live endpoint was not hit during this audit.
