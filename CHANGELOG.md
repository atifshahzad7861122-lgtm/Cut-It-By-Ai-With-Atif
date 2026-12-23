# Changelog

## 2026-12-23 — Close production gaps for beta

### Added
- Twitch identity persistence: Twitch OAuth + Helix exchange in `studio/accounts.py`, encrypted tokens saved as `tw_<id>` accounts, refresh/revoke, reconnect preserving settings, dashboard card, bulk-link and capability support. Twitch is identity-only (no video upload).
- Publish-job idempotency key and migration `0008_publish_job_idempotency`; duplicate plan submissions cannot create another job for the same clip/account/time slot.
- `tools/provider_smoke.py` (opt-in, default off, private-only, explicit `--execute`) and `docs/implementation/PROVIDER_SMOKE_TESTS.md`.
- `docs/implementation/OPERATIONS_BETA.md` and `docs/implementation/BETA_VERIFICATION_CHECKLIST.md`.

### Changed
- Safety hardening: blocked mode refuses enqueue/retry, holds due scheduled posts with `PUBLISH_BLOCKED` and skips plan targets; emergency-stop resume releases only valid and authorized held posts; live approval and live upload attempts are audited.
- Secret redaction helper (`studio/errors.py:redact_secrets`) extended to token shapes and applied to ops logs.

### Beta verification preparation (no real provider or public post)
- Added Settings > Publish plans dashboard screen (plan list, targets, skipped reasons, approval state and posting results, plus Check again) and `tools/check_publish_plans_screen.py` Playwright browser check.
- Added `tests/test_beta_verification.py` (migration 0008 with rollback, reusable link for four platforms, backup/restore, secret scan) and `docs/implementation/BETA_RELEASE_REPORT.md`.
- Documented the isolated staging environment and exact callback URLs in `OPERATIONS_BETA.md`; added automated check commands and release gates to `BETA_VERIFICATION_CHECKLIST.md`.

## 2026-12-19 — Bounded-autonomy clipping agent (inside existing architecture)

### Added
- `studio/autonomy.py`: owner modes `dry_run` / `approval_required` / `bounded_auto`; checkpointed stages
  `discover -> normalize -> rules_check -> score_select -> source_check -> clip -> qc -> schedule_publish ->
  analytics -> learning -> report`; campaign dedupe + provenance; rule completeness/rights checks; reproducible
  score explanation (unknown payout never counted); final readiness gate using the existing approval gate.
- Additive migration `0005_autonomy_and_learning`: `autonomy_runs`, `learning_history`, and Drive media metadata
  (`mime_type`, `checksum`, `sync_status`, `folder_path`, `permission_verified`) on `drive_files`.
- `studio/drive.py`: configurable folder path under PeakCut, checksum/mime/size/file/folder id registry, remote
  verification, retry-safe idempotent uploads, verified-only Drive links and safe local cleanup.
- Daily Excel report extended with `Daily Summary`, richer `Campaigns`, `Clips and Videos`, `Social Accounts`,
  `Posts and Metrics`, `Learning`; unknown metrics blank, inline-string cells, no tokens/secrets; sample at
  `docs/implementation/sample-daily-report.xlsx`.
- Owner routes for autonomy settings/runs/decide/advance/report and versioned learning history/apply/rollback.
- Read-only agent tools and Hermes MCP tools: `autonomy_status`, `autonomy_runs`, `learning_history`,
  `autonomy_report`; no write bypass for runs, approvals, rules, caps or learning.
- New `tests/test_autonomy.py` (56 checks); migration checks updated to five migrations.
- Docs: `docs/implementation/BOUNDED_AUTONOMY_REPORT.md`.

### Limits
- No account signup/warm-up engagement automation; real statuses only (`owner_created`, `connected`,
  `connection_expired`); accounts created by PeakCut stay unsupported/zero.
- Learning is versioned, small-sample recommendations only, owner-approved safe keys only, rollback kept separate
  from executable safety/policy. ClipsAI remains documentation-only; no Postiz/LangGraph/n8n added.

## 2026-12-19 — Production hardening (campaign rules, publish gate, security, recovery, operations)

### Added
- Versioned campaign rules (`studio/campaign_rules.py`) with per-field status/source/quote/URL/time, record version
  and hash; owner routes `GET/PUT /api/my-campaigns/{key}/rules`; deterministic document extraction (facts known,
  keyword hits `needs_review`); derived defaults only from My campaigns/brief, nothing guessed.
- Deterministic rule validators in `production.review`, `approvals.request/decide/auto_approve/can_publish`;
  approvals bind `rules_version` + `rules_hash`; rule change marks waiting posts `rules_stale`.
- Additive migration `0004_approval_rules_binding` (approvals `rules_version`, `rules_hash`) with down step.
- `safety.validate_config()` startup checks (publish mode, test mode, public bind with sign-in off, https URL,
  token key, database), printed as safe warnings in `_startup` and `main`.
- `accounts._redact()` strips tokens from platform error text.
- Duplicate source URL policy: `jobs.url_key`, `jobs.active_url_job`; `POST /api/jobs` returns the active job with
  `duplicate: true` unless `allow_duplicate` is sent.
- `studio/backup.py` backup/verify/restore CLI (SQLite snapshot or pg_dump, state files, checksums, integrity check,
  restore only into an empty folder, never `.env`/keys/media by default).
- Extended `/healthz` non-sensitive components; `RequestId` middleware plus request id in `opslog`; opslog drops
  caption/transcript/description fields.
- Optional bounded background patrol via `PEAKCUT_PATROL_EVERY` (default off, minimum 30 seconds).
- New suite `tests/test_production_hardening.py`; `tests/test_phase1.py` migration checks updated for `0004`.

### Changed
- `posting.start` marks interrupted `posting` posts `failed` + `unknown_outcome=True`; `posting.retry` refuses
  `unknown_outcome` posts.
- Docs: `docs/implementation/PRODUCTION_READINESS.md`, `.env.example` (patrol, lock, exposure, backup, report).
- Open-source tools evaluation closed: ClipsAI documented only as a future optional benchmark (first trial stopped
  and incomplete, no verified comparison, no code in tree, not a blocker); Postiz kept as future AGPL option;
  LangGraph/Mixpost/ShortGPT/n8n rejected. Added `docs/implementation/CLIPPER_CAPABILITIES_REPORT.md` and
  `docs/implementation/PRODUCTION_VERIFICATION_CHECKLIST.md` (Docker, PostgreSQL, OAuth, private staging).

## 2026-12-19 — Phase 5 publishing intelligence/learning and Phase 6 operations/revenue

### Added

- `studio/publish_intel.py`: connected account health with plain warnings, queue report with approval blockers
  and unknown-outcome handling, best local posting times by day part and weekday with a minimum sample, a
  read-only preflight for one clip, and a combined publishing intelligence read.
- `studio/learning.py`: saved local learning profile (`users/<user>/learning.json`) grouped by platform, streamer,
  campaign and posting time; missing view counts are skipped, not zero; plain suggestions with limits; unsaved
  summary when the saved window does not match.
- `studio/revenue.py`: per-campaign estimated, confirmed and paid money kept apart, warnings, and
  `import_statement` for CSV text or row objects. Confirmed/paid rows need a positive amount, currency, reference
  and date; invalid rows are reported, exact duplicates are skipped, and demo campaigns stay excluded.
- `studio/operations.py`: operations status with plain next actions, read-only safe plan per connected account,
  plain text report, and owner-triggered local patrol that refreshes learning and saves the report.
- Owner routes: `GET /api/publishing/intelligence`, `GET /api/learning`, `POST /api/learning/refresh`,
  `GET /api/revenue`, `POST /api/revenue/import`, `GET /api/operations`, `GET /api/operations/plan`,
  `POST /api/operations/patrol`.
- Read-only agent tools `publish_intel`, `learning_summary`, `revenue_summary`, `operations_status`,
  `operations_plan`; Hermes bridge tools `peakcut_publish_intel`, `peakcut_learning`, `peakcut_revenue`,
  `peakcut_operations`, `peakcut_operations_plan`. Hermes tool count is now 37.
- Agents > Publishing card for publishing intelligence, account health, queue blockers, best times, learned tips,
  revenue totals, operations next actions and Refresh learning / Run patrol buttons.
- New suite `tests/test_phase56.py` (54 checks) registered in `tests/run.py`; Phase 5 and 6 reports and updated
  status, architecture, limitations and Hermes README.

### Final review and commit (2026-12-19)

- Code review of Phase 5 and 6 found one gap: `/api/publishing/intelligence?days=` now passes the same `days`
  window to the learning summary it returns, so the whole card uses one window.
- Phases 2 to 6 (all local work after Phase 1) are committed together in one local commit; nothing was pushed.
- Full gate after the review change: 93 suites, 2,404 checks, 101 unittest cases, 0 failures.

### Review cleanup (2026-12-19)

- Queue summary counts cover every waiting and failed post, not only the rows shown on the first page.
- Preflight always includes the clip's own blocking reason next to account warnings.
- Learning best-time suggestions use the same minimum of three reported posts as the standalone time view.
- Revenue finds the saved campaign name for custom and Whop campaigns; removed unused summary fields.
- Publishing intelligence card does not repeat account warnings, shows global warnings such as paused posting,
  and shows each request's error even when only one request fails. Revenue card keeps each row's own currency,
  shows partial errors and hides fake zero totals when revenue failed to load. Buttons disable while working.

### Safety

- Owner gates are unchanged: no automatic approval, run start, post queue or upload, policy edit or account
  change. Agent/Hermes tokens can only read the new views; revenue import, learning refresh and patrol are
owner-only routes. Views never create confirmed or paid money.

## 2026-12-18 — Phase 0 safety guard and Phase 1 metadata/provenance/idempotency

### Added

- Fail-closed external-write guard (`studio/safety.py`): `PEAKCUT_PUBLISH_MODE=live|dry_run|blocked` (default
  `blocked`, unknown values blocked), `PEAKCUT_DRY_RUN=1`, `PEAKCUT_TEST_MODE=1`, `PEAKCUT_WORKFLOW_TRACKING=1`.
  Guards social uploads in `studio/accounts.py`, Drive writes in `studio/drive.py` and publish in
  `studio/posting.py`; refusals are `ExternalActionBlocked` (`PERMISSION_ERROR`, non-retryable).
- Structured error taxonomy and classification (`studio/errors.py`) with safe message masking.
- Structured workflow events (`studio/events.py`) written to `logs/ops.jsonl` and the new `workflow_events`
  table, with secret field filtering.
- Workflow runs, validated states with compare-and-set `state_version`, deterministic IDs, config snapshot,
  tool versions and provenance (`studio/workflow.py`).
- Persistent idempotency for `download`, `render`, `storage_upload` and `publish` (`studio/idempotency.py`),
  plus `publish_attempts`; unknown publish outcomes are never auto-retried and restarts mark interrupted
  attempts `unknown`.
- Small in-repo additive migration runner (`studio/migrations.py`) with `status`/`up`/`down`, `schema_migrations`
  table and three migrations with down steps: `0001_agent_steps_video`, `0002_workflow_tables`,
  `0003_approval_artifact_fields`.
- Approval rows now record `artifact_id`, `artifact_hash`, `artifact_version` and `expires_at` (waiting expiry
  uses the existing `KEEP_DAYS`); approval events are emitted. At Phase 1 the approval check still used only the
  metadata snapshot; the 2026-12-19 follow-up below adds media binding.
- Google Drive `_put_once` idempotent upload wrapper and dry-run plans for clip/sync; events around Drive calls.
- `media.probe` now returns fps, codecs, audio stream count and container; source metadata/hash is recorded.
- New focused suite `tests/test_phase1.py`; official harness sets blocked publish mode and `PEAKCUT_TEST_MODE=1`.
- Documentation: `docs/peakcut-workflow-state-machine.md`, `docs/peakcut-security.md`,
  `docs/peakcut-operations-runbook.md`, `docs/peakcut-phase-1-report.md`, updated
  `docs/peakcut-architecture-decisions.md` status and `.env.example` safety flags.

### Changed

- `posting._post` uses approval checks as before, records artifact identity, supports publish dry-run, replay
  and unknown-outcome protection, stores structured `error_code` and safe error messages, and records publish
  attempts/events. Existing YouTube daily quota/upload-limit waits and other posting behavior are preserved.
- `jobs.create`, `jobs._run_job`, `jobs._run_moments`, `jobs.render_one` and failure handling write additive
  workflow/provenance hooks and render idempotency.
- `posting.start` marks interrupted publish attempts and idempotency records `unknown`.
- `approvals.request`/`auto_approve`/`decide`/`withdraw` write artifact columns/events and advance workflow
  states best-effort.
- `db.init()` now runs pending additive migrations after table creation.

### Follow-up review (2026-12-19)

- Publish timeout detection now uses `errors.is_timeout` and `errors.is_ambiguous_external_error`. Every timeout
  exception type (built-in, `httpx`, or custom `*Timeout*` classes) and timeout/timed out error text is treated as
  an unknown publish outcome and is never retried or sent again.
- Cleanup: removed unused helpers/constants, moved interrupted-attempt events outside the database transaction,
  recorded each failed publish attempt once, removed the duplicate error-code list in `workflow.py`, simplified
  approval row/artifact helpers, renamed the Drive local `errors` list so it no longer shadows the module, and
  changed withdrawn auto-approvals to move the run to `MANUAL_REVIEW` (the old `REJECTED` move was invalid).

### Approval media binding (2026-12-19)

- `approvals.can_publish` now enforces the stored approval artifact hash and version. It hashes the clip file on
  disk and compares it with the approval row's `artifact_hash` and `artifact_version`. Changed media, a changed
  clip version, a missing file, or an old approval without a stored media hash needs a new approval. List and
  state responses expose `artifact_matches` and `artifact_reason`, and `can_publish` uses the same check. The
  check helper returns one problem reason, which removed the duplicate boolean/reason pair.
- `workflow.record_clip_artifact` now computes the real hash, size, version and path when
  `PEAKCUT_WORKFLOW_TRACKING=0` (still with no workflow/event DB writes), so approval requests store the media
  hash and version and changed-media checks work with tracking off.
- Added tests for unchanged media, changed bytes with the same version, restored bytes, changed version, new
  approval for the new version, missing media, a post that is blocked before upload when its media changed, and
  tracking-off approval hashing plus changed-media/version checks. `test_phase1.py` now has 104 checks.

### Not included / deferred

- Download and render dry-run planning (only publishing and Drive are dry-run capable).
- Approved-approval expiry policy (Phase 7 owner decision); waiting requests still expire after `KEEP_DAYS`.
- Legacy/synthetic approvals where both the stored and current media hash are empty (no clip file) fall back to
  the snapshot and version check; any real clip file present requires the stored hash to match.
- Drive storage interface, resumable range resume/checksums/quota queueing.
- Scene detection, Whisper fallback, layered duplicate detection, structured critical QC blocking,
  orchestration framework evaluation, PostgreSQL/Docker verification, dependency reconciliation.
- No live social/OAuth/Drive/AI tests were run; no production data or real accounts were touched.
