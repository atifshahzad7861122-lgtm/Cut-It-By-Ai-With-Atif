# Agentic Architecture Readiness Report

Phase G deliverable. No framework was installed or integrated.

> **Status: deferred (Revision 3).** The owner approved Fernet token encryption (P1.4) but has not
> authorised LangGraph, Hermes, autonomous publishing, database migrations or any production change. Nothing in this report may be implemented
> until a later phase is explicitly approved. It is retained as design input only.

---

## 1. Starting position

The application already contains the hard parts:

- a long-running, restart-safe job engine (`jobs.py`) with a fair queue;
- a publishing queue with retries, quotas and dedupe (`posting.py`);
- platform OAuth and upload clients (`accounts.py`);
- live campaign discovery (`campaigns.py`) and a (fabricated) Whop directory;
- per-creator rules and campaign policy (`creators.py`);
- AI provider abstraction with token accounting (`ai.py`, `usage.py`);
- a security gate with per-user isolation (`server.py`).

What it lacks for agents: **no workflow state**, **no approval records**, **no immutable event log**,
**no machine-readable tool contracts** (only HTML-facing routes), and **no relational model** for
campaigns, clips, publications or earnings.

## 2. LangGraph

### Fit assessment

| Requirement | LangGraph capability | Fit here |
|---|---|---|
| Stateful workflows | `StateGraph` with typed state | Good — pipeline stages map cleanly to nodes |
| Checkpoint persistence | Checkpointer scoped by `thread_id`; PostgreSQL/SQLite backends | Good — the app already speaks PostgreSQL; SQLite suitable for personal runs |
| Human approval interrupts | `interrupt()` pauses and persists state; resume with `Command` | **Excellent** — exactly the human-in-the-loop requirement |
| Workflow resumption | Resume from the latest checkpoint | Good — but video work itself is already resumable in `jobs.py`; the graph should resume *orchestration*, not re-render |
| Error recovery | Node retries + checkpoint replay | Good if nodes are **idempotent**; this is the main design obligation |
| Tool execution | `ToolNode` / plain Python functions | Good — wrap FastAPI calls, not internal imports |
| Conditional routing | Addressed edges, conditional edges | Good — e.g. campaign score → produce / skip / ask |
| Long-running jobs | Graph stays idle while a node polls job state | Good with polling nodes + `interrupt` between phases |

**Recommendation: yes, LangGraph should orchestrate.** It is MIT-licensed, Python ≥3.11 (compatible with
the app's 3.11 Docker image), and its interrupt model matches the approval requirement more directly than
alternatives. Keep graph state **small** (ids, scores, decisions) — never video bytes, transcripts or
file contents.

### Proposed graph (single graph, two policies)

```
campaign_intelligence → campaign_evaluation → campaign_strategy
      → video_intelligence → clip_production → quality_control
      → [approval?] → publishing → performance_analytics → earnings_report
                        ↑                                   │
                        └──────── supervisor feedback ──────┘
```

- **Autonomous mode** = `approval` node skipped by policy.
- **Human-in-the-loop mode** = `interrupt()` at `approval`, with the proposed clips/captions/posts as state.
- `campaign_strategy` must refuse campaigns whose provenance is `static-demo` (see C1 in the campaign
  audit) — a hard guard, not a prompt instruction.

### Checkpointer

Use LangGraph's PostgreSQL saver against the same database the app already supports, with a dedicated
schema. Do **not** hand-roll checkpoint tables; the schema is library-owned.

## 3. Hermes Agent

### What it is

A general-purpose, self-improving personal agent (MIT; Python-first; Docker image with Node/Chromium/
FFmpeg). Relevant capabilities:

- **MCP client** for local stdio and remote HTTP MCP servers;
- persistent memory (`MEMORY.md`/`USER.md` + SQLite FTS5 sessions);
- built-in **cron scheduler** (recurring and one-shot);
- an **OpenAI-compatible HTTP API server** and job endpoints;
- messaging gateway (Telegram/Discord/etc.) for reporting.

### Role: personal operations supervisor — **recommended, as a separate service**

| Responsibility | Why Hermes |
|---|---|
| Morning/evening briefs ("what earned, what failed, what needs approval") | Cron + messaging gateway |
| Natural-language control ("pause publishing", "clip this stream") | Conversational front end |
| Cross-system memory ("this creator's TikTok performs better") | Persistent memory |
| Escalation and reminders | Scheduled jobs |
| Calling the clipping app | MCP tool → app's internal HTTP API |

**It should not** own workflow state, render video, hold OAuth tokens, or bypass approvals. Treat it as a
supervisor that observes and instructs.

### Security boundaries

1. Run Hermes in its own process/container, bound to loopback.
2. Give it a **dedicated service token** with a small scope (read status, enqueue clip, request approval) —
   never the owner's session, never `accounts.json`. **A hard rule for every agent:** no agent may read
   `users/<uid>/accounts/accounts.json`, hold a raw refresh token, or reuse the owner's browser session
   cookie. Agents receive metadata-only account views (`accounts.list_accounts` shape) and act through
   the app. Phase 1 (P1.4) enforces the first half of this by encrypting tokens at rest and rejecting
   agent headers while `PEAKCUT_AGENT_ACCESS=0`; scoped service tokens are Phase 3 and not approved.
3. Its tools call the app; the app enforces limits, provenance and approval policy.
4. Outbound actions (publishing) always pass through the app's approval/paused gate.
5. Log every Hermes tool call into the app's `audit_events`.

### Constraint on this machine

Hermes' documented Docker floor is ~1 GB RAM/1 CPU (2–4 GB recommended with browser automation). On a
4-core/8.5 GB host that is feasible **only** if Hermes runs without browser automation and not
concurrently with heavy rendering (see `RESOURCE_AND_PERFORMANCE_REPORT.md`).

## 4. Existing Python services that should become agent tools

These already exist, are tested, and must **not** be reimplemented inside agents:

| Tool | Backing function | Notes |
|---|---|---|
| `campaigns.list` | `campaigns.listing` | Add `source/provenance/fetched_at` |
| `campaigns.detail` | `campaigns.detail` | Public brief only |
| `campaigns.attach` | `creators.lib_add` / `add_campaign` | Validated server-side |
| `jobs.create` | `jobs.create` + `enqueue` | Returns job id; agent polls |
| `jobs.status` | `jobs.get` / `jobs.public` | Poll, don't block |
| `clips.list` | `jobs.public(job)["clips"]` | Scores, status, files |
| `clips.retitle` | `jobs.update_text` | Respects server validation |
| `posting.schedule` | `posting.enqueue` | Gap/cap/dedupe enforced |
| `posting.queue` | `posting.schedule` / `overview` | Read model |
| `posting.pause` | `accounts.save_settings({"paused": …})` | Kill switch |
| `accounts.list` | `accounts.list_accounts` | Metadata only, no tokens |
| `analytics.summary` | `posting.overview` | Views/earnings estimate |
| `live.status` | `live.active_mine` | Recording state |
| `usage.summary` | `usage` module | AI spend |

Two additions are required before these are agent-safe:

- **Provenance** on campaign objects (real vs static-demo, fetched_at).
- **Idempotency keys** on `jobs.create` and `posting.enqueue` so a retried node cannot double-post.

## 5. Framework comparison (brief)

| Option | Verdict |
|---|---|
| **LangGraph** | **Choose** — checkpoints + `interrupt()` + conditional routing; MIT |
| CrewAI / AutoGen | Role-based agents with weaker durable checkpointing; would duplicate LangGraph's job here |
| Temporal | Excellent durable workflows, but a heavy server (Go + DB) and a bigger operational jump; LangGraph is enough at personal scale |
| Plain Python state machine | Cheapest, but approval interrupts and resumption would be hand-built — the exact thing LangGraph provides |
| Hermes alone | Wrong layer: supervisor, not workflow engine |

## 6. Readiness gaps to close first

| # | Gap | Why it blocks agents |
|---|---|---|
| G1 | Campaigns have no provenance/status/expiry | Agent could pursue fake or ended campaigns |
| G2 | Earnings are not a ledger (`estimated` vs `confirmed` vs `paid`) | Financial reporting would be fiction |
| G3 | Operational state is in JSON, not SQL | No audit joins, no multi-process safety |
| G4 | No approval/audit tables | HITL and autonomous modes cannot be evidenced |
| G5 | Routes are UI-shaped (HTML-oriented), not tool-shaped | Agents need stable JSON contracts + idempotency |
| G6 | No idempotency on create/enqueue | Retries duplicate work/posts |
| G7 | No service-token auth | Agents would run as the owner |
| G8 | No provenance on the Whop module | It must be quarantined before any agent uses it |

## 7. Recommendation

- **LangGraph orchestrates** the 11-step clipping workflow with PostgreSQL checkpoints.
- **Hermes supervises** personally: schedules, briefings, conversational control, escalation.
- **The existing FastAPI app remains the only place that touches video, OAuth and publishing.**
- Agents call a small, versioned internal API with service tokens; the app enforces policy.
- Ship in this order: provenance + earnings ledger + approval/audit tables → tool API → LangGraph
  in shadow mode (observe only) → HITL mode → autonomous mode behind a per-action policy flag.
- **Current state:** only the correctness/safety prerequisites (Phase 1 in the roadmap) are proposed.
  LangGraph and Hermes remain unapproved and uninstalled.
