# End-to-End Agentic Workflow Audit

Date: 2026-12-16
Project: PeakCut (`F:\Clip Pilot Ai`)
Scope: Complete campaign-to-publishing operations audit of the existing clipping tool, the in-app agent loop,
the agent tool door and the local Hermes Agent installation.
Rule followed: no application code was changed. Only throwaway test data was used. No live account was touched.

## How this audit was done

1. Read the source of every module named in the flow (`studio/*.py`, `hermes/*`, `web/index.html`, `tests/*`).
2. Ran the repository gate before this audit: 88 suites, 1,993 checks, 101 unittest cases, 0 failures or errors.
   One host-load test (`tests/test_load_queue.py`, "load ends within seconds") failed on the first run because the
   computer stayed busy; run alone, it passed all 16 checks. No agent-loop or publishing code was involved.
3. Ran live checks on a throwaway PeakCut server (port 8788, empty data folder, no real data, deleted after):
   - `hermes mcp test peakcut` with `HERMES_HOME=hermes/home`: connected, 22 tools discovered.
   - Hermes MCP bridge (`hermes/peakcut_mcp.py`) called 11 read tools successfully through
     `POST /api/agent/v1/call`; all 11 were written to `agent_calls` and the token's `last_used` was set.
   - A read-only token was refused for `peakcut_start_clip` and `peakcut_cancel_job` (403, needs `jobs:write`).
   - Real campaign discovery from Content Rewards' public page worked (4 campaigns scored). A deep read of
     "Fundingpips Clipping" returned its public brief, payouts and counts.
4. Inspected the local Hermes state (`hermes/home/state.db`, logs) and the production data folder `data/`.
   Secrets were not printed or copied into this report.

## Current production data state (evidence of what is really connected)

| Item | Value seen in `data/peakcut.db` / `data/users/u_local` |
|---|---|
| Users | 1 local owner |
| Agent tokens | 6 rows: 1 active (`Hermes`, scopes `read,jobs:write`), 5 revoked |
| Agent calls recorded | 0 |
| Campaign / media / production records | 0 / 0 / 0 |
| Approvals / policies / runs / steps | 0 / 0 / 0 / 0 |
| Connected social accounts | none (`data/users/u_local/accounts` holds only `settings.json`) |
| Videos, clips, posts | none |
| PeakCut server on port 8765 | not running at audit time |

## Platform integrations at a glance

| Platform | Purpose | State | Evidence |
|---|---|---|---|
| Content Rewards | Public campaign discovery | PASS (public part only) | Live call returned real campaigns; `studio/campaigns.py` |
| Whop | Live campaigns via API key; also 23 demo examples | LIVE = IMPLEMENTED BUT NOT TESTED (no key present); DEMO = PACKAGED EXAMPLES, clearly marked `demo` | `studio/whop.py`; demo entries never scored or started |
| YouTube | Connect, upload Shorts, processing state, views | IMPLEMENTED BUT NOT TESTED LIVE | `studio/accounts.py:youtube_upload/states/views`; tests use fake HTTP |
| Instagram | Connect (Instagram Login / Facebook Login), Reels upload, views | IMPLEMENTED BUT NOT TESTED LIVE; local server needs public https link or resumable upload | `studio/accounts.py:instagram_upload/views` |
| TikTok | Connect (Login Kit), Content Posting API upload | IMPLEMENTED BUT NOT TESTED LIVE; unaudited app can post only privately | `studio/accounts.py:tiktok_upload` |
| Google Drive | Remote media storage | NOT IMPLEMENTED | No Drive API code; `studio/storage.py` only moves a local folder |
| Twitch/Kick/YouTube discovery | Find live streamers to record | PASS (non-campaign) | `studio/discover.py`, `studio/profiles.py` |
| Hermes | Personal operations supervisor via MCP | PARTIAL: installed, config OK, 22 tools, bridge verified; no recorded production call yet | see `HERMES_INTEGRATION_AUDIT.md` |
| LangGraph | Workflow orchestration, state, checkpoints | NOT IMPLEMENTED | Not in `requirements.txt`, not installed in either `.venv`, no code import |

## Part 1: Campaign discovery

How it works: `studio/campaigns.py` reads Content Rewards' public discover page
(`https://contentrewards.com/c/discover/clipping`), pulls the embedded JSON payload (`parse`), and caches the list
for 30 minutes shared by all users (`discover._shared`, `KEEP_FOR=1800`). `detail(cid)` reads one campaign's own
public page (`parse_detail`). `studio/whop.py` adds owner custom campaigns, 23 static demo examples and (with
`WHOP_API_KEY`) live Whop campaigns. `studio/creators.py` holds the owner's "My campaigns" list, which is what
production actually uses for rules.

| # | Requirement | Status | Evidence and limits |
|---|---|---|---|
| 1.1 | Campaign platforms integrated | PARTIAL | Content Rewards public page (works); Whop API only with key (untested, no key); Whop demo list marked demo; manual "My campaigns". No other network (WAP etc.). |
| 1.2 | Automatic discovery | PARTIAL | Discovery happens when called (dashboard or agent tool). No background campaign scheduler. |
| 1.3 | Schedule or manual trigger | PARTIAL | On demand; 30-minute shared cache. `alerts` has digests but no campaign sync job. |
| 1.4 | Retrieve listings | PASS | `campaigns.listing` -> `_fetch` -> `parse`; live test scored 4 real campaigns. |
| 1.5 | Retrieve campaign details | PARTIAL | `campaigns.detail` / `parse_detail`; live deep read worked. Only public data. |
| 1.6 | Names, descriptions, budgets, CPM, payouts, deadlines | PARTIAL | Names, about, rate/CPM, budget, spent, left, pool, per-platform payouts (rate/min/max), launch time are read. **Deadlines/expiry are not read or stored.** |
| 1.7 | Eligibility requirements | PARTIAL | `apply`/pre-approval flag and platform list are read; requirement count is read; requirement text is joined-only and not read. |
| 1.8 | Supported platforms | PASS | `platforms` parsed against `PLATFORMS`; live test showed Instagram, TikTok, YouTube. |
| 1.9 | Campaign restrictions | NOT IMPLEMENTED | No restriction extraction from public data. |
| 1.10 | Reference videos / examples | PARTIAL | Only the count of reference files (`briefCounts.references`). No files or examples are opened. |
| 1.11 | Expiration detection | NOT IMPLEMENTED | No end date parsed; no expiry check. |
| 1.12 | Duplicate detection | PARTIAL | Duplicates by id removed per listing (`seen` set); upsert key `source:id`; no cross-source duplicate detection. |
| 1.13 | Update on source change | PASS for stored records | `campaign_intel.save` updates record, keeps `first_seen`, refreshes `last_checked`; cache is 30 min. |
| 1.14 | Source URL and verification timestamps | PASS | `source`, `source_url`, `url`, `verification`, `last_checked`, `last_checked_text`; stored in `campaign_records`. |
| 1.15 | Hermes can request discovery | PASS | Tools `peakcut_campaigns`, `peakcut_campaigns_evaluate`, `peakcut_campaigns_strategy`; live-tested through the bridge. |

Responsible files: `studio/campaigns.py`, `studio/campaign_intel.py`, `studio/whop.py`, `studio/discover.py`,
`studio/agenttools.py`, `hermes/peakcut_mcp.py`, `web/index.html`.

## Part 2: Campaign rules and requirements intelligence

Reality check: Content Rewards shows the full rules, requirements and reference files only to joined members. The
code says so in `campaigns.py`. PeakCut therefore reads only the public brief and counts. It does **not** claim a
complete rules profile.

| # | Requirement | Status | Evidence and limits |
|---|---|---|---|
| 2.1 | Open campaign details page | PASS | `campaigns._fetch_detail`; live deep read worked. |
| 2.2 | Read complete brief | PARTIAL | Public description up to 4,000 chars (`parse_detail`); joined-only content not available. |
| 2.3 | Extract all rules | PARTIAL | Hashtags from brief text (`creators.brief_tags`), @names helper (`campaigns.read_brief`). Rule text is not parsed into structured rules. |
| 2.4 | Eligible / prohibited content | NOT IMPLEMENTED | Not extracted or enforced. |
| 2.5 | Content requirements | PARTIAL | Free-text brief stored; only hashtags/mentions are helpers. |
| 2.6 | Min / max clip duration | PARTIAL | Supported as manual campaign rules in My campaigns (`min_len`, `max_len` in `creators._rules`); not extracted from the brief. |
| 2.7 | Required hashtags | PARTIAL | Auto-suggested from brief hashtags; owner can edit; enforced in clips (`creators.with_tags`) and QC (`production.review`). |
| 2.8 | Caption requirements | PARTIAL | Global caption style/template; no brief-driven caption rule parsing. |
| 2.9 | Tagging / mention requirements | PARTIAL | `campaigns.read_brief` finds @names in brief; not stored as a rule and not added to posts automatically. |
| 2.10 | Publishing platform requirements | PARTIAL | Platform list is known for scoring; not enforced on post scheduling beyond connected account type. |
| 2.11 | Account eligibility | PARTIAL | Application flag and postable platforms; no per-account eligibility rules. |
| 2.12 | Originality requirements | NOT IMPLEMENTED | No originality check; duplicate-content check between clips absent. |
| 2.13 | Prohibited editing practices | NOT IMPLEMENTED | No such rule model. |
| 2.14 | Payout conditions | PARTIAL | Rate per 1,000 views, pool, min/max per platform; conditions text not extracted. |
| 2.15 | View thresholds / engagement | NOT IMPLEMENTED | No threshold rules parsed or checked. |
| 2.16 | Campaign deadlines | NOT IMPLEMENTED | No deadline field. |
| 2.17 | Rules from PDFs / reference files | NOT IMPLEMENTED | Reference files are only counted; nothing is downloaded or read. |
| 2.18 | Structured rules profile | PARTIAL | `campaign_intel` record (identity, source, description, payouts, eligibility flags, effort counts, certainty) and My-campaign rules (length, clips, style, layout, focus, hashtags, logo, overlay text, autopost). Missing: eligibility text, prohibited content, mentions rule, payout conditions, deadlines, reference material, verification of rule text. |

Compliance path (brief to production to QC), as implemented:

1. Owner adds a listed campaign to My campaigns (`/api/my-campaigns`, `campaigns.for_creator`, `creators.add_campaign`)
   or sets up one by hand. Public brief and hashtags are pre-filled; owner fills length/clips/style/focus/logo/text.
2. `production.plan` resolves creator + campaign (`creators.settings_for`) and names the source of each rule.
3. `production.start` / `server.create_from_link` stores the campaign key on the job (`jobs.py`).
4. The jobs pipeline passes campaign rules into the AI prompt (`brain._rules`, `_focus`, hashtag hints) and
   render settings; it adds campaign hashtags (`creators.with_tags`) and logo/overlay (`creators.clip_extras`).
5. `clipcheck` measures sound/picture; `production.review` checks duration and required hashtags against the
   campaign rules and returns pass / needs a look / fail; the in-app loop runs this as its self-check.

Limit: this enforces only the fields above. It is not a complete campaign-rule compliance engine.

## Part 3: Campaign evaluation and selection

`studio/campaign_intel.py` scores each campaign 0-100 with four shown parts:

- Payout (40): rate per 1,000 views (full at $5) or expected pool share (full at $1,500); unknown pay earns 0.
- Eligibility (25): application needed/unknown and postable-platform count.
- Effort (20): fewer rules, requirements and files is better; unknown counts get half.
- Certainty (15): source proof, verified brand flag, known pay, rules read on page just now.

| Requirement | Status | Evidence and limits |
|---|---|---|
| Budget / payout / remaining budget | PASS | Rate, pool, budget left, creators count; per-platform payouts in detail. |
| Campaign duration / deadline | NOT IMPLEMENTED | No end date read. |
| Eligibility | PARTIAL | Application flag, platforms. |
| Competition | PARTIAL | Creator count only feeds pool share; no marketplace competition model. |
| Content availability | NOT IMPLEMENTED | Not assessed. |
| Production complexity / effort | PARTIAL | Rules/requirements/files counts and brief length; estimate is a guess, shown as such. |
| Historical campaign performance | NOT IMPLEMENTED | No history of past campaign results stored or scored. |
| Account compatibility | PARTIAL | Only "can PeakCut post to this platform"; connected accounts not compared. |
| Expected reward | PARTIAL | Pool expected share and rate-based scoring; no per-clip view forecast. |
| Information reliability | PASS | `verification`, `certainty`, `unknowns`, `last_checked`, source URL. |
| Opportunity score | PASS | Four-part score with scale in `score_parts`, `score_scale`. |
| Compare multiple campaigns | PASS | `evaluate` sorts best first; `strategy` returns picks and `left_out` with reasons. |
| Auto-prioritize by objectives | PARTIAL | Fixed weights only; no configurable objectives. |
| Reject unclear / unreliable payout | PARTIAL | Demo campaigns excluded; unknown pay gets 0 pay points and unknown notices; not a hard rejection. |

Live example (2026-12-16, public page + deep page read):

- "Fundingpips Clipping": list-only score 76.0; after `deep=true` score 84.0
  (payout 32.0/40, eligibility 25.0/25, effort 14.0/20, certainty 13.0/15, band "excellent").
- Verified public data: $4.00 per 1,000 views on Instagram, TikTok and YouTube (min $8, max $100), no application
  needed, brand not marked verified, budget left $1,684.07, 2,663 creators.
- Estimate: pool share not applicable (not a pool). Effort estimate: 4 rules, 0 requirements, 2 reference files,
  brief 260 characters; these counts are real, the work level "medium" is a guess.
- Missing: actual rule text, requirement text, the 2 reference files, deadline, any view threshold.

Strategy picks returned by the live bridge call: Fundingpips Clipping (76 -> 84), Freecash Christmas Road Trip
(68), "$3 CPM • Weight Loss Animation Clipping" (68); next step "add it to My campaigns, then make clips for it".

## Part 4: Source video discovery and acquisition

Status: PARTIAL. The system acquires a video only after the owner (or an agent) gives a YouTube, Twitch or Kick
URL, or clips a live stream that `discover.py` found. It does not search for source videos for a campaign.

| Requirement | Status | Evidence |
|---|---|---|
| Where sources are found | PARTIAL | Manual link/upload, or `discover.py` live Twitch/Kick/YouTube streamers (not campaign-driven). |
| Campaign reference links used | NOT IMPLEMENTED | Reference count only; links not extracted. |
| Relevant creators/channels found | PARTIAL | Streamer discovery and search (`discover.search`, `famous`, `top_live`); no campaign creator matching. |
| Search YouTube / other sources | NOT IMPLEMENTED | No video search by keyword; yt-dlp only fetches a given link metadata/media. |
| Title, description, metadata | PASS | `media.probe`/`info` via yt-dlp; saved in job. |
| Duration and quality | PASS | yt-dlp info/probe, format selection in job. |
| Duplicate source detection | NOT IMPLEMENTED | Same link can be given again (agents can use idempotency keys; jobs themselves do not dedupe). |
| Source suitability check | PARTIAL | `media.site_allowed` limits hosts; no campaign-specific suitability check. |
| Legal / contractual reuse check | NOT IMPLEMENTED | Nothing checks reuse rights. |
| Campaign source requirements | NOT IMPLEMENTED | Not modelled. |
| Download via yt-dlp | PASS | `jobs.py`/`media.py` download; covered by existing suites. |
| Unavailable video handling | PASS | Plain errors, tested (`tests/test_friendly_errors.py`). |
| Preserve source URL and metadata | PASS | Job source record. |
| Google Drive remote storage | NOT IMPLEMENTED | Local folder only (`studio/storage.py`). |
| Local staging for FFmpeg | PASS | Job folder and short temp render folder (`render.render_clip`). |

## Part 5: Video intelligence and clip selection

| Requirement | Status | Evidence |
|---|---|---|
| Extract audio | PASS | `jobs.py` ffmpeg audio extraction. |
| Transcript with word times | PASS | `transcribe.py` sherpa-onnx; tests `test_roman`, `test_captions`, etc. |
| Speaker identification | NOT IMPLEMENTED | No speaker diarization; facecam location only (`facecam.py`). |
| Context understanding | PASS | Transcript + title fed to AI (`brain.find_clips`); AI returns hook/title/reason. |
| Important / interesting moments | PASS | `brain.find_clips` returns scored moments; transcript-led fallback `curation.transcript_candidates`; heuristic signals `excite.py`, loudness, live chat (`brain.judge_signals`). |
| Emotional / engaging moments | PASS (AI) | Score 0-100 and reason from AI prompt; loudness/chat/reaction signals for live. |
| Scene transitions | NOT IMPLEMENTED | No scene-cut detector; `quality.motion_map` detects static screens only. |
| Conversation continuity | PARTIAL | AI given surrounding lines; sentence snapping (`brain.sentence_ends`, `_snap`). |
| Strong opening / hook | PASS | AI hook field, `brain.hook_text`, `curation.hook_supported`. |
| Clip scoring | PASS | AI score + `video_intel` readiness score (content/selection/quality/readiness). |
| Campaign compatibility in selection | PARTIAL | Min/max length, focus and hashtag hints passed to prompt; no full rule filter. |
| Avoid incomplete sentences | PASS | `brain.sentence_ends` and `_snap`; tested (`tests/test_stuck.py` etc.). |
| Avoid misleading context | PARTIAL | Prompt instruction and `hook_supported`; no systematic fact check. |
| Duplicate / overlap clips | PARTIAL | `brain._overlaps` and existing-moment filter while picking; no cross-video duplicate detection. |
| Best start/end timestamps | PASS | Sentence snapping, min/max length, renderer. |
| Rank candidates | PASS | Sorted by score, capped by `max_clips`. |
| Explain choice | PASS | Each clip has `score` and `reason`; `video_intel` exposes them and unknowns. |

Video Intelligence (`video_intel`) and Clip Selection (`brain` + `jobs`) exchange data through saved job records and
clip fields; `video_intel` does not drive selection, it reads and scores what exists.

## Part 6: Automated clip production

| Step | Status | Evidence |
|---|---|---|
| Timestamps passed to engine | PASS | Clip start/end in job -> `jobs.py` -> `render.render_clip`. |
| Segment extraction / cropping / vertical layout | PASS | ffmpeg filters, layouts, 9:16 geometry (`render.geometry`); many format tests in gate. |
| Speaker framing | PARTIAL | Facecam detection and facecam layout (`facecam.py`, `render.cam_*`); not full auto-framing of speakers. |
| Subtitles | PASS | Word-timed captions, ASS generation (`render.build_ass`), sync checks, `subtitles.validate_track`. |
| Hooks / captions | PASS | AI hook/title/description, caption styles and templates. |
| Visual template selection | PASS | `templates.py`, `styling.py`, creator style selection. |
| Audio processing | PASS | Included in pipeline/render; checks in `clipcheck`. |
| Render settings / final export | PASS | `jobs.py`, `render.py`; tested by e2e and ffmpeg suites. |
| Uses existing clipping engine | PASS | Agents call `production.start` -> `server.create_from_link` -> `jobs.py`; no mock production. |
| Multiple clips per source | PASS | `max_clips` (default and per campaign). |
| Regenerate a failed clip | PASS (manual/API) | `POST /api/jobs/{jid}/clips/{cid}/render` (rerender); job retry. The in-app loop does not auto-regenerate failed clips. |
| Preserve production history | PARTIAL | Clip `version` increments, jobs saved on disk, `production_records` stores QC decisions; no separate immutable render history table. |

## Part 7: Account branding and social identity

Status: NOT IMPLEMENTED for social account identity; PARTIAL only for clip visual branding.

- `studio/brands.py` is caption style presets only (font, size, colour, outline, words, active colour).
- Campaign branding supports a logo image, overlay text, colour, hashtags on clips (`creators.clip_extras`,
  `with_tags`).
- No code creates or suggests usernames, profile names, bios, profile pictures, banners, identity concepts, or
  per-account branding configs. No niche/audience model for accounts.
- Existing accounts can be listed and connected (OAuth), and account choice is manual. No account is created
  automatically; no owner-approved new-account setup checklist or asset pack exists.

## Part 8: Account warm-up and readiness

Status: NOT IMPLEMENTED. Evidence: search across `studio/` found no warm-up, health metrics, gradual schedule,
platform warning check or abnormal behaviour monitor.

What exists nearby: connect/disconnect and connection state (`accounts.py`), per-account posting spacing and daily
caps (`posting._next_slot`, `settings.day_limit`), campaign autopost caps (`creators._autopost`), post failure
alerts (`alerts.notify`), post history and errors (`posts.json`). There is no fake engagement or automated
interaction code anywhere; such behaviour is not present and must stay absent.

## Part 9: Campaign-specific content production

| Requirement | Status | Evidence |
|---|---|---|
| Load campaign rules profile | PARTIAL | `creators.settings_for` on job creation; manual rules only. |
| Load account branding | NOT IMPLEMENTED | No account branding exists. |
| Select compatible source videos | NOT IMPLEMENTED | Source link is given by owner/agent. |
| Select suitable clip moments | PASS | Same pipeline with campaign length/focus hints. |
| Correct format | PASS | Campaign style/layout rules override creator settings. |
| Hooks / captions | PASS | AI generated; caption style from template. |
| Required hashtags | PASS | `creators.with_tags` puts campaign tags first. |
| Required mentions | NOT IMPLEMENTED | @names from brief not applied. |
| Campaign-specific templates | PARTIAL | Style/layout/logo/overlay per campaign; no rule-derived template generator. |
| Duration restrictions | PASS | Prompt rules and `production.review`. |
| Content restrictions | NOT IMPLEMENTED | Prohibited content not checked. |
| Final compliance validation | PARTIAL | `production.review` + `selfcheck` (length, hashtags, sound/picture, title, score). |
| Different configs per campaign | PASS | My campaigns up to 40 entries each with own rules; job stores campaign key. |
| Prevent mixing rules | PASS | Rules resolved by campaign key per job; `production.plan` shows rule source; tested in campaign rules and loop tests. |

## Part 10: Quality control and final approval

| Requirement | Status | Evidence |
|---|---|---|
| Video/audio integrity, black frames, frozen picture, audio level | PASS/partial | `clipcheck.measure` checks loudness (LUFS), peak/clipping risk, black share, frozen source share; problem codes silent/quiet/loud/black/frozen. No checks for resolution/aspect, missing scenes, incorrect cropping, subtitle sync direct measurement. |
| Subtitle sync | PASS via pipeline + tests | Captions word times; `subtitles.validate_track`; existing caption tests. |
| Crop / aspect / resolution | PARTIAL | Chosen by render settings; not re-measured in QC. |
| Hook quality / context completeness | PARTIAL | AI title/hook and `hook_supported`; QC flags missing title and low score. |
| Campaign compliance | PARTIAL | Length and hashtags only. |
| Branding consistency / duplicates | NOT IMPLEMENTED | No checks. |
| Quality score | PASS | `video_intel.from_clip` readiness 0-100 with four parts; `production.review` pass/needs a look/fail. |
| Identify defects | PASS | Reasons and one fix per clip. |
| Send failed clips for regeneration | PARTIAL | Manual rerender/retry; agent loop skips failed clips instead of regenerating. |
| Reject rule violations | PARTIAL | Fails/needs a look on length, hashtags; not all rules. |
| Technical vs compliance separate | PASS | `clipcheck` technical result vs `production.review` rules checks. |

## Part 11: Publishing workflow

| # | Requirement | Status | Evidence |
|---|---|---|---|
| 11.1 | Identify connected accounts | PASS | `accounts.list_accounts`; none connected in current data. |
| 11.2 | Select account | PASS (manual) | Owner selects in UI/run; no automatic best-account pick. |
| 11.3 | Verify permissions | PARTIAL | OAuth scopes/connection checked; no pre-post permission probe. |
| 11.4 | Campaign compatibility | PARTIAL | Platform match only (account platform vs allowed); no per-account eligibility. |
| 11.5 | Final captions | PASS | `posting._caption`, title/description/hashtags. |
| 11.6 | Required hashtags | PASS | Clip hashtags carry campaign tags; YouTube adds #Shorts. |
| 11.7 | Required mentions | NOT IMPLEMENTED | No mention rule. |
| 11.8 | Publishing schedule | PASS | `posting.enqueue`, `_next_slot`, schedule route. |
| 11.9 | Daily limits | PASS | Per-account gap/cap (`day_limit`), campaign autopost caps, YouTube quota pause. |
| 11.10 | Duplicate posts prevented | PASS | `enqueue` refuses same job/clip/account when already open/posted; agent idempotency keys. |
| 11.11 | Submit media | IMPLEMENTED, NOT TESTED LIVE | YouTube resumable upload, Instagram Reels, TikTok upload code present. |
| 11.12 | Receive platform response | IMPLEMENTED, NOT TESTED LIVE | Response parsing and error mapping. |
| 11.13 | Store post id / URL | PASS | `remote_id`, `url`, `posted_at` in posts record. |
| 11.14 | Record timestamps | PASS | `posted_at`, `uploaded_at`, `due_at`. |
| 11.15 | Detect failures | PASS | Status failed, error text, alerts; YouTube states check. |
| 11.16 | Retry safely | PASS | Up to 3 tries 10 min apart; quota waits; approval re-check before each upload. |
| 11.17 | Dashboard update | PASS | Posts queue and sync bump; dashboard tests. |

Hard gate: `posting._post` calls `approvals.can_publish` before every upload; without a matching current approval
it stays scheduled and records the reason. `test_publishing` and `test_approvals` cover this. No live publish was
performed in this audit (rule: do not publish).

## Part 12: Performance analytics and learning

| Requirement | Status | Evidence |
|---|---|---|
| Collect views | PARTIAL | Every 30 min for posts < 14 days (`posting._stats`); YouTube and Instagram views fetched; **TikTok views are never collected**. |
| Likes, comments, shares, engagement, retention, watch time | NOT IMPLEMENTED | Only view counts exist. |
| Collection frequency | PASS | 1,800 s background loop. |
| Metrics tied to post | PASS | Stored on the post row (`views`). |
| Post tied to campaign | PASS | Job carries campaign; `posting.views_by_campaign` and `analytics.by_campaign`. |
| Compare clips / best posts | PASS | `analytics.top`, `by_platform`, `by_creator`, `by_campaign`, `daily`. |
| Successful hooks / formats | NOT IMPLEMENTED | No analysis of hook/format performance. |
| Publishing times evaluation | NOT IMPLEMENTED | Daily counts only; no best-time analysis. |
| Update future strategies | NOT IMPLEMENTED | No learning loop writes back to prompts, campaigns or policy. |
| Estimated rewards | PASS | `earnings.summary`: attributed views × real campaign rate; manual estimate only when campaign has no rate; demo excludes. |
| Confirmed / paid earnings | PASS (manual with evidence) | `earnings.confirm`/`pay` require reference/date/amount; stored in user `earnings.json`. No platform payout feed. |

No analytics number is invented: a post with no reported count is counted as "not reported".

## Part 13: Hermes integration verification

Full detail is in `HERMES_INTEGRATION_AUDIT.md`. Summary of live evidence:

- Hermes Agent 0.15.2 installed in `hermes/.venv` (separate Python), `mcp==1.26.0`.
- `hermes/home/config.yaml` enables server `peakcut`, command `hermes/.venv/Scripts/python.exe
  hermes/peakcut_mcp.py`, `PEAKCUT_URL=http://127.0.0.1:8765`, token in env (value not shown here).
- `hermes mcp test peakcut` now reports Connected and 22 tools discovered.
- Bridge test against a throwaway server: 11 read calls succeeded and were logged; read-only token refused
  `start_clip` and `cancel_job` with 403.
- Historical log: Dec 14 17:44:57 one `peakcut_status` tool call succeeded with a real payload; earlier call failed
  with "No agent token is set". Dec 13 initial MCP connections failed 3 times (later fixed).
- Production DB: active Hermes token never used (`last_used` NULL), 0 agent calls, PeakCut server not running now.
  So the current end-to-end link works when PeakCut runs, but no production tool call is on record yet.

Hermes vs LangGraph vs FastAPI:
- Hermes: personal operations supervisor. Natural-language chat, chooses and calls MCP tools, can inspect status,
  jobs, campaigns, evaluations, plans, reviews, approvals, posts, analytics, earnings; can start videos, ask for
  approval, schedule approved posts. No own database of business facts; every action goes through PeakCut's door.
  Requested features not reachable by Hermes: in-app agent-loop runs (no MCP tool for them), campaign rule editing,
  branding, warm-up, learning.
- LangGraph: NOT PRESENT. No graph, state, checkpoint, routing or recovery engine from LangGraph. The in-app loop
  (`studio/agentloop.py`) is a custom sequential stage machine with its own DB checkpoints and retry rules.
- FastAPI/PeakCut: executes media, platform and data operations.

## Part 14: Fully autonomous mode

| Stage | Autonomy today |
|---|---|
| Campaign discovery | Runs when called (agent or dashboard); not scheduled. |
| Campaign evaluation | Automatic and read-only (`campaigns_evaluate`, `strategy`). |
| Campaign selection | Manual in UI; the in-app loop can pick the top strategy campaign when given a link and no campaign (partial). |
| Rules extraction | Automatic only for hashtags/counts; full rules need owner. |
| Strategy creation | Ranking strategy only; no content/branding strategy. |
| Source video discovery | Manual link/upload; not autonomous per campaign. |
| Video analysis | Automatic once a job runs. |
| Clip selection | Automatic (AI + rules). |
| Clip production | Automatic once a job runs; start approval required for loop/run. |
| Branding application | Clip logo/overlay automatic if set; account branding absent. |
| Quality control | Automatic self-check in loop; review API; no auto-regenerate. |
| Publishing eligibility | Automatic (approval + policy). |
| Authorized publishing | Automatic after approval via queue; owner start gate always required; auto-approve needs owner-enabled policy, owner-approved start, score, daily cap, campaign allowlist. |
| Performance analytics | Views automatic every 30 min (YT/IG only) and loop review stage. |
| Earnings tracking | Estimate automatic for rated real campaigns; confirmed/paid manual with evidence. |
| Hermes reporting | On request via chat/tools; no scheduled Hermes report. |

Verdict: partial autonomy from a given video link through approving, scheduling and analytics. Not autonomous in
campaign-to-source discovery, full rules, branding, warm-up, learning and earnings confirmation.

## Part 15: Human-in-the-loop mode

| Owner control | Status | Mechanism |
|---|---|---|
| Campaign selection / rules | PASS | My campaigns UI/API, per-campaign rules, ready flag. |
| Campaign strategy | PARTIAL | Owner sees strategy and acts; no plan editor/approval record. |
| Source video selection | PASS | Link/upload/job ids in UI and agent loop. |
| Clip selection | PASS | Review clips, edit, render again, drop. |
| Branding configuration | PARTIAL | Logo/overlay/hashtag/colour per campaign and caption presets; no account branding. |
| Final clip quality | PASS | Approvals with snapshot hash; edit after approval invalidates it. |
| Publishing | PASS | Approve/reject/withdraw; queue schedule/post now/pause; posting re-checks approval. |
| Regeneration | PASS (UI/API) | Rerender, job retry; not from Hermes. |
| Account authorization | PASS | OAuth connect/remove. |
| Run start / stop | PASS | Every video needs owner start approval; stop between stages; waiting runs resume after approval. |
| Edit / resume | PASS | Approval answer resumes waiting loop; rerender; policy edits. |

Tested by `test_approvals`, `test_agentloop`, `test_dashboard`, `test_publishing`, `test_campaign_rules`.

## Part 16: End-to-end test scenario (executed vs simulated)

Scenario: "Fundingpips Clipping" (real public campaign) with a synthetic gaming clip as source media.

| Step | Mode | Result |
|---|---|---|
| 1. Discovery | Executed live | Content Rewards listing returned real campaigns; Fundingpips listed. |
| 2. Details retrieval | Executed live | `detail` read public brief (260 chars), 3 platform payouts, counts 4/0/2. |
| 3. Rules extraction | Executed live (limits shown) | Only public brief and counts; rule text and 2 files not exposed publicly. |
| 4. Evaluation | Executed live | List score 76.0; deep score 84.0 with four parts; unknowns empty after deep, but rule content still absent. |
| 5. Selection | Would be owner action | Add to My campaigns (`for_creator` path covered by tests with stand-ins). |
| 6-8. Source discovery/metadata/analysis | Simulated / pipeline tests | Source link must be supplied; yt-dlp metadata and transcription tested by existing suites/synthetic media; no live AI key configured (AI ready false in last real status). |
| 9. Moment selection | Pipeline verified by tests | AI selection and fallbacks covered by brain/curation tests; not run live here. |
| 10. Clip production | Pipeline verified by tests | Real ffmpeg engine; e2e suite and render suites passed in gate. |
| 11. Branding | Partial | Clip logo/overlay/hashtags configurable; no account branding. |
| 12. QC | Pipeline verified by tests | `clipcheck` + `production.review` + loop selfcheck tested. |
| 13. Publishing prep | Verified via tests | Approval snapshot, schedule queue, duplicate rules tested. |
| 14. Publishing simulation | Verified via tests only | No live account connected; no real publish allowed or done. |
| 15. Analytics record | Verified live on empty data + tests | Analytics/earnings tools returned real empty structures; logic tested with fake posts. |
| 16. Earnings record | Verified via tests | Estimate/confirm/pay rules tested; no live earnings. |
| 17. Hermes report | Executed live on throwaway server | `peakcut_status`, `peakcut_analytics`, `peakcut_earnings`, `peakcut_campaigns_evaluate/strategy` returned real results over MCP. |

## Part 17: Master checklist

See `AGENT_CAPABILITY_MATRIX.md` for the full requirement table with IDs, agents, files, functions, tools,
dependencies, status, tests, evidence, missing work and priority.

## Part 18: Reports

1. `docs/audit/END_TO_END_WORKFLOW_AUDIT.md` (this file)
2. `docs/audit/CAMPAIGN_TO_PUBLISHING_FLOW.md`
3. `docs/audit/AGENT_CAPABILITY_MATRIX.md`
4. `docs/audit/HERMES_INTEGRATION_AUDIT.md`
5. `docs/audit/AUTONOMOUS_MODE_READINESS.md`
6. `docs/audit/HUMAN_IN_THE_LOOP_AUDIT.md`
7. `docs/audit/END_TO_END_TEST_REPORT.md`
8. `docs/audit/FINAL_GAP_ANALYSIS.md`

## Parts 19: Direct answers to the final questions

See `FINAL_GAP_ANALYSIS.md` section "Answers to the 20 final questions".

## Overall status summary

- Implemented and verified: campaign public discovery and scoring, video analysis/clipping pipeline, QC checks,
  approvals with snapshot hashing, posting queue with approval gate and duplicate prevention, analytics views and
  honest four-number earnings, agent tool door with permissions/logging/idempotency, in-app loop with start gate
  and policy auto-approve, Hermes MCP bridge and tool discovery.
- Partial: campaign rules intelligence, source discovery, campaign compliance checks, account readiness-adjacent
  limits, analytics depth, Hermes use of in-app loop.
- Not implemented: LangGraph orchestration, campaign deadlines/reference files/PDF rules, legal reuse checks,
  Google Drive storage, social account branding, warm-up/health management, hooks/formats learning, TikTok views,
  scheduled autonomous campaign sourcing.
- Blocked / owner action: live social publishing needs connected accounts and owner authorization (none connected,
  deliberately not tested live); Whop live needs API key; full end-to-end live run needs a working AI key and
  network/media; Hermes production calls need PeakCut running and a verified token.
