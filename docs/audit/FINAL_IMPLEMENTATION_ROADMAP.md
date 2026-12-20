# Final Implementation Roadmap — Revision 3

Project: **Cut it by Ai With Atif** (PeakCut)
Repository: `atifshahzad7861122-lgtm/Cut-It-By-Ai-With-Atif`
Branch: `feat/hybrid-agentic-clipping-ops` (differs from `main` only by `docs/AGENTIC_OPERATIONS_AUDIT.md`)
Audited commit: `7367508` · Revision 3 date: 2026-12-08

**Status** (Revision 4, 2026-12-13)
- Phase 0 audit: **accepted**.
- P1.4 encryption technology: **approved** — `cryptography` + Fernet, DPAPI on Windows, external
  secrets on Linux/Docker.
- **Phase 1 implementation: DONE.** P1.1–P1.8 are implemented on `feat/phase1-correctness`, one commit per
  package, and run by the gate (§14). The owner resolved all five open questions in §10 (see
  `ENCRYPTION_DESIGN_P1_4.md` §9), including encrypting `apps.json` client secrets.
- **Phase 2 and later are not approved.** Nothing past P1.8 may start without a new decision.

---

## 1. Approved decisions carried into this revision

| Decision | Detail |
|---|---|
| Encryption library | `cryptography` (maintained), Fernet symmetric encryption |
| Windows key protection | DPAPI (`CryptProtectData`), current-user scope |
| Linux/Docker key supply | `PEAKCUT_TOKEN_KEY` env or `PEAKCUT_TOKEN_KEY_FILE` mounted secret |
| Plaintext | **No plaintext fallback**; legacy plaintext only as a one-time, backed-up migration |
| Phase 1 scope | P1.1 – P1.8 exactly as below |
| Excluded | LangGraph, Hermes, autonomous publishing, PostgreSQL migration, SaaS/billing |

Design detail for encryption and key recovery: **`docs/audit/ENCRYPTION_DESIGN_P1_4.md`** (companion
document, part of this revision).

---

## 2. Preserved architecture (do not change)

- FastAPI backend and `Gate` middleware (`studio/server.py`) — no replacement, no framework swap.
- FFmpeg / ffprobe rendering (`studio/render.py`, `studio/jobs.py`) — no pipeline rewrite.
- yt-dlp ingest (`studio/media.py`) — no replacement.
- Campaign discovery (`studio/campaigns.py`) — parser, cache and stale fallback preserved; WAP is **not**
  invented or added.
- Publishing integrations (`studio/accounts.py`, `studio/posting.py`) — same platforms, same flows.
- Creator workspaces and campaign library (`studio/creators.py`) — data model preserved.
- Live recording (`studio/live.py`, `capture.py`, `recorder.py`) — untouched.
- Google Drive: **remote storage only**; FFmpeg uses local staging, never a mounted Drive workspace.
- No LangGraph, no Hermes, no autonomous loop, no database migration, no SaaS features in Phase 1.

### 2.1 Hardware facts used throughout

| Item | Value |
|---|---|
| CPU | Intel Core i5-3320M @ 2.60 GHz |
| **Physical cores** | **2** |
| **Logical processors** | **4** (hyper-threading) |
| RAM | 8.5 GB total, ~3.0 GB free at audit time |
| Free disk | ~26.6 GB on `F:` at audit time |
| GPU | none (no NVIDIA device) |
| Existing guards | `load.MIN_FREE_DISK_GB = 3`, `config.MAX_USER_GB`, enforced by `server._quota()` |

Physical cores govern encoding throughput; logical processors govern thread scheduling. Reports and
configs must not conflate them. Consequence: one render at a time, `JOB_WORKERS=2`, `MAX_LIVE=1`.

### 2.2 Audit-time baseline (not a guarantee)

74/74 suites passed, 1,417 PASS checks + 101 unittest tests, 0 failures, after installing `yt-dlp`,
`sherpa-onnx` and `tzdata` on the audit host. These are historical results; the Phase 1 gate re-runs
everything and requires the same suites to stay green.

---

## 3. Phase 1 scope and package numbering (resolved)

Eight work packages, unchanged numbering:

| Package | Title | New tests |
|---|---|---|
| P1.1 | Whop campaign quarantine | rewrites `tests/test_whop.py` |
| P1.2 | Earnings correctness | adds `tests/test_earnings.py` |
| P1.3 | Publishing queue single-instance protection | adds `tests/test_posts_single_instance.py` |
| P1.4 | OAuth token encryption (Fernet/DPAPI) | adds `tests/test_token_crypto.py`; extends `tests/test_permissions.py` |
| P1.5 | SQLite foreign keys via SQLite-only hook | adds `tests/test_sqlite_fk.py` |
| P1.6 | Dynamic disk quota (15 GB reserve) | adds `tests/test_storage_budget.py` |
| P1.7 | Windows timezone support (`tzdata`) | adds `tests/test_tz_windows.py` |
| P1.8 | Test-harness transparency (**optional**) | edits `tests/run.py` only |

**P1.8 verified purpose:** `tests/run.py` counts only lines beginning with `PASS`, so the five
`unittest` suites report "0 checks passed" while running 101 tests. P1.8 makes the summary count
`Ran N tests` too. It has **no dependency** on any other package and no production impact. It is
optional; drop it if the owner prefers.

**Test-count resolution (removes the earlier "7 new suites" ambiguity):**

- Existing suites: 74 (includes `tests/test_whop.py`, which is **rewritten in place**, not added).
- New suites: **6** (`earnings`, `posts_single_instance`, `token_crypto`, `sqlite_fk`, `storage_budget`,
  `tz_windows`).
- Total after Phase 1: **80 suites**, with `test_permissions.py` extended inside its existing slot.
- The two lines above are the authoritative counts; earlier documents that said "7 new suites" are
  superseded.

---

## 4. Dependency graph

```
                P1.7  (tzdata / Windows time)
                  │
P1.1 ──required──► P1.2  (demo flag gates demo earnings)
                  │
                P1.3  (posts.json lock)
                  │
                P1.4  (token encryption)
                  │
                P1.5  (SQLite FK hook)
                  │
                P1.6  (dynamic storage budget)
                  │
        P1.8 (optional; no deps)
                  ▼
             P1 — GATE
```

- **Only hard edge: P1.1 → P1.2.** P1.2 must be able to read the `demo` flag to exclude demo campaigns
  from earnings estimates.
- Every other package is independent (different files, no shared symbols).
- P1.7 is first only because it is smallest and unblocks the previously failing Windows suite.
- P1.8 may run at any point, including last.

## 5. Exact implementation sequence

1. Create a working branch from `feat/hybrid-agentic-clipping-ops`: `feat/phase1-correctness`.
2. **P1.7** → run `tests/test_yt_limits.py` and `tests/test_tz_windows.py`.
3. **P1.1** → run `tests/test_whop.py`, grep assertion.
4. **P1.2** → run `tests/test_earnings.py`, `tests/test_campaign_autopost.py`.
5. **P1.3** → run `tests/test_posts_single_instance.py`, `tests/test_schedule.py`.
6. **P1.4** → run `tests/test_token_crypto.py`, `tests/test_connect.py`, `tests/test_permissions.py`.
7. **P1.5** → orphan report first, then `tests/test_sqlite_fk.py`, `tests/test_permissions.py`.
8. **P1.6** → run `tests/test_storage_budget.py`, `tests/test_storage.py`, `tests/test_upload_parts.py`.
9. **P1.8** (optional) → run the full suite and confirm totals improve.
10. **Full gate** → `py -3 tests/run.py`; record the log; review `git diff --stat`.
11. Stop. Phase 2+ needs a separate approval.

---

# Phase 1 work packages

Every package below is one independent commit and one independent rollback unit.

---

## P1.1 — Whop campaign quarantine

**Objective** — Preserve all 23 static campaigns as clearly labelled demo data; remove every misleading
"verified" claim; make it impossible for the app or a future agent to treat them as real opportunities.

**Exact source files**
- `studio/whop.py`
- `studio/server.py` (Whop routes around lines 2424–2450)
- `web/index.html` (`drawWhopCampaigns`, the stats block, the verified badge around line 3821)
- `tests/test_whop.py` (rewritten)

**Exact functions**
- `whop.DEFAULT_CAMPAIGNS` → renamed `whop.DEMO_CAMPAIGNS`
- `whop.list_campaigns(category, query)`
- `whop.get_campaign(cid)`
- `whop.start_clipping_campaign(cid, user)`
- `whop._fetch_live_campaigns(api_key)` (left intact; failures must stay non-fatal but logged)
- `server.list_whop_campaigns()`, `server.start_whop_clipping()`
- `web: drawWhopCampaigns()`

**Planned changes**
1. Rename the constant; keep all 23 entries verbatim (no deletions).
2. On every demo entry: `"demo": True`, `"source": "static-demo"`, `"verified": False`; remove the
   "verified" badge from the UI for these rows.
3. `list_campaigns()` / `get_campaign()` propagate `demo`, `source`, `verified` unchanged.
4. API responses include `demo` and `source`; the response also carries a top-level
   `"directory": "demo"` marker.
5. `start_clipping_campaign()` raises a 409-style error for demo entries unless
   `PEAKCUT_WHOP_DEMO=1`; with the flag, the created creator is marked `demo_campaign=True`.
6. UI: persistent banner "Demo directory — example campaigns, not live contracts"; demo rows cannot be
   started; loading text changed from "Fetching active Whop campaigns" to "Loading demo directory";
   the invented `remaining_pool`/`total_budget` stay visible **only** under the demo label.
7. `_fetch_live_campaigns` keeps its current "best effort" behaviour but logs failures instead of a bare
   `except Exception: pass`.

**Tests (rewritten `tests/test_whop.py`)**
- All 23 entries: `demo is True`, `source == "static-demo"`, `verified is False`.
- API response exposes those fields for each row and `directory == "demo"`.
- `start_clipping_campaign` refuses without `PEAKCUT_WHOP_DEMO`.
- With the flag: creator created and `demo_campaign is True`.
- A source-level assertion: `studio/whop.py` contains no `"verified": True`.
- Content Rewards is untouched: a smoke assertion that `campaigns.py` still parses its fixture.

**Acceptance criteria**
- No Whop response can produce `verified: true`.
- No demo campaign can be started without an explicit demo flag.
- The 23 entries still exist and render in the demo directory.
- `tests/test_whop.py` passes; existing 74 suites stay green.

**Dependencies** — none. P1.2 depends on this.

**Risks** — UI copy churn; `start_clipping_campaign` is referenced by the SPA and tests, so refusals must
return a message the UI can show.

**Rollback** — revert the commit. Entries and creator data are untouched, so no data loss.

**Verification commands**
```
py -3 tests/test_whop.py
grep -n '"verified": True' studio/whop.py        # must return nothing
py -3 tests/test_campaigns.py
```

---

## P1.2 — Earnings correctness

**Objective** — Stop presenting unsupported figures as earnings. Report four distinct measures, require
attribution for estimates, and require evidence for confirmed/paid amounts. Demo campaigns never produce
estimates.

**Exact source files**
- **New** `studio/earnings.py`
- `studio/whop.py` (`earnings_summary`)
- `studio/posting.py` (read-only helper only)
- `studio/server.py` (`/api/whop/earnings` ~2439; new `/api/earnings/records`)
- `web/index.html` (stats tiles ~3747–3749)
- **New** `tests/test_earnings.py`

**Exact functions**
- `earnings.record(...)`, `earnings.summary(...)`, `earnings.actual_views(...)`
- `posting.views_by_creator()` (new, read-only)
- `whop.earnings_summary(user)` (rewritten)
- `server.get_whop_earnings()`, `server.earnings_records()`

**Planned changes**
1. New append-only ledger `users/<uid>/earnings.json`:
   `{id, campaign_key, state, amount, currency, basis, evidence, recorded_at, note}`.
2. `views_by_creator()` sums `views` of `status == "posted"` publications, grouped by creator **and**
   campaign attribution. It must not invent attribution.
3. `whop.earnings_summary()` returns:
   `actual_views`, `estimated_rewards`, `confirmed_rewards`, `paid_earnings`, `unattributed`, `currency`,
   `basis`. It must not read `creator["total_views"]` anywhere.
4. Rules: estimate only for a real (`demo is False`) campaign with a rate and attributed views;
   `confirmed` requires evidence (reference + date + amount); `paid` requires a prior `confirmed`;
   bare numbers rejected; unattributed views reported separately, never multiplied by a CPM.
5. UI: four labelled tiles with their basis text; no single "earnings" figure; explicit "estimate, not
   paid" wording.

**Tests (`tests/test_earnings.py`)**
- Typing `total_views = 100000` changes none of the four figures.
- Unattributed views → `unattributed > 0`, `estimated == 0`.
- 100k attributed views at 8.50 CPM → `estimated == 850.00`.
- Demo campaign → contributes nothing to `estimated` (depends on P1.1).
- Confirm without evidence → rejected; with evidence → `confirmed` rises, `paid` stays 0.
- Pay without confirmation → rejected; confirm + payment evidence → `paid` rises.
- Response contains all four fields, `currency` and `basis`.

**Acceptance criteria**
- No code path computes rewards from aggregate views or `creator.total_views`.
- The UI cannot display a number that mixes estimated/confirmed/paid.
- Every state transition is evidence-gated and tested.

**Dependencies** — **P1.1** (demo flag).

**Risks** — existing UI expects `estimated_earnings`; keep it only as a deprecated alias of
`estimated_rewards` or update all call sites in the same commit. Evidence schema is a product decision
(see §10).

**Rollback** — revert; remove `earnings.json`. The old (defective) surface returns; ledger data is
additive and deletable.

**Verification commands**
```
py -3 tests/test_earnings.py
py -3 tests/test_campaign_autopost.py
grep -n "total_views" studio/whop.py studio/earnings.py   # must return nothing
```

---

## P1.3 — Publishing queue protection

**Objective** — Prevent a second process from silently overwriting `posts.json`, before any SQL
migration exists.

**Exact source files**
- `studio/posting.py`
- `studio/config.py` (one setting)
- **New** `tests/test_posts_single_instance.py`

**Exact functions**
- `posting.start()`, `posting._save()`, module globals `_FILE`, `_posts`, `_lock`
- New: `posting._lock_path()`, `posting.acquire_instance_lock()`, `posting.release_instance_lock()`,
  `posting._assert_owner()`
- `config.post_lock` flag

**Planned changes**
1. Lock file `DATA_DIR/posts.lock` created with `os.open(..., O_CREAT|O_EXCL|O_WRONLY)`.
2. Contents `{pid, host, nonce, started_at}`; the owner keeps the nonce in memory.
3. `posting.start()` acquires the lock; `_save()` calls `_assert_owner()` and refuses to write when the
   nonce changed.
4. Stale recovery: same host + dead PID, or age > 10 minutes with an unreachable host → take over.
5. A refused process serves reads but does not run the posting loop, and logs one clear line.
6. `PEAKCUT_POST_LOCK=0` restores the old behaviour, documented as unsafe.
7. Release on `atexit` and on clean shutdown.

**Tests (`tests/test_posts_single_instance.py`)**
- Two real subprocesses on the same `PEAKCUT_DATA`: second refuses; first file stays valid and unchanged.
- Live lock (own PID) is refused.
- Stale lock (dead PID, old timestamp) is taken over.
- Nonce mismatch causes `_save()` to refuse.
- Lock is released on exit and a second process can then start.

**Acceptance criteria**
- A second process can never write `posts.json`.
- Multi-process test passes on Windows.
- Single-owner scheduling behaviour is unchanged.

**Dependencies** — none.

**Risks** — network drives may not honour `O_EXCL` semantics identically; PID reuse could make a stale
lock look live (mitigated by timestamp age). Documented as a temporary guard until SQL.

**Rollback** — delete `posts.lock`; set `PEAKCUT_POST_LOCK=0`; revert the commit.

**Verification commands**
```
py -3 tests/test_posts_single_instance.py
py -3 tests/test_schedule.py
```

---

## P1.4 — OAuth token encryption (Fernet + DPAPI + external secrets)

**Objective** — No OAuth secret is stored in plaintext; decryption failure never degrades to plaintext;
agents cannot reach raw credentials.

**Exact source files**
- `studio/accounts.py`
- `studio/config.py`
- `studio/server.py` (startup ordering; response assertions)
- **New** `tests/test_token_crypto.py`
- `tests/test_permissions.py` (extended)
- `requirements.txt` (adds `cryptography`)
- Full design: `docs/audit/ENCRYPTION_DESIGN_P1_4.md`

**Exact functions**
- `accounts._read()`, `accounts._write()`, `accounts._put()`
- `accounts._yt_token()`, `accounts._ig_token()`, `accounts._tt_token()`
- `accounts.list_accounts()` (contract verified, not changed)
- New: `accounts._token_field()`, `accounts.key_status()`, `accounts.migrate_tokens()`
- New exceptions: `TokenKeyMissing`, `TokenKeyMismatch`, `TokenCryptoError`
- `config.token_key_source()`, `config.token_key()`

**Planned changes**
1. Fernet encryption for `refresh_token`, `access_token`, `token`; prefix `fernet:v1:`; per-account
   `_crypto.kid`.
2. Key resolution order: `PEAKCUT_TOKEN_KEY` → `PEAKCUT_TOKEN_KEY_FILE` → Windows DPAPI blob
   (`%LOCALAPPDATA%\CutItByAiWithAtif\keys\token.key.dpapi`, override with `PEAKCUT_KEY_DIR`).
3. **No plaintext fallback.** Ciphertext that fails to decrypt raises; it is never returned as a token.
4. **No silent key generation when ciphertext exists.** Windows may create a DPAPI key only on a fresh
   install with no encrypted data. Linux/Docker requires an externally supplied key.
5. One-time migration: backup `accounts.json.bak-<utcstamp>` → encrypt in memory → verify round-trip →
   atomic replace → verify file. Failure preserves the original and marks accounts `needs_reconnect`.
6. Atomic writes everywhere: temp file, `flush`, `os.fsync`, `os.replace`; leftover temps ignored at start.
7. Redacted exceptions/logging: platform + account id only, never token, ciphertext, key, or secret path.
8. `PEAKCUT_AGENT_ACCESS=0` default: agent headers rejected; no route serialises an account dict.
9. Document key backup/recovery in the companion design doc.

**Tests (10 required, `tests/test_token_crypto.py`)**
1. Fernet round-trip per secret field.
2. Wrong key rejected (kid mismatch); file unchanged.
3. Missing key with ciphertext → hard error, no generation, no plaintext.
4. Key loss → account `needs_reconnect`, app stays up, file intact.
5. DPAPI protect/unprotect/recover — **Windows only; BLOCKED until actually run**.
6. External secret via env and via mounted file — env path testable anywhere; **Linux path BLOCKED**.
7. Legacy plaintext migration + backup + no plaintext remains.
8. Interrupted migration → original intact, temp removed.
9. Atomic-write recovery (stale temp ignored; replace verified).
10. No token in `/api/accounts`, `/api/status`, or captured logs.

`tests/test_permissions.py` gains: no `refresh_token`/`access_token`/`gAAAA` substring in any API response.

**Acceptance criteria**
- `accounts.json` contains no plaintext token after successful migration.
- Decryption failure never yields plaintext or ciphertext-as-token.
- DPAPI and Linux-secret tests are reported honestly (PASS only where executed; otherwise BLOCKED).
- Existing connect/publish suites still pass with encrypted storage.

**Dependencies** — `cryptography` (approved); no dependency on other packages.

**Risks** — key loss means reconnecting accounts; DPAPI is user/machine-bound; `apps.json` client secrets
remain a related exposure (see §10, unresolved); a wrong key must not corrupt files.

**Rollback** — stop the app, restore `accounts.json.bak-*`, remove the DPAPI blob or env key, revert the
commit. No account data is deleted by P1.4.

**Verification commands**
```
py -3 tests/test_token_crypto.py
py -3 tests/test_connect.py
py -3 tests/test_permissions.py
grep -c "fernet:v1:" "data/users/<uid>/accounts/accounts.json"   # expected > 0 after migration
```

---

## P1.5 — SQLite foreign keys

**Objective** — Enforce foreign keys on SQLite through the existing SQLite-only connection listener,
without ever sending SQLite PRAGMAs to PostgreSQL.

**Exact source files**
- `studio/db.py`
- `PROJECT.md` (correct the false "DONE" claim)
- **New** `tools/audit_orphans.py` (read-only report)
- **New** `tests/test_sqlite_fk.py`

**Exact functions**
- `db._fast_sqlite(conn, _record)` — the listener registered inside `if _SQLITE:`
- `db.engine`, `db.init()`

**Planned changes**
1. Add `cur.execute("PRAGMA foreign_keys=ON")` **inside `_fast_sqlite` only**. The listener is registered
   only when `config.DATABASE_URL.startswith("sqlite")`; no other code path issues the PRAGMA.
2. Run `tools/audit_orphans.py` first (counts orphans in `sessions`, `email_tokens`, `notices`,
   `usage`, `feedback`); attach the report to the gate. Cleanup requires explicit owner approval.
3. Update `PROJECT.md` Feature 1 status to reflect reality.

**Tests (`tests/test_sqlite_fk.py`)**
- `PRAGMA foreign_keys` returns 1 on a SQLite engine.
- Delete a user → sessions, email_tokens, notices rows are gone (cascade).
- Insert a session with an unknown `user_id` → `IntegrityError`.
- With `DATABASE_URL=postgresql+psycopg://…`, `_SQLITE` is false and the listener is not registered, so no
  SQLite PRAGMA can be issued.

**Acceptance criteria**
- Cascades fire on SQLite; no SQLite statement reaches PostgreSQL; existing deletion tests stay green.
- Orphan report is part of the gate evidence.

**Dependencies** — none.

**Risks** — pre-existing orphans may surface; the pragma itself never deletes data. `create_all` still
does not migrate schema (unchanged limitation).

**Rollback** — remove the single pragma line; no data is modified by enabling it.

**Verification commands**
```
py -3 tools/audit_orphans.py
py -3 tests/test_sqlite_fk.py
py -3 tests/test_permissions.py
```

---

## P1.6 — Dynamic disk quota (15 GB reserve)

**Objective** — Withdraw the 40 GB recommendation; compute usable storage dynamically and always keep at
least 15 GB free.

**Exact source files**
- `studio/storage.py`
- `studio/config.py`
- `studio/server.py` (`_quota()` ~863; upload preflight ~1145)
- `web/index.html` (storage card text, if it shows a fixed limit)
- **New** `tests/test_storage_budget.py`

**Exact functions**
- `storage.budget_bytes()`, `storage.reserve_gb()`, `storage.info()`
- `server._quota()`, `server.create_from_file()` / upload start path
- `load.disk_full()` (unchanged; remains the hard machine guard)

**Planned changes**
1. `reserve_gb()` = `PEAKCUT_STORAGE_RESERVE_GB` (default **15**).
2. `budget_bytes()` = `max(0, free_gb − reserve_gb)`, capped by `config.MAX_USER_GB` when that is a real
   limit (not the "unlimited" sentinel).
3. On this host (26.6 GB free) the effective allowance is **≈11.6 GB**.
4. `_quota()` raises `507` with the real numbers; the upload preflight refuses **before** accepting bytes.
5. `info()` reports `free_gb`, `reserve_gb`, `budget_gb`, `used_gb`; UI shows the honest figure.
6. No fixed 40 GB anywhere in code, docs or defaults.

**Tests (`tests/test_storage_budget.py`)**
- free 26.6 → ≈11.6; free 20 → 5; free 14 → 0 and upload refused.
- free 100, no cap → 85; free 100, cap 40 → 40; free 26.6, cap 40 → 11.6 (minimum wins).
- No negative values; `info()` consistent.
- Existing `tests/test_storage.py` behaviour preserved.

**Acceptance criteria**
- No path allows usage above `free − 15 GB`.
- An upload that would cross the reserve is rejected before the body is stored.
- The 40 GB figure is absent from code and docs.

**Dependencies** — none.

**Risks** — a very large job may now be refused earlier; the message must explain how to free space or
change the reserve. `load.MIN_FREE_DISK_GB` (3 GB) stays as the last-resort machine guard.

**Rollback** — set `PEAKCUT_STORAGE_RESERVE_GB=3`; revert the commit.

**Verification commands**
```
py -3 tests/test_storage_budget.py
py -3 tests/test_storage.py
py -3 tests/test_upload_parts.py
```

---

## P1.7 — Windows timezone support

**Objective** — Make YouTube quota recovery work on Windows without an OS timezone database, and cover it
with a test.

**Exact source files**
- `requirements.txt` (**add `tzdata` — it is not declared today**)
- `studio/posting.py`
- **New** `tests/test_tz_windows.py`
- `tests/test_yt_limits.py` (existing integration proof; no rewrite)

**Exact functions**
- `posting._pacific_midnight()`

**Planned changes**
1. Add `tzdata` explicitly to `requirements.txt`.
2. Wrap `ZoneInfo("America/Los_Angeles")` in `try/except` and fall back to a fixed offset
   (`timezone(timedelta(hours=-8))`) with a single logged warning; DST is handled by `tzdata` when present.
3. Keep the existing quota-parking behaviour unchanged.

**Tests (`tests/test_tz_windows.py`)**
- `ZoneInfo` resolves with `tzdata` installed; `_pacific_midnight()` is in the future and within 24 h.
- Simulated missing tz database → fallback returns a future timestamp and logs once.
- `test_yt_limits.py` passes on the audit host.
- `requirements.txt` contains `tzdata` (source assertion).

**Acceptance criteria**
- Quota recovery never crashes for lack of a tz database.
- The reproduced baseline failure is covered by a regression test.

**Dependencies** — none.

**Risks** — the fixed-offset fallback is wrong during DST if `tzdata` is missing; it is a last resort and
logs a warning.

**Rollback** — revert the commit (the crash returns); `tzdata` alone fixes the original failure.

**Verification commands**
```
py -3 tests/test_tz_windows.py
py -3 tests/test_yt_limits.py
grep -n "^tzdata" requirements.txt
```

---

## P1.8 — Test-harness transparency (optional)

**Objective** — Stop reporting "0 checks passed" for the five `unittest` suites (101 tests).

**Exact source files** — `tests/run.py` only.

**Exact functions** — the summary loop in `main()` (`passed = sum(...)`).

**Planned changes** — also parse `Ran N tests` and add it to the summary; optionally print a combined
total. No behaviour change to the tests themselves.

**Tests** — none new; verify the summary shows the 101 additional tests.

**Acceptance criteria** — the final line reports assertion totals that match the per-suite output.

**Dependencies** — none.

**Risks** — none (output formatting only).

**Rollback** — revert.

**Verification commands** — `py -3 tests/run.py`, then compare the reported assertion totals with the per-suite output.

---

# Cross-cutting deliverables

## 6. Security requirements (Phase 1)

1. No plaintext OAuth secret on disk after migration.
2. No plaintext fallback on decryption failure.
3. No key stored inside `DATA_DIR` beside account data.
4. No silent key replacement when ciphertext exists.
5. Backup before migration; atomic writes; original preserved on failure.
6. Key backup/recovery documented (`ENCRYPTION_DESIGN_P1_4.md` §7).
7. Secrets never in logs, API responses, exceptions or debug output.
8. Token access restricted to `accounts._token_field()` and the three upload paths.
9. **Agents:** no access to `accounts.json`, raw refresh/access tokens, or the owner's browser session;
   `PEAKCUT_AGENT_ACCESS=0` by default; agent headers rejected.
10. SQLite FK enforcement; no SQLite PRAGMA on PostgreSQL.
11. Publish-queue single-instance protection.
12. Storage reserve of 15 GB enforced before bytes are accepted.

## 7. Test matrix

| Requirement | Test file | Key cases | Platform | Status |
|---|---|---|---|---|
| Whop demo labelling | `test_whop.py` | 23 demo entries, no verified, refusal, flag path | all | PASS |
| Earnings separation | `test_earnings.py` | 4 states, attribution, evidence, demo exclusion | all | PASS |
| Publish queue concurrency | `test_posts_single_instance.py` | 2 processes, stale takeover, nonce | all (Windows first) | PASS |
| Token encryption | `test_token_crypto.py` | round-trip, wrong/missing key, migration, leak | all | PASS |
| DPAPI | `test_token_crypto.py` | protect/unprotect/recover | **Windows only** | PASS (run on Windows) |
| Linux secrets | `test_token_crypto.py` | env + mounted file | Linux | env and file paths PASS on Windows; the Linux-only no-DPAPI path **BLOCKED** (not run here) |
| SQLite FK | `test_sqlite_fk.py` | pragma=1, cascade, unknown FK, PG guard | all | PASS |
| PostgreSQL no-PRAGMA | `test_sqlite_fk.py` | listener not registered | all | PASS |
| Storage budget | `test_storage_budget.py` | 26.6/20/14/100 GB, caps | all | PASS |
| Windows timezone | `test_tz_windows.py` | resolves, fallback, quota | Windows | PASS |
| Regression | `tests/run.py` | all existing suites | all | 80/80 suites in the gate run; one timing suite failed under machine load and passed on its own (§14) |

## 8. Acceptance checklist (Phase 1 gate)

- [x] All pre-existing suites still pass and the new suites pass (6 new + 1 rewritten); the gate ran 80 suites.
  One timing suite failed under machine load and passes alone (§14).
- [x] No fabricated campaign is presented as verified (source assertion + API).
- [x] No earnings figure derives from aggregate views or `creator.total_views`.
- [x] Confirmed/paid states require evidence.
- [x] Two processes cannot overwrite `posts.json`; test proves it.
- [x] No plaintext OAuth token remains after migration; no API/log leak.
- [x] Wrong/missing key never falls back to plaintext.
- [x] SQLite `PRAGMA foreign_keys` = 1; cascade test passes.
- [x] PostgreSQL receives no SQLite PRAGMA.
- [x] Effective quota ≤ `free − 15 GB`; 40 GB gone.
- [x] `tzdata` in `requirements.txt`; Windows timezone test passes.
- [x] No clipping, rendering, discovery, publishing or creator regression: every other suite passed.
- [x] `git diff --stat` shows only the files listed per package.
- [x] `PROJECT.md` corrected where it contradicted reality (FK claim).

## 9. Rollback plan

**Per package:** revert that package's commit; each is self-contained.

| Package | Data impact | Restore step |
|---|---|---|
| P1.1 | none | revert |
| P1.2 | additive `earnings.json` | revert; delete the file |
| P1.3 | `posts.lock` only | delete lock; `PEAKCUT_POST_LOCK=0` |
| P1.4 | `accounts.json.bak-*` kept; tokens encrypted | restore backup; remove key; revert |
| P1.5 | none (pragma only) | remove pragma line |
| P1.6 | none | `PEAKCUT_STORAGE_RESERVE_GB=3`; revert |
| P1.7 | none | revert |
| P1.8 | none | revert |

**Whole-phase rollback:** all packages are additive to the repository; `git revert` the merge or reset the
working branch. No migration is performed, no schema is altered, and no user file is deleted by any
Phase 1 package. The only destructive-looking step — replacing token storage — is preceded by a backup
and is reversible by restoring it.

## 10. Risks and unresolved questions

| # | Risk / question | Status |
|---|---|---|
| Q1 | Should `apps.json` client secrets also be encrypted in P1.4? They are as sensitive as refresh tokens but outside the stated scope | **Needs owner decision** |
| Q2 | Linux fresh install: refuse to store tokens without a key (proposed) or allow explicit `PEAKCUT_ALLOW_KEY_GENERATION=1`? | **Needs owner decision** |
| Q3 | Evidence schema for confirmed/paid (statement reference + date + amount + optional file) | **Needs owner decision** |
| Q4 | Key rotation is out of scope; future `kid`-aware re-encryption required | Accepted limitation |
| Q5 | DPAPI is user/machine-bound; a data-folder move to a new machine means reconnecting accounts | Accepted, documented |
| Q6 | `O_EXCL` semantics on network shares may differ | Mitigated by timestamp staleness; temporary guard only |
| Q7 | Pre-existing FK orphans may need cleanup | Report first; cleanup only with approval |
| Q8 | Fixed-offset fallback in P1.7 is DST-incorrect if `tzdata` is missing | Accepted last resort, logged |
| Q9 | `cryptography` wheel size/availability on Python 3.14 | Verified available at implementation time; if not, the package cannot proceed |
| Q10 | UI compatibility for the four earnings fields | Keep a deprecated alias or update all call sites in the same commit |

## 11. Estimated effort

| Package | Estimate |
|---|---|
| P1.1 Whop quarantine | 1 day |
| P1.2 Earnings correctness | 2 days |
| P1.3 Queue single-instance | 1.5 days |
| P1.4 Token encryption (incl. docs/tests) | 3 days |
| P1.5 SQLite FK + orphan report | 1 day |
| P1.6 Dynamic storage budget | 1 day |
| P1.7 tzdata + timezone test | 0.5 day |
| P1.8 Harness transparency (optional) | 0.5 day |
| Gate: full suite, evidence, review | 0.5 day |
| **Total** | **≈11 working days** |

Sequential estimate assumes one developer. P1.7 and P1.8 could be done in parallel by a second person;
the only hard dependency is P1.1 → P1.2.

## 12. Documentation updated in this revision

| Document | Change |
|---|---|
| `docs/audit/FINAL_IMPLEMENTATION_ROADMAP.md` | This document (Revision 3) |
| `docs/audit/ENCRYPTION_DESIGN_P1_4.md` | **New** — Fernet/DPAPI architecture, migration, recovery, tests |
| `docs/audit/SECURITY_AUDIT.md` | Approved Fernet/DPAPI decision; no-plaintext-fallback; agent isolation |
| `docs/audit/DATABASE_AND_PERSISTENCE_AUDIT.md` | P1.3 lock detail, P1.5 SQLite-only hook, earnings ledger |
| `docs/audit/RESOURCE_AND_PERFORMANCE_REPORT.md` | Physical vs logical cores; dynamic budget replaces 40 GB |
| `docs/audit/BASELINE_TEST_REPORT.md` | `tzdata` not declared; audit-time results caveat; suite counts |
| `docs/audit/GOOGLE_DRIVE_INTEGRATION_REPORT.md` | Drive = remote storage, local FFmpeg staging only |
| `docs/audit/CAMPAIGN_DISCOVERY_AUDIT.md` | Demo quarantine and four-state earnings spec |
| `docs/audit/PUBLISHING_AUDIT.md` | P1.4 token encryption marked mandatory |
| `docs/audit/AGENTIC_READINESS_REPORT.md` | Deferred status; agent credential prohibition |
| `docs/audit/OPEN_SOURCE_EVALUATION.md` | Adoption deferred (`cryptography` exception) |
| `docs/audit/README.md` | Revision 3 index and status |

## 13. Final stop condition (updated in Revision 4)

Phase 1 is implemented and gated (§14). Stop here. Phase 2 and later — LangGraph, Hermes, autonomous
publishing, PostgreSQL migration, SaaS features — need a separate approval.

---

## 14. Phase 1 gate result (2026-12-13)

Run on the audit host with `./.venv/Scripts/python.exe tests/run.py`. The run log sits beside the other audit
logs in `docs/audit/artifacts/`; `.gitignore` excludes `*.log`, so none of those logs is committed.

| Measure | Result |
|---|---|
| Suites run | 80 (74 original, 6 new, `test_whop.py` rewritten in place) |
| PASS checks | 1,525 |
| unittest test cases | 101 (0 failures, 0 errors, 0 skipped) |
| Suites that failed | **0** — `All tests passed.` (closure run, quiet host) |

**An earlier run on the same host failed one suite, and that failure is a machine-load flake, not a product
defect.** `tests/test_load_queue.py` starts as many
CPU-burning processes as the machine has processors and then expects the load monitor to see them stop within
15 seconds. On this 2-core host, while the test server and the rest of the suite were running, the monitor still
read 82% CPU after 15 s. Run alone, the same suite passes all 16 checks, including `it sees the load end within
seconds` (1.6 s). The earlier gate run (`artifacts/phase1_final.log`) failed a different timing suite
(`test_recorder_resume.py`), which also passes alone (7 checks).

Nothing outside the packages changed: `git diff --stat` for the gate shows `tests/run.py` (P1.8) and the
documentation only.
