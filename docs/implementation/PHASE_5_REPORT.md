# Phase 5 Report: Publishing Intelligence and Performance Learning

Date: 2026-12-19. Branch: `feat/phase1-correctness`. Built on Phase 4. Committed locally on 2026-12-19 (not
pushed).

## Goal

Phase 5 makes the post queue and past results easier to read. It shows account and queue health, why a waiting
post is blocked, the best local posting times from reported views, and a saved learning profile with plain
suggestions. It also gives the owner a read-only preflight before a clip is queued. No post is uploaded, no
approval is given, no policy is changed and no schedule is changed automatically.

## What was added

### 1. Publishing intelligence module

New `studio/publish_intel.py`:

- **Account health (`account_health`):** lists each connected account with its platform, saved posting settings
  (paused, daily cap, spacing, next due slot), waiting/ready/blocked/failed counts and plain warnings. Warnings
  include: no account connected, the account is paused, waiting posts have no valid approval for this account,
  posts failed, posts have an unknown outcome, or the account needs to be connected/its platform does not report
  view counts (TikTok).
- **Queue report (`queue_report`):** lists waiting and recent posts with the same approval check used before
  upload (`approvals.can_publish`). Each row shows status, account, campaign, scheduled time, `can_publish`,
  the plain blocking reason, retryable flag, unknown-outcome flag, error and last error code. Summary counts are
  waiting, ready, waiting approval, failed, posted, unknown outcome.
- **Best times (`best_times`):** compares average reported views by local day part (four six-hour windows) and
  weekday, over a 1–365 day window (default 90). Only posted clips that have a reported view count are averaged;
  missing counts are skipped, never treated as zero. Groups below `min_sample` (default 3, range 2–50) are
  marked `enough_data = false` and never recommended. Returns day parts, weekdays, recommendations and a plain
  note that own-post comparisons are not proof that the time caused the views.
- **Preflight (`preflight`):** read-only check for one clip on one or more given accounts, or on all connected
  accounts when none is given. Uses `approvals.can_publish` plus account warnings and returns per-account
  `can_publish`, `ready`, `reason`, `warnings`, `next_due_at`, `ready_accounts`, `can_schedule` and up to five
  learned suggestions. It raises a plain error for a missing video/clip, a clip that is not made yet, or an
  unknown account id. It queues nothing.
- **Combined read (`intelligence`):** account health, queue report, best times and learning summary for the
  Publishing page.

### 2. Learning module

New `studio/learning.py`:

- **Profile (`build`):** groups recent posted clips with a reported view count by platform, streamer, campaign
  and best times. A group needs at least two reported posts to be `enough_data = true`. Missing view counts are
  counted in `sample.posts_without_count`, not as zero. Suggestions are plain sentences from the saved data,
  with sample sizes and a limit that says these are comparisons from own past posts, not proof of cause.
- **Saved file (`refresh`):** writes `users/<user>/learning.json` with the generated time, 90-day default window,
  sample counts, grouped rows, best times, suggestions, basis and limits.
- **Read (`summary`):** returns the saved profile when its window matches; otherwise builds a fresh unsaved
  profile. It never writes.

### 3. Owner routes, agent tools and Hermes bridge

- Owner routes:
  - `GET /api/publishing/intelligence?days=` returns account health, queue report, best times and learning.
  - `GET /api/learning?days=` returns the saved profile or a fresh unsaved one.
  - `POST /api/learning/refresh?days=` rebuilds and saves the local learning profile.
  - `GET /api/operations*` and revenue routes are in the Phase 6 report.
  Bad `days` values return 400. All routes need the normal owner session.
- Agent door read tools (no write): `publish_intel`, `learning_summary`. No agent tool can refresh learning,
  queue a post, approve a clip or edit a policy.
- Hermes bridge: new `peakcut_publish_intel` and `peakcut_learning`. Total Hermes tools: **37** with Phase 6.

### 4. Agents > Publishing card

The Publishing tab now has a **Publishing intelligence** card showing account health and warnings, queue
blockers with reasons, best local times with sample sizes, and learned tips. Buttons: Refresh learning (owner
local write) and Run patrol (Phase 6). A failed read shows a plain red error.

## Files changed for Phase 5

| File | Change |
|---|---|
| `studio/publish_intel.py` | New: account health, queue report, best times, preflight, combined read |
| `studio/learning.py` | New: saved learning profile, grouping, suggestions, summary |
| `studio/agenttools.py` | Read tools `publish_intel`, `learning_summary` |
| `studio/server.py` | Owner routes `/api/publishing/intelligence`, `/api/learning`, `/api/learning/refresh` |
| `hermes/peakcut_mcp.py` | `peakcut_publish_intel`, `peakcut_learning` |
| `hermes/README.md` | Tool rows added |
| `web/index.html` | Publishing intelligence card, learning/patrol buttons and handlers |
| `tests/test_phase56.py` | New combined Phase 5 and 6 suite (55 checks) |
| `tests/run.py` | New suite registered |

## Final review note (2026-12-19)

- `publish_intel.intelligence(days=...)` now passes the same `days` window to its learning summary. Before,
  the learning part always used 90 days. One check was added for it (`tests/test_phase56.py`: 55 checks).

## Verification

- `py_compile` on new and changed Python files: passed.
- JavaScript syntax check of all inline scripts in `web/index.html`: passed (`JS_OK`).
- `tests/test_phase56.py`: 54 PASS.
- Focused existing suites: `test_agent_tools` 57 PASS, `test_dashboard` 36 PASS, `test_phase1` 104 PASS,
  `test_approvals` 46 PASS, `test_publishing` 57 PASS, `test_source_discovery` 44 PASS, `test_branding`
  81 PASS.
- Full gate (2026-12-19): 93 suites, 2,404 checks passed, 101 unittest cases, 0 failures/errors/skipped,
  exit 0.
- Local browser check with temporary data: the Publishing intelligence card was checked in normal, empty and
  error states (both requests failing and only learning failing). The normal and empty screens were captured.
  A browser check also caught and fixed duplicate warnings, hidden global warnings, ignored partial errors and
  missing campaign names.

## Limits

Learning uses local reported views only, never TikTok views, engagement or retention. It is not a statistical
significance test and does not change posting times or schedules by itself. The publishing card was checked in a local browser with temporary data
in normal, empty and error states; no live account was used.
