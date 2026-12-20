# Agent Capability Matrix (Master Checklist)

Status values: `[PASS]` implemented and verified; `[PARTIAL]` partially implemented; `[NOT IMPLEMENTED]`;
`[MOCK]` placeholder/simulated; `[BLOCKED]` external dependency or environment; `[OWNER ACTION]` needs owner
authorization. "Verified" means code inspection plus a passing test or a live call observed in this audit; a
file or class existing alone is never marked PASS.

Test legend: GATE = full repository gate run (88 suites, 1,993 checks, 101 unittest cases, 0 failures/errors);
LIVE = throwaway PeakCut server + Hermes bridge call made in this audit; unit suite name = suite passed in GATE.
No live social account was connected or published to.

Default responsible agents: CI = Campaign Intelligence (`studio/campaign_intel.py`); CR = Content Rewards reader
(`studio/campaigns.py`); VI = Video Intelligence (`studio/video_intel.py`); PR = Production/QC
(`studio/production.py`, `clipcheck.py`, `quality.py`); AP = Approvals (`studio/approvals.py`); PB = Publishing
(`studio/posting.py`, `accounts.py`); AN = Analytics/Earnings (`analytics.py`, `earnings.py`); AD = Agent Door
(`agenttools.py`); AL = In-app Agent Loop (`agentloop.py`); HM = Hermes bridge (`hermes/peakcut_mcp.py`);
PI = Pipeline (`jobs.py`, `brain.py`, `transcribe.py`, `render.py`, `creators.py`).

## Part 1: Complete campaign discovery

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 1.1 | Campaign platforms integrated | CR, WHOP | [PARTIAL] | test_campaigns, test_whop, LIVE | Content Rewards public page live; Whop API only with key (no key); Whop 23 demo entries marked demo; manual My campaigns. No other sources. |
| 1.2 | Automatic discovery | CR | [PARTIAL] | LIVE | `campaigns.listing` fetches on call; no background campaign scheduler. |
| 1.3 | Schedule or manual trigger | CR, HM | [PARTIAL] | code | On-demand from dashboard/agent tools; 30-min shared cache; no cron/schedule. |
| 1.4 | Retrieve listings | CR | [PASS] | LIVE | `_fetch` + `parse`; 4 real campaigns scored. |
| 1.5 | Retrieve individual details | CR | [PARTIAL] | LIVE | `detail`/`parse_detail`; only public page. |
| 1.6 | Names, descriptions, budgets, CPM, payouts, deadlines | CR | [PARTIAL] | LIVE, test_campaigns | All read except deadlines/expiry (not in record). |
| 1.7 | Eligibility requirements | CI/CR | [PARTIAL] | LIVE, test_campaign_intel | `apply`/approval flag, requirement count; requirement text not read. |
| 1.8 | Supported platforms | CR | [PASS] | LIVE | `platforms` parsed; live list Instagram/TikTok/YouTube. |
| 1.9 | Campaign restrictions | CI | [NOT IMPLEMENTED] | - | No restriction field or extraction. |
| 1.10 | Reference videos / examples | CR | [PARTIAL] | LIVE | Only count of reference files; files not opened. |
| 1.11 | Campaign expiration | CR/CI | [NOT IMPLEMENTED] | - | No deadline parsed or checked. |
| 1.12 | Duplicate campaigns | CR/CI | [PARTIAL] | test_campaign_intel | Dedupe by id within listing; upsert by source:id; no cross-source dedupe. |
| 1.13 | Update on source change | CI | [PASS] | test_campaign_intel | `save` upserts record; cache 30 min; `first_seen` kept. |
| 1.14 | Source URLs and verification timestamps | CI | [PASS] | test_campaign_intel, LIVE | `source_url`, `last_checked`, `last_checked_text`, `verification`. |
| 1.15 | Hermes can request discovery | HM/AD | [PASS] | LIVE | `peakcut_campaigns`, `peakcut_campaigns_evaluate`, `peakcut_campaigns_strategy` live via bridge. |

## Part 2: Campaign rules and requirements intelligence

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 2.1 | Open details page | CR | [PASS] | LIVE | `campaigns._fetch_detail`. |
| 2.2 | Read complete brief | CR | [PARTIAL] | LIVE | Public description; joined-only content unavailable (stated in code). |
| 2.3 | Extract all rules | CI/CR/creators | [PARTIAL] | test_campaign_rules | Hashtags and @name helper; rule text not parsed. |
| 2.4 | Eligible / prohibited content | CI | [NOT IMPLEMENTED] | - | No model. |
| 2.5 | Content requirements | CR/creators | [PARTIAL] | test_campaign_rules | Free brief stored; owner rules; no extraction. |
| 2.6 | Min / max clip duration | creators/PR | [PARTIAL] | test_campaign_rules, test_production | Manual rules `min_len`/`max_len`; enforced; not extracted from brief. |
| 2.7 | Required hashtags | creators/PI | [PARTIAL] | test_campaign_rules | Suggested from brief; enforced on clips and QC. |
| 2.8 | Caption requirements | PI/templates | [PARTIAL] | gate caption suites | Style/template; no brief-driven caption rule. |
| 2.9 | Tagging / mention requirements | CR/PB | [PARTIAL] | code | `campaigns.read_brief` finds names; not stored/applied to posts. |
| 2.10 | Platform requirements | CI/PB | [PARTIAL] | test_campaign_intel | Platform list used for scoring; account platform match at posting. |
| 2.11 | Account eligibility | PB | [PARTIAL] | test_publishing | Platform/connection checks; no per-account eligibility rule. |
| 2.12 | Originality requirements | PR | [NOT IMPLEMENTED] | - | No originality or duplicate-content check. |
| 2.13 | Prohibited editing practices | PR | [NOT IMPLEMENTED] | - | No rule model. |
| 2.14 | Payout conditions | CI/CR | [PARTIAL] | LIVE | Rate/pool/min/max; conditions text not extracted. |
| 2.15 | View thresholds / engagement | CI/PR | [NOT IMPLEMENTED] | - | No threshold rule. |
| 2.16 | Campaign deadlines | CR/CI | [NOT IMPLEMENTED] | - | Absent. |
| 2.17 | PDFs / documents / reference files | CR/CI | [NOT IMPLEMENTED] | - | Files only counted. |
| 2.18 | Structured rules profile | CI/creators | [PARTIAL] | test_campaign_intel, test_campaign_rules | Identity/source/description/payout/eligibility flags/counts/certainty + My-campaign rules. Missing: eligibility text, prohibited content, mentions, payout conditions, deadlines, reference material, rule verification. |

## Part 3: Campaign evaluation and selection

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 3.1 | Evaluate actual budget | CI | [PASS] | LIVE | budget/left/creators read; scoring by pay. |
| 3.2 | Payout structure | CI | [PASS] | LIVE | Rate per 1,000, pool share, per-platform payouts. |
| 3.3 | Remaining budget | CI | [PASS] | LIVE | `budget_left`; pool expected share. |
| 3.4 | Campaign duration | CI | [NOT IMPLEMENTED] | - | No duration/deadline. |
| 3.5 | Eligibility | CI | [PARTIAL] | test_campaign_intel | Application flag/platforms only. |
| 3.6 | Competition | CI | [PARTIAL] | code | Creator count used for pool share only. |
| 3.7 | Content availability | CI | [NOT IMPLEMENTED] | - | Not assessed. |
| 3.8 | Production complexity / effort | CI | [PARTIAL] | LIVE | Counts + brief length; heuristic. |
| 3.9 | Historical campaign performance | CI | [NOT IMPLEMENTED] | - | No history store. |
| 3.10 | Account compatibility | CI/PB | [PARTIAL] | code | Postable platform vs PeakCut; connected accounts not checked. |
| 3.11 | Expected reward | CI | [PARTIAL] | code | Pool share estimate; no view forecast. |
| 3.12 | Information reliability | CI | [PASS] | test_campaign_intel | Certainty, verification, unknowns, last checked. |
| 3.13 | Opportunity score | CI | [PASS] | test_campaign_intel, LIVE | 40/25/20/15 parts; score_scale. |
| 3.14 | Compare multiple campaigns | CI | [PASS] | LIVE | Sorted list; strategy picks and left_out. |
| 3.15 | Auto-prioritize by objectives | CI | [PARTIAL] | code | Fixed weights; not configurable. |
| 3.16 | Reject unclear/unreliable pay | CI | [PARTIAL] | test_campaign_intel | Demo excluded, unknown pay = 0 points, warnings; no hard reject. |
| 3.17 | Real example | CI | [PASS] | LIVE | Fundingpips 76 list -> 84 deep; parts 32/25/14/13. |

## Part 4: Source video discovery and acquisition

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 4.1 | Where source videos are found | PI/discover | [PARTIAL] | LIVE status | Owner link/upload or live streamer discovery; not campaign-driven. |
| 4.2 | Use campaign reference links | CR/PI | [NOT IMPLEMENTED] | - | No reference links extracted. |
| 4.3 | Find relevant creators/channels | discover | [PARTIAL] | gate discover suites | Streamer search/famous/live lists; no campaign matching. |
| 4.4 | Search YouTube / authorized sources | PI | [NOT IMPLEMENTED] | - | No keyword video search. |
| 4.5 | Title/description/metadata | media/jobs | [PASS] | gate media suites | yt-dlp info saved in job. |
| 4.6 | Duration and quality | media/jobs | [PASS] | gate media suites | Probe/format data. |
| 4.7 | Duplicate source detection | PI | [NOT IMPLEMENTED] | - | Same URL can start again; agents can use idempotency key. |
| 4.8 | Source suitability | PR/PI | [PARTIAL] | code | `media.site_allowed`; no campaign suitability. |
| 4.9 | Legal/contractual reuse check | - | [NOT IMPLEMENTED] | - | Nothing checks rights. |
| 4.10 | Campaign source requirements | CI | [NOT IMPLEMENTED] | - | Not modelled. |
| 4.11 | Download via yt-dlp | PI | [PASS] | GATE | `media.py`/`jobs.py`; tested. |
| 4.12 | Unavailable video handling | PI | [PASS] | test_friendly_errors | Plain error messages. |
| 4.13 | Preserve source URL/metadata | PI | [PASS] | gate suites | Job source record. |
| 4.14 | Google Drive remote storage | storage | [NOT IMPLEMENTED] | - | Local folder only. |
| 4.15 | Local staging for FFmpeg | render/jobs | [PASS] | GATE render suites | Short temp folder path. |

## Part 5: Video intelligence and clip selection

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 5.1 | Extract audio | PI | [PASS] | GATE | ffmpeg audio in jobs. |
| 5.2 | Transcripts | transcribe | [PASS] | GATE caption/roman suites | sherpa-onnx word times. |
| 5.3 | Speaker identification | facecam | [NOT IMPLEMENTED] | - | No diarization; facecam only. |
| 5.4 | Understand context | brain | [PASS] | GATE brain suites | Transcript/title to AI. |
| 5.5 | Important moments | brain/curation | [PASS] | GATE | AI + transcript candidates. |
| 5.6 | Interesting statements | brain/curation | [PASS] | GATE | AI scoring; markers heuristic. |
| 5.7 | Emotional/engaging signals | brain/excite/live | [PASS] | GATE | Loudness z-score, chat, excitement weights, AI. |
| 5.8 | Scene transitions | - | [NOT IMPLEMENTED] | - | Only static-screen map in `quality.py`. |
| 5.9 | Conversation continuity | brain | [PARTIAL] | GATE | Surrounding lines and sentence snapping; no continuity model. |
| 5.10 | Strong opening / hook | brain/curation | [PASS] | GATE | Hook + `hook_supported`. |
| 5.11 | Potential clip scores | brain/VI | [PASS] | GATE | AI score + readiness score. |
| 5.12 | Campaign compatibility | PI/PR | [PARTIAL] | test_campaign_rules | Length/focus/tags; not all rules. |
| 5.13 | Avoid incomplete sentences | brain | [PASS] | test_stuck etc. | `sentence_ends`, `_snap`. |
| 5.14 | Avoid misleading context | brain | [PARTIAL] | GATE | Prompt + hook support; no fact check. |
| 5.15 | Duplicate/overlap clips | brain | [PARTIAL] | GATE | Overlap filter while picking; no cross-video check. |
| 5.16 | Best start/end timestamps | brain/render | [PASS] | GATE | Snap and render. |
| 5.17 | Rank candidates | brain | [PASS] | GATE | Sort by score, cap max_clips. |
| 5.18 | Explain chosen moment | brain/VI | [PASS] | GATE | `reason`, `score`, certainty/unknowns. |
| 5.19 | VI and selection communication | VI/PI | [PARTIAL] | GATE | VI reads saved jobs after pipeline; it does not steer AI. |

## Part 6: Automated clip production

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 6.1 | Timestamps passed | PI | [PASS] | GATE e2e | jobs -> render_clip. |
| 6.2 | Segment extraction | render | [PASS] | GATE render/e2e | ffmpeg. |
| 6.3 | Aspect ratio selection | render | [PASS] | GATE split/neon | Layouts/geometry. |
| 6.4 | Vertical formatting | render | [PASS] | GATE e2e | 1080x1920 geometry. |
| 6.5 | Cropping | render | [PASS] | GATE | Crop/filter. |
| 6.6 | Speaker framing | facecam | [PARTIAL] | test_facecam | Facecam detection/layout; not full speaker framing. |
| 6.7 | Subtitles generation | render/subtitles | [PASS] | GATE | ASS from word times. |
| 6.8 | Subtitle sync verification | subtitles/tests | [PASS] | GATE | `validate_track`; caption tests. |
| 6.9 | Hooks | brain/render | [PASS] | GATE | AI hook rendered. |
| 6.10 | Captions | render/styling | [PASS] | GATE | Styles/captions. |
| 6.11 | Visual templates | templates | [PASS] | test_templates | Per creator/campaign template. |
| 6.12 | Audio processing | jobs/render | [PASS] | GATE | Pipeline audio. |
| 6.13 | Render settings | render/config | [PASS] | GATE | Encoder fallback tested. |
| 6.14 | Final export | jobs | [PASS] | GATE | Clip files saved. |
| 6.15 | Uses existing engine | AL/PR | [PASS] | GATE | `production.start` -> `create_from_link` -> jobs. |
| 6.16 | Multiple clips per source | PI | [PASS] | GATE | `max_clips`. |
| 6.17 | Regenerate failed clip | AL/PR | [PARTIAL] | GATE | API `rerender` and retry exist; loop does not auto-regenerate. |
| 6.18 | Preserve production history | PI/PR | [PARTIAL] | test_production | Clip versions and QC records; no immutable render log. |
| 6.19 | No mock results | AL | [PASS] | GATE | Calls real routes/engine. |

## Part 7: Account branding and social identity

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 7.1 | Identify connected accounts | accounts/PB | [PASS] | test_connect | `list_accounts`; none currently connected. |
| 7.2 | Choose appropriate account | PB | [PARTIAL] | code | Manual selection; platform check only. |
| 7.3 | Account niche/audience | - | [NOT IMPLEMENTED] | - | No model. |
| 7.4 | Campaign branding strategy | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.5 | Username suggestions | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.6 | Profile name suggestions | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.7 | Bio/description suggestions | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.8 | Profile picture suggestion | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.9 | Branding concepts | - | [NOT IMPLEMENTED] | - | Absent. |
| 7.10 | Banners / visual identity assets | - | [NOT IMPLEMENTED] | - | No generation. |
| 7.11 | Consistent colours/typography on clips | brands/templates | [PARTIAL] | test_templates | Caption presets + per-campaign colour/logo/overlay. |
| 7.12 | Reusable templates | templates | [PASS] | test_templates | Clip visual templates, not account identity templates. |
| 7.13 | Branding consistency across posts | - | [NOT IMPLEMENTED] | - | Not checked. |
| 7.14 | Store branding config per account | - | [NOT IMPLEMENTED] | - | Only caption brands (global presets). |
| 7.15 | No auto account creation; owner setup pack | - | [NOT IMPLEMENTED] | - | No creation code (good) and no asset/instruction pack. |

## Part 8: Account warm-up and readiness

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 8.1 | Check connection status | accounts | [PASS] | test_connect | Connected list, OAuth state. |
| 8.2 | Profile completeness | - | [NOT IMPLEMENTED] | - | Absent. |
| 8.3 | Verify permissions | accounts | [PARTIAL] | test_connect | OAuth scopes/connection; no live permission probe before post. |
| 8.4 | Platform restrictions/warnings | - | [NOT IMPLEMENTED] | - | No warning reader (except TikTok unaudited handled at post time). |
| 8.5 | Publishing history | posting | [PASS] | test_publishing | Posts per account with status/time/error. |
| 8.6 | Account publishing limits | posting/creators | [PARTIAL] | test_posting? GATE | Global `day_limit`, gap/cap, campaign autopost caps; not per-account configured warm-up caps. |
| 8.7 | Health indicators | - | [NOT IMPLEMENTED] | - | Only failure alerts. |
| 8.8 | Gradual publishing schedule | posting | [PARTIAL] | GATE | Spacing/daily caps exist, not a warm-up plan. |
| 8.9 | Monitor publishing errors | posting/alerts | [PASS] | test_publishing | Error field, retries, alerts notify. |
| 8.10 | Suspicious/abnormal behaviour | - | [NOT IMPLEMENTED] | - | Absent. No fake engagement exists. |
| 8.11 | Readiness affects campaign/publishing | - | [NOT IMPLEMENTED] | - | No readiness signal beyond caps/platform. |

## Part 9: Campaign-specific content production

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 9.1 | Load campaign rules profile | PR/PI | [PARTIAL] | test_campaign_rules | `creators.settings_for` manual rules. |
| 9.2 | Load account branding | - | [NOT IMPLEMENTED] | - | Absent. |
| 9.3 | Select compatible sources | - | [NOT IMPLEMENTED] | - | Manual link. |
| 9.4 | Select suitable moments | PI | [PASS] | GATE | Same selection with campaign hints. |
| 9.5 | Correct format | render/templates | [PASS] | test_templates | Layout/style rules. |
| 9.6 | Appropriate hooks | brain | [PASS] | GATE | AI hook. |
| 9.7 | Captions | render | [PASS] | GATE | AI fix + styles. |
| 9.8 | Required hashtags | creators/PI | [PASS] | test_campaign_rules | `with_tags` puts campaign tags first. |
| 9.9 | Required mentions | PB | [NOT IMPLEMENTED] | - | Not applied. |
| 9.10 | Campaign-specific templates | templates/creators | [PARTIAL] | test_templates | Style/layout/logo/overlay; no rule-driven asset generation. |
| 9.11 | Duration restrictions | PI/PR | [PASS] | test_production | Prompt + review. |
| 9.12 | Content restrictions | PR | [NOT IMPLEMENTED] | - | Prohibited content not checked. |
| 9.13 | Final compliance validation | PR/AL | [PARTIAL] | test_production, test_agentloop | Length, hashtags, checks, title, score. |
| 9.14 | Different configs per campaign | creators | [PASS] | test_campaign_rules | Up to 40 campaigns, own rules each. |
| 9.15 | Prevent mixing rules | creators/jobs | [PASS] | test_campaign_rules | Job stores campaign key; rules resolved per key. |

## Part 10: Quality control and final approval

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 10.1 | Video integrity | clipcheck | [PARTIAL] | GATE | Black/frozen checks; no decode integrity summary. |
| 10.2 | Audio integrity | clipcheck | [PASS] | GATE | LUFS/peak/silent/quiet/loud. |
| 10.3 | Subtitle sync | subtitles/render | [PASS] | GATE | Word-timed captions; validated. |
| 10.4 | Clip duration | PR/VI | [PASS] | test_production | Rules check + readiness. |
| 10.5 | Aspect ratio | render | [PASS] production | [not re-measured in QC] | Geometry tests. |
| 10.6 | Resolution | render | [PARTIAL] | GATE | Set at render; QC does not measure. |
| 10.7 | Black frames | clipcheck | [PASS] | GATE | blackdetect share. |
| 10.8 | Missing scenes | - | [NOT IMPLEMENTED] | - | No scene completeness check. |
| 10.9 | Audio clipping | clipcheck | [PASS] | GATE | True peak threshold. |
| 10.10 | Incorrect cropping | - | [NOT IMPLEMENTED] | - | Not measured. |
| 10.11 | Hook quality | PR/brain | [PARTIAL] | GATE | Missing title flagged; hook_supported heuristic; score threshold. |
| 10.12 | Context completeness | brain/PR | [PARTIAL] | GATE | Sentence snapping; no systematic check. |
| 10.13 | Campaign compliance | PR | [PARTIAL] | test_production | Duration + hashtags only. |
| 10.14 | Branding consistency | - | [NOT IMPLEMENTED] | - | Absent. |
| 10.15 | Duplicate content | - | [NOT IMPLEMENTED] | - | No cross-clip duplicate check. |
| 10.16 | Platform compatibility | render/accounts | [PARTIAL] | test_publishing | Platform upload formats implemented; no preflight spec check. |
| 10.17 | Quality score | VI/PR | [PASS] | test_video_intel, test_production | 0-100 readiness + decision. |
| 10.18 | Identify specific defects | PR/clipcheck | [PASS] | test_production | Reason + fix per clip. |
| 10.19 | Send back for regeneration | AL/PR | [PARTIAL] | test_agentloop | Manual rerender/retry; loop skips failures. |
| 10.20 | Reject rule violations | AP/PR | [PARTIAL] | test_production | Length/tags fail or need look; not all rules. |
| 10.21 | Technical vs compliance separate | PR | [PASS] | test_production | clipcheck vs rules checks. |

## Part 11: Publishing workflow

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 11.1 | Identify connected accounts | PB | [PASS] | test_connect | `accounts.list_accounts`; none currently connected. |
| 11.2 | Select account | PB | [PASS] | test_publishing | Owner selects; queue uses it. |
| 11.3 | Verify permissions | accounts | [PARTIAL] | test_connect | OAuth scopes; no preflight probe. |
| 11.4 | Verify campaign compatibility | PB | [PARTIAL] | code | Platform type only. |
| 11.5 | Final captions | posting | [PASS] | test_publishing | `_caption` + title. |
| 11.6 | Required hashtags | posting/creators | [PASS] | test_publishing | Clip tags carried; YouTube #Shorts. |
| 11.7 | Required mentions | PB | [NOT IMPLEMENTED] | - | Absent. |
| 11.8 | Publishing schedule | posting | [PASS] | test_post_schedule, test_publishing | `enqueue`, `_next_slot`, schedule route. |
| 11.9 | Daily limits | posting | [PASS] | GATE | gap/cap/day_limit, YouTube quota pause. |
| 11.10 | Duplicate prevention | posting/AD | [PASS] | test_publishing, test_agent_tools | Queue refusal + idempotency keys. |
| 11.11 | Submit media | accounts | [BLOCKED] | code only | Real APIs implemented; no connected account/owner authorization; not tested live. |
| 11.12 | Receive platform responses | accounts/posting | [BLOCKED] | code only | Same. |
| 11.13 | Store post ID/URL | posting | [PASS] | test_publishing | `remote_id`, `url`. |
| 11.14 | Record timestamps | posting | [PASS] | test_publishing | `posted_at`, `uploaded_at`, `due_at`. |
| 11.15 | Detect failures | posting | [PASS] | test_publishing | Failed status, error, YouTube state checks. |
| 11.16 | Retry safely | posting | [PASS] | test_publishing | 3 tries/10 min; quota waits; approval re-check. |
| 11.17 | Update dashboard | posting/server | [PASS] | test_dashboard, test_publishing | Queue API + sync bump. |
| 11.18 | Do not publish in audit | all | [PASS] | observed | No publish performed. |

## Part 12: Performance analytics and learning

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 12.1 | Collect views | posting/AN | [PARTIAL] | GATE | Every 30 min for 14 days; YouTube + Instagram; TikTok missing. |
| 12.2 | Likes | - | [NOT IMPLEMENTED] | - | Not collected. |
| 12.3 | Comments | - | [NOT IMPLEMENTED] | - | Not collected. |
| 12.4 | Shares | - | [NOT IMPLEMENTED] | - | Not collected. |
| 12.5 | Engagement | - | [NOT IMPLEMENTED] | - | Not computed. |
| 12.6 | Retention | - | [NOT IMPLEMENTED] | - | Not collected. |
| 12.7 | Watch time | - | [NOT IMPLEMENTED] | - | Not collected. |
| 12.8 | Campaign performance | AN | [PASS] | test_publishing | `by_campaign`. |
| 12.9 | Account performance | AN | [PARTIAL] | code | Per platform/creator; account names in rows; no account totals. |
| 12.10 | Clip performance | AN | [PASS] | test_publishing | `top` posts with views. |
| 12.11 | Metrics tied to individual posts | posting | [PASS] | test_publishing | Views on post row. |
| 12.12 | Posts tied to campaigns | posting/jobs | [PASS] | test_publishing | Post carries job/campaign. |
| 12.13 | Compare clips | AN | [PASS] | test_publishing | Top/group summaries. |
| 12.14 | Successful hooks | - | [NOT IMPLEMENTED] | - | No analysis. |
| 12.15 | Successful formats | - | [NOT IMPLEMENTED] | - | No analysis. |
| 12.16 | Publishing times evaluation | - | [NOT IMPLEMENTED] | - | No best-time analysis. |
| 12.17 | Update future strategies | - | [NOT IMPLEMENTED] | - | No feedback loop. |
| 12.18 | Record estimated rewards | earnings | [PASS] | test_earnings | Views × real rate only; demo excluded. |
| 12.19 | Confirmed and paid earnings | earnings | [PASS] | test_earnings | Manual with required evidence. |
| 12.20 | No fabricated analytics/earnings | posting/AN | [PASS] | test_publishing, test_earnings | "not reported" handling; four numbers separate. |

## Part 13: Hermes integration verification

| ID | Requirement | Owner | Status | Test | Evidence / missing |
|---|---|---|---|---|---|
| 13.1 | Hermes talks to app | HM/AD | [PASS] | LIVE | Bridge calls 11 read tools on throwaway server. |
| 13.2 | Access MCP tools | HM | [PASS] | LIVE | `hermes mcp test peakcut`: 22 tools discovered. |
| 13.3 | Inspect system status | HM | [PASS] | LIVE, state.db | `peakcut_status` returned real payload; production log shows Dec 14 success. |
| 13.4 | Discover campaigns | HM | [PASS] | LIVE | `campaigns_evaluate/strategy` live; `campaigns` tool. |
| 13.5 | Request campaign evaluation | HM | [PASS] | LIVE | `peakcut_campaigns_evaluate`. |
| 13.6 | Start LangGraph workflow | - | [NOT IMPLEMENTED] | - | No LangGraph. |
| 13.7 | Monitor workflow execution | HM | [PARTIAL] | LIVE | Jobs/status monitor; no in-app run tools. |
| 13.8 | Inspect agent results | HM | [PASS] | LIVE | `videos_evaluate`, `clips_strategy`, `production_review`, `posts_queue`. |
| 13.9 | Identify failed workflows | HM | [PARTIAL] | LIVE | Failed jobs/posts visible; no agent-loop run listing. |
| 13.10 | Request safe retries | HM | [PASS] | LIVE/test_agent_tools | `peakcut_retry_job`, idempotency keys. |
| 13.11 | Access analytics | HM | [PASS] | LIVE | `peakcut_analytics`. |
| 13.12 | Retrieval of earnings reports | HM | [PASS] | LIVE | `peakcut_earnings`. |
| 13.13 | Daily summaries | HM | [PARTIAL] | code | Can compose on request; no scheduled Hermes digest. |
| 13.14 | Natural-language instructions | HM | [PASS] | state.db | Hermes chat sessions; Gemini configured. |
| 13.15 | Coordinate multiple workflows | - | [NOT IMPLEMENTED] | - | No workflow coordinator; one in-app run at a time, not reachable by Hermes. |
| 13.16 | Permissions restricted | AD | [PASS] | LIVE, test_agent_tools | Scopes; read-only refused write (403); no approve/delete/settings. |
| 13.17 | Resume/monitor long tasks | HM | [PARTIAL] | LIVE | Poll job status; no run resumption. |
| 13.18 | Preserve context across sessions | HM | [PASS] | state.db | 8 sessions, 78 messages persisted; memory/session search are Hermes features not audited. |
| 13.19 | Secrets not exposed | HM | [PASS] | observed | Token only via env/file; call log stores no token; report redacts. |

## Part 14: Fully autonomous mode

| ID | Stage | Autonomy | Status |
|---|---|---|---|
| 14.1 | Campaign discovery | On call only | [PARTIAL] |
| 14.2 | Campaign evaluation | Automatic | [PASS] |
| 14.3 | Campaign selection | Owner; loop pick partial | [PARTIAL] |
| 14.4 | Rules extraction | Hashtags/counts only | [PARTIAL] |
| 14.5 | Strategy creation | Ranking only | [PARTIAL] |
| 14.6 | Source discovery | Manual | [NOT IMPLEMENTED] |
| 14.7 | Video analysis | Automatic once started | [PASS] |
| 14.8 | Clip selection | Automatic | [PASS] |
| 14.9 | Clip production | Automatic after owner start | [PARTIAL] |
| 14.10 | Branding application | Clip overlay only | [PARTIAL] |
| 14.11 | Quality control | Automatic self-check | [PASS] |
| 14.12 | Publishing eligibility | Automatic | [PASS] |
| 14.13 | Authorized publishing | Automatic after approval/owner start | [PARTIAL] |
| 14.14 | Performance analytics | YT/IG views automatic | [PARTIAL] |
| 14.15 | Earnings tracking | Estimate auto; evidence manual | [PARTIAL] |
| 14.16 | Hermes reporting | On request | [PARTIAL] |
| 14.17 | Limits and platform rules enforced | Caps, approval, policy, rate limit | [PASS] |

## Part 15: Human-in-the-loop mode

| ID | Control | Status | Test | Mechanism |
|---|---|---|---|---|
| 15.1 | Campaign selection | [PASS] | test_campaign_rules | My campaigns UI/API. |
| 15.2 | Campaign strategy | [PARTIAL] | - | Strategy shown; no plan approval/edit record. |
| 15.3 | Source video selection | [PASS] | test_agentloop, test_e2e | Link, upload, job id. |
| 15.4 | Clip selection | [PASS] | GATE | Edit/rerender/drop. |
| 15.5 | Branding configuration | [PARTIAL] | test_templates | Clip logo/overlay/captions; no account branding. |
| 15.6 | Final clip quality approval | [PASS] | test_approvals | Snapshot hash; change invalidates. |
| 15.7 | Publishing approval & schedule | [PASS] | test_publishing, test_approvals | Approve/reject/withdraw/pause/schedule. |
| 15.8 | Regeneration | [PASS] | GATE | Rerender/retry routes; not by Hermes. |
| 15.9 | Account authorization | [PASS] | test_connect | OAuth connect/remove. |
| 15.10 | Run start/stop | [PASS] | test_agentloop | Start gate per video, stop, approve_start. |
| 15.11 | Approval resume | [PASS] | test_agentloop | Waiting run resumes on answer. |
| 15.12 | Policy edit | [PASS] | test_agentloop | Policy API/UI, all_accounts option. |

## Part 16: End-to-end test scenario steps

| ID | Step | Mode in this audit | Status |
|---|---|---|---|
| 16.1 | Campaign discovery | Executed live | [PASS] |
| 16.2 | Details retrieval | Executed live | [PASS] public part |
| 16.3 | Rules extraction | Executed live (limits) | [PARTIAL] |
| 16.4 | Campaign evaluation | Executed live | [PASS] |
| 16.5 | Campaign selection | Not executed (owner action) | [OWNER ACTION] |
| 16.6 | Source video discovery | Not executed | [PARTIAL] |
| 16.7 | Metadata retrieval | Pipeline tests | [PASS] tested, not live |
| 16.8 | Video analysis | Pipeline tests; live AI off | [PARTIAL] not run live |
| 16.9 | Candidate moment selection | Pipeline tests | [PASS] tested |
| 16.10 | Clip production | Pipeline tests | [PASS] tested |
| 16.11 | Branding application | Code inspection | [PARTIAL] |
| 16.12 | Quality control | Pipeline tests | [PASS] tested |
| 16.13 | Publishing preparation | Tests | [PASS] tested |
| 16.14 | Publishing simulation | Tests with fake HTTP only | [BLOCKED] no live account |
| 16.15 | Analytics record creation | Live empty + tests | [PASS] |
| 16.16 | Earnings record creation | Tests | [PASS] |
| 16.17 | Hermes operational report | Executed live on throwaway server | [PASS] |

## Part 18/19: Reports and answers

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| 18.1-18.8 | Eight reports written | [PASS] | Files in `docs/audit/`. |
| 18.9 | Architecture diagram | [PASS] | In `CAMPAIGN_TO_PUBLISHING_FLOW.md`. |
| 19.1-19.20 | Twenty final answers | [PASS] | `FINAL_GAP_ANALYSIS.md`. |
