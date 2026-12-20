# PeakCut Security Notes (Phase 0 safety + Phase 1)

Date: 2026-12-18. This document covers the fail-closed publishing/Drive guard, dry-run and test-mode flags,
structured error/event secret handling, additive migrations, and the residual security gaps that remain open.
It does not claim the whole repository is audited or that existing security debt is fixed.

## 1. Fail-closed external write guard

Implemented in `studio/safety.py` (`require_external_write`, `external_mode`) and called at the lowest current
layers:

- `studio/accounts.py`: `youtube_upload`, `instagram_upload`, `tiktok_upload` before token/HTTP work.
- `studio/drive.py`: folder creation, new/update upload, `_put_once` via `_put`, `upload_clip` and `sync_day`.
- `studio/posting.py`: dry-run branch before any platform call; platform uploaders are also guarded.

Refusal raises `studio.errors.ExternalActionBlocked`, a `PermissionError` with category `PERMISSION_ERROR` and
`retryable = False`. Nothing is sent when the guard refuses.

### Flags and precedence

| Variable | Values | Default | Behavior |
|---|---|---|---|
| `PEAKCUT_PUBLISH_MODE` | `live`, `dry_run`, `blocked` | `blocked` | Real publishing mode. Unknown/empty values are treated as `blocked` (fail-closed). |
| `PEAKCUT_DRY_RUN` | `0`/`1` (also `true`, `yes`, `on`) | `0` | `1` means dry-run for publishing and Drive uploads/sync, even when publish mode is `live`. |
| `PEAKCUT_TEST_MODE` | `0`/`1` | `0` | `1` refuses real external writes with `blocked_test` even when publish mode is `live`. Patched test doubles/mock transport are still allowed. |
| `PEAKCUT_WORKFLOW_TRACKING` | `0`/`1` | `1` | `0` disables workflow/event DB writes. Publish idempotency and approval clip media hashing stay enabled. |

Precedence in `safety.external_mode`: dry-run first, then an explicitly mocked/test-double transport (treated as
`live` because it is not a real external write), then test mode (`blocked_test`), then `PEAKCUT_PUBLISH_MODE`.

### Test-double detection

- Social uploads: `accounts._http_mocked()` compares `httpx.post/get/put` with the real functions saved at
  import time (`accounts._REAL_HTTP`). If tests replace them, the guard permits the call.
- Google Drive: `drive._transport is not None` marks a mock transport (used by `tests/test_drive.py`).
- Tests that call the real upload functions with a patched transport are allowed under `PEAKCUT_TEST_MODE=1`;
  real transports are refused.
- The official harness (`tests/run.py`) sets `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_DRY_RUN=0` and
  `PEAKCUT_TEST_MODE=1`.

### Dry-run behavior

- Publishing (`posting._post`): after approval checks and artifact recording, returns before any platform call;
  the post is saved with `status="dry_run"`, `dry_run=True`, `planned` (platform, account name, title,
  artifact ID, artifact hash) and an `external_call_finished` event. `retry()` accepts `dry_run` posts.
- Social upload functions: if called directly in dry-run, return `("dry-run-<platform>", "")` before token/HTTP.
- Google Drive: `upload_clip` returns a planned action with `dry_run=True` and planned item list; `sync_day`
  returns `ok=True, dry_run=True` with zero uploaded/skipped counts and the day summary. Individual Drive
  upload helpers return a dry-run placeholder instead of sending.
- Not implemented: download/render dry-run planning (the media pipeline needs real media). This is a documented
  gap, not a silent no-op.

## 2. Errors, logs and events

- `studio/errors.py` defines the eleven categories and retry classes. `safe_message` masks bearer tokens,
  `token`/`secret`/`password`/`code` query-style values and full URLs in log/event text.
- `studio/events.py` writes filtered JSON lines through `opslog.write` and rows in `workflow_events`. Fields
  whose name contains `token`, `secret`, `password`, `authorization`, `cookie`, `api_key` or `apikey` are
  dropped; strings are truncated.
- `posting._post` stores structured `error_code` and safe messages in post errors; publish attempts store
  truncated response JSON and safe messages.
- Caveat: event/opslog field-name filtering does not automatically redact secrets placed inside an arbitrary
  `detail` string. Callers must use `errors.safe_message` or write only safe text. Phase 1 tests cover field
  filtering and `safe_message`.
- Source URL provenance strips one-time credential query values (`token`, `key`, `sig`, `auth`, `password`,
  `secret`) and drops URL fragments; the config snapshot only includes non-secret settings/tool versions.

## 3. Data and migrations

- New tables: `workflow_runs`, `workflow_artifacts`, `workflow_events`, `publish_attempts`,
  `idempotency_keys`, plus `schema_migrations`.
- Additive approval columns: `artifact_id`, `artifact_hash`, `artifact_version`, `expires_at`.
- `studio/migrations.py` runs pending migrations once in order at `db.init()`, records them in
  `schema_migrations`, and provides `down <id>`/`down_all` for rollback. Tested on SQLite only.
- Existing JSON files and all existing columns remain readable. No production data folder was touched; tests
  used temporary folders.

## 4. Rollback

1. Turn off workflow metadata writes with `PEAKCUT_WORKFLOW_TRACKING=0` if needed (publish idempotency stays
   on intentionally).
2. Keep publishing fail-closed (`PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_DRY_RUN=0`) or use `dry_run`.
3. Database migrations can be reversed newest first with `python -m studio.migrations down 0003_approval_artifact_fields`,
   then `0002_workflow_tables`, then `0001_agent_steps_video`. Coding rollback is removing the new modules and
   hooks and restoring `accounts.py`, `drive.py`, `posting.py`, `jobs.py`, `approvals.py`, `media.py`, `db.py`
   and `tests/run.py`; then run the full test suite.
4. Applying `down 0002` drops the new workflow/idempotency tables. Do not reverse it while a publish could be in
   flight; unknown publish outcomes recorded there would be lost. Back up the database first.

## 5. Open security gaps and owner actions

- **Approval media binding is active.** `approvals.can_publish` compares the approval row's stored
  `artifact_hash` and `artifact_version` with the clip file and version now. The hash/version are stored even
  when `PEAKCUT_WORKFLOW_TRACKING=0`. Changed bytes, a changed version, a
  missing file, or an old approval without a stored hash needs a new approval. Residual case: legacy/synthetic
  approvals where both stored and current media hashes are empty (no clip file) fall back to the metadata
  snapshot and version checks; any real clip file present requires the stored hash to match.
- **Approved approvals do not expire yet.** Waiting requests use the existing 14-day `KEEP_DAYS` expiry;
  `expires_at` is stored as `now + KEEP_DAYS*86400`. The owner must choose whether approved approvals expire.
- **Plaintext AI key in `data/ai.json`** and plaintext local transcripts remain as found in Phase 0.
- **QC remains advisory**; critical QC does not block approval or publishing.
- **Publish restart reconciliation** marks interrupted/stale attempts as `unknown` and blocks automatic retry;
  it does not query provider APIs to reconcile. An operator must check the account before retrying manually.
- **Google Drive** is still direct functions, not behind the storage interface; resumable range resume,
  checksum verification and quota queueing are not implemented in Phase 1.
- **PostgreSQL migrations, live OAuth/publishing/Drive behavior, dependency vulnerability scanning and existing
  log secret scans were not run or verified.** Environment pin drift recorded in Phase 0 remains.
- **No production social publishing or Drive test was performed; never use real accounts for tests.** To
  publish for real, an owner must explicitly set `PEAKCUT_PUBLISH_MODE=live` (and keep `PEAKCUT_TEST_MODE=0`)
  on a trusted deployment, after reviewing approvals and account connections.
