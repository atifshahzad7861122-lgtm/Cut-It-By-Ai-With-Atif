# Phase 0 Audit — Index (Revision 3)

Audit of **Cut it by Ai With Atif (PeakCut)** at commit `7367508`.
Branch: `feat/hybrid-agentic-clipping-ops`. Revision 3 date: 2026-12-08.

**Status (Revision 4, 2026-12-13):** Phase 0 accepted. **Phase 1 (P1.1–P1.8) is implemented** on
`feat/phase1-correctness`, one commit per package, with new tests for each. The closure run passed all 80
suites: 1,525 checks and 101 unittest cases, 0 failures, errors or skips. Earlier runs on this busy 2-core
host hit one timing-sensitive suite, which passes on its own (see `FINAL_IMPLEMENTATION_ROADMAP.md` §14). LangGraph, Hermes, autonomous publishing,
PostgreSQL migration and SaaS features remain unapproved.

**Phase 0 changed no source or test file and connected no account.** Phase 1 changed the files listed per
package in the roadmap; no data was migrated destructively and nothing was published.

## Reports

| Report | Covers |
|---|---|
| [FINAL_IMPLEMENTATION_ROADMAP.md](FINAL_IMPLEMENTATION_ROADMAP.md) | **Revision 4** — eight packages P1.1–P1.8 with files, functions, tests, acceptance, dependencies, risks, rollback, commands; dependency graph; sequence; test matrix; gate; effort; **status and gate result (§14)** |
| [ENCRYPTION_DESIGN_P1_4.md](ENCRYPTION_DESIGN_P1_4.md) | **New** — Fernet/DPAPI architecture, key hierarchy, atomic migration, failure semantics, key backup and recovery, required tests |
| [ARCHITECTURE_AUDIT.md](ARCHITECTURE_AUDIT.md) | Backend/frontend structure, 174 routes, persistence map, dependency graph, risks |
| [BASELINE_TEST_REPORT.md](BASELINE_TEST_REPORT.md) | Test harness, as-found failures, clean run, per-suite table, `tzdata` correction, audit-time caveat |
| [CAMPAIGN_DISCOVERY_AUDIT.md](CAMPAIGN_DISCOVERY_AUDIT.md) | Content Rewards, Whop (fabricated), absent WAP, provenance, four-state earnings spec |
| [VIDEO_PIPELINE_AUDIT.md](VIDEO_PIPELINE_AUDIT.md) | Stage-by-stage pipeline, synthetic media results, render measurement, gaps |
| [PUBLISHING_AUDIT.md](PUBLISHING_AUDIT.md) | YouTube/Instagram/TikTok OAuth, tokens, uploads, retries, approvals |
| [DATABASE_AND_PERSISTENCE_AUDIT.md](DATABASE_AND_PERSISTENCE_AUDIT.md) | 8 SQL tables vs JSON stores, FK hook, single-instance lock, proposed schema |
| [AGENTIC_READINESS_REPORT.md](AGENTIC_READINESS_REPORT.md) | LangGraph, Hermes, tool inventory, gaps — **deferred, design only** |
| [GOOGLE_DRIVE_INTEGRATION_REPORT.md](GOOGLE_DRIVE_INTEGRATION_REPORT.md) | Drive as remote storage; local FFmpeg staging only (never a mount) |
| [SECURITY_AUDIT.md](SECURITY_AUDIT.md) | Gate, auth, mandatory encryption/isolation prerequisites, 10 findings |
| [OPEN_SOURCE_EVALUATION.md](OPEN_SOURCE_EVALUATION.md) | LangGraph/Hermes deferred; only `tzdata` and `cryptography` approved |
| [RESOURCE_AND_PERFORMANCE_REPORT.md](RESOURCE_AND_PERFORMANCE_REPORT.md) | 2 physical cores / 4 logical processors, 1.7× realtime encode, dynamic storage budget |

## Artifacts

| File | What it is |
|---|---|
| `artifacts/baseline_tests.log` | First full run, as-found environment (4 suites blocked) |
| `artifacts/followup_tests.log` | The four affected suites re-run after installing dependencies |
| `artifacts/baseline_tests_clean.log` | Clean full run: 74/74 suites, exit 0 |
| `artifacts/phase1_baseline.log` | Full run after the Phase 1 dependency install, before the packages |
| `artifacts/phase1_final.log` | First Phase 1 gate run (80 suites; one timing suite failed under load) |
| `artifacts/phase1_gate_2026-12-13.log` | Phase 1 gate run recorded in the roadmap §14 |
| `artifacts/probe_check.py` | Synthetic media probe used for the pipeline audit |
| `artifacts/summarize_results.py` | Parser that produced the per-suite table |

## Executive summary

- **Tests (audit-time):** 74/74 suites pass, 1,417 PASS checks + 101 unittest tests, 0 failures.
  Four suites were initially blocked: `yt-dlp`, `sherpa-onnx` (declared, installed) and **`tzdata`
  (not declared — a real defect, fixed in P1.7)**.
- **Critical findings:** 23 fabricated "verified" Whop campaigns; earnings computed from a field nothing
  populates; `tzdata` crash in YouTube quota recovery; plaintext OAuth tokens.
- **Hardware:** i5-3320M, **2 physical cores / 4 logical processors**, 8.5 GB RAM, ~26.6 GB free, no GPU.
  Effective storage allowance ≈11.6 GB (`free − 15 GB`); the earlier 40 GB figure is withdrawn.
- **Next phase (awaiting approval):** Phase 1 — P1.1 Whop quarantine, P1.2 earnings states,
  P1.3 `posts.json` lock, P1.4 Fernet/DPAPI token encryption, P1.5 SQLite-only FK hook, P1.6 dynamic
  budget, P1.7 `tzdata`, P1.8 harness transparency (optional). ≈11 working days.
- **Open decisions:** whether to encrypt `apps.json` secrets too, Linux key generation policy, and the
  evidence schema for confirmed/paid earnings (roadmap §10).
