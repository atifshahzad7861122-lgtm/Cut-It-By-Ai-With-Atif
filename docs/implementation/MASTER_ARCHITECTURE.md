# Master Architecture

Date: 2026-12-19. Personal-use Agentic Clipping Operations System. This document describes the code that exists
now. Planned phases are marked as planned, not as built.

## Current shape

PeakCut is one FastAPI application (`studio/server.py`) with one HTML/CSS/JS app (`web/index.html`), background
workers in Python, and local media tools. It is not split into microservices. Hermes is a separate local
supervisor that talks to PeakCut through a narrow MCP bridge.

| Layer | Responsibility | Main files |
|---|---|---|
| Web app | Owner dashboard, approvals, queue, Agents page, settings | `web/index.html`, `studio/server.py` |
| Agent door | Agent tokens, permissions, call log, idempotency, rate limit | `studio/agenttools.py`, routes under `/api/agent/v1/` |
| Workflow engine | In-app runs: check, choose, make, selfcheck, approve, schedule, review; checkpoints; pause/resume/stop; start gate | `studio/agentloop.py`, tables `agent_runs`, `agent_steps`, `agent_policies` |
| Campaign intelligence | Content Rewards public list/detail, scoring and strategy, public brief tags, budget/competition health, warnings, saved records with change log and change feed | `studio/campaigns.py`, `studio/campaign_intel.py`, `studio/whop.py` |
| Source discovery | Candidate source links and channels from public briefs, existing videos and saved streamers; canonical link types, rights guard, duplicate check; read only | `studio/source_discovery.py` |
| Branding | Saved profiles per default/campaign/streamer/account; identity text, voice notes, style, colours and brand hashtags; text ideas and checklist; clip consistency checks; read-only agent tool | `studio/branding.py`, `studio/templates.py` |
| Video and production intelligence | Video/clip evaluation, campaign rules, production plan and review, branding-aware plan warnings and review problems | `studio/video_intel.py`, `studio/production.py`, `studio/clipcheck.py` |
| Media pipeline | Download, speech model, transcription, rendering, upload | `studio/media.py`, `studio/transcribe.py`, `studio/render.py`, `studio/jobs.py`, `studio/live.py` |
| Approvals | Snapshot hash, owner-only approve/reject/withdraw, auto policy rows | `studio/approvals.py` |
| Publishing | Post queue, spacing, daily cap, approval re-check before upload, views polling | `studio/posting.py`, `studio/accounts.py`, `studio/analytics.py`, `studio/earnings.py` |
| Publishing intelligence and learning | Account and queue health, blocked post reasons, best local times with sample sizes, read-only preflight, saved local learning profile | `studio/publish_intel.py`, `studio/learning.py` |
| Revenue and operations | Per-campaign estimated/confirmed/paid money, evidence-gated statement import, next actions, safe read-only plan per account, local patrol report | `studio/revenue.py`, `studio/operations.py` |
| Storage | Local data folder, Google Drive sync, daily Excel report | `studio/storage.py`, `studio/drive.py`, `studio/xlsx.py` |
| Operations log | JSON-lines run lifecycle and refused-call log, no secrets | `studio/opslog.py` |
| Hermes bridge | MCP stdio server mapping Hermes tools to `/api/agent/v1/call` | `hermes/peakcut_mcp.py` |
| Persistence | SQLAlchemy Core; SQLite locally, PostgreSQL in deployment | `studio/db.py`, `docker-compose.yml` |

## Safety boundaries

- **Owner-only routes:** `/api/agent-loop/*` (policy, start-gate approval, stop, pause, resume), approvals
  decisions, settings, branding profile saves, learning refresh (`POST /api/learning/refresh`), revenue import
  (`POST /api/revenue/import`), patrol (`POST /api/operations/patrol`) and agent token management. An agent token
  gets `403` outside `/api/agent/v1/`. Branding, publishing intelligence, learning, revenue and operations are
  read-only on the agent door; no tool can create or change an account, import money or run a patrol.
- **Agent permissions:** `read`, `jobs:write`, `runs:write`. A token gets only what the owner gave it.
- **Publish gate:** `posting._post` checks `approvals.can_publish` immediately before upload. A changed clip
  loses its approval because the snapshot hash no longer matches.
- **Start gate:** every video in an in-app run waits for the owner's `approve-start`. No policy or agent token
  can approve a start. Auto-approve of clips also requires the owner's start approval.
- **No secrets in logs:** agent tokens are stored hashed; the call log keeps arguments and results without tokens;
  `opslog.py` drops secret-like field names and never receives token values.

## In-app workflow engine (current orchestrator)

`agentloop.py` is the workflow engine. A run moves through seven fixed stages and saves one checkpoint row per
stage attempt:

`check -> choose -> make -> selfcheck -> approve -> schedule -> review`

- One active run per owner (running, waiting or paused).
- A run can work on up to three videos, one after another; each video resets the start gate.
- Temporary failures retry up to three times; permanent failures stop with a plain reason.
- An owner or a token with `runs:write` can pause a run. A waiting run pauses at once; a running run pauses at
  the next safe point. Resume restores the previous state and saved place. Stop is final.
- LangGraph is not installed. The directive requires a documented assessment and owner approval before changing
  that; Phase 1 keeps and extends the existing engine.

## Hermes supervisor

Hermes (`hermes/.venv`) starts `hermes/peakcut_mcp.py` as an MCP server. The bridge exposes 48 tools (37 after
Phases 5 and 6, then warm-up, deployment verify, accounts, campaign rules, supervisor preflight and supervisor
decision tools); every call goes to PeakCut's agent door, which decides permissions and writes the call log. New tools in Phase 1: `peakcut_runs`,
`peakcut_run`, `peakcut_run_start`, `peakcut_run_pause`, `peakcut_run_resume`, `peakcut_run_stop`. Phase 2 added
`peakcut_campaigns_changes`; Phase 3 added `peakcut_sources_discover`; Phase 4 added
`peakcut_branding_profile` and `peakcut_branding_check`; Phase 5 added `peakcut_publish_intel` and
`peakcut_learning`; Phase 6 added `peakcut_revenue`, `peakcut_operations` and `peakcut_operations_plan`. Hermes
cannot approve a start, approve a clip, edit branding, import revenue, run patrol or edit a policy. The Hermes
supervisor adds a read-only preflight and a durable decision audit (`supervisor_decisions`, migration `0006`);
the cron/runbook is in `HERMES_SUPERVISOR.md`.

## Data stores

- SQL tables: users, sessions, usage, email tokens, feedback, notices, admin log, approvals, agent tokens/calls,
  agent policies/runs/steps, campaign/video/production records, Google Drive file records.
- File-based media: per-job folders under the data folder (`jobs/`), creator libraries, connected account JSON,
  post queue `posts.json`, branding profiles `branding.json`, learning profile `learning.json`, operations patrol
  report `operations.json`, local clips and covers. Google Drive is a second copy for clips, covers, captions,
  subtitles and daily reports; FFmpeg still works in local temporary folders.

## Phase roadmap (this directive)

1. **Operational Foundation and Hermes Run Control** — completed in Phase 1.
2. Campaign Intelligence V2 — completed in Phase 2 (public records, warnings, change log, filtered strategy, change feed).
3. Autonomous Source Discovery — completed in Phase 3 (candidate links from public briefs, existing videos and streamers, rights guard, duplicate check, agent/Hermes/owner read paths).
4. Branding and Production Intelligence — completed in Phase 4 (saved branding profiles, text ideas, clip consistency checks, branding-aware production plans and reviews, owner routes/UI and read-only agent/Hermes tools).
5. Publishing Intelligence and Performance Learning — completed in Phase 5 (account and queue health, blocked reasons, best local times with minimum sample, saved learning profile, read-only preflight, owner routes/UI and read-only agent/Hermes tools).
6. Autonomous Operations and Revenue Intelligence — completed in Phase 6 (per-campaign estimated/confirmed/paid money, evidence-gated statement import, next actions, safe read-only plan per account, local patrol report, owner routes/UI and read-only agent/Hermes tools).

All six phases of this directive are complete. Anything that approves a start or clip, changes a policy or uses
a real social account stays with the owner.
