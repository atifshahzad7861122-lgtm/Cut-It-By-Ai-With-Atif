# Human-in-the-Loop Audit

Date: 2026-12-16. Checks whether the owner can supervise and control each step, and whether approve, reject, edit
and resume really work. Evidence from source reading and tests that passed in the repository gate.

## Summary

Human control is strong on publishing safety: approvals use snapshot hashes, only the owner can answer, and the
posting queue re-checks approval right before upload. Video start approval is always on for in-app runs. The
weaker areas are campaign strategy (no plan approval/edit record), account branding/warm-up (not implemented), and
no agent-loop MCP tools for Hermes.

## Control matrix

| Control area | What the owner can do | Where | Status | Test evidence |
|---|---|---|---|---|
| Campaign selection | Add listed campaign or hand-made entry, edit name/url/pay/brief/hashtags, set rules (length, clips, style, layout, focus, autopost), logo, overlay text, colour, ready flag, use on creator | `web/index.html`, `/api/my-campaigns`, `/api/creators/{cid}/campaigns`, `creators.py` | [PASS] | test_campaign_rules, test_creator suites in GATE |
| Campaign strategy | Read ranked strategy and unknowns; choose next step | Agent tools/dashboard | [PARTIAL] | No strategy editor or approval record; ranking only |
| Source video selection | Give a link, upload a file, choose an existing video/clip; in a run give up to 3 videos (links or ids) | `/api/jobs`, `/api/upload`, `/api/agent-loop/runs`, loop `loop_more` | [PASS] | test_agentloop (mixed/batch refusals), test_e2e |
| Clip selection | Review clips, edit title/description/hashtags (and rerender text), change hook/text, render again, drop clip, copy clip, clip by hand with timestamps | `/api/jobs/{jid}/clips/{cid}/*`, UI | [PASS] | GATE clip/e2e suites |
| Branding configuration | Caption presets, template, per-campaign logo/overlay/colour/hashtags | `brands.py`, `templates.py`, `creators.py`, UI | [PARTIAL] | test_templates; no account identity branding |
| Final clip quality | Approve or reject a snapshot; withdraw an auto-approval; changing clip text/times/moving it invalidates the approval | `/api/approvals/{id}/approve|reject|withdraw`, `approvals.py` | [PASS] | test_approvals, test_dashboard |
| Publishing | Answer approvals, see queue, schedule/post now, pause queue, cancel/reschedule/retry posts, remove accounts | `/api/approvals`, posting routes/UI, `/api/settings` | [PASS] | test_publishing, test_approvals |
| Regeneration | Rerender a clip (`/api/jobs/{jid}/clips/{cid}/render`) or retry a stopped/failed job | server routes/UI | [PASS] | GATE; not exposed to Hermes |
| Account authorization | OAuth connect/disconnect YouTube/Instagram/TikTok; per-platform app keys | `/oauth/{platform}/start`, `/api/apps`, `accounts.py` | [PASS] | test_connect; no account currently connected |
| Run start | Every in-app run video waits at the start gate; owner presses "Approve start" (`approve_start`); policy cannot approve a start by itself | `agentloop._stage_make/_stage_approve`, `approve_start`, UI | [PASS] | test_agentloop |
| Run stop | Stop a waiting run at once or a running run between stages; waiters are released | `agentloop.stop_run`, `/api/agent-loop/runs/{id}/stop` | [PASS] | test_agentloop |
| Approval resume | A run waiting for approval (`_Waiting`) is resumed when the owner answers; stage re-checks `approvals.state` | `agentloop._resumable/advance`, `_stage_schedule` | [PASS] | test_agentloop |
| Policy edit | Per-account auto-approve settings (enabled, min_score, daily_cap, campaigns, all accounts); can withdraw auto approvals | `agentloop.save_policy`, UI policy card | [PASS] | test_agentloop |
| Edit campaign rules while running | Changing a campaign after a job started does not alter that job; a new video is needed | `production.plan` unknown note | Documented limit |
| Hermes actions | Hermes requests approval through the door; only owner can answer on owner routes; agent token cannot reach approval routes | `agenttools.py`, server gate | [PASS] | test_agent_dashboard, test_agent_tools |

## Safety properties verified

- Approval snapshot: title, description, hashtags, heading, start/end and accounts are hashed; `still_matches`
  turns false when the clip changes; `can_publish` requires state approved and hash match.
- Waiting is not approval; requests expire after 14 days (`KEEP_DAYS`).
- Only waiting requests can be answered, once (`decide`).
- Account-scoped approvals: an approval that names accounts covers only those; an approval with no accounts covers
  any account; asking about one account does not cancel another account's approval.
- Posting re-checks approval immediately before upload (`posting._post`) and holds the post if missing.
- Start gate: `start_approved_by` must be "you" for policy auto-approve; each video in a batch resets the gate.
- Read-only agent token refused write tools (live 403 test).
- No agent tool can approve, reject, delete or change settings.

## Gaps for human supervision

- No dedicated "campaign concept / strategy" approval screen; strategy is a read-only suggestion.
- No UI to configure account branding or a warm-up plan (features do not exist).
- Hermes cannot see or operate in-app agent-loop runs; the owner must use the dashboard for that.
- No bulk regeneration from QC failure list; each clip is rerendered individually.
- Earnings confirmed/paid need manual evidence entry; there is no review workflow for statement files beyond a
  text reference and file name.
