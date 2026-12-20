# Phase 2 Report: Campaign Intelligence V2

Date: 2026-12-17. Branch: `feat/phase1-correctness` (no commit was made). Built on the approved Phase 1 report.
All work is uncommitted on top of the existing dirty worktree.

## Goal

Phase 2 turns saved campaign records into actionable intelligence from the public data PeakCut already reads.
It does not add a new campaign source, does not join a campaign, and does not publish anything. The existing
0–100 score and its four parts stay unchanged, so earlier decisions stay comparable.

## What was added

### 1. Richer campaign records

Each record from `studio/campaign_intel.py` now also carries:

| Field | Contents |
|---|---|
| `brief` | The public brief text (up to 4,000 characters), from the campaign page when read |
| `brief_info` | `chars`, `preview` (first 240 characters, single line), `hashtags` and `mentions` asked for by the brief |
| `payout.platforms` | Pay per platform from the campaign page, as before (now kept beside the record) |
| `budget` | `total`, `spent`, `left`, `remaining_ratio`, `creators`, `left_per_creator` from public numbers; unknown stays `None` |
| `competition` | `creators` and `level`: `open` (under 100), `moderate` (100 to 499), `crowded` (500 or more), `unknown` |
| `launched`, `age_days` | When the listing started and how many days ago, when the source gives it |
| `warnings` | Plain warnings, listed below |
| `changes`, `change_log`, `revision` | What changed at the last save, a short timed history (last 20 entries), and revision number |

Warnings (plain rules, never a score change):

- the shared budget is nearly used up (budget left below 20% of the total);
- 500 or more creators are already on it;
- the listing is older than 90 days: confirm it is still active;
- it needs an application and approval;
- its rules and files were not read;
- its pay is not known.

`from_whop` and `from_mine` fill the same fields from what those sources provide. Demo campaigns still have no
score and are never picked.

### 2. Change tracking and change feed

`save()` compares each new record with the saved record for the same key and writes plain changes when something
moved:

- score and band;
- pay per 1,000 views, expected pool share or budget left;
- application need, postable platforms, platforms or rules-read state;
- verification flag or excluded state;
- the public brief text.

The record keeps `changes` (last save) and `change_log` (last 20 timed entries). A changed save also writes one
`campaign_changed` line to the operational log (`logs/ops.jsonl`). Saving the same numbers again adds no change.

`campaign_intel.changes(limit)` returns the saved change entries newest first. It is a read of local saved
records: no network.

### 3. Strategy filters and richer picks

`campaign_intel.strategy()` now accepts optional filters:

| Filter | Meaning |
|---|---|
| `platform` | Only campaigns PeakCut can post to that platform |
| `min_score` | Lowest score to include, 0 to 100 |
| `max_effort` | `low`, `medium` or `high`: most work to accept |
| `no_application` | Leave out campaigns that need an application |
| `source` | Only one source (`content-rewards`, `whop-live`, `whop`, `mine`) |

Every pick now also includes `brief` (600 characters), `brief_info`, `payout`, `eligibility`, `effort`,
`budget`, `competition`, `warnings`, `age_days`, `verification` and `last_checked_text`. The answer also returns
`filters`, `summary` and `recent_changes` (last 10 saved changes). Filters never pick a demo campaign; a filter
that removes a campaign records the plain reason in `left_out`.

### 4. Agent door, Hermes bridge and owner view

- Agent tools (all `read`, none changes anything):
  - `campaigns_evaluate` — unchanged arguments;
  - `campaigns_strategy` — new optional filter arguments;
  - new `campaigns_changes` — `limit` 1–100 (20), returns the recent saved change entries.
- Hermes bridge (`hermes/peakcut_mcp.py`): `peakcut_campaigns_strategy` takes the same filters and new
  `peakcut_campaigns_changes` gives the change feed. Total Hermes tools: **29**.
- Owner route `GET /api/campaigns/intelligence` accepts the same filters (plus `top` and `deep`) and returns the
  strategy answer. It is defined before `/api/campaigns/{camp}` so it is not treated as a campaign id.
- Agents > Campaigns tab now shows a **Campaign intelligence** card: best campaigns to work on now with score,
  band, work level, competition level, age, top reasons and warnings, plus recent changes. It refreshes with the
  tab; it joins nothing and publishes nothing.

## Files changed for Phase 2

| File | Change |
|---|---|
| `studio/campaign_intel.py` | Enriched records, brief tags/names, budget and competition health, warnings, change tracking, change feed, filtered strategy |
| `studio/agenttools.py` | New `campaigns_changes` tool; `campaigns_strategy` filter arguments |
| `studio/server.py` | Owner route `GET /api/campaigns/intelligence` |
| `hermes/peakcut_mcp.py` | Strategy filters; new `peakcut_campaigns_changes` tool |
| `hermes/README.md` | Tool rows updated |
| `web/index.html` | Campaign intelligence card in Agents > Campaigns |
| `tests/test_campaign_intel.py` | Enriched record, warning, change log/feed, filter, tool, owner-route and page checks |
| `docs/implementation/*.md` | Status, architecture, limitations, this report |

## Verification

### Targeted tests (all passed)

- `tests/test_campaign_intel.py` — "All campaign intelligence checks passed." (83 checks after the review fixes, no network)
- `tests/test_agentloop.py` — "All in-app agent loop checks passed."
- `tests/test_agent_tools.py` — "All agent checks passed."
- `tests/test_dashboard.py` — "All Agent Control Center checks passed."
- `tests/test_production.py` — "All production checks passed."
- `tests/test_publishing.py` — "All publishing checks passed."
- `tests/test_campaigns.py` — "ALL PASSED"
- `tests/test_whop.py` — "ALL PASSED"
- `py_compile` on the changed Python files: passed.
- `node --check` on the main script block of `web/index.html`: exit 0.

### Hermes bridge

- `hermes mcp test peakcut` connected and reported **29 tools discovered**, including
  `peakcut_campaigns_strategy` and the new `peakcut_campaigns_changes`.
- No production data, accounts or tokens were changed.

### Browser check of the Campaign intelligence card

Checked Agents > Campaigns in the local browser against a throwaway server with temporary data and a fake
campaign feed:

- **Normal:** two picks showed score, band, work, competition, whole-day age, reasons and warnings, plus recent
  changes.
- **Empty:** the card showed "No scored campaigns yet. Press Check now or Refresh."
- **Source error:** the card first showed the empty message instead of the error. Fixed: a `problem` from the feed
  (or an API-route error) now shows in red and the empty message is hidden.
- **Review fixes:** listing age now uses whole days ("468 days", "1 day"/"N days"); the Campaigns tab loads its
  five reads in one parallel call; tests were added for whole-day age, a dead source in a strategy plan, and the
  error text on the page.

### Full gate

Command: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`

- Result after Phase 2: **89 suites, 2118 checks passed, 101 unittest cases (0 failures, 0 errors, 0 skipped), exit 0 — "All tests passed."**
- Compare with the Phase 1 gate: 2094 checks before; **+24 checks** from Phase 2. Same 89 suites and 101 unittest cases.
- `test_yt_limits.py` and all other suites stayed green.
- The review fixes added 3 checks to `test_campaign_intel.py`; the combined gate after Phase 3 is recorded in
  `PHASE_3_REPORT.md`.

## Not checked / limits

- **No live external campaign page was fetched in Phase 2 tests**; the existing `campaigns.py` parser is
  unchanged and the new fields come from the same public row/detail data with stand-ins in tests.
- The Campaign intelligence card was checked in the browser in normal, empty and error states before Phase 3 (see
  above). The Phase 3 Source discovery card added later was checked in the browser; see `PHASE_3_REPORT.md`.
- Joined-only rules, reference files and deadlines are still not readable from the public page; they remain
  owner-entered in My campaigns.
- Warnings are simple rules (budget ratio, creator count, age, application, unread rules, unknown pay), not a
  forecast or an expiry check. The source does not provide a reliable deadline field here.
- Change history is local to each saved record (last 20 entries) and the operational log; there is no separate
  alert or external notification.
- Phase 3 (Autonomous Source Discovery) was not started at the time of the Phase 2 gate (see the Phase 2 review
  addendum above); the owner later asked to start it, and it is recorded in `PHASE_3_REPORT.md`.
