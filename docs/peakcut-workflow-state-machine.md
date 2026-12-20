# PeakCut Workflow State Machine and Metadata (Phase 1)

Date: 2026-12-18. Status: implemented as an **additive layer** beside the existing JSON job state and SQL
tables. Existing workers still read and write `job.json`, `clips`, `posts.json` and the existing SQL tables;
the new tables and event log record validated state changes, provenance, artifacts, approval metadata and
idempotency without requiring a worker rewrite.

Source files:

- `studio/workflow.py` — states, transitions, runs, artifacts, provenance, config snapshot, tool versions.
- `studio/events.py` — structured events (`logs/ops.jsonl` and `workflow_events`).
- `studio/idempotency.py` — keys and states for download, render, storage upload and publish.
- `studio/migrations.py` — additive schema migrations.
- `studio/db.py` — the new tables and approval columns.

## 1. States

Canonical states (`workflow.STATES`):

`CREATED`, `DISCOVERED`, `SOURCE_SELECTED`, `DOWNLOAD_PENDING`, `DOWNLOADED`, `TRANSCRIPTION_PENDING`,
`TRANSCRIBED`, `CLIP_PLAN_READY`, `RENDERED`, `QC_PENDING`, `QC_PASSED`, `QC_FAILED`, `APPROVAL_PENDING`,
`APPROVED`, `REJECTED`, `APPROVAL_EXPIRED`, `PUBLISH_PENDING`, `PUBLISHED`, `PUBLISH_FAILED`, `COMPLETED`,
`MANUAL_REVIEW`.

Legacy mapping (used to seed a run for a job created before this layer existed):

| Job/clip/post legacy state | Initial workflow state |
|---|---|
| any clip `done` or job `done` | `RENDERED` |
| job `error` or `stopped` | `MANUAL_REVIEW` |
| job `running` | `DOWNLOAD_PENDING` |
| job has a source | `SOURCE_SELECTED` |
| otherwise | `CREATED` |

`MANUAL_REVIEW` is a safe stop for non-retryable failures and unexpected errors. It does not move
automatically; `MANUAL_REVIEW -> APPROVAL_PENDING` is the only allowed automatic exit.

## 2. Allowed transitions

A transition to the same state is a no-op: no version increment and no event. Any other transition not in this
table raises `InvalidTransition`. Unknown states raise `ValueError`.

| From | Allowed next states (besides itself) |
|---|---|
| `CREATED` | `DISCOVERED`, `SOURCE_SELECTED`, `DOWNLOAD_PENDING`, `MANUAL_REVIEW` |
| `DISCOVERED` | `SOURCE_SELECTED`, `MANUAL_REVIEW` |
| `SOURCE_SELECTED` | `DOWNLOAD_PENDING`, `MANUAL_REVIEW` |
| `DOWNLOAD_PENDING` | `DOWNLOADED`, `MANUAL_REVIEW` |
| `DOWNLOADED` | `TRANSCRIPTION_PENDING`, `CLIP_PLAN_READY`, `MANUAL_REVIEW` |
| `TRANSCRIPTION_PENDING` | `TRANSCRIBED`, `MANUAL_REVIEW` |
| `TRANSCRIBED` | `CLIP_PLAN_READY`, `MANUAL_REVIEW` |
| `CLIP_PLAN_READY` | `RENDERED`, `MANUAL_REVIEW` |
| `RENDERED` | `QC_PENDING`, `QC_PASSED`, `QC_FAILED`, `APPROVAL_PENDING`, `MANUAL_REVIEW` |
| `QC_PENDING` | `QC_PASSED`, `QC_FAILED`, `MANUAL_REVIEW` |
| `QC_PASSED` | `QC_PENDING`, `RENDERED`, `APPROVAL_PENDING`, `COMPLETED`, `MANUAL_REVIEW` |
| `QC_FAILED` | `QC_PENDING`, `RENDERED`, `APPROVAL_PENDING`, `MANUAL_REVIEW` |
| `APPROVAL_PENDING` | `APPROVED`, `REJECTED`, `APPROVAL_EXPIRED`, `MANUAL_REVIEW` |
| `APPROVED` | `APPROVAL_PENDING`, `APPROVAL_EXPIRED`, `PUBLISH_PENDING`, `MANUAL_REVIEW` |
| `REJECTED` | `MANUAL_REVIEW` |
| `APPROVAL_EXPIRED` | `APPROVAL_PENDING`, `MANUAL_REVIEW` |
| `PUBLISH_PENDING` | `PUBLISHED`, `PUBLISH_FAILED`, `MANUAL_REVIEW` |
| `PUBLISH_FAILED` | `PUBLISH_PENDING`, `APPROVAL_PENDING`, `MANUAL_REVIEW` |
| `PUBLISHED` | `COMPLETED`, `MANUAL_REVIEW` |
| `COMPLETED` | none (terminal) |
| `MANUAL_REVIEW` | `APPROVAL_PENDING` |

Note: `QC_FAILED` is advisory in Phase 1. Existing QC checks do not block approval or publishing. Approval
artifact hash and version enforcement is active in `approvals.can_publish`: it compares the approval row's
stored `artifact_hash` and `artifact_version` with the clip file and version now. Changed bytes, a changed clip
version, a missing clip file, or an old approval with no stored media hash needs a new approval. Legacy/synthetic
approvals where both stored and current hashes are empty (no clip file) fall back to snapshot and version checks.

## 3. Concurrency and versioning

- Every run has one deterministic `run_id = "run_" + sha256("job\n" + job_id)[:20]` (or a random ID when there
  is no job).
- Every committed transition increments `state_version` by exactly one.
- The update uses compare-and-set: `UPDATE workflow_runs SET ... WHERE id = :id AND state_version = :old`.
  If another writer changed the version first, `rowcount != 1` and the caller gets
  `RuntimeError("Workflow state changed at the same time. Reload and try again.")`.
- Pipeline hooks call `workflow.advance_job(...)`, which is best-effort: it returns `None` for an invalid
  transition and never raises into the media worker. Explicit callers use `workflow.transition(...)`, which
  validates and raises.

## 4. Identifiers and provenance

| Item | Form / fields |
|---|---|
| `run_id` | `run_<20 hex>` from job ID; stable for the life of a job |
| `source_id` | `src_<20 hex>` from canonical URL or file identity (not credentials) |
| `artifact_id` for a clip | `art_<20 hex>` from job ID + clip ID + version |
| `attempt_id` | `att_<16 hex>` for a publish/upload attempt |
| Source URL provenance | stored without one-time credential query values (`token`, `key`, `sig`, `auth`, `password`, `secret` replaced with `[hidden]` URL-encoded) |
| Source artifact | `local_path`, `storage_key`, `source_url`, `canonical_source_id`, `source_hash`, `file_size`, `start_offset`, `end_offset`, `duration`, `width`, `height`, `fps`, `video_codec`, `audio_codec`, `audio_streams`, `container` |
| Transcript provenance | `transcript_model`, `transcript_version` on the run and clip artifact; `transcript_source` (`youtube` or `own`/`moments`) on the run |
| Clip artifact | `output_hash`, `file_size`, `start_offset`, `end_offset`, `duration`, dimensions, source media fields, `transcript_model`, `transcript_version`, `scene_detector_version` (`not_run` in Phase 1), `fingerprint_visual`/`fingerprint_audio` (empty in Phase 1), `qc_result` JSON, `qc_passed`, `version` |
| Run snapshot | `config_snapshot` (app release, safety status, limits, flags, ASR model names, non-secret tool versions) and `provenance` (source URL/ID, media metadata, transcript, source hash). `tool_versions` records app release, Python, `yt_dlp`, `sherpa_onnx`, `sqlalchemy`, `cryptography` and `ffmpeg_available`; it does **not** start ffmpeg just to read its version (so job creation and live tests spawn no process). |

Hashes are SHA-256 of the file, computed up to the 512 MB cap in `workflow.file_sha256`; above that, the hash is
empty and provenance notes `not computed (file too large)`. Missing files hash to an empty string and size 0.

`PEAKCUT_WORKFLOW_TRACKING=0` turns off workflow/event DB writes. Helpers return disabled/stable-ID results
instead, but clip media hashing still runs: `record_clip_artifact` returns the real hash, size, version and
path without DB writes, so approval media binding and changed-media checks still work. Publish idempotency stays
enabled because it is a safety control.

## 5. Structured events

`events.emit(event, **fields)` writes:

1. one JSON line to `logs/ops.jsonl` (via `opslog.write`, field-name secret filtering and 300-character
   truncation), and
2. one row in `workflow_events` with `event`, `user_id`, `run_id`, `artifact_id`, `attempt_id`, `from_state`,
   `to_state`, `state_version`, `error_code`, `detail` and JSON `data` (safe fields only).

Required event names:

`workflow_started`, `state_transition`, `external_call_started`, `external_call_finished`,
`retry_scheduled`, `approval_requested`, `approval_decided`, `approval_expired`, `artifact_created`,
`duplicate_flagged`, `workflow_failed`.

`duplicate_flagged` is part of the contract but no duplicate detector exists in Phase 1. Event fields whose
name contains `token`, `secret`, `password`, `authorization`, `cookie`, `api_key` or `apikey` are dropped.
Callers must pass already-safe text in `detail` (publishing uses `errors.safe_message`, which masks bearer
values, `token=...` query values and full URLs).

## 6. Idempotency and attempts

Scopes: `download`, `render`, `storage_upload`, `publish`. Each key is
`sha256` of delimited inputs (at most 160 characters, stored as hex).

States: `in_progress`, `succeeded`, `failed`, `unknown`.

| Scope | Key inputs (current implementation) | Replay / duplicate behavior |
|---|---|---|
| `download` | URL, start, end, target job directory | Finished result returns the saved file when it still exists; a live `in_progress` claim raises a retry-later error; failure marks `failed` and can be claimed again |
| `render` | job ID, clip ID, target version, offsets, style/layout/template/look, captions, watermark, hook, width, height, quality, caption words | Finished result reuses the rendered file when present; a live duplicate returns without rendering; failure marks `failed` |
| `storage_upload` | `drive`, user, cache key, payload hash (or size fallback), file ID, optional force nonce | Finished result returns the saved Drive file record without another upload; live duplicate raises a retry-later error |
| `publish` | post ID, job ID, clip ID, account, approval ID, artifact ID, artifact hash | Finished result applies the saved `remote_id`/`url` and does not call the platform; live duplicate/unknown refuses to send again |

Unknown publish outcomes: if the upload raises any timeout exception (built-in `TimeoutError`, `socket.timeout`,
http client timeout classes, custom classes named `*Timeout*`), a `RemoteProtocolError`, or an error whose text
says `timeout`/`timed out` after the send, the attempt and idempotency key become `unknown`, the post is marked
failed with `unknown_outcome=True`, and the user is told to check the account before retrying. Timeout exceptions
are always classified as `NETWORK_ERROR`. The same key will never be claimed automatically again, and pressing
retry still cannot send it again.
On startup, `posting.start` marks any `started` publish attempt as `unknown` with a safe error and keeps the
existing interrupted-post message.

`publish_attempts` records one row per attempt: `attempt_id`, `run_id`, `artifact_id`, `post_id`, `platform`,
`account`, `approval_id`, `idempotency_key`, `state`, timestamps, `remote_id`, `response_status`,
`error_code`, `error_message` and a truncated JSON `response` (no secrets).

## 7. Phase 1 wiring points (existing pipeline kept)

- `jobs.create` starts the workflow run.
- `jobs._run_job`/`_run_moments`: source selection/download states, source metadata/hash, transcript model,
  clip plan ready.
- `jobs.render_one`: render idempotency claim/finish and `workflow.record_qc` (artifact hash, QC rows/states).
- `approvals.request`/`auto_approve`/`decide`/`withdraw`: artifact identity columns, waiting expiry, approval
  events and state advances. `approvals.can_publish` and approved rows from `state`/`list_for` compare stored
  `artifact_hash`/`artifact_version` with `workflow.clip_media_state(job, clip)` and expose `artifact_matches`
  and `artifact_reason`; a mismatch blocks the post with `APPROVAL_REQUIRED`. Requests still store the real hash
  and version when `PEAKCUT_WORKFLOW_TRACKING=0`.
- `posting._post`: approval check and existing YouTube limits behavior preserved, dry-run plan, publish
  idempotency, attempt rows, events, structured error codes, safe error messages.
- `posting.start`: interrupted attempts become `unknown`.
- `drive`: guard plus dry-run plan for clip/sync, idempotent `_put_once` for clip/cover/caption/subtitles/day
  data/report uploads and events.

## 8. Known limitations / deferred work

- No download or render dry-run planning (only publishing and Drive); media pipeline still needs real media.
- Approved approvals still do not expire (owner decision open); waiting requests use the 14-day `KEEP_DAYS`
  expiry. Legacy/synthetic approvals with both stored and current media hashes empty fall back to snapshot and
  version checks; any real clip file present requires the stored hash to match.
- Artifact/attempt IDs are not yet stored on every legacy job/post JSON field; correlation is via IDs in the
  new tables/events and the IDs written into posts/approvals.
- No duplicate detector; `duplicate_flagged` is not emitted yet.
- No structured critical QC rules or QC blocking.
- PostgreSQL migration execution, Docker deploy and live provider behavior were not tested here.
- `config_snapshot` includes `safety.status()` at run creation; later flag changes do not rewrite history.
- Tool provenance records `ffmpeg_available` (configured executable found) instead of running `ffmpeg -version`; the ffmpeg version string is not captured yet.
