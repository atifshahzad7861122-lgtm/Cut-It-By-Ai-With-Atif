# Phase 1 — Implementation Closure Report

Project: **Cut it by Ai With Atif** (PeakCut)
Branch: `feat/phase1-correctness`
Date: 2026-12-13
Status: **Phase 1 (P1.1–P1.8) is closed.** Phase 2 has not started.

This report records what Phase 1 changed, how it was tested, what could not be tested here, how to recover
the encrypted data, and what risk remains. The design record stays in `docs/audit/`; this file is the
closure summary.

---

## 1. What Phase 1 delivered

| Package | Change | Commit |
|---|---|---|
| P1.7 | YouTube quota reset time uses a real timezone database (`tzdata` declared) | `cf57be6` |
| P1.1 | The 23 Whop campaigns are labelled demo data, never "verified" | `8c37b66` |
| P1.2 | Views, estimates, confirmed rewards and paid money are reported separately | `c87b356` |
| P1.3 | Only one PeakCut process may write the post queue | `63b738d` |
| P1.4 | Saved sign-ins, app client secrets and notification credentials are encrypted (Fernet + DPAPI) | `3281c67` |
| P1.5 | SQLite foreign keys are switched on, for SQLite connections only | `593f3dc` |
| P1.6 | One real disk budget that always leaves 15 GB free | `e218664` |
| P1.8 | The test runner reports unittest cases as well as checks, and runs the six new suites | `7ba50f3` |

The existing clipping architecture was not changed: FastAPI backend, `Gate` middleware, FFmpeg/ffprobe
rendering, yt-dlp ingest, campaign parser, publishing flows and live recording all keep their shape.

## 2. Commits

Commits are on `feat/phase1-correctness`, oldest first. The history of P1.1 to P1.7 was kept as it was.

| Commit | Message | Files |
|---|---|---|
| `cf57be6` | fix: work out YouTube's reset time with a real timezone database | `requirements.txt`, `studio/posting.py`, `tests/test_tz_windows.py` (new) |
| `8c37b66` | fix: label the 23 Whop campaigns as demo data, not live contracts | `studio/whop.py`, `studio/server.py`, `tests/test_whop.py`, `web/index.html` |
| `c87b356` | fix: report views, estimates, confirmed rewards and paid money separately | `studio/earnings.py` (new), `studio/posting.py`, `studio/server.py`, `studio/whop.py`, `tests/test_earnings.py` (new), `web/index.html` |
| `63b738d` | fix: let only one PeakCut process write the post queue | `studio/posting.py`, `tests/test_posts_single_instance.py` (new) |
| `3281c67` | security: encrypt saved sign-ins and app secrets, with no plain-text fallback | `requirements.txt`, `studio/crypto.py` (new), `studio/accounts.py`, `studio/config.py`, `studio/server.py`, `tests/run.py`, `tests/test_token_crypto.py` (new), `tests/test_connect.py`, `tests/test_permissions.py`, `tests/test_upgrade.py` |
| `593f3dc` | fix: switch SQLite foreign keys on, for SQLite connections only | `studio/db.py`, `PROJECT.md`, `tests/test_sqlite_fk.py` (new), `tools/audit_orphans.py` (new) |
| `e218664` | fix: one real disk budget that always leaves 15 GB free | `studio/storage.py`, `studio/server.py`, `web/index.html`, `tests/test_storage_budget.py` (new) |
| `7ba50f3` | test: report unittest cases as well as checks, and run the six Phase 1 suites | `tests/run.py` |
| `058709f` | docs: record Phase 1 as implemented, with the gate result | `docs/audit/ENCRYPTION_DESIGN_P1_4.md`, `docs/audit/FINAL_IMPLEMENTATION_ROADMAP.md`, `docs/audit/README.md` |
| `e747ab3` | fix: let upload-finish free its disk reservation | `studio/server.py` |
| not committed yet | docs: add the Phase 1 closure report | `docs/PHASE1_IMPLEMENTATION_REPORT.md` (new), `docs/audit/ENCRYPTION_DESIGN_P1_4.md` (status and §8 rows 5–6), `docs/audit/README.md` and `docs/audit/FINAL_IMPLEMENTATION_ROADMAP.md` §14 (final run: 1,525 checks, 0 failures) |

### 2.1 Review of the commits made during closure

**`7ba50f3` (P1.8, `tests/run.py`, +41/−4).** The change does two things and weakens nothing:

- It adds the six Phase 1 suites to the runner. All suites still run, in the same way.
- It adds the count of `Ran N tests` and `FAILED (...)` lines from unittest suites to the summary.

The pass/fail rule became **stricter**, not looser: the runner now fails the gate on a unittest failure or
error that the old runner ignored.

**`e747ab3` (`studio/server.py`, 1 line).** The audit found a real bug that P1.6 introduced: `upload_finish`
called `storage.release(...)`, but `storage` was only imported inside other functions, so the call raised
`NameError: name 'storage' is not defined`. The end-to-end suite hung on it. The fix restores the module-level
`storage` import. Before the fix, a finished upload never freed its disk reservation.

**No unintended production change remains.** `git diff --stat` from the last package commit (`e218664`) to
HEAD is: `tests/run.py`, the three audit documents, and the one-line `studio/server.py` fix above.

## 3. New dependency and settings

| Item | Value |
|---|---|
| New dependency | `cryptography>=43` (approved), `tzdata>=2024.1` (declared defect fix) |
| Key settings | `PEAKCUT_TOKEN_KEY`, `PEAKCUT_TOKEN_KEY_FILE`, `PEAKCUT_KEY_DIR`, `PEAKCUT_AGENT_ACCESS` (default `0`) |
| Phase 1 settings | `PEAKCUT_STORAGE_RESERVE_GB` (default `15`), `PEAKCUT_POST_LOCK` (default `1`) |
| Windows key file | `%LOCALAPPDATA%\CutItByAiWithAtif\keys\token.key.dpapi` (DPAPI, current user) |

No LangGraph, Hermes or other package was installed.

## 4. Test evidence

### 4.1 Command and log

```
./.venv/Scripts/python.exe tests/run.py
```

The complete suite ran after the closure commits. The log is `docs/audit/artifacts/phase1_closure_tests.log`
(`*.log` is gitignored, so no log is committed).

### 4.2 Final result

| Measure | Result |
|---|---|
| Suites run | **80** (74 original, 6 new, `test_whop.py` rewritten in place) |
| PASS checks | **1,525** |
| unittest test cases | **101** (0 failures, 0 errors, 0 skipped) |
| Failed suites | **0** |
| Result line | `All tests passed.` |

This is the closure run: it was made after all the commits in §2, on the same host, with no other work of
ours running. The runner printed `Suites run: 80 (checks passed: 1525; unittest cases: 101, failures: 0,
errors: 0, skipped: 0)` and then `All tests passed.` The log ends there; the runner does not write an exit
code line of its own.

Two earlier full runs were made during the same closure work and are kept for honesty: the first failed
`test_recorder_resume.py` under load, and a later one was run while a large package install was using the
machine and failed two timing-sensitive suites. Both suites pass on their own and in this final run (§4.3).

### 4.3 The machine-load timing flake (documented honestly)

The gate host is an i5-3320M with **2 physical cores and 4 logical processors**, and other work was running
on it. `tests/test_load_queue.py` starts as many CPU-burning processes as the machine has processors, then
expects the load monitor to see them stop within 15 seconds. Under that load the monitor still read 82% CPU
after 15 s, so that check failed. **Run alone, the same suite passes all 16 checks**, including "it sees the
load end within seconds" (1.6 s measured). An earlier gate run failed a different timing suite,
`test_recorder_resume.py`, which also passes alone (7 checks).

This is a limit of the test host, not of the product. It stays recorded as a flake and is not hidden: the
suite is not skipped or loosened.

### 4.4 What the green suite does and does not prove

It proves that every suite runs, that the new Phase 1 behaviour is covered by tests on Windows, and that the
existing behaviour did not regress. It does not prove anything on Linux, on PostgreSQL, or with real speech
models or real platform uploads (see §5).

## 5. Platform limits (BLOCKED, not passed)

| Item | State |
|---|---|
| DPAPI protect/unprotect | **PASS on Windows** (run in the gate via `tests/test_token_crypto.py`) |
| Linux-only no-DPAPI path | **BLOCKED** — not executed here. The test prints `BLOCKED DPAPI key protection: this machine is not Windows` on non-Windows |
| Linux/Docker deployment | **BLOCKED** — not executed |
| PostgreSQL path | **BLOCKED** — no server available; all tests use SQLite |
| Remotion frontend build | **BLOCKED** — `npm run build` not run (`node_modules/` absent) |

Nothing in this report claims a PASS for a check that did not run on its platform.

## 6. Backup and recovery

### 6.1 Account data before and after migration

- Before the first encrypted replace, P1.4 writes `accounts.json.bak-<utcstamp>`, fsynced.
- Backups are **encrypted** (`.enc`) when the source was plaintext. The backup is kept until the operator
  deletes it; there is no automatic pruning.

### 6.2 If the key is lost

**Windows**
1. Back up `%LOCALAPPDATA%\CutItByAiWithAtif\keys\token.key.dpapi` separately.
2. The blob restores only for the **same Windows user on the same machine** (DPAPI user scope).
3. To restore, put the blob back before the app starts.
4. If the blob is gone: every connected account must be reconnected. Clip and job data are untouched.

**Linux / Docker**
1. Keep the key in the operator's secret store (`PEAKCUT_TOKEN_KEY` / `PEAKCUT_TOKEN_KEY_FILE`), never in the
   repo or the data volume.
2. To restore, set the same secret before start.
3. If the secret is gone: reconnect accounts.

### 6.3 Rolling back P1.4

1. Stop the app.
2. Restore the newest `accounts.json.bak-*.enc` with `crypto.restore_backup()`.
3. Remove the key blob or the deployment secret.
4. Revert the P1.4 commit.

No step deletes clip or video data.

### 6.4 Disk budget

P1.6 reserves `PEAKCUT_STORAGE_RESERVE_GB` (default 15 GB) of free space before a job starts. If free space
drops below the reserve, new jobs are refused with a clear message; running jobs finish.

## 7. Remaining risks

| # | Risk | Level | Note |
|---|---|---|---|
| R1 | Timing-sensitive suites (`test_load_queue.py`, `test_recorder_resume.py`) can fail on this 2-core host under load | Medium | Flake, passes alone; keep the host quiet for gate runs |
| R2 | Nothing ran on Linux or PostgreSQL | Medium | Both paths stay BLOCKED until executed on that platform |
| R3 | A lost DPAPI key or lost Linux secret means reconnecting accounts | Low | Documented; no plaintext fallback by design |
| R4 | No key rotation | Low | `kid` in each value makes a future re-encrypt routine possible |
| R5 | `apps.json` and notification credentials are now encrypted (owner decision) | Low | A manual edit of those files must go through the app or the setup panel |
| R6 | The full suite takes 35–60 minutes on the audit host | Low | The end-to-end suite is the slow part |

## 8. Stop condition

Phase 1 ends here. Phase 2 and later — LangGraph, Hermes, autonomous publishing, PostgreSQL migration and
SaaS features — need a separate approval. No such work has started, and no architecture change was made.
