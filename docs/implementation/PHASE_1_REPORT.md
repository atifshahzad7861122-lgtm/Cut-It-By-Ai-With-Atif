# Phase 1 Report: Operational Foundation and Hermes Run Control

Date: 2026-12-16. Branch: `feat/phase1-correctness` (current branch; no commit was made). All work is uncommitted
on top of the existing dirty worktree.

## What was built

### 1. New `runs:write` scope

- `SCOPES` in `studio/agenttools.py` is now `("read", "jobs:write", "runs:write")`.
- A token may carry `read`, `jobs:write`, `runs:write`, or any valid combination. The owner creates tokens in the
  Agents page or with `python tools/agent_token.py new "Hermes" read jobs:write runs:write`.
- Existing tokens were **not** changed. A token with only `read` or `read jobs:write` is refused on run-control
  tools with `403` and the message that it needs `runs:write`. Hermes's current token keeps working for its old
  tools; the owner must make a new token with `runs:write` to use run controls.

### 2. Run-control tools (6 new; 28 total in bridge)

| Tool | Scope | What it does |
|---|---|---|
| `runs_list` / `peakcut_runs` | read | List in-app runs newest first with state, stage, gate and counts |
| `run_get` / `peakcut_run` | read | One run in full with saved steps, decisions and reasons |
| `run_start` / `peakcut_run_start` | runs:write | Start one in-app run for a connected account (video link, job id, existing video, ready clip or goal + campaign) |
| `run_pause` / `peakcut_run_pause` | runs:write | Pause a waiting or running run |
| `run_resume` / `peakcut_run_resume` | runs:write | Continue a paused run from its saved place |
| `run_stop` / `peakcut_run_stop` | runs:write | Stop a waiting, paused or running run |

`run_start` accepts an idempotency key and still requires the owner's start approval for every video. If there is
already an active run, it refuses with a plain message and gives the active run id.

### 3. Approve-start, approvals and policy remain owner-only

- No agent tool can approve a run start, approve or reject a clip, change an auto-approve policy, or delete data.
- The owner routes `POST /api/agent-loop/runs/{run_id}/approve-start`, `POST /api/agent-loop/runs/{run_id}/pause`,
  `POST /api/agent-loop/runs/{run_id}/resume` and the other `/api/agent-loop/*` routes stay owner-only. An agent
  token used outside `/api/agent/v1/` gets `403`.
- Tests check that an agent with `runs:write` cannot approve a start through the agent door or the owner route.

### 4. Pause and resume

- Implemented in `studio/agentloop.py` without a database migration. A paused run has `state = "paused"` and keeps
  `paused_from`, `paused_reason` and `pause_requested` in its target JSON; its completed checkpoints stay intact.
- A waiting run pauses at once. An idle running run pauses at once. A run with a stage active finishes that step,
  saves its checkpoint, then parks as `paused` at the next safe point.
- Resume restores the previous state and saved place. Resuming a run that is not paused is refused.
- A paused run still counts as the one active run per owner; a second run is refused until it is resumed or
  stopped. Clearing finished runs and pruning keep paused runs. A paused run can be stopped.
- Owner routes: `POST /api/agent-loop/runs/{run_id}/pause` and `POST /api/agent-loop/runs/{run_id}/resume`.
- Overview API and Agents page now report paused runs; the run card shows **Pause** for waiting/running runs and
  **Resume** for paused runs, plus **Stop**.
- Agent tools `run_pause` / `run_resume` use the same functions and permission checks.

### 5. Operational log

- New `studio/opslog.py` writes JSON lines to `<data folder>/logs/ops.jsonl`.
- Records run created, started, stage finished, start approved, paused, resumed, stopped, and refused agent calls
  (with agent id and reason).
- Drops secret-like field names (`token`, `secret`, `password`, `key`, `authorization`, `cookie`) and never
  receives a token value. Rotates at 1 MB to `ops.jsonl.1` (one old file kept).
- No external service is used.

## Files changed for Phase 1

| File | Change |
|---|---|
| `studio/opslog.py` | New safe JSON-lines operational log |
| `studio/agentloop.py` | `paused` state, `pause_run`, `resume_run`, pause handling in the loop and stop, opslog events |
| `studio/agenttools.py` | `runs:write` scope, 6 run tools, refusal logging |
| `studio/server.py` | Owner pause/resume routes, `runs_paused` in overview |
| `web/index.html` | Pause/Resume buttons and handlers, paused badge/attention/pill |
| `hermes/peakcut_mcp.py` | 6 new Hermes tools, token text mentions `runs:write` |
| `hermes/README.md` | Tool table and token command updated, owner-only note |
| `tools/agent_token.py` | Example command and explanation updated |
| `tests/test_agent_tools.py` | Scope, permission, refusal and owner-route checks |
| `tests/test_agentloop.py` | Pause/resume/stop, edge cases, start gate, agent-door, opslog and log-secret checks |
| `tests/test_dashboard.py` | Tool catalogue and permission checks |
| `studio/posting.py` | Fixed YouTube limit checks: a missing clip is fetched from Drive for the post's owner, not from the request context |
| `docs/implementation/*.md` | Architecture, status, limitations, this report |

## Review edge cases fixed after Phase 1

1. **YouTube limit tests failed before upload.** `_post` called `drive.ensure_local(ctx.uid(), ...)`, which raised
   "No signed-in user" when the post ran without a request context (the test calls `_post` directly). That error
   hid the YouTube daily-limit handling. It now uses the post's own owner (`p.get("user") or ctx.uid()`); real
   posts still run in the owner's context. All 6 checks in `test_yt_limits.py` now pass.
2. **Pause during a step that ends waiting for the owner.** The run used to park as `paused_from: running` and
   could re-run that stage after resume, writing a second awaiting step. It now parks as `paused_from: waiting` with
   the waiting reason, and resume puts it back to waiting without re-running the stage.
3. **Stop and pause at the same time.** `pause_run` now refuses with "That run is already stopping." when a stop
   is already requested, so a stop-requested run cannot become paused and get stuck outside the worker loop. The
   active-run check now runs for waiting runs too, so a waiting run that is being advanced is paused after its step.
4. **Long `more` list in `run_start`.** The generic 500-character argument limit cut a list of two long video links.
   `more` now keeps up to 1200 characters (two 500-character entries plus a line break).
5. **Agents page help text.** The permissions help now explains `runs:write` (it was blank), says no agent can
   approve a clip or a start, and the Pause toast says "Pausing after the current step." while a step is still
   running instead of claiming it is already paused.

Remaining small behaviour to know: a link in `more` must start with `http://` or `https://`, otherwise it is treated
as a video id; a link containing a comma is split by `more`. Neither blocks normal use.

## Verification results

### Full gate

Command: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`

| Run | Suites | Checks passed | Unittest cases | Failed suites |
|---|---|---|---|---|
| Baseline (before edits) | 89 | 2034 | 101 (0 failures, 0 errors, 0 skipped) | `queue under load`; `YouTube limits wait instead of failing; videos gone from YouTube stop showing as posted`; `a live recording carries on through an app restart` |
| Phase 1 first pass | 89 | 2086 | 101 (0 failures, 0 errors, 0 skipped) | `YouTube limits wait instead of failing; videos gone from YouTube stop showing as posted` |
| Phase 1 after review fixes | 89 | 2094 | 101 (0 failures, 0 errors, 0 skipped) | None (exit 0, "All tests passed.") |

- Delta from baseline: **+60 checks** (Phase 1 +52, review edge-case tests +8), same 89 suites and 101 unittest cases.
- All 89 suites pass, including `test_yt_limits.py` (6 checks), `queue under load` and the recorder restart checks.

### Targeted tests (all passed)

- `tests/test_agent_tools.py` - "All agent checks passed."
- `tests/test_agentloop.py` - "All in-app agent loop checks passed." (includes Phase 1 pause/resume/stop, edge-case, start-gate, agent-door and opslog checks)
- `tests/test_yt_limits.py` - "ALL PASS" (all 6 checks)
- `tests/test_dashboard.py` - "All Agent Control Center checks passed."
- `tests/test_approvals.py` - "All approval checks passed."
- `tests/test_publishing.py` - "All publishing checks passed."
- `tests/test_campaigns.py` (with `PEAKCUT_ACCOUNTS=1 PEAKCUT_PUBLIC_URL=https://clips.example.com`) - "ALL PASSED"
- `tests/test_drive.py` - "ALL PASSED"
- `tests/test_upgrade.py` - "ALL PASSED"
- `tests/test_load_queue.py "F:/Clip Pilot Ai"` - "ALL PASSED"

### Syntax checks

- `python -m py_compile` on the changed Python files: passed.
- `node --check` on the main script block of `web/index.html`: exit 0.

### Hermes bridge verification (isolated, no production data)

- Throwaway PeakCut server on port 8798 with a temporary data folder and a temporary token
  (`read jobs:write runs:write`). No production token or data was touched; the temporary folder and token were
  deleted after the check.
- Bridge function check: 9 checks passed, including 28 exposed tools, all 6 new run-control tools exposed,
  `peakcut_status` and `peakcut_runs` answer through the bridge, missing run gives `404`, starting without a
  connected account gives `400`, refused calls are in the operational log and no token is in the log.
- Hermes MCP discovery: `hermes mcp test peakcut` connected and reported **28 tools discovered**, including
  `peakcut_runs`, `peakcut_run`, `peakcut_run_start`, `peakcut_run_pause`, `peakcut_run_resume`,
  `peakcut_run_stop`.

## Security checks covered by tests

- `read` and `read jobs:write` tokens cannot start, pause, resume or stop runs and are told they need `runs:write`.
- `runs:write` token can use the 6 run tools.
- No tool lets an agent approve a start, approve a clip or change a policy.
- An agent token gets `403` on the owner's approve-start, pause, resume and stop routes.
- An agent-started run waits for the owner's start approval; the owner must approve each video.
- Operational log records refused calls but never contains the temporary agent token.
- Existing owner-only approval and publish gates are unchanged; approval tests still pass.

## What was not checked / limits

- **No live social publishing or connected account test.** No real account was used in Phase 1.
- **No live Google Drive OAuth or Whop/AI key test** in this workspace; code paths remain covered by existing tests
  and stand-ins only.
- **Hermes current installed token has no `runs:write`.** The owner must create a new token with `runs:write` and
  update `hermes/home/.env` to use run controls from Hermes. This was left unchanged on purpose.
- **New Pause/Resume buttons were not visually checked in a real browser** in this Phase 1 pass. The page script
  passes `node --check`, the static page checks pass, and the owner routes/API behavior are tested; the owner
  should open the Agents page and click Pause/Resume once to confirm the look.
- **Pause is safe-point pause:** a running step (render, upload, AI call) is not interrupted mid-step.
- **A link in `run_start`'s `more` field needs `http://` or `https://`.** Without it the value is treated as a
  video id, and a comma inside a link splits the list.
- **No scheduled daily report to Hermes** was added in Phase 1.

## Phase gate

Phase 1 is complete and ready for owner review. Phase 2 (Campaign Intelligence V2) has **not** been started.
It waits for the owner's approval of this report.
