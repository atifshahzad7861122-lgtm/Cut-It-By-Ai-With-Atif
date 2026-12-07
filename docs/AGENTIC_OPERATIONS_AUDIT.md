# Hybrid Agentic Clipping Operations System
## Phase 0: Preliminary Repository Audit

Date: 2026-12-07
Repository: https://github.com/atifshahzad7861122-lgtm/Cut-It-By-Ai-With-Atif
Working branch: feat/hybrid-agentic-clipping-ops

This is a preliminary source inspection. It is not a runtime audit. The repository could be read through GitHub, but a local clone could not be created in the current execution environment because outbound DNS/network access to GitHub was unavailable. No tests were executed by this audit.

## 1. Existing capabilities to preserve

- FastAPI application in `studio/server.py`.
- Video processing pipeline in `studio/jobs.py`.
- FFmpeg and ffprobe based rendering and media checks.
- yt-dlp based video ingest and live source handling.
- sherpa-onnx speech recognition.
- Live recording and live clipping in `studio/live.py`, with a separate optional recorder container.
- Creator workspaces and per-campaign clip settings in `studio/creators.py`.
- YouTube, Instagram and TikTok OAuth and publishing integration in `studio/accounts.py`.
- Posting queue, scheduling, retry handling and duplicate queue prevention in `studio/posting.py`.
- Content Rewards discovery in `studio/campaigns.py`.
- Whop campaign integration in `studio/whop.py`.
- Existing user authentication and PostgreSQL/SQLite support.

Do not rebuild these features before checking the existing implementation and its tests.

## 2. Current persistence architecture observed

### SQL database
`studio/db.py` currently defines these eight tables:
- users
- sessions
- usage
- email_ok
- email_tokens
- feedback
- notices
- admin_log

The current SQL schema does not yet define first-class relational tables for campaigns, creators, connected social accounts, source videos, clips, publications, approvals, agent runs, earnings or Google Drive files.

### File-based operational data
The inspected modules show:
- Creator workspaces are stored under per-user directories.
- Connected social account records and OAuth tokens are stored in per-user JSON files.
- Jobs are saved as per-job `job.json` files.
- The publishing queue is persisted in `posts.json`.
- Whop settings and custom campaign entries are stored in `whop.json`.
- Campaign settings and creator mappings are stored in creator workspace files.

This architecture supports the current application, but central cross-account analytics and relational reporting will require a careful persistence strategy.

## 3. Campaign discovery findings

- `studio/campaigns.py` fetches Content Rewards' public clipping discovery page, parses campaign data and caches the result.
- The Content Rewards campaign detail page exposes public brief information and payout details. Some joined-only rules and reference files are not available through the public page and are currently expected to be supplied by the user.
- `studio/whop.py` combines custom campaigns, a curated hardcoded campaign directory and optional live Whop API results when an API key is configured.
- The Whop API mapping currently supplies fallback CPM and budget values when fields are absent and marks mapped live results as verified. This needs a data-provenance correction before using those values for financial decisions.
- `earnings_summary` calculates estimated earnings from creator views and CPM. It does not establish that a platform has actually paid those earnings.
- WAP and any other campaign-source integrations still need a full module-level inventory. Do not remove or replace existing discovery sources.

## 4. Publishing and account findings

- Connected account records and credentials are currently stored in per-user JSON files.
- Publishing supports YouTube, Instagram and TikTok in the inspected code.
- The posting queue is persisted to `posts.json`, processed by a background loop and has per-account spacing/daily-cap logic.
- Duplicate prevention exists for the same job, clip and account while a publication is scheduled, posting or posted.
- Each publication already carries account, creator, platform, due time, status, URL, remote ID, views and error fields in its queue record.
- This is valuable existing functionality. A database migration must preserve its behavior and historical records.

## 5. Storage findings

- `studio/config.py` currently supports a local data directory and local storage-folder selection.
- No Google Drive API integration was found in the inspected files.
- Google One personal storage will require a new OAuth and Drive API adapter. A Drive file ID and metadata should be stored in the database. Local temporary files should remain available to FFmpeg during processing.
- Do not treat a Google Drive web URL or a mounted sync folder as equivalent to a reliable Drive API integration.

## 6. Agentic architecture direction

Proposed:
- Existing FastAPI app remains the application/API boundary.
- LangGraph is the candidate for stateful agent workflows, checkpoints and human approval interrupts.
- Hermes Agent is evaluated as a separate personal operations supervisor, not as a replacement for the core application orchestrator.
- Agents call narrow application services through authenticated internal APIs or MCP tools.
- The existing clipping engine remains the production tool used by the production agent.
- The application database remains the source of truth for workflow, account, creator, publication and financial records.
- Fully autonomous and human-in-the-loop modes share the same workflow graph and use policy-controlled approval checkpoints.

No LangGraph or Hermes dependencies were observed in the inspected `requirements.txt`. Their integration has not yet been implemented.

## 7. Proposed next audit tasks

1. Inventory every campaign provider, including WAP, and identify API, scraping, cache and provenance behavior.
2. Map all persistence files and their read/write paths, including migrations and deletion behavior.
3. Map all publishing routes, token refresh behavior, upload states, polling and analytics collection.
4. Map job lifecycle, worker startup, recovery and live recorder coordination.
5. Inspect test coverage for account publishing, campaigns, jobs, creators, restart recovery and user isolation.
6. Verify current upstream open-source candidates and licenses before any code is copied or adapted.
7. Produce a migration plan with backward compatibility and rollback before changing persistence.
8. Build a small LangGraph proof of concept against mocked application services before connecting live accounts.
9. Design Google Drive OAuth, resumable upload and file metadata integration.
10. Do not enable autonomous publishing until approval policies, duplicate protection, account mapping and audit logs pass tests.

## 8. Test evidence

The repository's `TEST_READY.md` documents 82/82 E2E tests passing on 2026-11-17. This is repository-provided test evidence only. This audit did not independently run the suite.

## 9. Scope guardrails

- Personal-use system first.
- No SaaS billing, subscription plans, quotas or public multi-tenant commercialization work in this phase.
- Retain existing campaign discovery and clipping functionality.
- Hybrid operation: fully autonomous mode and human-in-the-loop mode.
- Google One personal 5 TB storage is the planned video storage target.
- Do not publish to live social accounts during development tests.
