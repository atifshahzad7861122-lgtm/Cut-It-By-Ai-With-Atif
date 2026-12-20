# PeakCut Architecture Decisions and Specification Conflict Log

Date: 2026-12-17. Status: **Phase 0 proposal with the Phase 0 safety guard and Phase 1 implementation
completed on 2026-12-18** (see `docs/peakcut-phase-1-report.md`). The sections below keep the original Phase 0
proposal wording for traceability; the current implementation status is listed in §17 at the end:

- Fail-closed publish/Drive guards, `PEAKCUT_PUBLISH_MODE` (`live|dry_run|blocked`, default `blocked`),
  `PEAKCUT_DRY_RUN`, `PEAKCUT_TEST_MODE` and `PEAKCUT_WORKFLOW_TRACKING` are implemented.
- Structured error categories (`studio/errors.py`), secret-safe events (`studio/events.py`), workflow states
  with compare-and-set (`studio/workflow.py`), provenance/artifact metadata, approval artifact fields and
  idempotency (`studio/idempotency.py`) are implemented.
- The small in-repo additive migration runner (`studio/migrations.py`) is implemented with three migrations
  and down steps.
- Not implemented in Phase 1: download/render dry-run planning (only publishing and Drive), Drive storage
  interface, scene detection, Whisper fallback, layered duplicate detection, structured QC blocking and
  orchestration framework evaluation. Approval artifact hash/version enforcement was added in the 2026-12-19
  follow-up and is active in `approvals.can_publish`.

Phase 0 itself was read-only discovery plus baseline testing and three documentation files. No application
behavior, dependency, schema or production data was changed in Phase 0.

## 1. Binding constraints

- Keep the existing FastAPI backend, `agentloop.py`, Hermes MCP bridge, FFmpeg pipeline, yt-dlp, Sherpa-onnx
  transcription, SQL database, authentication, approvals and publishing controls.
- Make additive, reversible changes. Do not drop or rename existing columns.
- One owner per responsibility. Do not add a second workflow engine or any orchestration framework in Phase 1.
- Every new behavior sits behind a configuration flag until its tests and acceptance criteria pass.
- No live social publishing, OAuth flow, AI provider or Google Drive operation in development or tests.
- Treat media, filenames, subtitles, transcripts and tool output as untrusted input.
- Do not log or commit secrets.
- Stop after each phase and wait for owner approval.

## 2. Responsibility ownership (current code)

| Responsibility | Owner in this repository | Notes |
|---|---|---|
| HTTP API | `studio/server.py` (FastAPI) | 213 route decorators; `Gate` middleware for auth/limits |
| Business workflow | `studio/agentloop.py` plus asset/job states in `studio/jobs.py`, `studio/posting.py` | No unified state machine today |
| Operational tool permissions | `studio/agenttools.py` behind Hermes MCP (`hermes/peakcut_mcp.py`) | Scopes: `read`, `jobs:write`, `runs:write` |
| Human approval | `studio/approvals.py` + owner dashboard routes | Snapshot-hash approvals; start gate in AgentLoop |
| Media processing | `studio/render.py`, `studio/media.py`, FFmpeg/FFprobe | Keep FFmpeg; do not replace |
| Primary transcription | `studio/transcribe.py` with Sherpa-onnx | Keep as default |
| Optional transcription fallback | None today | Whisper is not implemented |
| Local artifact storage | Local files under `PEAKCUT_DATA` (`users/<uid>/jobs/...`) | No storage interface adapter yet |
| Cloud artifact storage | `studio/drive.py` Google Drive API | Direct functions, not behind a common interface |
| Metadata and provenance | SQL `studio/db.py` and per-job/clip JSON files | Mostly JSON files; no migration framework in use |
| Scheduling | Existing threads/timers in workers and `posting.py` | Keep until a measured need is proven |
| Observability | `print`, `data/peakcut.log`, `opslog.py`, `agent_calls`, `log.jsonl`, `error.log` | No run/artifact/attempt correlation IDs |
| Agent supervisor | Hermes in `hermes/.venv` + `hermes/peakcut_mcp.py` | 32 MCP tools |

## 3. Conflicts between the repository and the specification

`docs/peakcut-current-state.md` has the code evidence. Each conflict blocks or changes a phase.

| # | Specification requirement | Repository reality | Impact / needed decision |
|---|---|---|---|
| C1 | Development/test mode must prevent real publishing; dry-run download/render/upload/publish where practical (§6) | **No** `PEAKCUT_TEST_MODE`, publish guard, or dry-run flag exists. Test safety relies on `tests/run.py` using a fresh temp data folder with blank keys and mocked uploads. A developer running the app against a real data folder with a due approved queue can upload to connected accounts. | Add a fail-closed publish guard and explicit real-publish allow flag before Phase 1. Owner must approve flag names/default. Phase 0 did not implement this to keep behavior unchanged. |
| C2 | Unified workflow state machine with validated transitions, `run_id`, `source_id`, `artifact_id`, `attempt_id`, `state_version`, timestamps, error code, `config_snapshot`, `provenance` (§4) | Four separate state sets exist: job status (`queued/running/done/error/stopped/live`), clip status (`queued/rendering/done/error/dropped`), AgentLoop run/stages, post states (`scheduled/posting/posted/failed/cancelled/deleted`). No explicit transition validator, `artifact_id`, `attempt_id`, `state_version`, config snapshot or provenance. Job ID doubles as source/run identity. | Add an additive state/artifact/attempt layer owned by the workflow; map existing states instead of rewriting workers at once. |
| C3 | Additive database migrations using the project's existing migration mechanism, reversible/safely deployable (§7) | No migration framework in use. `db.init()` runs `meta.create_all()` and one try/except `ALTER TABLE agent_steps ADD COLUMN video ...`; exceptions are swallowed. Alembic is installed in the venv but is not in `requirements.txt` and is not imported. | Choose a small versioned migration runner or approve/wire Alembic. Must work on SQLite and PostgreSQL and include down/rollback steps before Phase 1 schema changes. |
| C4 | Approval tied to exact artifact hash; new hash needs new approval; approval expiry (§13) | `approvals._snapshot` hashes job/clip IDs, title, description, hashtags, heading and start/end. It does **not** include the rendered media file/hash or `clip.version`. Re-rendering a clip with unchanged text/times keeps an old approval valid. Only `waiting` requests expire (14 days); `approved` approvals never expire. | Extend approval snapshot with artifact hash/version and expiration. Backward-compatible migration and re-approval rule needed. |
| C5 | Critical QC failure blocks approval; publishing checks artifact existence, QC, approval, expiry, hash, destination, idempotency key, preflight quota (§10, §13) | QC (`clipcheck.py`, `production.py`) is advisory. `approvals.request` and manual approve do not check QC. `posting._post` checks only `approvals.can_publish` (state + metadata hash + account coverage). `clipcheck.check` returns `[]` when ffmpeg cannot read a clip, so a failed check can look like "checked, no problems" in `video_intel`. No preflight quota check; quota errors are handled after an upload attempt. | Add critical/warning QC rule storage, block approval/publish on critical failures, distinguish unchecked from checked-clean. |
| C6 | Every external operation has timeout, retry classification, structured error and safe failure state (§2) | Many httpx/ffmpeg calls have timeouts, but retry decisions use ad hoc string checks (`"HTTP 429"`, `"quotaExceeded"`, etc.) and broad `except Exception`. No structured `error_code` enum or retry classification. | Define the error taxonomy and event schema below; map existing exceptions into it. |
| C7 | Idempotency keys for source download, render, storage upload and publish; retry returns existing result or in-progress, never a duplicate artifact/post (§5, §7) | Idempotency exists only for agent-door calls (`agent_calls.idem_key` per token) and AgentLoop tool steps. `posting.enqueue` dedupes open/posted posts in JSON memory/`posts.json`; it does not protect remote YouTube/Instagram/TikTok uploads. On restart, `posting.start` marks in-flight uploads `failed`; a timeout after remote success can be retried and create a second post. Drive upload has no idempotency key; retries may create/update differently. | Add persistent idempotency records for download, render, upload and publish; record attempts before the external call; reconcile on restart. |
| C8 | Layered duplicate detection for artifacts with evidence and operator override (§11) | Only source discovery compares canonical source URLs with existing videos. No file hash, metadata/duration comparison, perceptual hash, audio fingerprint, embedding, or artifact duplicate workflow. | Add layered duplicate checks in Phase 5 after artifact metadata exists; never delete silently. |
| C9 | Scene detection after download with stored offsets, detector version/config, padding, fallback, feature flag, benchmark (§8) | PySceneDetect is not installed and not in requirements. Clips come from AI transcript/heatmap/chat/loudness/moments logic; no scene boundaries. Existing `docs/audit/OPEN_SOURCE_EVALUATION.md` lists PySceneDetect (BSD-3-Clause) as a candidate only. | Add isolated optional module behind a flag; document license/compat/resources before adding. Keep existing clip selection path. |
| C10 | Optional Whisper fallback behind a flag, benchmarked before default, no diarization claim (§9) | Only Sherpa-onnx path exists. `faster-whisper==1.2.1` is installed in `.venv` but is not in `requirements.txt` and is not imported by code. No benchmark set, WER, timestamp error or resource data. Remote worker also uses Sherpa-onnx. | Treat `faster-whisper` install as environment drift, not adoption. Add optional fallback only after benchmark; keep Sherpa default. |
| C11 | Media QC checks: readable file, full decode, container/codec, duration, resolution/fps, audio stream, black/frozen, silence/clipping, subtitle/overlay safe area, hash, watermark, max file size; rule result JSON; critical blocks approval (§10) | `clipcheck.py` runs one ffmpeg pass for loudness/peak, blackdetect and freezedetect (120 s timeout) and returns `{code, text}` warnings. No full-decode pass, container/codec/fps/audio-stream/safe-area/hash/watermark/max-size checks, no severity threshold fields, no stored rule objects, no block. | Extend QC with a structured rule schema and store per-artifact results; treat existing clipcheck codes as initial warning rules. |
| C12 | Storage interface with `put_artifact`, `get_artifact`, `exists`, `delete`, `head`; local first; Drive adapter behind it; resumable upload, rate limits, checksum/size verification, local fallback, location visibility, safe delete (§12) | Local storage is direct filesystem paths; Drive is direct functions (`drive.py`) with `_put`/`_upload_new`/`_upload_update`. Drive upload uses a resumable session URL but sends the whole file in one PUT with 3 retries and short backoff, no range resume, no checksum/size verification, no quota/rate-limit queue state. Disconnect deletes DB rows but not Drive files; no artifact storage-location field. | Introduce a small storage interface with local adapter first; put Drive behind it; add upload status and safe-delete rules. |
| C13 | Provenance fields: source hash, dimensions/fps/codecs/audio streams, transcript model/version, clip offsets, scene detector version, output hash, perceptual/audio fingerprints, QC rules, approval identity/expiry, publish destination/remote ID/status/attempt ID, tool versions (§7) | Partial only: job source URL/path, title/uploader/duration/width/height; clip start/end, version, checks, posts summary; `ai.model` (AI clip model, not ASR model version); approval state/decided_by/decided_at; post platform/account/remote_id/url/error/tries. No source/output hashes, fps/codecs/audio streams, fingerprints, transcript model version, scene version, approval expiry, attempt ID, dependency version snapshot. | Add additive provenance fields/tables with first Phase 1 implementation; avoid storing secrets or raw transcript in event logs. |
| C14 | Structured events for workflow start, state transition, external call, retry, approval, artifact creation, terminal failure (§6, §15) | `opslog.py` only logs AgentLoop lifecycle and refused agent calls. No unified event schema or correlation IDs. `print`/tracebacks and per-job `error.log`/creator `log.jsonl` are separate. | Extend events using run/artifact/attempt IDs; keep secret filtering and size limits. |
| C15 | Orchestration framework evaluation benchmark against AgentLoop, no multiple frameworks; do not install LangGraph/CrewAI/OpenAI Agents SDK/Prefect/Kestra/Temporal in Phase 1 (§5, §14) | No orchestration framework is installed or used; AgentLoop is the custom engine. No benchmark harness exists for the specification criteria. Existing audit documents mention options only. | Keep AgentLoop for Phase 1. Benchmark later only after workflow/provenance basics; do not add frameworks now. |
| C16 | Secrets: no raw tokens in logs, traces, errors or prompts; protect transcripts inside previews/artifacts; dependency vulnerability scanning (§15) | OAuth tokens, app secrets, notification credentials are encrypted; agent tokens hashed; opslog filters secret field names. **Gap:** dashboard AI key is saved plaintext in `data/ai.json` (mode 600, not encrypted). Transcripts/`words.json` are local plaintext. No dependency vulnerability scan or CI. `docs/audit/SECURITY_AUDIT.md` records no `pip-audit` CVE scan. | Owner decision needed on encrypting/migrating `ai.json` key and transcript protection; add scanning in Phase 0/1 security work. Do not treat existing state as sufficient. |
| C17 | Test harness should run without real social publishing and baseline must be recorded honestly (§2, §16) | Harness uses temp data, blank keys, disabled Drive sync, dead AI address, and tests mock upload paths. No hard guard exists (C1). Also a known timing-sensitive live recorder test (`tests/test_recorder_restart.py`) can fail under full-gate load; see baseline in the Phase 0 report. | Add hard guard; keep documenting/existing handling of load-sensitive test results honestly. |
| C18 | Naming/entry-point alignment | Product code/UI and release are branded "Cut it by Ai With Atif"; specification says"PeakCut". `requirements.txt` pins differ from the current `.venv` installs (fastapi, SQLAlchemy, pillow, opencv variant). Alembic/pytest/faster-whisper are installed but undeclared. | Confirm whether to rename anything (proposal: keep existing code/product name and use "PeakCut" only in the new specification documents). Reconcile environment pins before measuring performance or adding dependencies. |
| C19 | New documents listed in §17 and CHANGELOG | Only `docs/peakcut-current-state.md` and this file exist after Phase 0. `docs/peakcut-workflow-state-machine.md`, `peakcut-storage.md`, `peakcut-qc-rules.md`, `peakcut-security.md`, `peakcut-benchmark-results.md`, `peakcut-operations-runbook.md`, `CHANGELOG.md` do not exist yet. | Create each document as its phase starts; keep assumptions/configuration/failure behavior/owner actions in each. |

## 4. Proposed workflow contract mapping (not implemented)

Target state names from the specification map onto existing data as follows. New code should write the canonical
target state and keep legacy fields in sync during migration.

| Target state | Existing equivalent | Owning step |
|---|---|---|
| `CREATED` | Agent run row created (`agent_runs`, state `running`, stage `check`) or job row created (status `queued`/`live`) | `agentloop.create_run`, `jobs.create` |
| `DISCOVERED` | Campaign/source discovery read result only (`source_discovery.py`, `campaigns.py`); not attached to a run/job | Discovery service |
| `SOURCE_SELECTED` | Job `source` dict type `url`/`file`/`live`; AgentLoop `target` url/job/campaign/creator | `create_from_link`, upload, `create_run` |
| `DOWNLOAD_PENDING` | Job status `queued`/`running`, stage "Getting the audio"; AgentLoop stage `make` | `jobs._worker` |
| `DOWNLOADED` | `job.source_path`, `duration`, `width`, `height`; source file in job folder | `jobs._run_job` |
| `TRANSCRIPTION_PENDING` | Stage "Writing the transcript"; YouTube transcript fetch | `jobs._run_job` |
| `TRANSCRIBED` | `job.transcript_from`, `words.json`; `job.lang` | `transcribe.transcribe` / `media.youtube_words` |
| `CLIP_PLAN_READY` | Clip records appended with status `queued` | `brain.find_clips` + `_run_job` |
| `RENDERED` | Clip status `done`, `file`, `version >= 1`; output sidecar JSON | `render.render_clip` / `jobs.render_one` |
| `QC_PENDING` | `clipcheck.check` run; `production.review` saved to `production_records` | `jobs.render_one`, `agentloop._stage_selfcheck`, `production.review` |
| `QC_PASSED` / `QC_FAILED` | `production_records.decision = pass` / `needs a look` or `fail`; `clip.checks` warnings | Production review (currently advisory only) |
| `APPROVAL_PENDING` | `approvals.state = waiting`; AgentLoop state `waiting` at stage `approve`/`schedule` | `approvals.request` |
| `APPROVED` / `REJECTED` / `APPROVAL_EXPIRED` | `approvals.state = approved/rejected/expired` (only waiting expires after 14 days) | `approvals.decide` / `_state` |
| `PUBLISH_PENDING` | Post status `scheduled` or `posting` | `posting.enqueue` / `_run` |
| `PUBLISHED` / `PUBLISH_FAILED` | Post status `posted` (YouTube may keep `posting` + `processing`) / `failed` | `posting._post` |
| `COMPLETED` | Job `done`; AgentLoop run `done`; posts `posted` | Workers / `agentloop._finish` |
| `MANUAL_REVIEW` | No single state: job `error`/`stopped`, clip `error`, run `waiting`/`failed`, post `failed`, review "needs a look" | Needs explicit mapping |

Proposed transition validation rules:

- Only listed transitions are allowed; any other change raises a validation error and records an event.
- Use a compare-and-set update on `state_version` (increment by one per committed transition). A stale version
  must fail and the caller must reload.
- Each transition records `run_id`, optional `artifact_id`, `attempt_id`, `from_state`, `to_state`,
  `state_version`, `error_code` and plain message.
- Download/render/QC/approval/publish each have their own idempotency key and attempt record. A restart resumes
  from the last committed state; an in-flight publish attempt is reconciled before any retry.
- Terminal states (`PUBLISHED`, `COMPLETED`, `REJECTED`, `APPROVAL_EXPIRED`) do not move automatically.
- A changed artifact hash returns an approved clip to `APPROVAL_PENDING`; it never reuses the old approval.
- `MANUAL_REVIEW` is a safe stop for critical QC failure, duplicate suspicion, non-retryable errors and
  ambiguous publish outcomes. Nothing publishes while a run is in `MANUAL_REVIEW`.

## 5. Proposed error taxonomy and retry policy (not implemented)

| Error code | Meaning | Retry class | Safe failure state |
|---|---|---|---|
| `VALIDATION_ERROR` | Bad input/options or failed state transition validation | No retry | Reject request; job/run stays in prior state with a plain message |
| `AUTH_ERROR` | Missing/expired/invalid credential or OAuth token refresh refused | One token refresh where the provider supports it; otherwise no retry | `MANUAL_REVIEW` requiring reconnect |
| `PERMISSION_ERROR` | Scope, ownership or platform permission refused | No retry | Terminal failure / `MANUAL_REVIEW` |
| `RATE_LIMITED` | Provider 429/quota; includes YouTube daily quota | Bounded retry with provider wait/backoff and jitter | `PUBLISH_PENDING`/queued work kept; no partial post |
| `NETWORK_ERROR` | Timeout, DNS, connection reset, read timeout | Bounded retry with backoff and jitter | Attempt recorded; artifact preserved |
| `TRANSIENT_PROVIDER_ERROR` | Provider 5xx or temporary processing failure | Bounded retry | Attempt recorded; no duplicate artifact/post |
| `MEDIA_DECODE_ERROR` | ffprobe/ffmpeg/yt-dlp cannot decode or invalid media | No automatic retry unless an explicit re-download path is chosen | `QC_FAILED` / `MANUAL_REVIEW`; bad artifact kept for inspection |
| `QC_FAILED` | Critical QC rule failed | No retry until media is fixed/re-rendered | Blocks approval; `QC_FAILED` / `MANUAL_REVIEW` |
| `DUPLICATE_ARTIFACT` | Exact or near duplicate candidate detected | No automatic retry and **no silent delete** | Marked duplicate with evidence; operator may override with reason |
| `APPROVAL_REQUIRED` | Waiting for a human decision | Not an error; wait state | `APPROVAL_PENDING`; expiry becomes `APPROVAL_EXPIRED` |
| `NON_RETRYABLE_ERROR` | All other permanent failures | No retry | Terminal failure / `MANUAL_REVIEW` with plain reason |

Retry limits, base delay and maximum delay must be configurable per operation and recorded on each attempt.
Retry classification must be based on structured status/exception types, not free-text matching, after the
refactor; existing string checks can be mapped temporarily.

## 6. Proposed structured events (not implemented)

Write JSON-line events through a small extension of `opslog` (existing secret-field filtering and size caps
must apply; never include raw tokens, OAuth codes, private signed URLs, or raw transcript text):

```json
{
  "ts": 0.0,
  "event": "state_transition",
  "run_id": "...",
  "source_id": "...",
  "artifact_id": "...",
  "attempt_id": "...",
  "from_state": "DOWNLOADED",
  "to_state": "TRANSCRIPTION_PENDING",
  "state_version": 4,
  "error_code": "",
  "detail": "short safe text"
}
```

Required event names: `workflow_started`, `state_transition`, `external_call_started`, `external_call_finished`,
`retry_scheduled`, `approval_requested`, `approval_decided`, `approval_expired`, `artifact_created`,
`duplicate_flagged`, `workflow_failed`. Existing `run_*` events can be mapped or kept alongside during migration.

## 7. Proposed safety flags and dry-run mode (not implemented)

Because the repository has no guard (C1), this is the first implementation item to approve before Phase 1.

Proposed semantics:

- `PEAKCUT_TEST_MODE=1`: refuse every real social upload, Drive write, OAuth connect/exchange and external
  publishing action with `PERMISSION_ERROR` unless a test explicitly injects a mock adapter.
- `PEAKCUT_PUBLISH_MODE=live|dry_run|blocked` (or equivalent owner-approved names): default `live` only for an
  existing production install to preserve behavior; `dry_run` runs approval/publish checks and records the
  intended upload without network; `blocked` refuses all uploads. Tests and CI force a non-live mode.
- `PEAKCUT_DRY_RUN=1`: for download/render/upload/publish where practical, return a planned-action result with
  no external write and no permanent artifact. Media decode may use local fixtures; no real social call.
- Enforce at the lowest layer (`accounts.youtube_upload`, `accounts.instagram_upload`,
  `accounts.tiktok_upload`, `posting._post`, `drive._put`/`drive._upload_new`/`drive._upload_update`) so a
  missed caller cannot bypass the guard. Fail closed on unknown mode values.
- Audit/log every guard refusal with a safe event; never print tokens.
- Owner must choose the default for existing installs, because changing default behavior could stop an
  already-configured owner's queue.

## 8. Proposed idempotency design (Phase 1, not implemented)

- New persistent table(s), e.g. `workflow_runs`, `artifacts`, `attempts`, `idempotency_keys`; additive only.
- `idempotency_keys` unique on `(scope, key)` where scope is `download|render|upload|publish`; state
  `in_progress|succeeded|failed` with result references and timestamps.
- Deterministic keys:
  - download: canonical source ID + time range + quality + relevant options;
  - render: source/artifact ID + clip offsets + style/template/look options + renderer version;
  - storage upload: artifact hash + destination/folder + storage adapter;
  - publish: approval ID + artifact hash + destination account/platform + queued post ID.
- Repeating a key returns the existing result, or a safe `in_progress` response (HTTP 409/202 style) without
  starting a duplicate artifact or upload.
- Before an external publish call, write the attempt row (`attempt_id`, destination, approval ID, artifact
  hash, request start). On restart/timeout, reconcile: YouTube/Instagram/TikTok status endpoints or saved remote
  IDs are checked before any retry; if the remote result is unknown, stop in `MANUAL_REVIEW` rather than
  posting twice.
- Sensitive values never enter serialized state or logs; only IDs/references.

## 9. Proposed migrations and provenance (Phase 1, not implemented)

- Add a small ordered migration runner with a `schema_migrations` table, or wire Alembic after owner approval;
  each migration is additive, idempotent, runs in a transaction where supported, and has a documented rollback.
- Keep existing JSON job files as the worker's live state at first; write additive SQL provenance/event rows
  and backfill lazily or in a batch. Do not rewrite workers in one step.
- Record at least: canonical source URL/ID; source hash when available; local path/storage key; source duration,
  dimensions, frame rate, codecs, audio streams; transcript model/version; clip start/end; scene detector
  version/config; output hash; perceptual/audio fingerprints when added; structured QC rule results; approval
  identity/timestamp/decision/expiration; publish destination/remote post ID/response status/attempt ID; tool
  and dependency versions.
- SQLite writes need the existing busy timeout/WAL behavior; migrations must be tested on PostgreSQL as well
  before a server deploy.

## 10. Proposed approval and publishing safeguards (Phase 1/7, not implemented)

- Approval snapshot must include artifact content hash (SHA-256 of clip file), clip version, start/end,
  title/description/hashtags/heading, campaign key and destination platform/account IDs.
- Re-rendering, editing media or changing destination requires a new approval.
- Expire approved approvals after a configurable period (owner must choose default; e.g. existing `KEEP_DAYS=14`
  can apply to both waiting and approved after decision).
- Before approval and before publish: verify campaign/account authorization, artifact exists, QC passed with no
  critical failure, approval state/expiry/hash match, idempotency key exists, preflight token/quota check where
  available.
- Add explicit publish action only through existing queue/owner gates; keep owner-only approval and start gate.
- Add mock publishing adapter in tests simulating success, duplicate response, auth failure, rate limit,
  timeout and partial provider failure. Do not implement unsupervised publishing.

## 11. Proposed QC rule schema (Phase 4, not implemented)

Each rule result:

```json
{
  "rule": "black_frames",
  "status": "pass",
  "severity": "warning",
  "value": 0.0,
  "threshold": 0.02,
  "message": "No material black-frame segment detected"
}
```

Proposed `status` values: `pass|fail|warn|could_not_check`; `severity`: `critical|warning`. A `critical` rule
that is not `pass` blocks approval and publish. Warnings are visible and configurable. Store rule results with
the artifact and show both machine-readable and plain-language results. Initial rule set should map existing
`clipcheck.py` checks (`silent`, `quiet`, `loud`, `black`, `frozen`) and add: file readable, full decode,
container/codec, duration tolerance, resolution/frame rate, required audio stream, black-frame percentage,
frozen duration, silence/audio clipping, subtitle/overlay safe areas, output SHA-256, required
watermark/branding elements, and destination maximum file size. Use VMAF/PSNR/SSIM only with a suitable
reference and never as the only check.

## 12. Feature flags proposed for later phases (none implemented)

Suggested names (owner can change):

| Flag | Default | Purpose |
|---|---|---|
| `PEAKCUT_TEST_MODE` | off (tests force on) | Block all real external writes |
| `PEAKCUT_PUBLISH_MODE` | `live` for compatibility; owner decision | `live`, `dry_run`, `blocked` |
| `PEAKCUT_DRY_RUN` | off | Plan-only download/render/upload/publish |
| `PEAKCUT_SCENE_DETECT` | off | Optional PySceneDetect boundary assistance |
| `PEAKCUT_WHISPER_FALLBACK` | off | Optional Whisper transcription fallback |
| `PEAKCUT_QC_STRICT` | off until rules pass tests | Critical QC blocks approval/publish |
| `PEAKCUT_DUP_LAYERS` | off | Layered duplicate detection |
| `PEAKCUT_DRIVE_INTERFACE` | off | Route Drive through storage adapter |
| `PEAKCUT_WORKFLOW_V2` | off | New state machine/IDs dual-write/read compat |

## 13. Phase-specific decisions (proposed)

- **Phase 2 scene detection:** keep manual/AI clip selection; add optional isolated scene module, store source
  offsets + detector version/config, pad boundaries to avoid cutting speech, fallback to current path on failure,
  benchmark before enabling. `docs/audit/OPEN_SOURCE_EVALUATION.md` notes PySceneDetect (BSD-3-Clause); adding it
  requires license/compat/resource documentation and owner approval. No dependency was added in Phase 0.
- **Phase 3 transcription:** keep Sherpa-onnx default; add Whisper behind flag only after evaluation set and
  WER/timestamp/resource/failure benchmark; do not claim diarization unless a real diarization model runs; keep
  diarization separate; redact transcripts in logs. The installed `faster-whisper` is not adopted.
- **Phase 5 duplicate detection:** exact hash first, then normalized metadata/duration, keyframe perceptual,
  audio fingerprint, optional embeddings; record method/threshold/artifact IDs/score/decision reason; mark
  `DUPLICATE_ARTIFACT`, preserve evidence, allow recorded operator override; never delete silently.
- **Phase 6 storage:** small interface (`put_artifact`, `get_artifact`, `exists`, `delete`, `head`) with local
  adapter first; Drive adapter behind it using minimum OAuth scopes (`drive.file` already used), resumable
  uploads with bounded retry/exponential backoff+jitter, interrupted/expired session handling, size/checksum
  verification where supported, store Drive file/folder/MIME/size/status, handle per-user daily/rate limits,
  explicit cleanup/retention, no credentials in logs/repo. Local remains fallback; show local-only/cloud-backed/
  synced; do not delete the only copy without approval; no MinIO without measured need.
- **Phase 8 orchestration:** no framework now. If later approved, evaluate LangGraph and OpenAI Agents SDK
  first, CrewAI only if role-based multi-agent collaboration is needed; do not add Prefect/Kestra/Temporal
  without a proven scheduling/queueing need. Benchmark dummy campaign with Hermes mock tools, approval pause/
  resume, simulated worker restart and traceable final state without real publishing.

## 14. Rollback and compatibility approach

- Every future migration is additive, has a documented down path, and keeps old JSON/SQL fields readable during
  a compatibility window.
- New behavior is behind flags that default off until its phase tests pass; rollback turns the flag off and
  leaves existing data intact.
- Phase 0 itself changes no runtime behavior; rollback is deleting the new Phase 0 documents.

## 15. Decisions that require owner approval before Phase 1

1. **Approve Phase 1 scope** (metadata, provenance, idempotency) and whether the fail-closed test/publish guard
   plus dry-run flags from §6/§7 must be implemented first as a Phase 0 safety prerequisite. Recommended: yes,
   guard first.
2. **Choose the migration mechanism:** small in-repo versioned SQL migration runner (recommended, no new
   dependency) or wire/add Alembic.
3. **Choose publish flag names and defaults** for existing installs (`live` default vs fail-closed dry-run).
4. **Choose approval expiry** for approved approvals and confirm artifact-hash binding.
5. **Confirm whether to encrypt the dashboard AI key in `ai.json`** (and migrate existing keys) and whether
   transcript files need at-rest protection now.
6. **Confirm naming:** keep "Cut it by Ai With Atif" in product/code while new docs use "PeakCut".
7. **Confirm dependency reconciliation** before adding PySceneDetect/Whisper or measuring resources
   (`requirements.txt` currently differs from the installed venv; undeclared `faster-whisper`, `alembic`,
   `pytest` are present).
8. **Confirm no live posting/OAuth/Drive tests** until the Phase 7 mock adapter and owner-approved pilot config.

## 16. Recommended next step

Stop after Phase 0. Do not start Phase 1 data-model changes until the owner approves the list in §15. The first
approved code change should be the publish/test guard and structured error/event foundation behind flags (small,
additive, covered by focused tests), then the Phase 1 migration runner and provenance/idempotency tables.

## 17. Phase 0 safety and Phase 1 implementation status (2026-12-18)

The owner approved the fail-closed guard, dry-run flags, structured errors/events, then Phase 1 metadata,
provenance and idempotency, using a small in-repo additive migration runner and fail-closed publishing by
default. Implemented status against the conflicts above:

| # | Status after this work | Notes |
|---|---|---|
| C1 | **Implemented** | `studio/safety.py`; `PEAKCUT_PUBLISH_MODE` default `blocked` (unknown = blocked), `PEAKCUT_DRY_RUN=1`, `PEAKCUT_TEST_MODE=1`; guards in `accounts.youtube_upload/instagram_upload/tiktok_upload`, `drive` folder/upload/update/clip/sync and `posting._post`; refusal is `ExternalActionBlocked` (`PERMISSION_ERROR`, non-retryable). Dry-run is implemented for publishing and Drive uploads/sync; download/render dry-run is deferred. |
| C2 | **Partly implemented (additive)** | `studio/workflow.py` adds runs, validated transitions, `state_version` CAS, IDs, config snapshot and provenance. Existing JSON job state and workers remain the live state; legacy states map into workflow states at hooks. AgentLoop was not rewritten. |
| C3 | **Implemented** | `studio/migrations.py` with `schema_migrations`, three additive migrations (`0001_agent_steps_video`, `0002_workflow_tables`, `0003_approval_artifact_fields`) and down steps; `db.init()` runs pending migrations. Tested on SQLite only; PostgreSQL deploy verification remains open. |
| C4 | **Mostly implemented** | Approvals store `artifact_id`, `artifact_hash`, `artifact_version` and `expires_at` (waiting expiry uses existing `KEEP_DAYS`) even when `PEAKCUT_WORKFLOW_TRACKING=0`. `approvals.can_publish` enforces the stored artifact hash/version against the clip file now: changed media, a changed version, a missing file, or an old approval without a stored hash needs a new approval. Legacy/synthetic approvals with both hashes empty fall back to snapshot/version checks. Approved approvals still keep their existing no-expiry behavior (owner decision open). |
| C5 | **Not changed** | QC remains advisory; critical QC does not block approval or publish yet. |
| C6 | **Implemented foundation** | Error taxonomy and classification in `studio/errors.py`; posting uses structured `error_code`, safe messages and retry classes while keeping existing YouTube quota/upload-limit waits and other behavior. Not every caller was refactored. |
| C7 | **Implemented foundation** | Persistent `idempotency_keys`, `publish_attempts`, `workflow_artifacts`; keys for download, render, storage upload and publish; publish replay, in-progress/unknown protection and interrupted-attempt unknown marking on start. Unknown publish outcomes are never auto-retried. |
| C8–C12 | **Not started** | Deferred to their phases; no new media/storage/orchestration dependencies were added. |
| C13 | **Implemented foundation** | Provenance fields/tables: source metadata/hash, transcript model/source, clip offsets/hash/size, QC JSON, approval artifact fields, publish attempts/remote IDs, tool/config snapshot. Fingerprints, scene detector, watermark and structured QC rules are deferred. |
| C14 | **Implemented foundation** | `studio/events.py` writes filtered JSON lines to `logs/ops.jsonl` and rows to `workflow_events`; events include workflow start, state transition, external calls, retry, approvals, artifact creation and failure. `duplicate_flagged` is defined in the event contract but no duplicate detector emits it yet. |
| C15 | **Not started** | AgentLoop kept; no orchestration framework benchmark or install. |
| C16 | **Unchanged** | Secret filtering was extended for new events/log fields; `ai.json` plaintext key, transcript files and dependency scanning remain owner decisions/open gaps. |
| C17 | **Implemented** | Test harness sets `PEAKCUT_TEST_MODE=1` and blocked publish mode; test doubles still work. |
| C18 | **Unchanged** | Product name/branding and environment pin drift remain as recorded. |
| C19 | **Partly implemented** | Added `docs/peakcut-workflow-state-machine.md`, `docs/peakcut-security.md`, `docs/peakcut-operations-runbook.md`, `docs/peakcut-phase-1-report.md` and `CHANGELOG.md`; remaining phase documents are still future work. |
