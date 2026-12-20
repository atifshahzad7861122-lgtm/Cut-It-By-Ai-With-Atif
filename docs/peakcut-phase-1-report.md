# PeakCut Phase 1 Report (with Phase 0 safety prerequisite)

Date: 2026-12-18. Owner approval: implement the fail-closed test/publish guard, dry-run flags, structured
errors/events first, then Phase 1 metadata, provenance and idempotency; use a small in-repo additive migration
runner; make publishing fail-closed by default. This work was implemented, not committed. No live social
publishing, OAuth, Google Drive, AI or SMTP test was run; no real account or production data was touched.

## 1. Files changed

Added:

- `studio/errors.py` — error categories, `WorkflowError`, `ExternalActionBlocked`, `classify_exception`,
  `safe_message`.
- `studio/safety.py` — fail-closed publish/Drive guard, publish/test/dry-run/workflow flags.
- `studio/events.py` — secret-filtered structured events to `logs/ops.jsonl` and `workflow_events`.
- `studio/idempotency.py` — download/render/storage_upload/publish keys and claim/finish states.
- `studio/migrations.py` — small additive migration runner with `status`, `up`, `down`.
- `studio/workflow.py` — workflow states, validated transitions, compare-and-set versioning, runs, artifacts,
  provenance, config snapshot, tool versions, QC recording.
- `tests/test_phase1.py` — 104 new checks for guards, dry-run, errors, events, migrations, state machine/CAS,
  provenance, approval artifact fields/media binding (including tracking off) and idempotency.
- `docs/peakcut-workflow-state-machine.md`, `docs/peakcut-security.md`,
  `docs/peakcut-operations-runbook.md`, `docs/peakcut-phase-1-report.md` (this report), `CHANGELOG.md`.

Modified in this work:

- `studio/db.py` — added `workflow_runs`, `workflow_artifacts`, `workflow_events`, `publish_attempts`,
  `idempotency_keys`, approval artifact/expiry columns and `db.init()` migration call.
- `studio/media.py` — `probe` adds fps/codecs/audio stream count/container; `download_audio` uses download
  idempotency.
- `studio/accounts.py` — publish guard before real social uploads and dry-run return values.
- `studio/drive.py` — Drive guards/dry-run, `_put_once` idempotent uploads, events.
- `studio/posting.py` — publish dry-run, artifact identity, publish idempotency/attempts/events, structured
  error codes/safe messages, interrupted-attempt `unknown` marking, retry of `dry_run` posts; existing approval
  checks and YouTube quota/upload-limit behavior kept.
- `studio/jobs.py` — additive workflow/provenance hooks, render idempotency, failure events/state.
- `studio/approvals.py` — artifact columns, waiting expiry, approval events and workflow state hooks (snapshot
  approval semantics unchanged).
- `tests/run.py` — adds `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_DRY_RUN=0`, `PEAKCUT_TEST_MODE=1` to the
  harness environment and registers the new suite.
- `docs/peakcut-architecture-decisions.md` — status and conflict implementation table added.
- `.env.example` — publishing safety flags documented.

Existing working-tree state: the branch was already dirty before this work with earlier-phase changes
(including many untracked `studio/`, `docs/`, `tests/` files). Those were preserved. Nothing was staged or
committed. Temporary test logs in the system temp folder are deleted after recording results.

## 2. Database migrations

Three additive migrations are applied automatically by `db.init()` through `studio/migrations.py`, recorded in
`schema_migrations`, each with a down step:

1. `0001_agent_steps_video` — adds `agent_steps.video INTEGER NOT NULL DEFAULT 1` if missing; down drops it.
2. `0002_workflow_tables` — creates `workflow_runs`, `workflow_artifacts`, `workflow_events`,
   `publish_attempts`, `idempotency_keys`; down drops those tables.
3. `0003_approval_artifact_fields` — adds `approvals.artifact_id`, `artifact_hash`, `artifact_version`,
   `expires_at`; down drops those columns.

No existing column was dropped or renamed. `db.init()` still calls `meta.create_all()` first, then migrations
(so existing old databases get the new columns/tables). Tested on fresh/old temporary SQLite databases,
including repeated `up` (no-op), single `down`, and `down_all` followed by `up`. PostgreSQL execution was not
tested here.

## 3. Dependencies added and licenses

None added and none installed. No new media, storage or orchestration library was adopted. Existing environment
drift recorded in Phase 0 (`requirements.txt` vs `.venv`, undeclared unused `faster-whisper`/`alembic`/`pytest`)
remains open.

## 4. Configuration changes

New flags (also documented in `.env.example` and `docs/peakcut-operations-runbook.md`):

| Flag | Default | Meaning |
|---|---|---|
| `PEAKCUT_PUBLISH_MODE` | `blocked` | `live`, `dry_run` or `blocked`; unknown values are treated as `blocked` |
| `PEAKCUT_DRY_RUN` | `0` | `1` means dry-run for publishing and Drive uploads/sync |
| `PEAKCUT_TEST_MODE` | `0` | `1` refuses real publishing/Drive writes; mocked/patched test doubles still work |
| `PEAKCUT_WORKFLOW_TRACKING` | `1` | `0` disables workflow/event DB writes; publish idempotency and approval clip media hashing stay on |

The official test harness sets `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_DRY_RUN=0`, `PEAKCUT_TEST_MODE=1`.
No `.env` or secret was edited or read; no real credentials were used.

## 5. Commands run, tests and exact results

Environment: Windows, Python 3.14.8 (`.venv`), Git Bash, SQLite, branch `feat/phase1-correctness`, HEAD
`e747ab3`, dirty working tree from earlier work. Full suite used
`PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py` as in the Phase 0 baseline.

Focused runs (all with `PEAKCUT_TEST_MODE=1`, temporary data folders, no network):

| Test | Result | Checks |
|---|---|---|
| `tests/test_phase1.py` (new) | EXIT 0, ALL PASS | 104 PASS |
| `tests/test_live.py` (rerun after tool-version fix) | EXIT 0, ALL PASSED | 4 PASS |
| `tests/test_templates.py` (isolated rerun after full-run flake) | EXIT 0, ALL PASS | 49 PASS |
| `tests/test_yt_limits.py` | EXIT 0, ALL PASS | 6 PASS |
| `tests/test_drive.py` | EXIT 0, ALL PASS | 33 PASS |
| `tests/test_approvals.py` | EXIT 0, all approval checks passed | 46 PASS |
| `tests/test_upgrade.py` | EXIT 0, ALL PASSED | 28 PASS |
| `tests/test_sqlite_fk.py` | EXIT 0, ALL PASSED | 7 PASS |
| `tests/test_connect.py` | EXIT 0, ALL PASSED | 69 PASS |
| `tests/test_publishing.py` | EXIT 0, all publishing checks passed | 57 PASS |
| `tests/test_agentloop.py` | EXIT 0, all checks passed | 153 PASS |
| `tests/test_posts_single_instance.py` | EXIT 0, ALL PASSED | 12 PASS |

The new test suite covers: default/unknown/live/dry-run/test-mode guard behavior; upload guard refusal before
token/HTTP for YouTube/TikTok and dry-run placeholders; error classification and safe messages; secret field
filtering in `ops.jsonl` and `workflow_events`; tracking-off behavior; fresh/old/repeat/down/up migrations;
valid/invalid workflow transitions, version increment, event emission and a two-thread compare-and-set race;
source/transcript/QC provenance rows and hashes; approval artifact id/hash/version/expiry/events; idempotency
claim/replay/failure/unknown; download replay; Drive storage replay; render replay; publish replay and
unknown-timeout no-resend.

Full regression runs (exact results; duration was not separately timed):

First full run, before the tool-version fix:

```
Suites run: 92   (checks passed: 2330; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
FAILED: live recording stops and empty stream URLs
FULL_EXIT:1
```

The failed suite was `tests/test_live.py`: one check failed (`ffmpeg is never started when stop came during the
lookup`, `Popen calls=1`). Cause: the new `workflow.tool_versions()` ran `ffmpeg -version` through
`subprocess.run` inside `jobs.create`; the test patches `live.subprocess.Popen` (the same module object) to count
any ffmpeg start. Fix: `tool_versions()` now records `ffmpeg_available` from a configured path/`shutil.which`
check and starts no process. `tests/test_live.py` then passed alone (4/4 PASS, EXIT 0) and `tests/test_phase1.py`
still passed (85 PASS, EXIT 0).

Second full run, after that fix:

```
Suites run: 92   (checks passed: 2307; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
FAILED: templates: ready-made and own, picked per video or streamer, old looks kept
FULL_EXIT:1
```

The failed suite was `tests/test_templates.py` (25 checks passed before an uncaught error): `templates.sample()`
raised `RuntimeError("Couldn't make the style preview video")` while generating the ffmpeg style preview under
full-gate load. No changed module is in that path. The isolated rerun passed (49/49 PASS, EXIT 0). This matched
the kind of load-sensitive flake already recorded in Phase 0, so the full gate was run again.

Third full run (final):

```
Suites run: 92   (checks passed: 2331; unittest cases: 101, failures: 0, errors: 0, skipped: 0)

All tests passed.
FULL_EXIT:0
```

The clean total is 85 checks more than the Phase 0 clean baseline (2,246 + 85 = 2,331): the new
`tests/test_phase1.py` suite plus the added harness safety environment. No test was skipped or weakened to make
the run pass.

Follow-up review and timeout fix (2026-12-19):

- Fixed the publish timeout rule. `errors.is_timeout` now recognizes every timeout exception type (built-in
  `TimeoutError`/`socket.timeout`, `httpx` timeout classes, and custom classes named `*Timeout*`), and
  `errors.is_ambiguous_external_error` treats all of them plus `RemoteProtocolError` and timeout/"timed out"
  text as an unknown publish outcome. `posting._post` uses this helper, so those failures mark the attempt and
  idempotency key `unknown` and never retry or send again. The new test raises a custom `GatewayTimeout` and
  checks retry after it sends nothing.
- Cleanup from the fresh-eyes review: removed unused helpers/constants (`events._REQUIRED`,
  `idempotency.release_failed`, duplicate `_ERROR_CODES`, unused `artifact_for` parameter), moved interrupted
  publish events outside the database transaction, recorded each failed publish attempt once, added one
  approval artifact helper and simpler row fields, renamed the Drive local `errors` list, and moved a withdrawn
  auto approval's run to `MANUAL_REVIEW` (its old `REJECTED` move was invalid).
- Focused reruns after these edits: `tests/test_phase1.py` (88 PASS, EXIT 0), `tests/test_yt_limits.py`
  (6 PASS, EXIT 0), `tests/test_approvals.py` (46 PASS, EXIT 0), plus compile check passed.
- Full run after the timeout fix and cleanup: 92 suites, 2,334 checks, 101 unittest cases, 0 failures, 0 errors,
  0 skipped, exit 0.

Approval media binding (2026-12-19):

- `approvals.can_publish` now enforces the stored `artifact_hash` and `artifact_version`. It hashes the clip file
  with `workflow.clip_media_state` and blocks publishing when the bytes changed, the clip version changed, the
  file is missing, or an old approval has no stored media hash. Approved list/state rows expose
  `artifact_matches` and `artifact_reason`. Legacy/synthetic approvals with both hashes empty (no clip file)
  fall back to snapshot and version checks.
- New checks cover unchanged media allowed, changed bytes under the same version blocked, the owner list marked
  not publishable, restored bytes allowed again, changed version blocked, a new approval for the new version
  allowed, missing media blocked, and `posting._post` refusing to upload changed media (`APPROVAL_REQUIRED`).
- Tracking-off follow-up (2026-12-19): `workflow.record_clip_artifact` now computes the real hash, size,
  version and path when `PEAKCUT_WORKFLOW_TRACKING=0` without writing workflow/event rows. `approvals.request`
  and `auto_approve` therefore store the real media hash/version with tracking off, and changed-media/version
  checks still block publishing. The approval check was simplified to one `_artifact_problem` helper that
  returns a reason or an empty string.
- New tracking-off checks cover stored approval hash/version, approve, unchanged media allowed, changed media
  blocked, the owner list marked not publishable, no workflow artifact row written, and changed clip version
  blocked. The existing direct artifact helper check now expects the real hash instead of an empty hash.
- Focused reruns after the tracking-off change: `tests/test_phase1.py` (104 PASS, EXIT 0),
  `tests/test_approvals.py` (46 PASS, EXIT 0), `tests/test_publishing.py` (57 PASS, EXIT 0),
  `tests/test_agentloop.py` (153 PASS, EXIT 0), plus compile check passed.

Final full run after approval media binding and the tracking-off fix:

```
Suites run: 92   (checks passed: 2350; unittest cases: 101, failures: 0, errors: 0, skipped: 0)

All tests passed.
FULL_EXIT:0
```

The final total is 2,350 checks: the Phase 0 baseline 2,246 plus the 104 checks in `tests/test_phase1.py`. No test
was skipped or weakened. One earlier full run failed in `tests/test_templates.py` at `templates.sample()`
(`Couldn't make the style preview video`, the known ffmpeg preview flake); focused `test_templates.py` passed
(EXIT 0) and the full rerun passed with the totals above.

## 6. Benchmark results

None. No performance, scene-detection, transcription-quality, duplicate-detection or orchestration benchmark
was requested or run in this phase.

## 7. Known limitations and gaps

- Deferred by design/approval: download and render dry-run planning (only publishing and Drive); approved
  approval expiry policy; Drive storage interface; scene detection; Whisper fallback; layered duplicate
  detection; structured critical QC blocking; orchestration framework evaluation; PostgreSQL/Docker
  verification.
- Approval media binding is enforced (2026-12-19): `approvals.can_publish` compares the stored
  `artifact_hash`/`artifact_version` with the clip file and version now. Changed bytes, a changed version, a
  missing file, or an old approval without a stored media hash needs a new approval; list/state rows also show
  `artifact_matches` and `artifact_reason`. This works with `PEAKCUT_WORKFLOW_TRACKING=0`: requests still store
  the real clip media hash/version, with no workflow/event rows written. Legacy/synthetic approvals with both
  stored and current media hashes empty (no clip file) fall back to the snapshot and version checks; any real
  clip file requires the stored hash to match. Approved approvals still do not expire.
- `QC_FAILED` is advisory; it does not block approval or publishing in Phase 1.
- Unknown publish outcomes are blocked from automatic retry and marked `unknown`; there is no provider API
  reconciliation. An operator must check the account before deciding what to do.
- `duplicate_flagged` is part of the event contract but no detector emits it yet.
- `workflow.py` hooks are best-effort and do not raise into media workers; workflow state can lag if a hook
  cannot take an allowed transition, while legacy JSON state remains authoritative.
- Event field-name filtering does not scrub secrets embedded in arbitrary `detail` text; callers use
  `errors.safe_message`. Pre-existing gaps (`data/ai.json` plaintext key, plaintext transcripts, no dependency
  vulnerability scan or existing-log secret scan) remain open.
- Source/output hashing is capped at 512 MB; larger files store empty hash and a provenance note.
- Tool provenance records `ffmpeg_available` instead of running `ffmpeg -version` (the version probe spawned a
  process during job creation and broke the live recording test's check that ffmpeg never starts). The ffmpeg
  version string is not stored yet.
- The final full gate passed cleanly, but two earlier full runs each hit one different load/behavior failure:
  the tool-version process start (fixed and rerun) and a `templates.sample()` ffmpeg preview failure that passed
  alone. That preview path is still a load-sensitive flake risk.
- No live OAuth/social publishing/Drive/AI/Whop/SMTP check was run. PostgreSQL migrations and Docker deployment
  were not exercised. Existing guard test doubles rely on `httpx` monkeypatching/`drive._transport`; a future
  refactor must keep that detection working or expose an explicit adapter.

## 8. Security considerations

- Publishing and Drive writes are fail-closed by default (`PEAKCUT_PUBLISH_MODE=blocked`); unknown mode values
  also block. Refusal is a non-retryable `PERMISSION_ERROR` and sends nothing. Tests force `PEAKCUT_TEST_MODE=1`
  with blocked mode; only patched test doubles/mock transport are allowed.
- Publish idempotency and attempts prevent duplicate sends on repeats and block automatic retry after an
  ambiguous timeout or restart; interrupted attempts become `unknown`.
- Structured error/event data filters secret-named fields and masks bearer tokens, token/password query-style
  values and full URLs in safe messages. Source URLs strip credential query values in provenance.
- No secrets were printed, committed or written to documentation/logs by this work. Temp logs containing no
  secrets are deleted after recording results.
- No production database/data folder was modified; all test data used temporary folders.

## 9. Rollback instructions

1. Set `PEAKCUT_PUBLISH_MODE=blocked` and `PEAKCUT_DRY_RUN=0` to stop real external writes; optionally
   `PEAKCUT_WORKFLOW_TRACKING=0`.
2. Back up the database before schema rollback. Reverse migrations newest first:
   `python -m studio.migrations down 0003_approval_artifact_fields`,
   `python -m studio.migrations down 0002_workflow_tables`,
   `python -m studio.migrations down 0001_agent_steps_video`.
   Note `down 0002` drops the new workflow/idempotency tables; do not reverse while a publish is in flight or
   before verifying unknown publish outcomes.
3. Code rollback: remove the new modules (`errors.py`, `safety.py`, `events.py`, `idempotency.py`,
   `migrations.py`, `workflow.py`, `tests/test_phase1.py`), remove the new docs/CHANGELOG entry, and restore
   the pre-change versions of `db.py`, `media.py`, `accounts.py`, `drive.py`, `posting.py`, `jobs.py`,
   `approvals.py`, `tests/run.py`, `.env.example` and `docs/peakcut-architecture-decisions.md`.
4. Run focused tests and the full suite after rollback. Do not delete logs/idempotency/attempt rows to force a
   retry.

## 10. Recommended next step

Stop after Phase 1. Do not start Phase 2 or Phase 7 media work without owner approval. Before any real
publishing rollout, the owner should choose the approved-approval expiry policy, verify PostgreSQL
migrations/Docker deployment on a staging copy, and decide how to treat an unknown publish outcome operationally.
The next code phase can build on the stored artifact hashes, provenance and approval media binding (for example
structured QC rules) after those decisions.

## 11. Questions requiring owner approval

1. **Approved-approval expiry:** approval media binding (`artifact_hash`/`artifact_version` in
   `approvals.can_publish`) is now enforced. Choose whether approved approvals expire and after how long
   (waiting currently uses `KEEP_DAYS=14`).
2. **Unknown publish outcome operation:** confirm operators should check the platform account and create a new
   post (new key) when absent, rather than clearing the `unknown` idempotency row manually.
3. **Dry-run scope:** confirm download/render dry-run planning is not required now; current dry-run covers
   publishing and Google Drive only.
4. **AI key/transcript protection:** approve encrypting/migrating the plaintext `data/ai.json` key and whether
   transcript files need at-rest protection in the near term.
5. **Naming and dependency reconciliation:** keep "Cut it by Ai With Atif" in product/code while new docs use
   "PeakCut"; align `requirements.txt` with the tested `.venv` and remove/declare unused `faster-whisper`,
   `alembic`, `pytest`.
6. **Environment verification:** approve a staging PostgreSQL migration check and Docker deploy check before
   relying on the new tables in a server deployment (not done here).
7. **Test/live boundary:** confirm no live social/OAuth/Drive/AI tests or real publishing until the Phase 7
   mock publishing adapter and owner-approved pilot configuration exist.

## 12. Conflicts and unknowns

The C1–C19 conflict table in `docs/peakcut-architecture-decisions.md` now includes Phase 1 implementation
status. Implemented foundations: C1, C3, C17 and partly C2/C4/C6/C7/C13/C14/C19; C5, C8–C12, C15, C16, C18
remain unchanged or open. Unknowns not verified in this phase: live provider/OAuth/Drive/AI behavior,
PostgreSQL migration runtime, Docker deployment, real production data/logs, Hermes live behavior, and existing
log secret content. No production data or real account was inspected or changed.
