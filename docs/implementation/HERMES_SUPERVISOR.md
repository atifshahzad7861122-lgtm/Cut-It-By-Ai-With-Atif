# Hermes supervisor: verified gaps, protocol and runbook

Date: 2026-12-22. Branch `feat/phase1-correctness`. This document records what exists in the repository now, what
was added for the Hermes supervisor role, and what remains an owner action or blocker. It does not claim a live
publish, a real account connection, a paid API call or an always-on Hermes runtime.

## 1. Verified gap report

Checked against the code, tests and the installed Hermes 0.15.2 in `hermes/.venv`.

| Capability | Status before this change | Evidence |
|---|---|---|
| PeakCut agent door with token scopes, audit call log and idempotency | Present | `studio/agenttools.py`, `tests/test_agent_tools.py` |
| Durable in-app runs with checkpoints, pause/resume/stop and start gate | Present | `studio/agentloop.py`, `tests/test_agentloop.py` |
| Versioned campaign rules, approval binding, fail-closed publish mode and unknown-outcome stop | Present | `studio/campaign_rules.py`, `studio/approvals.py`, `studio/posting.py`, `tests/test_phase1.py`, `tests/test_production_hardening.py` |
| Campaign discovery, strategy, sources, video/clip review, branding, analytics, learning, revenue, operations and reports | Present | `studio/campaign_intel.py`, `studio/source_discovery.py`, `studio/production.py`, `studio/operations.py`, Phases 1-6 reports |
| Hermes MCP bridge with read and write tools through the agent door | Present (41 tools before this change) | `hermes/peakcut_mcp.py`, `tests/test_phase56.py` |
| Read-only complete campaign rules and version for Hermes | Missing | No agent tool returned `campaign_rules.summary`; only plan/review summaries existed |
| Connected-account list with platform and connection status for Hermes | Partial | Available inside `autonomy_status`/`operations_plan`, no direct read tool |
| Machine-readable Hermes decision record (`run_id`, decision, evidence, rule version, accounts, planned actions, blockers, actor) | Missing | Run steps and agent call log existed, but no planner-decision record with this shape |
| Supervisor preflight | Partial | Checks were spread across `system_status`, `operations` and `autonomy_status` |
| Scheduled Hermes trigger | Not running | `hermes cron list`: no scheduled jobs. `hermes cron status`: gateway is not running, so cron jobs will not fire |
| Local scheduled patrol and alerts | Present (off by default) | `PEAKCUT_PATROL_EVERY`, `studio/operations.py` |
| Live social, OAuth and Drive actions | Not tested (by design) | No owner account or live post was used |

## 2. Architecture decision

- **Hermes = planner/supervisor.** It reads evidence, chooses a campaign/action, records a decision and starts or
  controls one PeakCut run.
- **PeakCut = executor and policy authority.** The existing in-app agent run engine (`agentloop`) is the one
  canonical durable workflow. Its run id, saved steps, approvals, queue, publish checks and reports stay the
  source of truth. No second parallel state model was added.
- **Trigger path chosen:** Hermes Gateway + one Hermes cron job running `hermes/supervisor_prompt.md` with the
  PeakCut MCP toolset enabled. This uses the installed Hermes scheduler and avoids a second orchestrator.
  Hermes API Server Runs and MCP events are not used for this path because the local gateway is not running
  and MCP events are experimental. Polling is bounded: the cron fires a fresh session, then PeakCut's own
  background workers and stored run steps do the long work. Hermes reads status between cycles, not in a tight
  loop.
- **Blocker:** Hermes Gateway is not running on this machine. The cron job will not fire until the owner starts
  or installs the gateway. This work therefore does not claim always-on supervision. A local PeakCut patrol can
  run without Hermes only when the owner sets `PEAKCUT_PATROL_EVERY`.

## 3. What was added

| Area | Change |
|---|---|
| `studio/supervisor.py` | New: read-only `preflight`, durable `record_decision`, `decisions` listing |
| `studio/db.py` | New table `supervisor_decisions` (audit only, no gate changes) |
| `studio/migrations.py` | Additive migration `0006_supervisor_decisions` with a down step |
| `studio/agenttools.py` | New read tools `accounts_list`, `campaign_rules_get`, `supervisor_preflight`, `supervisor_decisions`; new `supervisor:write` tool `supervisor_decision_record` |
| `studio/server.py` | Owner-only read routes `GET /api/supervisor/preflight` and `GET /api/supervisor/decisions`; agent tokens are refused there |
| `hermes/peakcut_mcp.py` | New bridge tools `peakcut_accounts`, `peakcut_campaign_rules`, `peakcut_supervisor_preflight`, `peakcut_supervisor_decisions`, `peakcut_supervisor_record_decision` |
| `hermes/supervisor_prompt.md` | Self-contained cron prompt for one bounded supervision cycle |
| `tests/test_supervisor.py` | New suite registered in `tests/run.py`; prompt-injection text is kept as data, scope and route refusals are checked |
| `tests/test_phase1.py` | Migration expectations include `0006_supervisor_decisions` |

A recorded decision is never permission. It approves nothing, starts nothing, changes no policy or gate and
cannot bypass the owner start gate, approval binding, rule version check, account limits or publish mode.

## 4. MCP tool inventory (46 tools)

All tools call `POST /api/agent/v1/call`. Read tools need `read`; write tools need `jobs:write`, `runs:write`
or `supervisor:write` as shown. PeakCut enforces policy gates on every write.

| Tool | Class | Scope | Side effect | Gate |
|---|---|---|---|---|
| `peakcut_status` | read | `read` | none | none |
| `peakcut_jobs`, `peakcut_job` | read | `read` | none | none |
| `peakcut_start_clip` | write | `jobs:write` | creates a clip job | AI key, queue, duplicate URL check, idempotency key |
| `peakcut_cancel_job`, `peakcut_retry_job` | write | `jobs:write` | changes a job | job state checks |
| `peakcut_runs`, `peakcut_run` | read | `read` | none | none |
| `peakcut_run_start` | write | `runs:write` | creates one in-app run | one active run, owner start gate, policy |
| `peakcut_run_pause`, `peakcut_run_resume`, `peakcut_run_stop` | write | `runs:write` | controls a run | saved run state |
| `peakcut_campaigns`, `peakcut_campaigns_evaluate`, `peakcut_campaigns_strategy`, `peakcut_campaigns_changes` | read | `read` | none (deep evaluate reads public pages) | none |
| `peakcut_campaign_rules` (new) | read | `read` | none | unknown rules stay unknown |
| `peakcut_sources_discover` | read | `read` | none | rights guard and duplicate check |
| `peakcut_videos_evaluate`, `peakcut_clips_strategy` | read | `read` | none | none |
| `peakcut_production_plan`, `peakcut_production_review` | read | `read` | none | rules and QA checks |
| `peakcut_production_start` | write | `jobs:write` | creates a job with campaign rules | AI key, duplicate check |
| `peakcut_branding_profile`, `peakcut_branding_check` | read | `read` | none | none |
| `peakcut_approvals_request` | write | `jobs:write` | asks the owner to approve a clip | snapshot/artifact/rules binding; cannot approve |
| `peakcut_approvals`, `peakcut_approval_check` | read | `read` | none | re-checks binding |
| `peakcut_posts_schedule` | write | `jobs:write` | queues an approved clip | approval, rules, account limits; upload checks again |
| `peakcut_posts_queue` | read | `read` | none | none |
| `peakcut_analytics`, `peakcut_publish_intel`, `peakcut_learning`, `peakcut_learning_history` | read | `read` | none | reported facts only |
| `peakcut_live_streams` | read | `read` | none | none |
| `peakcut_earnings`, `peakcut_revenue` | read | `read` | none | estimated/confirmed/paid kept apart |
| `peakcut_operations`, `peakcut_operations_plan`, `peakcut_autonomy_status`, `peakcut_autonomy_runs`, `peakcut_autonomy_report` | read | `read` | none | none |
| `peakcut_accounts` (new) | read | `read` | none | owner-connected accounts only |
| `peakcut_supervisor_preflight` (new) | read | `read` | none | reports blockers/warnings; changes nothing |
| `peakcut_supervisor_decisions` (new) | read | `read` | none | owner audit list |
| `peakcut_supervisor_record_decision` (new) | write | `supervisor:write` | saves an audit decision | validated decision enum; approves/executes nothing |

Not exposed to Hermes or agent tokens (owner only): approvals answers, start-gate approval, policy or learning
changes, rules file upload, revenue import, patrol/report sending, token management, account/token secrets,
settings and deleting. Unknown publish outcomes are shown to Hermes as owner actions; reconciliation stays a
manual owner check and is never retried automatically.

## 5. Hermes setup and runbook

Installed runtime verified on this machine:

- Hermes Agent v0.15.2 in `hermes/.venv` (Python 3.14); `HERMES_HOME=hermes\home`.
- `hermes/home/config.yaml` has the `peakcut` MCP server and a model provider. Secrets stay in
  `hermes/home/.env` or `hermes/home/agent_token` and are not in git.
- Current config has no `trust` set and no `tools: exclude` list. Do not assume unattended MCP calls are
  approved or that `trust: full` is safe. Before enabling cron, verify a manual chat call and set
  `trust: full` only for this audited `peakcut` server with a narrow tool list if Hermes requires it for
  unattended runs. Keep Hermes global `approvals.mode: off`, `--yolo` and `/yolo` off. PeakCut still enforces
  token scopes and all gates on every call.

### Token

Use one token for Hermes with `read jobs:write runs:write supervisor:write` (or `read` only for a read-only
observer). Existing tokens keep working for their old tools; make a new token to save decisions:

```bat
python tools\agent_token.py new "Hermes" read jobs:write runs:write supervisor:write
```

Put the one-time value in `hermes/home/agent_token` (the existing config points at that file). Never commit it.

### MCP config

Keep the existing `mcp_servers.peakcut` block (`hermes/peakcut_mcp.py`, `PEAKCUT_URL`, token file). To remove
write tools from a read-only observer, add `tools: exclude:` with the write tool names. To let cron load only
what it needs, set the cron job's `enabled_toolsets` to the PeakCut MCP toolset (installed Hermes uses
`mcp-<server>`, so check the exact name with `hermes tools`; the cron CLI in 0.15.2 does not expose this flag,
so use Hermes chat `/cron` or the job editor). Keep other toolsets off for the supervisor job.

### Trigger (after the owner starts the gateway)

1. Start PeakCut: `python -m studio.server`.
2. Test the connection: set `HERMES_HOME` to `hermes\home`, run `hermes mcp test peakcut`.
3. Test one manual Hermes chat with the supervisor prompt and confirm it calls `peakcut_supervisor_preflight`
   and records a decision, without starting anything live.
4. Start Hermes Gateway (`hermes gateway` or install it as the user service as printed by
   `hermes cron status`). Current status here: **not running**.
5. Create the daily job with the text of `hermes/supervisor_prompt.md`:

```bat
hermes cron create "0 9 * * *" --name "PeakCut daily supervisor" --deliver local --workdir "F:\Clip Pilot Ai" "<paste prompt>"
```

6. Check `hermes cron list` and `hermes cron status`. Use `hermes cron pause <id>` / `resume <id>` / `run <id>`
   for owner control. Pause PeakCut posting separately in Settings; the preflight reports posting paused as a
   blocker. Keep `PEAKCUT_PUBLISH_MODE=blocked` until the owner completes staging checks.

### Health checks, recovery and backup

- Read PeakCut `GET /api/supervisor/preflight` and `GET /api/supervisor/decisions`, and the owner Agents page
  call log `GET /api/agents/runs`.
- PeakCut run state and decisions are in the database; back up and restore with the existing
  `python -m studio.backup` path. Hermes memory or cron notes are not authoritative.
- On gateway restart, PeakCut keeps run checkpoints and idempotency records. On worker restart, interrupted
  uploads stay in the manual-check state. Never re-run a write without an idempotency key after a timeout.
- If the database, disk, ffmpeg, account or rule preflight fails, the supervisor cycle stops with a recorded
  blocker and an owner report.

## 6. Reporting and learning

- Daily Excel/Drive report uses the existing PeakCut report pipeline; a sample with fake data is at
  `docs/implementation/sample-daily-report.xlsx`. Counts come from database and verified platform results, not
  from Hermes narrative. Unsupported metrics stay blank.
- Revenue keeps estimated, confirmed and paid separate. TikTok analytics stays not available until the
  integration provides it.
- Learning recommendations are saved in `learning_history` with evidence and sample size. Hermes may read them
  and propose changes, but cannot apply, roll back or change policy, permissions or tool scopes.

## 7. Verification and remaining steps

Automated checks for this change:

- `py_compile` on changed Python files: passed.
- `tests/test_supervisor.py` (new): 20 checks passed, exit 0.
- `tests/test_phase1.py` (migration up/down/up includes `0006`): exit 0.
- `tests/test_agent_tools.py`, `tests/test_dashboard.py`, `tests/test_agentloop.py`: exit 0.
- Full gate `python tests/run.py` on a clean checkout of this commit: result in the final task report.

Not verified live (owner or staging only):

- Hermes Gateway running and a real cron firing a model-backed session.
- Real OAuth account connection, private/live publish, Drive write or paid API call.
- Exact next step for staging approval: owner starts PeakCut with `PEAKCUT_PUBLISH_MODE=blocked` and
  `PEAKCUT_TEST_MODE=1`, starts Hermes Gateway, runs the supervisor prompt manually in chat, then enables the
  cron job and watches one cycle read-only before allowing a single private test post.
