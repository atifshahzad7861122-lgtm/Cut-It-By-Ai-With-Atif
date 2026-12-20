# Open-source tools evaluation

Scope: this note checks the earlier open-source tool research against PeakCut's real gaps. A tool is not rejected
only because wiring it needs work. Each tool must solve a real gap and must not duplicate an existing feature,
weaken the approval/campaign-rule/publish gates, or add an uncontrollable service. This is a single-owner
self-hosted product; no live account, post, paid API or external submission was used.

## Decision table

| Tool | License | Real gap? | Decision now | Reason |
|---|---|---|---|---|
| ClipsAI | MIT | Possibly: an extra, non-AI clip-candidate finder for comparison | Documentation only — future optional benchmark; no code in the tree; not a production-readiness blocker | See below. First test was stopped and incomplete; no comparative result was verified; heavy optional stack |
| Postiz | AGPL-3.0 | Only future channel expansion (more networks) | Do not replace current publishing. Documented as future option only | PeakCut already has official YouTube/Instagram/TikTok integrations, approvals, idempotency, fail-closed mode, retries and audit; no platform coverage gap today |
| LangGraph | MIT | None now | Do not add | Duplicates the existing workflow state machine, checkpoints, agent loop and approval/audit gates |
| Mixpost | AGPL-3.0 (Lite; 2.x and earlier MIT; Pro/Enterprise commercial) | None | Do not add | Scheduler/social publishing duplicates PeakCut's queue; Lite platform coverage is small; separate PHP/Laravel stack |
| ShortGPT | MIT | None | Do not add | Experimental script-to-video/TTS/footage framework; duplicates PeakCut's clip, caption and AI pipeline; documentation is incomplete and activity is low |
| n8n | Sustainable Use License (fair-code, not OSI open source) | None | Do not add | Workflow automation duplicates the in-app queue/scheduler/patrol; adds a Node service and credential surface; license limits apply |

## 1. ClipsAI (closed scope — future optional benchmark only)

**Current status**

- PeakCut's existing clipper already covers the required workflow (video/live inputs, AI moment finder,
  sentence-aware clips, captions, layouts, templates, campaign rules, approval and publish gates). There is no
  specific unmet clipping capability and no measured quality gap that justifies a new clipping engine.
- The first ClipsAI experiment (optional adapter plus benchmark draft) was **stopped and left incomplete**. Its
  test suite was never finished or verified. No ClipsAI comparison was run on real or permissioned media. No
  comparative result (overlap, quality, reviewer ratings) was verified.
- No ClipsAI code remains in the active tree, requirements or pipeline. It is documented here only as a future
  optional benchmark idea. It is **not** a production-readiness blocker.
- No new clipping engine or orchestration framework should be proposed unless a specific unmet capability or a
  measured quality gap appears. Examples of evidence that would be needed: repeated reviewer ratings showing
  the existing finder misses important moments on permissioned samples, or a concrete input type the current
  pipeline cannot handle.

**Why it stays out of production (known limitations for any future trial)**

- `clipsai` is not installed and is not in `requirements.txt`. Its dependency set includes torch,
  sentence-transformers (model download), pyannote.audio, mediapipe, opencv, nltk and WhisperX for its own
  transcription path. The desktop environment here is Python 3.14.8; some of these may have no wheels for it.
- Importing `clipsai.transcribe.transcription` may run `nltk.download("punkt")` and `ClipFinder` downloads a
  sentence-embedding model on first use. That needs network access and model storage, so it stays out of app
  startup and tests.
- ClipsAI expects WhisperX-style character timestamps. A future adapter would need to build equivalent timings
  from PeakCut's existing words, without adding a second transcription service. Unpunctuated transcripts (for
  example YouTube captions) give few sentence boundaries and coarser ranges.
- Any future ClipsAI output must stay candidate time ranges only. It must never approve a clip, change campaign
  rules, enter the post queue or bypass the publish gate.

**If the owner later wants a benchmark (permissioned or synthetic media only)**

1. Use an isolated development environment, not production. Do not add ClipsAI to the app requirements unless a
   later decision after evidence says so.
2. Record a local transcript fixture and the existing moment finder's time ranges for a sample you own or have
   permission to use (or a synthetic fixture).
3. Build a small separate comparison report with: candidate timecodes, duration, length fit, overlap against the
   existing finder, and an empty reviewer rating field. Fill reviewer ratings (1 to 5) for both sets.
4. Only propose an optional setting if repeated samples show better reviewer ratings and at least equal length
   fit, with all approval, campaign-rule and publish gates unchanged. Until then, keep the existing finder as
   default and change nothing.

## 2. Postiz (future channel-expansion option, not a replacement)

- PeakCut currently publishes through its own official YouTube, Instagram and TikTok integrations, with owner
  approval bound to artifact hash + campaign rules, publish-mode fail-closed checks, idempotency, bounded retry,
  quota handling and audit events.
- Postiz is a full scheduler (Docker with PostgreSQL, Redis and Temporal). Replacing PeakCut's queue would duplicate
  existing controls and move approvals/audit outside PeakCut. No required platform gap exists today, so no adapter
  is implemented.
- **License: AGPL-3.0.** If PeakCut ever links or modifies Postiz code and makes it available over a network, AGPL
  source-disclosure obligations can apply to the combined work. Keep any future use as a separate service over a
  narrow API, or review the license with legal advice first.
- An adapter should be considered only if a real platform coverage gap appears, and it must preserve owner
  approval, artifact/rules binding, fail-closed publish mode, idempotency for ambiguous outcomes, safe-only retries,
  quota bounds and audit logging. Postiz must never become the source of truth for approvals.

## 3. Tools not added to the core stack

- **LangGraph (MIT):** PeakCut already has a durable workflow state machine, checkpoints, an in-app agent loop,
  approval gates, provenance and audit tables. Adding LangGraph now duplicates that orchestration and adds a new
  state store. Revisit only if branching multi-agent graphs become a concrete requirement.
- **Mixpost (AGPL-3.0 for current Lite; 2.x and earlier MIT; Pro/Enterprise commercial):** duplicates the
  scheduler/publishing queue and approval features; Lite covers few networks and the stack is PHP/Laravel, not the
  Python app. Not a fit for the current architecture.
- **ShortGPT (MIT):** experimental script-to-video framework (LLM script, TTS, stock footage, captions) with
  incomplete documentation and low recent activity. It duplicates PeakCut's AI clip/caption/render pipeline and is
  not a production-ready component. Do not add.
- **n8n (Sustainable Use License, fair-code, not OSI open source):** duplicates the existing queue, recording and
  operations patrol; adds a separate Node service and credential surface; the license restricts use and
  redistribution. Do not add.

## 4. Production-readiness impact

- ClipsAI is closed as documentation-only for now. It does not block production readiness, and the default moment
  finder, campaign rules, approval and publish gates are unchanged.
- Remaining production verification is tracked separately in `docs/implementation/PRODUCTION_VERIFICATION_CHECKLIST.md`
  (Docker runtime, PostgreSQL migration/backup-restore, OAuth setup checklist and mocked/private staging checks).
