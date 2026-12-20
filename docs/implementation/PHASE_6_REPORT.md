# Phase 6 Report: Autonomous Operations and Revenue Intelligence

Date: 2026-12-19. Branch: `feat/phase1-correctness`. Built on Phase 5. Committed locally on 2026-12-19 (not
pushed).

## Goal

Phase 6 adds per-campaign revenue views kept as estimated, confirmed and paid, an evidence-gated statement
import, an operations status with plain next actions, a safe next-step plan per account and a local patrol
report. It does not approve anything, start a video, queue or publish a post, change a policy, or treat views
or a statement row without evidence as confirmed or paid money.

## What was added

### 1. Revenue intelligence module

New `studio/revenue.py`:

- **Summary (`summary`):** builds per-campaign rows from kept-apart earnings records and attributed posted
  views. Each row has campaign id/name, views, rate per 1,000, estimated reward, confirmed reward, paid
  earnings, currency, state and last activity. The top level keeps `estimated_rewards`, `confirmed_rewards`,
  `paid_earnings`, `attributed_views`, `unattributed_views`, currency, records and plain warnings. Estimated,
  confirmed and paid are never added together.
- **Statement import (`import_statement`):** accepts CSV text with a header row or a list of objects. Column
  names are normalised (lower case, spaces to underscores). Rows must have:
  - state: `confirmed` or `paid` only (an `estimated` row is reported as an error, not imported);
  - a campaign id;
  - a non-empty statement/payment reference and date;
  - a positive amount and a valid currency, through the existing `earnings.evidence` rules.
  Each valid row is added through `earnings.add`; a demo campaign or other earnings rule error is returned as a
  row error. Duplicate rows with the same state, campaign, reference, date, amount and currency are skipped.
  Empty input, missing headers, non-list rows or more than the row limit raise a plain `ValueError` (HTTP 400).
  The response reports rows, imported records, skipped duplicates, per-row errors (with row number) and the
  updated summary when anything was imported.

### 2. Operations module

New `studio/operations.py`:

- **Status (`status`):** reads in-app runs, waiting approvals, account health, queue blockers, learning summary
  and revenue summary, with `health` and `alerts`. Counts cover connected accounts, running/waiting/paused runs,
  waiting start/approval gates, waiting approvals, queue totals, failed and unknown posts, and estimated /
  confirmed / paid money. It builds plain `next_actions` (with priority, kind, title, why and where to go) for:
  waiting start approvals, waiting clip approvals, paused runs, blocked queued posts, no connected account,
  posting paused, failed posts, confirmed rewards waiting for payment evidence, no reported views yet, unknown
  publish outcomes (never retry automatically), accounts with warnings, unsaved learning, and a safe next
  campaign step when no gate is waiting.
- **Plan (`plan`):** read-only safe next steps per connected account from saved scored campaigns, saved policy
  and source discovery candidates (Phase 3 rights guard kept). Each pick shows the saved campaign, fitting
  platform, score, sources with `can_use = false` reminders, plain steps and limits. The plan says it does not
  open a link, start a run or verify rights.
- **Report (`report_text`):** plain text daily operations report with the date, counts, money kept as
  estimated / confirmed / paid, alerts and next actions.
- **Patrol (`patrol`):** owner-triggered local run. It refreshes the learning profile, builds the status and
  report, saves `users/<user>/operations.json` (with `last_patrol`, `last_patrol_text`, report, actions, counts,
  learning generated time) and writes one best-effort `operations_patrol` line to the ops log. It changes nothing
  else: no approval, no start, no queue, no upload, no policy change, no account change.

### 3. Owner routes, agent tools and Hermes bridge

- Owner routes:
  - `GET /api/revenue` returns the per-campaign money summary.
  - `POST /api/revenue/import` accepts `{"csv": "..."}` or `{"rows": [...]}`; bad or empty input returns 400.
  - `GET /api/operations` returns operations status and next actions.
  - `GET /api/operations/plan?account=` returns the safe plan; an unknown account returns 404.
  - `POST /api/operations/patrol` refreshes learning and saves the local report.
- Agent door read tools (no write): `revenue_summary`, `operations_status`, `operations_plan`. No agent tool can
  import revenue or run patrol.
- Hermes bridge: new `peakcut_revenue`, `peakcut_operations` and `peakcut_operations_plan`. Total Hermes tools:
  **37**.

### 4. Agents > Publishing card

The Publishing intelligence card includes a **Revenue and operations** area: estimated, confirmed and paid
totals, per-campaign money rows, plain warnings, next actions with buttons/links to the right tab, and buttons
to refresh learning and run the local patrol.

## Files changed for Phase 6

| File | Change |
|---|---|
| `studio/revenue.py` | New: per-campaign summary, CSV/rows evidence import with duplicate skip and row errors |
| `studio/operations.py` | New: status, next actions, safe plan, plain report, local patrol |
| `studio/agenttools.py` | Read tools `revenue_summary`, `operations_status`, `operations_plan` |
| `studio/server.py` | Owner routes `/api/revenue`, `/api/revenue/import`, `/api/operations`, `/api/operations/plan`, `/api/operations/patrol` |
| `hermes/peakcut_mcp.py` | `peakcut_revenue`, `peakcut_operations`, `peakcut_operations_plan` |
| `hermes/README.md` | Tool rows added |
| `web/index.html` | Revenue and operations area, refresh learning / run patrol handlers |
| `tests/test_phase56.py` | New combined Phase 5 and 6 suite (55 checks) |
| `tests/run.py` | New suite registered |

## Verification

- `py_compile` on new and changed Python files: passed.
- `tests/test_phase56.py`: 54 PASS.
- Focused existing suites: see Phase 5 report.
- Full gate (2026-12-19): 93 suites, 2,404 checks passed, 101 unittest cases, 0 failures/errors/skipped,
  exit 0.
- Local browser check with temporary data: the Revenue and operations card on Monitor was checked in normal,
  empty and error states. The normal screen was captured; campaign names now show the saved campaign name.

## Limits

Revenue import records what the owner supplies with a reference and date; it does not download statements,
confirm a bank payout or check a platform balance. Operations status is computed on request; the patrol is
local and owner-triggered (no scheduler or external alert). The plan never opens a source link or verifies
rights, and it never starts a run or changes a policy. No live account or real money data was used.
