# Phase 6 — Approvals Before Publishing

Date: 2026-12-14. Built on Phase 5's quality decisions, on the same agent door. Nothing is committed.

## What this phase adds

An agent can now **ask** the owner to approve a clip. Only the owner can **answer**. An approval is tied to the
exact text and times that were approved: change the clip afterwards and the approval no longer counts. A request
nobody answers expires; silence is never a yes.

Nothing in this phase posts anything. Publishing is Phase 7, and it must ask `can_publish` first.

| File | Change |
|---|---|
| `studio/approvals.py` | New: request, list, decide, state, `can_publish` |
| `studio/db.py` | New table `approvals` |
| `studio/server.py` | Owner routes `GET /api/approvals`, `POST /api/approvals/{id}/approve`, `POST /api/approvals/{id}/reject` |
| `studio/agenttools.py` | Tools `approvals_request` (`jobs:write`), `approvals_list` and `approvals_check` (read) |
| `hermes/peakcut_mcp.py` | The same three tools for Hermes |
| `tests/test_approvals.py` | New: 39 checks, no network (46 after the Phase 7 follow-up) |
| `tests/run.py` | Runs the new check file after the production checks |
| `hermes/README.md` | Three rows in the tool table |

## What is approved

A request keeps a copy of exactly what would be posted:

```json
{"job": "20261214-180000-abcdef1234", "clip": "clip01",
 "title": "The moment it broke", "description": "Watch this #bigclips",
 "hashtags": ["bigclips"], "heading": "WAIT FOR IT", "start": 10.0, "end": 40.0}
```

That copy is hashed. `still_matches` is true only while the clip's current text and times make the same hash. So:

- editing the title, description, hashtags, heading or times after approval **cancels** it;
- asking again after a change makes a new request and marks the old waiting one `expired`;
- an approved request that no longer matches says `can_publish: false` with the reason "The clip changed after it
  was approved, so it needs a new approval."

The accounts are part of the request, not of the hash: `accounts: ["acc1", "acc2"]` says where it would go. An
empty list means any account.

## The states

| State | Meaning |
|---|---|
| `waiting` | Asked, not answered. Never a yes. |
| `approved` | The owner said yes, and the clip still matches. |
| `rejected` | The owner said no. |
| `expired` | Nobody answered within 14 days (`KEEP_DAYS`), or the clip changed while it waited. |

Only a `waiting` request can be answered, and only once. Answering it twice answers 409.

`can_publish(job_id, clip_id)` is the one question publishing must ask. It answers `(True, "")` only for an
approved request whose clip still matches. Otherwise it says why: no request, waiting, rejected, expired, or
changed.

## The tools

| Tool | Permission | Arguments | Answer |
|---|---|---|---|
| `approvals_request` | jobs:write | `job_id`, `clip_id` (needed), `accounts`, `note` | The request, with `state`, `what`, `already` |
| `approvals_list` | read | `state` (optional), `limit` 1–200 (50) | `approvals`, newest first |
| `approvals_check` | read | `job_id`, `clip_id` (needed) | `can_publish`, `reason`, the newest `approval` |

Asking twice about the same unchanged clip returns the same request with `already: true`, so a retried call does
not make a second ask. A clip that is not made yet is refused with a plain sentence (400). A video or clip id that
is not found answers 404.

## The owner's routes

These are on the dashboard's own address. The gate sends an agent token only to `/api/agent/v1/`, so **no token
can approve its own request**; the test checks that an agent token gets 403 on `/api/approvals`.

| Route | What it does |
|---|---|
| `GET /api/approvals?state=` | This account's requests, newest first, with `still_matches` and `can_publish` |
| `POST /api/approvals/{id}/approve` | Approve a waiting request; body may carry `{"note": "…"}` |
| `POST /api/approvals/{id}/reject` | Reject a waiting request |

Every answer calls `ctx.bump()`, so the dashboard updates without a reload.

## Storage

`approvals` in the application database:

| Column | Holds |
|---|---|
| `id` | A random 16-character id |
| `user_id` | Whose approval it is |
| `job_id`, `clip_id` | What it is about |
| `accounts` | Comma list; empty means any account |
| `title` | The clip's title, for the list |
| `snapshot`, `text_hash` | Exactly what was approved, and its fingerprint |
| `state` | `waiting`, `approved`, `rejected` or `expired` |
| `asked_by` | The agent token's label |
| `note` | The asker's note, or the owner's answer |
| `created_at`, `decided_at`, `decided_by` | When it was asked and answered, and by whom |

## Limits, stated plainly

- **Nothing is published.** This phase records a decision. Phase 7 must call `can_publish` before any upload, and
  that is not built yet.
- **The approval covers text and times, not the video file.** A re-render that keeps the same text and times keeps
  the approval. That is intended: the owner approved what would be posted.
- **No notification.** The owner sees requests on `GET /api/approvals`; there is no email or bell yet.
- **One process.** Two servers writing the same account's approvals at once are not locked against each other; the
  app runs as one process today.
- **Expiry is read-time.** An old waiting request is reported as `expired`; its row is not rewritten until it is
  answered or replaced.
- **A quality review is not an approval.** `production_review` says whether a clip fits the rules; an approval says
  the owner said yes. Both are needed before publishing.

## Checks run

| Check | Result |
|---|---|
| `tests/test_approvals.py` | **All approval checks passed** (39 checks; 46 after the Phase 7 follow-up) |
| `tests/test_production.py` | All production checks passed (54 checks, after the simplification below) |
| `tests/test_agent_tools.py` | All agent checks passed (needs `PEAKCUT_STORAGE_RESERVE_GB=3` on this machine) |
| `tests/test_local.py` | ALL PASSED |
| `tests/run.py` (full gate) | **85 suites, 1,784 checks, 101 unittest cases, 0 failures, 0 errors, 0 skipped. All tests passed** (`EXIT=0`). Log: `docs/audit/artifacts/phase6_tests.log` |
| `py_compile` on every changed file | Compiles |
| Real Hermes bridge | `hermes mcp test peakcut` → connected, 19 tools discovered |

### The Phase 5 simplification made first

`production.review` chose its "what to do" advice by reading the reason text back and matching words in it
(`"second" in text and "rules" in text`). That is the same fragile trick the Phase 4 fix removed. Now each problem
is a pair: the reason and its fix, made in the same branch from the same fact. The first problem gives the fix, so
the advice cannot drift from the reason. The duplicate `status`/`decision` field on a plan is gone too. All 54
production checks still pass.
