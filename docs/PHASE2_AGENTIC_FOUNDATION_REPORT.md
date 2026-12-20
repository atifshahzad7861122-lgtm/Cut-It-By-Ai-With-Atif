# Phase 2: Agentic Foundation — implementation report

Date: 2026-12-14. Scope: the controlled door an agent uses to reach PeakCut. Nothing in Phase 3 or later
(campaign agents, video intelligence, LangGraph) is built yet.

## What exists now

An outside program (Hermes, a script, a future LangGraph worker) can reach PeakCut in exactly one way: a
**token** and a **fixed list of tools**. It cannot use the owner's sign-in, read a saved account token,
delete a video, publish a clip or change a setting.

| Piece | File | What it does |
|---|---|---|
| Token store and tool list | `studio/agenttools.py` | Makes, lists and turns off tokens; checks a token and its permissions; runs a tool; records the call; answers a repeated idempotency key from the record |
| Database tables | `studio/db.py` (`agent_tokens`, `agent_calls`) | One row per token (only a fingerprint and the last four characters are kept), one row per call |
| The door | `studio/server.py` | `GET /api/agent/v1/tools`, `POST /api/agent/v1/call`, `GET /api/agent/v1/runs`; the gate accepts a token only on those three addresses |
| Owner control | `studio/server.py`, `tools/agent_token.py` | `GET/POST /api/agents/tokens`, `DELETE /api/agents/tokens/{id}`, and the same three actions from the command line |
| Hermes bridge | `hermes/peakcut_mcp.py` | The nine MCP tools Hermes sees; each one is a call through the door |

## The tools an agent may use

| Tool | Permission | Changes something |
|---|---|---|
| `system_status` | read | no |
| `jobs_list` | read | no |
| `job_get` | read | no |
| `campaigns_list` | read | no |
| `live_streams` | read | no |
| `earnings_summary` | read | no |
| `job_start` | jobs:write | yes |
| `job_cancel` | jobs:write | yes |
| `job_retry` | jobs:write | yes |

Every tool calls PeakCut's own route function, so an agent gets the same checks, the same limits and the same
plain-worded messages as the dashboard: no AI key means no video, also for an agent.

Nothing on the list deletes, publishes, edits settings or exposes an account. Those routes exist for people,
not for agents, and there is no way to reach them with a token.

## How a call works

1. The gate sees a request to `/api/agent/v1/...` and reads the `X-Agent-Token` header.
2. `agenttools.identify` finds a working token (not revoked) and returns the account it belongs to and its
   permissions. A missing, wrong or revoked token is `401`.
3. The tool must exist, and the token must carry its permission, or the answer is `404` / `403`.
4. Arguments are checked: only the names the tool declares, as text, with the required ones present.
5. A rate limit of 240 calls a minute per token protects the queue.
6. The tool runs for the token's own account (`ctx.as_user`), so one account's videos stay out of another's.
7. The call is written down: tool, arguments, whether it worked, the error, the time it took, and the answer.
8. With an `idempotency_key`, a second call with the same key is answered from the record and the work is not
   done twice. A recorded failure is replayed as a failure with the same words, so a retry cannot quietly
   duplicate a video.

## Evidence

`tests/test_agent_tools.py` (45 checks, added to `tests/run.py`) covers: no token, a made-up token, a revoked
token, an agent header outside the door, token creation and listing (the token is never shown twice), refused
permissions, all argument errors, unknown tools, a real read call, a write tool refused for a read-only token,
one call per idempotency key, the record of calls, no token in the record, and the owner's view of the log.

`tests/test_local.py` and `tests/test_token_crypto.py` still pass, so the gate's old rule holds: an agent
header anywhere outside `/api/agent/v1/` is still refused.

The Hermes bridge was run against a live PeakCut and returned real data:

```
python -c "import sys; sys.path.insert(0,'hermes'); import peakcut_mcp as b; print(b.peakcut_status())"
{'disk_full': False, 'no_ffmpeg': False, 'ai': {...}, 'jobs': {'total': 0, ...}, ...}
```

PeakCut recorded those calls itself (`GET /api/agent/v1/runs`):

```
system_status, jobs_list, earnings_summary — all ok, 0–1 ms
```

## Limits, said plainly

- **LangGraph is not installed.** Workflow state, checkpoints and retries belong to it; Phase 2 built the door
  and the durable record of calls, not the graph.
- **Publishing and deleting are not reachable by an agent.** That is on purpose: Phase 6 and 7 add approvals
  before those exist.
- **One process.** The idempotency lock is a lock inside one process. PeakCut runs as one process, so this is
  enough today; a second worker would need the database-level unique index instead.
- **No screen for tokens yet.** They are made with `python tools/agent_token.py` or the API. A page in the
  dashboard belongs with the Agent Control Center in a later phase.
- **No agent-to-agent messages.** Each call is one request; there are no long-running agent jobs.

## Next phase

Phase 3 (Campaign Intelligence): a campaign table with source, verification and last-checked date; an
opportunity score that uses payout, eligibility, effort and uncertainty; and tools `campaigns_evaluate` and
`campaigns_strategy` on the same door.
