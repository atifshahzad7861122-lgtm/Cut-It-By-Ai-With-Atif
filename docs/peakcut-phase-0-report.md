# PeakCut Phase 0 Report

Date: 2026-12-17. Specification: PeakCut integration and upgrade specification v1.0. Phase 0 was read-only
discovery plus baseline testing and three documentation files. **No business behavior, production code, test,
dependency, configuration or database schema was changed.** Phase 1 was not started.

## 1. Files changed

Added (documentation only):

- `docs/peakcut-current-state.md` — discovered architecture, routes, workers, AgentLoop, Hermes MCP, media
  flow, publishing paths, database, tests baseline, env/secrets, retry/recovery, logging, limitations, unknowns.
- `docs/peakcut-architecture-decisions.md` — ownership table, repository-vs-specification conflicts, proposed
  state mapping, error taxonomy, event schema, safety/dry-run flags, idempotency, migrations/provenance,
  approval/QC/storage design notes, open owner decisions.
- `docs/peakcut-phase-0-report.md` — this report.

No existing file was edited. `git status --porcelain` had 57 pre-existing changed/untracked paths from the
earlier directive before these three files were added (60 including them); none was staged or committed.
No code/test/config file differs from the pre-Phase-0 working tree.

## 2. Database migrations

None. No schema change, no migration file, no database write outside the test harness's temporary test data.

## 3. Dependencies added and licenses

None added and none installed. No license review was needed for Phase 0. Discovery facts:

- `requirements.txt` differs from the installed `.venv` (`fastapi`, `SQLAlchemy`, `pillow`, `opencv` variant).
- `faster-whisper==1.2.1`, `alembic==1.20.1` and `pytest==9.1.1` are installed in `.venv` but undeclared and
  unused by application code; they are environment drift, not adopted dependencies.
- No orchestration framework (`langgraph`, `crewai`, `openai-agents`, `prefect`, `kestra`, `temporal`) or
  PySceneDetect is installed. Existing `docs/audit/OPEN_SOURCE_EVALUATION.md` lists PySceneDetect (BSD-3-Clause)
  as a reference candidate only; license and compatibility must be checked before Phase 2 adds it.

## 4. Configuration changes

None. No `.env`, flag, secret or settings change. No test used real accounts or keys.

## 5. Commands run, tests and exact results

Environment: Windows 10 19045 x86_64, 4 logical CPUs; Python 3.14.8 (`.venv`); Node v22.16.0; FFmpeg/FFprobe
9.0.2; SQLite; branch `feat/phase1-correctness`, HEAD `e747ab3`, dirty working tree from earlier directive.
`F:` had about 15 GB free, so the baseline used the same `PEAKCUT_STORAGE_RESERVE_GB=3` as earlier gates on this
machine. The harness uses a fresh temporary data folder, blank Google/SMTP/AI keys, dead AI address,
`PEAKCUT_ACCOUNTS=1`, `PEAKCUT_VERIFY_EMAIL=1`, `PEAKCUT_DRIVE_SYNC=0`, `PEAKCUT_CAMPAIGN_REFRESH=0`,
`PEAKCUT_FETCH_MODEL=0`, `PEAKCUT_UPDATE_CHECK=0`, empty `DATABASE_URL`.

Commands:

```bash
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/test_recorder_restart.py
```

Baseline results:

| Run | Test files / suites | Checks / unittest cases | Failures / errors / skipped | Duration | Exit |
|---|---|---|---|---|---|
| Full gate, first run | 91 test files, 91 suites | 2,245 PASS checks counted (one check failed); 101 unittest cases | Harness summary: 0 failures, 0 errors, 0 skipped; suite failure: `a live recording carries on through an app restart` (1 FAIL: "app 2: it started from where the transcript had got to", got `30.2926875`) | 1104 s | 1 |
| Isolated rerun of `tests/test_recorder_restart.py` | 1 suite | 19/19 PASS | 0 | 61 s | 0 |
| Full gate, repeat run | 91 test files, 91 suites | 2,246 PASS checks passed; 101 unittest cases | 0 failures, 0 errors, 0 skipped | 1052 s | 0 |

Exact harness summary line for the first full run:

```
Suites run: 91   (checks passed: 2245; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
FAILED: a live recording carries on through an app restart
PHASE0_BASELINE_DURATION_SECONDS=1104 EXIT_CODE=1
```

Exact harness summary lines for the repeat full run:

```
Suites run: 91   (checks passed: 2246; unittest cases: 101, failures: 0, errors: 0, skipped: 0)
All tests passed.
PHASE0_BASELINE_RERUN_DURATION_SECONDS=1052 EXIT_CODE=0
```

The failing check is a known timing/load issue recorded in `docs/implementation/KNOWN_LIMITATIONS.md` (lines
83–85) and `docs/implementation/PHASE_1_REPORT.md`; it passed in isolation. The failed check was not modified,
skipped or hidden. The first full run does **not** fully pass; the repeat full run above is the clean-baseline
confirmation.

Also checked without modifying data: route decorator counts in `studio/server.py` (213) and
`studio/asr_worker.py` (2), Hermes tool count (`@mcp.tool()` = 32), module/table counts, and source search for
`TODO|FIXME|XXX|HACK` (0 matches in source/pre-existing docs).

## 6. Benchmark results

None. Phase 0 ran no performance, scene-detection, transcription-quality or orchestration benchmark. No
benchmark data exists yet for:
- scene-assisted vs current clip segmentation;
- Sherpa-onnx vs Whisper fallback (WER, timestamp error, processing time, CPU/RAM/GPU, failures);
- duplicate-detection false-positive/false-negative rates;
- AgentLoop vs a candidate orchestration framework.

## 7. Known limitations and gaps found

- **Deferred §6 code tasks (not implemented on purpose in Phase 0):**
  - no hard `PEAKCUT_TEST_MODE` or equivalent fail-closed guard preventing real publishing;
  - no dry-run flag for download/render/upload/publish;
  - no error-category module (`VALIDATION_ERROR` … `NON_RETRYABLE_ERROR`);
  - no structured workflow events (workflow start, state transition, external call, retry, approval, artifact
    creation, terminal failure) with run/artifact/attempt IDs.
- **Phase 0 acceptance criteria not fully met:** "No test or development command can accidentally publish to a
  real account" is false today because no hard guard exists; "Every workflow run has a stable `run_id`" is
  false because runs/jobs use job IDs and AgentLoop run IDs without artifact/attempt IDs; state transitions and
  failure categories are only proposed in `docs/peakcut-architecture-decisions.md`.
- Existing architecture limitations: no unified workflow state machine or state validation; no migration
  framework; approval snapshot lacks media hash/version and approved approvals never expire; QC is advisory
  and cannot block approval/publish; publish retries are not idempotent and restart marks in-flight uploads
  failed; no structured error taxonomy/events; no duplicate detection for artifacts; no storage interface;
  no scene detection; no Whisper fallback implementation; no provenance fields; no mock publishing adapter.
- Environment drift: `requirements.txt` pins differ from `.venv`; unused `faster-whisper`, `alembic`, `pytest`
  are installed but undeclared; no CI/secret scan/dependency vulnerability scan.
- Baseline flake: `tests/test_recorder_restart.py` fails intermittently in the full gate under load (first
  baseline run) and passes alone. This is pre-existing and documented; not introduced by Phase 0.
- Not verified: live OAuth/social publishing/Drive/AI/Whop/SMTP behavior, PostgreSQL runtime, Docker deployment,
  real production data folder contents, existing logs for secrets. See `UNKNOWN` list in current-state.

## 8. Security considerations

- No secrets were printed, read into output, committed or persisted. The value of the single key in `.env`
  was not inspected; only its key name is recorded. No live account, OAuth, AI, Drive or SMTP call was made.
- No production `data` folder was read or changed. Tests used temporary data folders.
- Security risks found during inspection (not fixed in Phase 0):
  1. No hard publishing guard (above); a developer with a real data folder and due approved queue can publish.
  2. Dashboard-saved AI key is plaintext JSON in `data/ai.json` (mode 600, not encrypted).
  3. Approval is bound to metadata snapshot only, not rendered media hash/version; a changed artifact can
     publish under an old approval.
  4. Timeout after a remote publish may be retried and create a duplicate post; restart marks in-flight posts
     failed without reconciling remote state.
  5. Transcripts and job data are stored as plaintext local files; access depends on local filesystem
     permissions.
  6. No dependency vulnerability scan or CI check; `requirements.txt` drift could hide vulnerable versions.
- No secret-value scan of existing logs was run (`UNKNOWN`), and no dependency audit was run. Current
  `opslog`/`agent_calls` records include key-name filtering and truncation; OAuth tokens/app secrets are
  encrypted (Fernet + Windows DPAPI or env key); agent tokens are stored hashed.

## 9. Rollback instructions

Delete the three new documentation files:

```bash
rm docs/peakcut-current-state.md docs/peakcut-architecture-decisions.md docs/peakcut-phase-0-report.md
```

No database, config, code, test, dependency or production data was changed, so nothing else is required.
Temporary baseline log files in the system temp folder are deleted after recording results.

## 10. Recommended next step

Stop after Phase 0. Before Phase 1 data-model work, approve and implement the small fail-closed publish/test
guard plus dry-run flags (with focused tests), because §6 requires it and the repository has none. Then start
Phase 1 (additive migrations, metadata/provenance, idempotency) with the owner-approved migration mechanism.
No orchestration framework and no new media dependency should be added in Phase 1.

## 11. Questions requiring owner approval

1. **Phase 1 approval (exact approval needed):** "I approve implementing the deferred Phase 0 safety guard
   (fail-closed test/publish mode, dry-run flags, structured error categories and events) first, and then Phase
   1 (metadata, provenance, idempotency) per the specification." Or state if you approve Phase 1 directly
   without the guard prerequisite.
2. **Migration mechanism:** a small in-repo versioned additive SQL migration runner (recommended; no new
   production dependency) or approve wiring/declaring Alembic.
3. **Publish safety flag defaults:** proposed `PEAKCUT_TEST_MODE` (tests force on), `PEAKCUT_PUBLISH_MODE`
   (`live|dry_run|blocked`), `PEAKCUT_DRY_RUN`. What should the default be for existing installs: `live`
   (compatible, current behavior) or fail-closed dry-run/blocked (safer, stops current auto-queue uploads
   until explicitly enabled)?
4. **Approval binding/expiry:** confirm approval must be bound to the artifact SHA-256 and clip version, and
   choose an expiry for approved approvals (waiting already expires after 14 days).
5. **AI key/transcript protection:** approve encrypting/migrating the plaintext AI key in `ai.json`, and whether
   transcript files need at-rest protection in the near term.
6. **Naming:** keep "Cut it by Ai With Atif" in product/code while new docs use "PeakCut"?
7. **Dependency reconciliation:** approve aligning `requirements.txt` with the tested `.venv` and removing or
   declaring the unused installed `faster-whisper`/`alembic`/`pytest` before adding any media dependency.
8. **Test/live boundary:** confirm no live social/OAuth/Drive/AI tests or real publishing until the mock
   publishing adapter and owner-approved pilot configuration exist.

## 12. Conflicts and unknowns

The full conflict table (C1–C19) is in `docs/peakcut-architecture-decisions.md`. The `UNKNOWN` list is in
`docs/peakcut-current-state.md` §13: production data/account state, live provider behavior, PostgreSQL/Docker
runtime, Hermes live model behavior in Phase 0, and whether existing logs contain secrets.
