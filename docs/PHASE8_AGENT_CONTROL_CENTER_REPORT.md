# Phase 8 — Agent Control Center (dashboard)

Date: 2026-12-15. Scope chosen by the owner: the Agent Control Center dashboard for what Phases 2 to 7 built.
Nothing is committed.

## What this phase adds

| File | Change |
|---|---|
| `web/index.html` | New Agents page at `/app/agents`, with a sidebar entry and four tabs: Approvals, Analytics, Agents (tokens) and Activity (call log) |
| `studio/server.py` | Owner route `GET /api/analytics?days=` (same numbers as `analytics.summary`); `GET /api/agents/tokens` also returns `catalogue`, the tool list the page shows |
| `studio/agenttools.py` | `ctx.bump()` when a token is made or turned off, and after every agent call, so the dashboard knows something changed |
| `tests/test_dashboard.py` | New: 32 checks, no network |
| `tests/run.py` | Runs the new check file after the publishing checks |

## The page, in plain words

The Agents entry sits in the sidebar after Schedule. It opens on `/app/agents` and has four tabs:

- **Approvals** — every request for this account, newest first, with a filter (All, Waiting, Approved, Rejected,
  Expired). Each card shows the title, who asked and when, the accounts it would go to, the exact snapshot
  that was approved (title, heading, description, hashtags, clip times), and a warning when the clip changed
  after the request. Waiting requests have a note box and **Approve** / **Reject** buttons. Only the owner's
  session can answer: an agent token gets `403` on the approval routes.
- **Analytics** — the posting results for 7, 14, 30 or 90 days: counts (posted, waiting, waiting for approval,
  failed), reported views and how many posts have no reported count, the four money numbers kept apart, and
  tables by platform, streamer and campaign, the best posts, and the days that had posts. It says on the page
  that views are only the counts the platforms reported and nothing is guessed.
- **Agents (tokens)** — make a new token (name, permission tick boxes, the new token shown once with a Copy
  button), list the account's tokens with name, permissions, last four characters, created, last used and
  state, and turn one off after a confirmation. It also lists every tool an agent may use with its permission
  and whether it changes something (22 tools at the time of writing).
- **Activity** — the log of agent calls: when, tool, OK or refused with the plain reason, time taken, and the
  arguments. No token or password is recorded or shown.

Each tab has a Refresh button. Approving, rejecting, creating or turning off a token reloads that tab.

## What it will not do

- **No agent token can reach the page's owner routes.** `/api/analytics` and `/api/agents/...` sit outside
  `/api/agent/v1/`, so the gate refuses an agent token there (`403`, tested).
- **No token is ever shown twice.** PeakCut keeps only a fingerprint and the last four characters; the page
  shows the full token once in the browser's memory and does not store it.
- **No guessed numbers.** Analytics uses only reported views; TikTok posts still show as "no reported count"
  because TikTok view counts are not collected yet (known gap P5).
- **No shadow styling.** The new styles use the existing palette, borders and colour-only states.

## Checks run

| Check | Result |
|---|---|
| `node --check` on the page script | Parses (0 errors) |
| `tests/test_dashboard.py` | **All Agent Control Center checks passed** (32 checks) |
| `tests/test_agent_tools.py` | All agent checks passed |
| `tests/test_approvals.py` | All approval checks passed |
| `tests/test_publishing.py` | All publishing checks passed |
| Browser check (throwaway copy on port 8767, empty data) | Page opened at `/app/agents`; all four tabs rendered; a token was created from the form; a real `system_status` call with that token appeared in Activity; Approve changed a request to approved with its note. The job behind the approval was made outside the running server's memory, so the card showed "clip changed"; that is a test-setup effect, not a page fault. |
| `tests/run.py` (full gate), run 1 | 87 suites, 1,876 checks, 101 unittest cases, 0 failures; exit 1 because `tests/test_upgrade.py` hit a transient `sqlite3.OperationalError: disk I/O error`. That suite passed when run alone. |
| `tests/run.py` (full gate), run 2 | 87 suites, 1,880 checks, 101 unittest cases, 0 failures; exit 1 because `tests/test_load_queue.py` failed the timing check "it sees the load end within seconds" (15.1 s, processor at 100 %, 1.4 GB free). That suite passed when run alone (1.4 s). |
| Machine notes | Both failing suites are timing or disk sensitive and unrelated to the Phase 8 files. They failed on different suites in each run and each passed alone on the same machine. |

## Limits, stated plainly

- **Approvals and analytics are on one page.** They live together under Agents because that is the Agent
  Control Center; no separate sidebar entries were added.
- **The Activity tab does not auto-refresh.** Use Refresh, or act on the page. An agent call now bumps the
  dashboard counter, so the rest of the app updates on its own.
- **No screenshot was saved.** The page was checked through the browser's page tree and script state.
