# Hermes Integration Audit

Date: 2026-12-16. No secrets are shown in this report.

## What is installed

| Item | Seen |
|---|---|
| Hermes program | `hermes/.venv/Scripts/hermes.exe`, package `hermes-agent 0.15.2` |
| MCP library | `mcp 1.26.0` (the version Hermes pins; `mcp-types 2.3.0` also present) |
| Hermes home | `hermes/home/` (separate from PeakCut; not in git) |
| Bridge file | `hermes/peakcut_mcp.py` (22 tools) |
| Start helper | `hermes/start_hermes.cmd` (sets `HERMES_HOME=hermes\home`) |
| Config | `hermes/home/config.yaml`: server `peakcut`, enabled, timeout 120, command `F:\Clip Pilot Ai\hermes\.venv\Scripts\python.exe`, args `F:\Clip Pilot Ai\hermes\peakcut_mcp.py`, env `PEAKCUT_URL=http://127.0.0.1:8765` and `PEAKCUT_AGENT_TOKEN` (value redacted) |
| Model | `gemini-3.5-flash-lite`, provider `gemini`; key in `hermes/home/.env` (redacted) |
| Hermes state | `hermes/home/state.db`: 8 sessions, 78 messages |
| Hermes logs | `hermes/home/logs/agent.log`, `errors.log`, `mcp-stderr.log` |
| PeakCut side | Agent door `studio/agenttools.py` route `POST /api/agent/v1/call`; tokens in `agent_tokens`; call log in `agent_calls` |

## Connection tests made in this audit

1. `HERMES_HOME=hermes/home hermes/.venv/Scripts/hermes.exe mcp test peakcut`
   -> `Connected (3972ms)`, `Tools discovered: 22`. All 22 `peakcut_*` tools were listed.
2. Throwaway PeakCut server on `http://127.0.0.1:8788` with an empty temp data folder and a temp data token
   (deleted after the test). Hermes's own Python ran the real bridge file with `PEAKCUT_URL` and
   `PEAKCUT_AGENT_TOKEN_FILE`:
   - Calls that succeeded (HTTP 200 through the agent door): `peakcut_status`, `peakcut_jobs`,
     `peakcut_videos_evaluate`, `peakcut_clips_strategy`, `peakcut_production_plan`, `peakcut_approvals`,
     `peakcut_posts_queue`, `peakcut_analytics`, `peakcut_earnings`, `peakcut_approval_check` (returned
     `can_publish: false`, "No approval was asked for this clip."), and `peakcut_campaigns_evaluate` /
     `peakcut_campaigns_strategy` / `peakcut_campaigns`.
   - Real campaign data came back: 4 campaigns scored; deep read of "Fundingpips Clipping" score 84.0 with
     payouts and counts.
   - `peakcut_posts_schedule` with a missing id was refused cleanly: HTTP 404 "Nothing with that id was found."
   - A second token with only `read` was refused for `peakcut_start_clip` and `peakcut_cancel_job`:
     HTTP 403 "This token may not use job_start. It needs the permission jobs:write."
   - The call log table recorded every call (tool, ok/error, milliseconds) and both tokens got `last_used`.
     No token appeared in any call-log answer.

## Production history (real data, not the throwaway server)

- `hermes/home/logs/agent.log`, Dec 14 17:43: an older bridge registered 13 tools (the current file has 22).
- Dec 13 23:00: three failed initial MCP connections in `errors.log` ("unhandled errors in a TaskGroup"), later
  resolved (the README notes `mcp` 1.26.0 pin; `mcp-stderr.log` shows successful starts on Dec 14-15).
- `hermes/home/state.db`: on Dec 14 17:43:24 a call failed with "No agent token is set." On Dec 14 17:44:57
  `mcp_peakcut_peakcut_status` returned a real PeakCut status payload (0 jobs, AI not ready) and Hermes answered
  in one line. On Dec 15 10:46 `mcp-stderr.log` shows only a `ListToolsRequest`, no tool call.
- Current production DB `data/peakcut.db`: 6 agent tokens for the owner; 5 revoked; 1 active (`Hermes`,
  `read,jobs:write`); **`agent_calls` = 0 and the active token `last_used` is NULL**. So the one successful call in
  Hermes history is not recorded in the current `agent_calls` table (it most likely ran against a different data
  folder before the token rotation; the record cannot be reconciled from the current DB).
- At audit time no PeakCut server listens on port 8765 and no Hermes process is running. Hermes tools will answer
  in plain words that PeakCut is not answering until PeakCut is started.

Conclusion: the installation and connection path works and was demonstrated live against a throwaway server.
A production call with the current active token has not yet been recorded.

## Tool list (22 tools in `hermes/peakcut_mcp.py`)

Read tools: `peakcut_status`, `peakcut_jobs`, `peakcut_job`, `peakcut_campaigns`, `peakcut_campaigns_evaluate`,
`peakcut_campaigns_strategy`, `peakcut_videos_evaluate`, `peakcut_clips_strategy`, `peakcut_production_plan`,
`peakcut_production_review`, `peakcut_approvals`, `peakcut_approval_check`, `peakcut_posts_queue`,
`peakcut_analytics`, `peakcut_live_streams`, `peakcut_earnings`.
Write tools (`jobs:write`): `peakcut_start_clip`, `peakcut_cancel_job`, `peakcut_retry_job`,
`peakcut_production_start`, `peakcut_approvals_request`, `peakcut_posts_schedule` (with optional
`idempotency_key`).
Every tool is one call to `POST /api/agent/v1/call`; the tool name maps 1:1 to `agenttools.TOOLS`.

## Permissions and safety

- Identity is the agent token; scopes are `read` or `read,jobs:write`. Unknown tools are refused 404, wrong scope
  403, bad arguments 400.
- The door cannot approve or reject approvals, delete jobs/clips/accounts, change settings, read saved sign-ins or
  account tokens. Owner-only routes are not under `/api/agent/v1/`.
- Publishing re-checks `approvals.can_publish` inside `posting._post` right before upload; an agent cannot bypass
  the owner's approval.
- Every call is logged (`agent_calls`: tool, args, ok, error, ms, result cut at 20,000 chars). Rate limit 240
  calls per 60 seconds per token. Idempotency key makes a repeated write call replay its stored answer.
- `hermes/home/` holds Hermes secrets and is not in git. `PEAKCUT_AGENT_TOKEN` was passed in `config.yaml` env in
  this install; README recommends `PEAKCUT_AGENT_TOKEN_FILE`; the bridge supports both. Never commit `hermes/home`.

## What Hermes can and cannot do today

Can:
- Inspect PeakCut health, jobs, one job, live streamers.
- Discover and score campaigns, get a campaign strategy, evaluate videos, get a clip shortlist, get a production
  plan and review.
- Start a video for a streamer/campaign, start a plain clip job, cancel, retry (with idempotency keys).
- Request owner approval for a clip, read approvals, check publish eligibility, schedule an approved clip in the
  queue, read the queue, analytics, earnings.
- Keep chat sessions and natural-language instructions; its own model provider is Gemini.

Cannot (no tool or no feature):
- Start, monitor, stop, resume or clear the in-app agent-loop runs (`/api/agent-loop/*` has no MCP tool). Thus it
  cannot trigger the built-in start gate/policy pipeline as a run; it can only do individual calls.
- Start or monitor a LangGraph workflow (LangGraph does not exist).
- Run safe retries of a failed workflow as a unit; it can retry an individual job (`peakcut_retry_job`).
- Edit campaign rules, connected accounts, branding or warm-up settings.
- Receive a scheduled daily summary on its own (Hermes can compose one when asked; PeakCut's alert digest is
  separate and sends to configured webhooks, not to Hermes).
- Coordinate multiple workflows concurrently.
- Preserve business state across sessions by itself; business state lives in PeakCut, chat context in
  `hermes/home/state.db`.

## Responsibilities: Hermes vs LangGraph vs FastAPI

| Layer | Responsibility today |
|---|---|
| Hermes | Personal operations supervisor in chat: understand a natural-language request, pick PeakCut tools, read results, start allowed operations, ask for approvals, report. Holds no business records and cannot approve its own requests. |
| LangGraph | Intended for workflow execution, state, checkpoints, routing and recovery. **Not implemented.** The custom `studio/agentloop.py` covers a fixed pipeline with DB checkpoints, owner start gate, retries for temporary failures, policy auto-approve and resume after approval, but it is not LangGraph and has no graph routing. |
| FastAPI app | Executes all real operations: media pipeline, storage, approvals, posting, analytics, earnings, dashboard routes and the agent door. |
