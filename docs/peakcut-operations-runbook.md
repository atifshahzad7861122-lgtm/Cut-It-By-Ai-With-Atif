# PeakCut Operations Runbook (Phase 0/1 Safety and Metadata)

Date: 2026-12-18. Use this runbook to operate the fail-closed publishing guard, dry-run mode, additive
migrations, workflow metadata and publish idempotency. Do not run live publish/Drive/OAuth tests against real
accounts unless the owner explicitly approves a pilot.

## 1. Normal safe defaults

```
PEAKCUT_PUBLISH_MODE=blocked   # default; unknown values also mean blocked
PEAKCUT_DRY_RUN=0              # 1 = plan only for publish/Drive
PEAKCUT_TEST_MODE=0            # 1 = block real publish/Drive writes (tests force 1)
PEAKCUT_WORKFLOW_TRACKING=1    # 0 = no workflow/event DB writes; publish idempotency and approval media hashing stay on
```

With defaults, approved queued posts will fail with `PERMISSION_ERROR` / blocked message instead of uploading.
This is intentional fail-closed behavior. Check `/api/status` or the server logs for what happened.

- **Dry-run a publish:** set `PEAKCUT_PUBLISH_MODE=dry_run` or `PEAKCUT_DRY_RUN=1`, restart/reload the app,
  approve/queue posts as usual. Posts finish with `status="dry_run"` and a `planned` object; nothing is sent.
  `retry()` accepts dry-run posts, so clear dry-run mode before retrying if real posting is intended.
- **Enable real publishing:** set `PEAKCUT_PUBLISH_MODE=live` and keep `PEAKCUT_TEST_MODE=0` on the production
  deployment only. Verify connected accounts, approvals and queued posts first. Set back to `blocked` to stop
  real uploads immediately at the next check.
- **Google Drive:** same flags apply to folder creation/uploads/sync. Dry-run `upload_clip` returns planned
  items; dry-run `sync_day` returns `ok=True, dry_run=True` with zero uploads. Real Drive writes require
  `PEAKCUT_PUBLISH_MODE=live` or a mock transport in tests.

## 2. Database migrations

Migrations are additive and run automatically inside `db.init()` at app startup.

```bash
# Show status (applied/pending) for the configured PEAKCUT_DATA / DATABASE_URL
./.venv/Scripts/python.exe -m studio.migrations status

# Apply pending migrations (also runs db.init())
./.venv/Scripts/python.exe -m studio.migrations up

# Reverse one applied migration (newest first is safest)
./.venv/Scripts/python.exe -m studio.migrations down 0003_approval_artifact_fields
./.venv/Scripts/python.exe -m studio.migrations down 0002_workflow_tables
./.venv/Scripts/python.exe -m studio.migrations down 0001_agent_steps_video
```

Migrations:

1. `0001_agent_steps_video` — adds `agent_steps.video` if missing (replaces the old swallowed ALTER).
2. `0002_workflow_tables` — creates `workflow_runs`, `workflow_artifacts`, `workflow_events`,
   `publish_attempts`, `idempotency_keys`.
3. `0003_approval_artifact_fields` — adds `approvals.artifact_id`, `artifact_hash`, `artifact_version`,
   `expires_at`.

Back up the database before any `down` on a production install. `down 0002` drops the new workflow/idempotency
tables, including any unknown publish-outcome protection records. Do not reverse while publishing is active.
PostgreSQL migration execution is not yet verified in this repo.

## 3. Inspecting workflow runs, artifacts, events and attempts

Use SQL against the configured database (or a read-only copy):

```sql
-- Recent runs and states
SELECT id, job_id, state, state_version, error_code, updated_at
FROM workflow_runs ORDER BY updated_at DESC LIMIT 20;

-- Events for one run (newest last)
SELECT t, event, from_state, to_state, state_version, error_code, detail
FROM workflow_events WHERE run_id = 'run_...' ORDER BY id;

-- Artifacts and hashes for a job
SELECT id, kind, clip_id, version, source_hash, output_hash, file_size, qc_passed, qc_result
FROM workflow_artifacts WHERE job_id = 'job_...' ORDER BY version;

-- Publish attempts and their states
SELECT id, post_id, platform, account, approval_id, state, remote_id, error_code, started_at, finished_at
FROM publish_attempts ORDER BY started_at DESC LIMIT 50;

-- Idempotency records (scopes: download, render, storage_upload, publish)
SELECT scope, key, state, result_ref, attempt_id, updated_at
FROM idempotency_keys ORDER BY updated_at DESC LIMIT 50;
```

Text events are also in `PEAKCUT_DATA/logs/ops.jsonl` (JSON lines, field-name secret filtering, rotated when
over `MAX_BYTES`). `GET /api/status` includes safety status in config snapshots; existing owner/admin routes
still show jobs/posts/approvals.

## 4. Handling a failed or unknown publish

- `status="failed"`, `unknown_outcome=True`, `error_code="NETWORK_ERROR"` (or a timeout/ambiguous error):
  the platform may have received the post. **Check the account first.** The publish idempotency key and
  attempt are `unknown`; pressing retry or running the post again will not send it again.
- If the post is on the platform: there is no automatic reconciliation in Phase 1; record it manually or
  leave it failed and confirm on the platform. Do not delete the idempotency row unless an operator has
  verified it is safe and intentionally wants to clear the block.
- If the post is not on the platform: an operator must make an explicit decision. The safe procedure in
  Phase 1 is to create a fresh post through the normal queue (new post ID gives a new publish key) after
  checking approval and account state; the old post remains failed.
- On startup `posting.start` marks any `posting`+not-processing post failed and any `started` publish attempt
  `unknown`, with a message to check the account before retrying.
- Retryable errors (`RATE_LIMITED`, `NETWORK_ERROR`, `TRANSIENT_PROVIDER_ERROR`, with existing limits) stay
  scheduled with up to 3 tries in posting; YouTube daily quota/upload-limit behavior remains unchanged.

## 5. Approvals and artifacts

- `approvals.request` and `auto_approve` now record `artifact_id`, `artifact_hash` (SHA-256 of clip file) and
  `artifact_version`, plus `expires_at = now + KEEP_DAYS*86400` for waiting requests. This also happens when
  `PEAKCUT_WORKFLOW_TRACKING=0`, because approval media binding is a safety check.
- `approvals.can_publish` checks the stored artifact hash and version against the clip file now. Changed bytes,
  a changed clip version, a missing file, or an old approval without a stored media hash needs a new approval.
  Approved rows in `state`/`list_for` show `artifact_matches` and `artifact_reason`.
- Approval events (`approval_requested`, `approval_decided`, `approval_expired`) are in `logs/ops.jsonl` and
  `workflow_events`; these workflow writes are off when `PEAKCUT_WORKFLOW_TRACKING=0`.
- If a clip file is missing, the stored artifact hash is empty and size is 0; check logs/job folder before
  approving. Both stored and current hashes are empty only for legacy or synthetic approvals with no clip file;
  those fall back to the metadata snapshot and version check.

## 6. Rollback and recovery

1. Set `PEAKCUT_PUBLISH_MODE=blocked` (fail-closed) and `PEAKCUT_DRY_RUN=0`; restart the app if needed.
2. Optional: set `PEAKCUT_WORKFLOW_TRACKING=0` to stop new workflow/event DB writes. Publish idempotency stays
   on; do not disable it to force a retry.
3. Database rollback: reverse migrations in newest-first order as in §2 after backing up. Code rollback:
   remove the new modules/hooks and restore the pre-change `accounts.py`, `drive.py`, `posting.py`, `jobs.py`,
   `approvals.py`, `media.py`, `db.py` and `tests/run.py`; then run focused tests and the full suite.
4. Never delete `logs/ops.jsonl`, `workflow_events`, `publish_attempts` or `idempotency_keys` to "fix" a stuck
   post without checking the platform account first. Unknown outcomes are intentional safety blocks.

## 7. Troubleshooting

| Symptom | Likely cause / action |
|---|---|
| Post failed with "Publishing is fail-closed..." | `PEAKCUT_PUBLISH_MODE` is `blocked` (default) or unknown. Set `dry_run` to plan, or `live` only when real posting is intended. |
| Tests or dev machine tried to upload | Set `PEAKCUT_TEST_MODE=1`; official harness sets it. Use patched HTTP/transport doubles for tests. |
| Drive sync does nothing and says dry-run | `PEAKCUT_DRY_RUN=1` or `PEAKCUT_PUBLISH_MODE=dry_run`; turn off only for real Drive writes. |
| `python -m studio.migrations status` shows pending | Run `python -m studio.migrations up` or start the app (`db.init()` migrates). |
| `InvalidTransition` or workflow not advancing | Existing pipeline hook attempted a state not allowed from the current state; check `workflow_runs.state` and events. Pipeline hooks are best-effort and do not raise into media workers. |
| Duplicate render/download/upload | Idempotency key is `in_progress` or succeeded; check `idempotency_keys` and `publish_attempts`. A stale `in_progress` can be reclaimed after its TTL; `unknown` cannot. |
| No workflow rows | `PEAKCUT_WORKFLOW_TRACKING=0` or a job created before Phase 1 (runs are created lazily on first hook/approval/publish). |

## 8. Test harness reference

`python tests/run.py` starts the app on port 8799 with a temporary `PEAKCUT_DATA`, blank AI/SMTP/Google keys,
dead AI URL, disabled Drive sync, `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_DRY_RUN=0`, `PEAKCUT_TEST_MODE=1`.
Use `PEAKCUT_STORAGE_RESERVE_GB=3` on this machine if free disk is low. Run focused tests with the same env
overrides; never point tests at real data/accounts.
