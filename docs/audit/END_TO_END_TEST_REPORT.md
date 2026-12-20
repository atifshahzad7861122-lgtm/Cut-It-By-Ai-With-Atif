# End-to-End Test Report

Date: 2026-12-16. This report separates what was executed in this audit from what is verified only by existing
tests, and what could not be run safely or lacked environment.

## 1. Repository gate (executed before this audit)

Command: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`
Started 2026-12-16 00:13, finished 01:16.

Result: `Suites run: 88   (checks passed: 1993; unittest cases: 101, failures: 0, errors: 0, skipped: 0)`.
One check failed on that run: "queue under load" -> "it sees the load end within seconds" in
`tests/test_load_queue.py` (host CPU stayed 100% past 15 s at the start of the gate). The same suite run alone
passed all 16 checks (load ended in 1.4 s). That suite tests the host load monitor; it was not changed by the
agent-loop work. Gate exit code was therefore 1, and the rest of the gate was clean.

Agent-related suites passed in that gate (checks passed): agents/tool door 43, campaign intelligence 56, video
intelligence 68, production 54, approvals 46, publishing 57, agent control center dashboard 32, in-app agent loop
113, plus existing suites for campaigns, whop, earnings, rules, e2e (82 unittest cases), publishing queue,
schedule, youtube routes and limits. Full e2e suite: 82 tests OK.

## 2. Live checks executed in this audit

Environment: throwaway PeakCut server on `http://127.0.0.1:8788`, empty temp data folder, stand-in AI config
(no network AI), temp agent tokens; deleted after. Production `data/` was not written to.

| Check | Command / path | Observed result |
|---|---|---|
| Hermes MCP connection | `HERMES_HOME=hermes/home hermes/.venv/Scripts/hermes.exe mcp test peakcut` | Connected in 3972 ms; 22 tools discovered and listed |
| MCP bridge read tools | Hermes Python calls to `hermes/peakcut_mcp.py` | 11 read calls succeeded; 11 rows written to `agent_calls`; token `last_used` set |
| Agent door refusal | `peakcut_posts_schedule` with unknown ids | HTTP 404 "Nothing with that id was found."; recorded ok=0 |
| Scope enforcement | Read-only token calls `peakcut_start_clip`, `peakcut_cancel_job` | HTTP 403 "This token may not use job_start. It needs the permission jobs:write." |
| Real campaign listing and scoring | `peakcut_campaigns_evaluate(limit=4)` | count 4, no problem; top "Fundingpips Clipping" score 76.0 (parts 32/25/10/9), unknown: rules not read |
| Real campaign deep read | `peakcut_campaigns_evaluate(campaign_id=..., deep=True)` | score 84.0 (parts 32/25/14/13), brief 260 chars, payouts $4/1k Instagram/TikTok/YouTube min $8 max $100, budget left $1684.07, 2663 creators, 4 rules / 0 requirements / 2 reference files |
| Campaign strategy | `peakcut_campaigns_strategy(top=3)` | 3 picks with next step and unknowns |
| Analytics / earnings / queue / approvals / plan / review tools | bridge calls | Real structures returned on empty data (zeros, no invented numbers) |
| Production state | sqlite read of `data/peakcut.db`, listing `data/users/u_local` | 1 user, 1 active Hermes token (5 revoked), 0 calls, 0 records, no connected social accounts |

## 3. End-to-end scenario trace (Fundingpips Clipping + synthetic source)

| Step | Executed live? | Verified by tests? | Result |
|---|---|---|---|
| Campaign discovery | Yes | yes | Real campaign list returned |
| Details retrieval | Yes | yes | Public brief, payouts, counts |
| Rules extraction | Yes (limits) | yes | Only public info; rule text/files unavailable |
| Evaluation | Yes | yes | 76 list / 84 deep with parts and unknowns |
| Selection | No (owner action) | yes | `for_creator`/My campaigns path tested with stand-ins |
| Source discovery | No | n/a | Not automatic; requires a link |
| Metadata retrieval | No | yes (GATE) | yt-dlp probe tested |
| Video analysis | No live (no AI key/remote media) | yes (GATE e2e + caption suites) | Existing pipeline verified with synthetic media |
| Moment selection | No | yes | AI/curation logic tested |
| Clip production | No live | yes (GATE render/e2e) | Existing ffmpeg engine verified |
| Branding | No | partial | Clip overlay/logo/tags only |
| Quality control | No live | yes | clipcheck + review tested |
| Publishing preparation | No | yes | Approval snapshot and queue tested |
| Publishing simulation | No real publish | yes (fake HTTP tests) | No account connected; rule forbids real publish |
| Analytics record | Yes on empty data | yes | Real empty analytics structure |
| Earnings record | Yes on empty data | yes | Real empty four-number structure |
| Hermes report | Yes on throwaway server | - | Tools returned results over MCP |

Why the live media run was not executed: the real data folder has no configured PeakCut AI key (Hermes status
on Dec 14 showed AI ready false, usage table 0), no connected accounts, and rule "do not publish to real accounts /
use synthetic media for external actions". The existing pipeline behaviour is therefore evidenced by the passing
suites, not by a new live run.

## 4. What could not be checked

- Real uploads to YouTube, Instagram, TikTok (no connected accounts; prohibited in this audit). Code is present
  and unit-tested with fake HTTP; status: BLOCKED / OWNER ACTION.
- Real Whop live API (no `WHOP_API_KEY`). Demo entries are marked demo and excluded.
- Actual Content Rewards joined-only rules, PDFs and reference files (require a joined account; not exposed
  publicly).
- Hermes model chat turn in this audit (would use the Gemini key/quota). Hermes model setup was verified from
  config and prior session records; the bridge and MCP registration were tested without a model.
- Production `agent_calls` after Hermes call: 0 rows; the active token has no recorded use yet.
- TikTok view collection: code does not fetch TikTok views, so nothing to test.

## 5. Files inspected for this report

`studio/campaigns.py`, `campaign_intel.py`, `whop.py`, `creators.py`, `production.py`, `video_intel.py`,
`clipcheck.py`, `quality.py`, `approvals.py`, `posting.py`, `accounts.py`, `analytics.py`, `earnings.py`,
`agenttools.py`, `agentloop.py`, `jobs.py` (key parts), `brain.py` (key parts), `render.py` (function map),
`subtitles.py`, `brands.py`, `profiles.py`, `discover.py`, `db.py`, `server.py` (routes), `web/index.html` (loop
and agent UI), `hermes/peakcut_mcp.py`, `hermes/README.md`, `hermes/home/config.yaml` (secrets redacted),
`hermes/home/state.db` (read-only), logs, and test files for the agent features.
