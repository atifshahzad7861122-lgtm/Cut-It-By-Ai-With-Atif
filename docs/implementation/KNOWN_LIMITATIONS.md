# Known Limitations

Date: 2026-12-19. Only limits that exist in the repository now. Nothing here is hidden by a passing test.

## Phase 1 scope limits

- **Approve-start and approvals are owner-only.** Hermes/agent tokens cannot approve a start, approve/reject a clip,
  change an auto-approve policy, delete data or change settings. This is intentional; a token can start a run but
  the video waits for the owner's dashboard approval.
- **No LangGraph.** The custom `agentloop.py` remains the workflow engine. Switching orchestrators needs a written
  assessment and owner approval; none was requested for Phase 1.
- **Pause is safe-point pause.** A running run pauses after its current step, not in the middle of an ffmpeg render or
  an upload. A waiting run pauses at once. A paused run still counts as the one active run per owner.
- **Existing Hermes token has no `runs:write`.** The token already installed in `hermes/home` keeps its old
  permissions. The owner must make a token with `read jobs:write runs:write` and put it in `hermes/home/.env` to
  use the new run-control tools. The existing token file was not changed.
- **No scheduled daily report to Hermes.** PeakCut's alert digest and the Hermes chat tools are separate. Hermes can
  compose a report when asked; Phase 1 did not add a cron delivery.
- **Operational log is local JSON lines.** `logs/ops.jsonl` inside the data folder records run lifecycle and refused
  agent calls. It is not shipped to an external log service and keeps only the newest file (`ops.jsonl.1` rotation).

## Phase 3 scope limits

- **Source discovery is link-only.** It lists links already present in saved public briefs, existing videos and
  saved streamer channels. It does not search YouTube, Twitch, Kick or the web for new videos.
- **Links are not opened.** Title, length, live state and whether a video still exists are unknown until the
  owner adds it in PeakCut.
- **Reuse rights are never confirmed automatically.** Every candidate has `rights.can_use = false` and says what
  the owner must confirm. PeakCut does not check ownership, licences, music rights or platform reuse terms, and
  this is not legal advice. Discovery never starts, downloads or publishes anything.
- **Joined-only reference files are not read.** Content Rewards' reference files and full rules are still not
  readable; only public brief text is searched for links.
- **Duplicate check uses the canonical URL.** The same video at two different addresses or a re-upload is not
  detected.
- **No saved candidate history.** Discovery is computed when asked and keeps no separate candidate log or new-link
  notification.
- **Source discovery browser check used temporary data.** The card was checked in normal, empty and error states
  against a throwaway server with a fake campaign feed; the error state simulated a failed request. No live
  campaign page was fetched.

## Phase 4 scope limits

- **Branding profiles are text and colour choices, not account management.** PeakCut does not create accounts,
  reserve handles, upload profile pictures or banners, edit social bios or check handle availability. Text ideas
  are suggestions from saved data, not facts about any platform.
- **Branding checks only read saved records.** They compare a clip's saved style id, hashtags and caption look.
  They do not watch the clip, inspect a logo or watermark image or check spoken words.
- **A branding profile is not applied to new clips automatically.** The renderer and prompt still use streamer
  and campaign settings. The profile feeds warnings and checks; the owner chooses matching style and hashtags in
  settings or updates the clip after review.
- **Branding profiles are local JSON per user.** There is no database table, cross-device sync or audit history
  of profile changes.
- **Browser check used temporary data and a fake feed.** The Branding and production card was checked through
  the page text and interactions; the screenshot tool failed during that check and no live account was used.

## Phase 5 scope limits

- **Learning uses reported views only.** It reads posted clips that already have a view count from the
  platform. TikTok views are not collected, and likes, comments, shares, retention and watch time are not used.
  Posts with no reported count are shown in the sample but never averaged as zero.
- **Small groups are marked, not hidden.** A group needs two reported posts to count as enough data for the
  learning profile; best-time suggestions need three (configurable 2–50). Groups below the minimum are shown as
  not having enough data and are never recommended.
- **Learning is descriptive, not causal.** Suggestions are comparisons from the owner's own past posts and say
  so. There is no statistical significance test, no holdout test and no automatic change to posting times,
  schedules, styles or campaigns.
- **The learning profile is a local JSON file.** `users/<user>/learning.json` has no database table, history or
  cross-device sync. `summary` returns a fresh unsaved profile when the saved window does not match.
- **Publishing preflight is read-only.** It checks approvals and account state and shows learned suggestions, but
  it does not queue a post, create an approval or change an account setting.
- **Browser check used temporary data.** The Publishing intelligence card was checked in a local browser in
  normal, empty and error states; no live account was used.

## Phase 6 scope limits

- **Revenue import trusts the owner's statement file.** The owner supplies CSV or rows with a state
  (`confirmed` or `paid`), campaign id, amount, currency, reference and date. PeakCut records that evidence and
  skips exact duplicates. It does not download statements, verify a bank payout, read platform balances or
  auto-confirm money from views. An `estimated` row is refused by the import.
- **Operations status is computed on request.** It reads current local runs, approvals, queue, health, learning
  and revenue. There is no background supervisor loop, no scheduler and no external alert.
- **The patrol is local and owner-triggered.** It refreshes the learning profile, writes a plain report to
  `users/<user>/operations.json` and adds one best-effort ops-log line. It never approves a start or clip, starts
  a run, queues a post, uploads, edits a policy or changes an account. No cron delivery exists.
- **The safe plan is a suggestion list.** It uses saved scored campaigns, the saved policy and Phase 3 source
  candidates. Candidates still need rights confirmation, links are not opened and nothing starts automatically.
  An account without a saved campaign or matching candidate gets no pick.
- **Only the owner can import or patrol.** Agent and Hermes tokens have read-only views for revenue,
  operations status and the plan; they cannot import revenue or run a patrol.

## Existing system limits (unchanged)

- **No live publishing verification.** No social account is connected in the data folder used for tests; real
  uploads were not attempted. Publishing code exists for YouTube, Instagram and TikTok.
- **Live AI and Whop not verified.** No working AI key or Whop API key was configured for Phase 1 tests. AI paths are
  covered with stand-ins and mocks; Whop live campaigns need `WHOP_API_KEY`; demo entries are not real campaigns.
- **Public campaign rules only.** Content Rewards public brief, payouts, hashtags and counts are read, and
  Campaign Intelligence V2 shows their tags, names, budget health and competition. Joined-only rule text,
  reference files and deadlines must be entered by the owner in My campaigns; PeakCut does not invent or guess
  them.
- **Campaign warnings are plain rules, not a forecast.** A warning is raised when the public budget left is below
  20% of the total, when 500 or more creators are listed, when the listing is older than 90 days, when an
  application is needed, when rules were not read, or when pay is unknown. Warnings do not change the score.
- **Campaign change log is local and small.** Each saved campaign record keeps its last 20 change entries in its
  JSON record; the operational log gets one `campaign_changed` line per changed save. There is no separate
  campaign-change notification or external alert.
- **Autonomous source discovery is partial.** PeakCut can list candidate source links and channels from saved
  campaign briefs, existing videos and saved streamers, but it cannot search external platforms, open candidate
  links or verify reuse rights. The owner still adds the chosen link or starts the run.
- **Account warm-up absent.** Clip visuals, per-campaign logos, saved branding profiles and read-only account
  health exist; gradual warm-up plans, account-age checks and automatic schedule adjustment from history do not.
- **Analytics depth limited.** TikTok views are not collected; likes, comments, shares, retention and watch time are
  not collected. Learning uses only local reported view counts (see Phase 5 limits).
- **Earnings need evidence.** Estimated rewards use views × real campaign rate; confirmed and paid need owner evidence.
  CSV/rows import records owner-supplied evidence; no automatic payout or statement sync exists.
- **Google Drive live OAuth not verified in Phase 1.** Drive code and tests exist; a real Google account connection
  was not tested here.
- **One-time timing/load flakes in the baseline gate.** Before Phase 1 edits, `queue under load` and
  `a live recording carries on through an app restart` failed in the full gate under load and passed when run
  alone and in later gates. `test_yt_limits.py` failed in the baseline gate because `studio/posting.py` used the
  request context user for a Drive download instead of the post owner; that is fixed now. See `PHASE_1_REPORT.md`
  for exact numbers.
- **Full gate duration.** `tests/run.py` takes about 15 minutes on this machine and starts a throwaway server on port
  8799 with a temporary data folder; it does not touch real data or social accounts.
