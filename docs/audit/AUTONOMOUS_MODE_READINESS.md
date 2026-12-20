# Autonomous Mode Readiness

Date: 2026-12-16. Truthful assessment of which stages run without a person, which need the owner, and what is
missing. Nothing in this report was changed in the app; no new implementation phase was started.

## Can the system run the whole flow without the owner approving every action?

No. It can run a bounded pipeline for a video it was given, with approvals covered by a saved policy. It cannot
run the complete campaign-to-source-to-branding-to-learning chain alone.

## Stage-by-stage autonomy

| Stage | Runs without a person today? | Gate or gap |
|---|---|---|
| Campaign Discovery | On request only; Hermes or dashboard triggers it | No scheduler/cron for campaigns; public sources only |
| Campaign Evaluation | Yes | Read-only scoring, saves records |
| Campaign Selection | No in the dashboard; partial in the in-app loop | Loop auto-picks top strategist campaign only when given a URL and no campaign key |
| Rules Extraction | Partial | Only public brief, hashtags, @name helper and counts; full rules must be entered by owner |
| Strategy Creation | Ranking only | No content/branding plan; no strategy record |
| Source Video Discovery | No | Owner must give URL/upload/pick existing clip; no campaign reference links, no search |
| Video Analysis | Yes, after job starts | Needs AI key, ffmpeg, speech model |
| Clip Selection | Yes | AI + rules |
| Clip Production | Yes, after start | Every video needs owner start approval in a run; jobs started directly by owner are already authorized |
| Branding Application | Clip visual only | No account branding system |
| Quality Control | Yes | `clipcheck` + `production.review`; loop self-check; no auto-regenerate of failed clips |
| Publishing Eligibility | Yes | Approval + policy check |
| Authorized Publishing | Yes, after approval | Queue uploads only with valid approval for the account; owner start gate always exists |
| Performance Analytics | Views automatic every 30 min | YouTube + Instagram only; no TikTok views; views only, no engagement |
| Earnings Tracking | Estimate automatic for rated real campaigns | Confirmed and paid require owner evidence; no payout API sync |
| Hermes Reporting | On request | No scheduled report; Hermes cannot start/monitor in-app loop runs |

## What the saved policy can do (existing auto-approve)

`studio/agentloop.py` + `studio/approvals.py`:

- Policy is per account (`agent_policies`): enabled, `min_score`, `daily_cap`, optional `allow_campaigns`,
  `all_accounts` writes the same policy to every connected account. `ask_before_start` is always on and cannot be
  switched off in the current UI/API (old saved "off" is ignored).
- An auto-approval is allowed only when: policy enabled; the owner actually approved the start of this run
  (`start_approved_by == "you"`); campaign allowed if list set; clip readiness score >= `min_score`; today's
  auto-approvals for the account < `daily_cap`; the owner never rejected this clip before.
- Every video in a batch is reset to the start gate (`start_approved=False`), so each video needs owner approval.
- Auto-approved clips keep the same snapshot hash and can be withdrawn by the owner before posting.
- Everything is written as approval records with `asked_by="Auto policy"` and the reason.
- Tested in `tests/test_agentloop.py` (113 checks passed in the gate):
  auto-approve under policy, daily cap, reject blocks future auto-approval, withdraw, start gate required,
  policy cannot approve without owner start, batch videos in one run, retries only on temporary failures,
  self-check checks clips, mixed URL/id batch refusals.

Limits: no policy option for campaign discovery, no policy for source selection or branding, no policy for
publishing time beyond queue caps, no dry-run/simulation mode, single active run per user.

## Missing permissions, integrations, state transitions

1. No LangGraph graph/store/checkpoints; the loop is fixed stages. There is no arbitrary workflow start/resume
   API and no run list/stop/approve tools for Hermes.
2. No schedule (cron) for campaign discovery and no automatic "campaign to source video" step.
3. No campaign rule extraction beyond public text/counts; no PDF/file reading.
4. No social account branding generation or storage; no warm-up/readiness model that affects decisions.
5. No feedback learning from views into clip prompts, formats, hooks or posting times.
6. No Google Drive storage integration; local storage only.
7. No live platform analytics beyond views; TikTok views absent; earnings confirmation needs owner evidence.
8. Publishing to real accounts is blocked by owner authorization and environment: no account is connected in
   `data/users/u_local/accounts`; nothing was published in this audit.
9. Whop live campaigns need `WHOP_API_KEY` (not set); demo campaigns are clearly excluded from scoring and are
   never started unless `PEAKCUT_WHOP_DEMO=1` is set on purpose.

## Fully autonomous readiness verdict

- Ready now: campaign discovery/evaluation on demand, a given video through analysis, clip making, automatic QC,
  policy-based approval, queued publishing after approval, view collection and estimated earnings.
- Not ready: campaign-driven sourcing, full rules extraction, branding, warm-up, learning, autonomous confirmed
  earnings, Hermes-run workflow control.
- Safety stance kept: no fake engagement, no automated account creation, no bypass of platform rules, no upload
  without a matching approval.
