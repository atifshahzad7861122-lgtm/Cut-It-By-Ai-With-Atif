# Campaign to Publishing Flow

This report traces what actually happens today, stage by stage, from campaign discovery to publishing and
reporting. It names the real functions and marks where the flow is complete, partial or missing.

## Architecture diagram (as built)

```
+---------------------------------------------------------------+
| Hermes Agent (personal operations supervisor)                  |
| hermes/.venv, hermes/home/config.yaml, model: Gemini           |
+-----------------------------+---------------------------------+
                              | MCP over stdio (22 tools)
                              v
+---------------------------------------------------------------+
| MCP Tool Interface: hermes/peakcut_mcp.py                      |
| HTTP POST /api/agent/v1/call with X-Agent-Token                |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Agent Door: studio/agenttools.py                               |
| token scopes (read, jobs:write), call log, idempotency,        |
| rate limit 240/60s, refusals for approve/delete/settings       |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Orchestration (custom, NOT LangGraph):                         |
| studio/agentloop.py stages:                                    |
| check -> choose -> make -> selfcheck -> approve -> schedule    |
| -> review ; owner start gate per video; retry only temporary   |
| failures; checkpoints in agent_runs / agent_steps tables       |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Specialized service modules (agents in this codebase)         |
| campaign_intel | video_intel | production | approvals |        |
| posting | analytics | earnings | accounts | jobs/brain/render |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Existing FastAPI app: studio/server.py (routes, gate, auth)    |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Existing clipping engine: studio/jobs.py, brain.py,            |
| transcribe.py, render.py, templates.py, clipcheck.py,          |
| quality.py, facecam.py, subtitles.py                           |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Publishing integrations: studio/posting.py ->                  |
| studio/accounts.py -> YouTube Data API, Instagram Graph API,   |
| TikTok Content Posting API                                     |
+-----------------------------+---------------------------------+
                              v
+---------------------------------------------------------------+
| Analytics and earnings: studio/analytics.py, earnings.py       |
| views polling, four separate money numbers, per-user JSON      |
+---------------------------------------------------------------+
```

LangGraph is not present anywhere in this diagram. The orchestration box is the custom in-app loop and the
Hermes tool loop.

## Stage table

| # | Stage | What really happens | Files / functions | Status |
|---|---|---|---|---|
| 1 | Campaign discovery | Content Rewards public page parsed and cached 30 min; Whop demo + optional API; owner My campaigns. On demand, no scheduler. | `campaigns.listing/_fetch/parse`, `whop.list_campaigns/_fetch_live_campaigns`, `creators.lib_all` | PASS for public list; PARTIAL overall |
| 2 | Campaign details | Public campaign page: description, per-platform payouts, counts of rules/requirements/files, approval flag. No rules text, files or deadlines. | `campaigns.detail/_fetch_detail/parse_detail` | PARTIAL |
| 3 | Rules profile | Structured record for scoring; production rules come from My campaigns that the owner fills (length, clips, style, layout, focus, hashtags, logo, overlay, autopost). | `campaign_intel.from_content_rewards`, `creators.add_campaign/_campaign/_rules/_autopost` | PARTIAL |
| 4 | Evaluation | Four-part 0-100 score and band; unknowns listed; demo excluded; strategy picks and left-out reasons. | `campaign_intel.evaluate/strategy/_finalize` | PASS |
| 5 | Campaign selection | Owner picks in dashboard; agent can call strategy; in-app loop auto-picks top campaign only when given a URL and no campaign key. | `web/index.html`, `agentloop._stage_choose` | PARTIAL |
| 6 | Source video discovery | No campaign-driven search. Owner/agent gives URL or picks a ready clip. Live streamer discovery is separate. | `production.start`, `server.create_from_link`, `discover.py` | NOT IMPLEMENTED for campaigns |
| 7 | Source acquisition and metadata | yt-dlp download/probe for given links, or upload; local staging in job folder. No Drive. | `media.py`, `jobs.py`, `storage.py` | PASS local; Drive absent |
| 8 | Video analysis | Audio extraction, sherpa-onnx transcript with word times, AI clip finding with context, loudness/chat/facecam helpers. No speaker diarization or scene-cut detection. | `jobs.py`, `transcribe.py`, `brain.find_clips`, `facecam.py`, `excite.py` | PASS/partial |
| 9 | Clip selection | AI scores, hooks, titles, reasons; heuristics fallback; sentence snapping; ok/overlap filtering; max clips. | `brain.find_clips/_tidy/_snap`, `curation.py` | PASS |
| 10 | Clip production | Existing ffmpeg/PIL engine renders vertical clips, captions, hooks, layouts, templates; campaign rules and tags applied; clip version incremented. | `jobs.py`, `render.render_clip`, `templates.py`, `creators.settings_for/with_tags/clip_extras` | PASS |
| 11 | Branding | Clip logo, overlay text, colour, hashtags, caption presets. No account identity branding. | `creators._campaign`, `brands.py`, `styling.py` | PARTIAL (visual only) |
| 12 | Quality control | Clip sound/picture check; review decides pass/needs a look/fail against length, hashtags, title, score; loop self-check records results. No auto-regenerate. | `clipcheck.measure/judge`, `production.review`, `video_intel.from_clip/from_job`, `agentloop._stage_selfcheck` | PASS/partial |
| 13 | Publishing eligibility | Approval snapshot hash must match current clip and account, or nothing uploads. | `approvals.request/can_publish/auto_approve/decide/withdraw`, `posting._post` | PASS |
| 14 | Scheduling | Queue with per-account gap and daily cap, duplicate refusal, approval re-check, pause, YouTube quota wait, retry 3 tries. | `posting.enqueue/_next_slot/_post/_run` | PASS |
| 15 | Publishing | Real API code for YouTube resumable upload, Instagram Reels, TikTok chunked upload; stores remote id/url/time/error. | `accounts.youtube_upload/instagram_upload/tiktok_upload`, `posting._post`, `check_processing`, `check_gone` | IMPLEMENTED, NOT TESTED LIVE; no accounts connected |
| 16 | Analytics | Views polled every 30 min for recent posts (YouTube and Instagram); grouping by platform, creator, campaign; top posts; daily counts. No likes/comments/shares/retention. | `posting._stats_for/_stats`, `analytics.summary` | PARTIAL |
| 17 | Earnings | Estimated = attributed views × real campaign rate; confirmed/paid only with owner evidence; demo never earns. | `earnings.summary/add/confirm/pay` | PASS (manual evidence steps) |
| 18 | Hermes reporting | On request: status, jobs, campaigns evaluate/strategy, videos evaluate, clips strategy, plan, review, approvals, posts, analytics, earnings. No in-app run control, no scheduled report. | `hermes/peakcut_mcp.py`, `agenttools.TOOLS` | PARTIAL |

## Writing path: how one clip goes out today

1. Owner adds a campaign to My campaigns (public brief and hashtags pre-filled by `campaigns.for_creator`) and
   fills the rules that matter: length, clips, style, layout, focus, hashtags, logo, overlay text, autopost.
2. Owner creates or selects a streamer (creator) with channel links and default settings (`creators.py`).
3. Owner starts a video: dashboard link/upload or in-app run (`agentloop.create_run`) with the account, URL or
   job id, campaign key and creator. The loop checks `system_status` and `production_plan` (tool calls).
4. Loop waits for the owner's start approval (`approve_start`, "start gate"), then calls `production_start`
   through the agent door. The video downloads, transcribes, picks clips with AI and renders them with the
   campaign rules and tags.
5. Loop self-check measures clips (`clipcheck.measure`), calls `production_review`; only passing clips move on.
6. Approval stage: if the account's saved policy allows (enabled, owner-started run, optional campaign list, score
   >= min_score, daily cap not reached, not rejected before), the in-app loop writes an auto-approval
   (`approvals.auto_approve`) and the owner can still withdraw it; otherwise an approval request waits for the owner.
7. Schedule stage calls `posts_schedule`; without a valid approval the door refuses. The post waits in the queue.
8. Posting worker checks `approvals.can_publish` again, then uploads with the platform API. Errors retry safely;
   approval or clip changes stop the upload and record why.
9. Views are collected later and shown in analytics; estimates use the campaign's real rate. Confirmed and paid
   amounts need evidence entered by the owner.

## Where the chain breaks today

- Campaign source rules: brief text, rule files and deadlines are not extracted; owner must maintain rules.
- Source videos: no campaign-driven search or reference-link use; legal reuse is not checked.
- Branding: no social account identity system.
- Readiness: no warm-up/health system.
- Learning: analytics does not change future selection or strategy.
- Orchestration: no LangGraph; the in-app loop is a fixed pipeline with policy gates, not a general graph runner.
- Hermes: cannot start, monitor or retry in-app loop runs; it can do individual operations through the same door.
