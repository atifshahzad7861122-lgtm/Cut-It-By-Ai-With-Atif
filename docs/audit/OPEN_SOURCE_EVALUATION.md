# Open-Source Integration Evaluation

Phase J deliverable. Licences and versions were checked against public sources (GitHub repositories and
official docs) in December 2026. **No code was copied, vendored or installed.**

> **Status (Revision 3): agent frameworks deferred; two runtime packages approved.** LangGraph and Hermes
> are **not approved** and must not be installed or integrated yet. Phase 1 adds exactly two runtime
> dependencies: `tzdata` (Windows timezone correctness, P1.7) and **`cryptography`** (Fernet token
> encryption, P1.4, owner-approved). Both are permissively licensed and used as libraries only; no
> third-party service, agent runtime or clipping engine is introduced.

Classification key: **Reuse directly** · **Integrate as a service** · **Adapt selected components** ·
**Reference only** · **Reject**

---

## 1. Summary

| Project | Licence | Language | Latest known | Classification | Why |
|---|---|---|---|---|---|
| **LangGraph** | MIT | Python ≥3.11 | 1.2.x (Dec 2026) | **Reuse directly** (library) | Checksummed workflow state, `interrupt()` for approvals, conditional routing |
| **Hermes Agent** | MIT | Python (Node UI) | 0.23.x (Dec 2026) | **Integrate as a service** | Supervisor, MCP client, cron, memory, messaging |
| **Crawl4AI** | Apache-2.0 | Python ≥3.10 | 0.9.x (Nov 2026) | **Adapt selected components** | Robust crawling when Content Rewards markup changes; 4 GB RAM if run as a service |
| **Browser Use** | MIT | Python ≥3.11 | 1.0.x (Dec 2026) | **Reference only** (initially) | Useful for portals without APIs; brittle, browser-heavy, cloud defaults |
| **Firecrawl** | **AGPL-3.0** | TypeScript | 2.11.x (Dec 2026) | **Reject** (for now) | AGPL + Postgres/Redis/RabbitMQ stack is disproportionate here |
| **Postiz** | **AGPL-3.0** | TS/Next/Nest/Prisma/Temporal | 2.26.x (Dec 2026) | **Reject** (for now) | Duplicates a working publisher; AGPL; 2–4 GB + DB/Redis |
| **WhisperX** | BSD-2-Clause | Python | active | **Reference only** | Word-level ASR alternative; the app already has sherpa-onnx + YouTube words |
| **PySceneDetect** | BSD-3-Clause | Python/OpenCV | 0.7.x (Dec 2026) | **Adapt selected components** | Cheap scene boundaries could improve cut precision |
| **ClipsAI** | MIT | Python | stale since 2024 | **Reject** | Unmaintained; the clipping engine already exceeds it |
| **Lighthouse** (line) | Apache-2.0 | Python | unverified | **Reference only** | Highlight detection research, not a maintained product |

---

## 2. LangGraph

- **Repo:** `langchain-ai/langgraph` · **Licence:** MIT · **Python:** ≥3.11
- **Dependencies:** `langchain-core`, `langgraph-checkpoint`, `langgraph-sdk`, `langgraph-prebuilt`,
  `pydantic`, `xxhash`. Adds a moderate dependency tree.
- **Architecture:** state graph + checkpointer; checkpoints scoped to `thread_id`; PostgreSQL and SQLite
  persistence backends; `interrupt()`/`Command` for human-in-the-loop; durable execution.
- **Integration:** import as a library in a **new `agents/` package**, not inside `studio/`. Nodes call the
  app's HTTP API; the app remains the only writer of operational data.
- **Security:** no network surface of its own; checkpointer DB holds workflow state — treat as sensitive
  (may contain campaign/brief text).
- **Resources:** negligible without models; the DB grows with checkpoints.
- **Complexity:** Medium. Main cost is making tool calls idempotent.

## 3. Hermes Agent

- **Repo:** `NousResearch/hermes-agent` · **Licence:** MIT · **Runtime:** current installs target Python
  3.14; Docker image bundles Node 26, Chromium, FFmpeg.
- **Capabilities:** agent loop, tool/plugin system, **MCP client** (stdio + remote HTTP), built-in cron
  scheduler, persistent memory (`MEMORY.md`/`USER.md`, SQLite FTS5 sessions), OpenAI-compatible HTTP API
  server, messaging gateway.
- **Integration:** run separately (container or venv), localhost only; expose the clipping app as an MCP
  server or call its internal API with a scoped service token.
- **Security:** the agent has shell/browser tools by default — restrict its toolset and run it under a
  dedicated OS user; never mount the app's data folder read-write.
- **Resources:** documented Docker floor ~1 GB RAM/1 CPU; 2–4 GB recommended with browser automation.
- **Complexity:** Medium–High (operational: a second long-running service with its own updates).

## 4. Crawl4AI

- **Repo:** `unclecode/crawl4ai` · **Licence:** Apache-2.0 · **Python:** ≥3.10
- **Architecture:** async crawler (`AsyncWebCrawler`) on Playwright/Patchright, extraction strategies,
  caching; self-hostable Docker with REST endpoints (requires `CRAWL4AI_API_TOKEN` since 0.9), MCP support.
- **Fit:** the Content Rewards scraper (`campaigns.py`) depends on a Next.js payload shape. Crawl4AI
  would not parse that payload better; it would help if the page becomes JS-gated or moves to a
  normal DOM. Use as a **fallback fetcher**, not a replacement for the tested parser.
- **Resources:** Docker guide asks for ≥4 GB RAM — significant on this host.
- **Complexity:** Low–Medium as a service; Medium as an embedded dependency (Patchright downloads).

## 5. Browser Use

- **Repo:** `browser-use/browser-use` · **Licence:** MIT · **Python:** ≥3.11
- **Architecture:** agent drives Chromium over CDP; 1.0 runs generated Python in a REPL; defaults may
  route model/browser work through Browser Use Cloud.
- **Fit:** last-resort automation for campaign portals without APIs (applications, dashboards). Slow,
  expensive in tokens, and needs a model key.
- **Security:** a browser with the user's sessions is a serious boundary; use a dedicated profile,
  never the user's daily browser.
- **Verdict:** **Reference only** until a concrete portal requires it.

## 6. Firecrawl

- **Licence:** **AGPL-3.0** (TypeScript core). Self-hostable, but the stack is API + workers + Playwright +
  Redis + RabbitMQ + PostgreSQL; Cloud-only features (Agent, Browser/Interact) are not in the open core.
- **AGPL implication:** if you modify it and serve it over a network, you must offer the source of the
  modified version. Calling an unmodified self-hosted instance as a service is a different question —
  get legal advice before embedding.
- **Verdict for now: Reject.** Too heavy for this machine and unnecessary for a single known page.

## 7. Postiz

- **Licence:** **AGPL-3.0** · **Stack:** Nx/pnpm monorepo, Next.js + NestJS + Prisma + Redis +
  PostgreSQL + Temporal.
- **Fit:** a full social scheduling product. This app already has a publisher with quota handling,
  dedupe, retries, TikTok chunking, Instagram signed delivery and YouTube processing polling — arguably
  **better integrated** than Postiz would be.
- **Resources:** 2 vCPU/2 GB is the documented floor for occasional single-user posting; 4 GB+ realistic.
- **Verdict: Reject** for the current phase. Revisit only if multi-platform coverage (X, LinkedIn,
  Threads, Pinterest) becomes a requirement, and then run it as a **separate service**, not vendored.

## 8. Video intelligence components

| Project | Licence | Use |
|---|---|---|
| **WhisperX** | BSD-2-Clause | Word-level timestamps + diarization. Only worth adopting if sherpa-onnx accuracy proves insufficient; adds PyTorch (GB of deps) — **reference** |
| **PySceneDetect** | BSD-3-Clause | Scene cuts to snap clip boundaries; light (OpenCV already present) — **adapt selected components** |
| **ClipsAI** | MIT | Unmaintained since 2024 per its own issue tracker — **reject** |
| **Lighthouse** (line) | Apache-2.0 | Highlight-detection research code; no verified release cadence — **reference** |

## 9. Licence-risk notes

- **AGPL (Firecrawl, Postiz):** network copyleft. Do not copy code into `studio/` or link it into the
  served application without legal review.
- **MIT (LangGraph, Hermes, Browser Use, ClipsAI):** permissive; keep copyright notices.
- **Apache-2.0 (Crawl4AI, Lighthouse):** permissive with patent grant; keep NOTICE if redistributed.
- **BSD (WhisperX, PySceneDetect):** permissive; keep copyright.

## 10. Recommendation

1. **Adopt now:** nothing. Phase 1 is limited to correctness and safety fixes.
2. **Recommend for a later, separately approved phase:** LangGraph (library) as the workflow engine.
3. **Recommend after that:** Hermes Agent as a separate supervisor service with a restricted toolset.
4. **Prepare, don't install:** Crawl4AI (fallback fetcher), PySceneDetect (boundary refinement).
5. **Do not adopt:** Firecrawl, Postiz, ClipsAI.
6. **Do not replace** `jobs.py` / `render.py` with any third-party clipping engine — the existing
   pipeline is tested, Windows-aware and already handles restart recovery.
