# Phase 7 — Publishing and Analytics

Date: 2026-12-15. Built on Phase 6's approvals. **Publishing now asks `approvals.can_publish` before every upload
and refuses to upload when the answer is no.** Nothing is committed.

## What this phase adds

| File | Change |
|---|---|
| `studio/posting.py` | `_post` asks `approvals.can_publish` before any upload; new `queue()` read helper |
| `studio/approvals.py` | `can_publish(..., account=...)`: only a request that covers the account counts; a new ask about one account never cancels another account's approval or waiting ask |
| `studio/analytics.py` | New: posting results from the platforms' own reported counts and the four money numbers |
| `studio/agenttools.py` | Tools `posts_schedule` (`jobs:write`), `posts_queue` and `analytics_summary` (read); `approvals_check` takes an optional `account` |
| `hermes/peakcut_mcp.py` | The same tools for Hermes, and `account` on `peakcut_approval_check` |
| `tests/test_publishing.py` | New: 57 checks, no network, fake uploaders |
| `tests/test_yt_limits.py` | Now approves the clip before the three YouTube-limit checks, because uploads need approval |
| `tests/test_agent_tools.py` | The old "no post tools" check is now "no delete or approve tools, and only queue + schedule for posts" |
| `tests/run.py` | Runs the new check file after the approvals checks |
| `hermes/README.md` | Three rows in the tool table; the "cannot publish" sentence now says what posting can do |

## The gate, in plain words

`posting._post` is the one function that uploads to YouTube, Instagram or TikTok. It reads the job and clip,
and while both exist it asks before anything else:

```python
if job and clip:
    ok, why = approvals.can_publish(p["job"], p["clip"], user=p.get("user"), account=p.get("account"))
    if not ok:
        p.update(status="scheduled", due_at=time.time() + 600, error=f"Not posted: {why}")
        _save(); _mirror(p); return
```

A post whose job or clip is gone skips the question because it cannot upload anyway, and fails with the same
plain reason as before (tested).

So:

- **No approval** → nothing is uploaded. The post stays in the queue, uses no try, and its card says
  "Not posted: No approval was asked for this clip."
- **Waiting, rejected or expired** → nothing is uploaded, and the reason is on the card.
- **The clip changed after approval** → nothing is uploaded; it needs a new approval.
- **The approval was for other accounts** → nothing is uploaded. An approval with no accounts named covers any
  account; one that names accounts covers only those.
- The post is looked at again in 10 minutes (`APPROVAL_WAIT = 600`). If the owner approves in the meantime, it
  goes out without being queued again.
- **"Post now" does not skip the check.** It only moves the time; `_post` still asks.
- **Auto-post queues, but cannot upload** until the owner approves each clip. Old posts already in the queue before
  this change also stop until approved.

There is no switch to turn the gate off. The dashboard routes that could previously schedule or press "Post now"
go through the same `_post` when the queue uploads.

## The tools

| Tool | Permission | Arguments | Answer |
|---|---|---|---|
| `posts_schedule` | jobs:write | `job_id`, `clip_id`, `accounts` (comma list; needed), `now`, `at` | The queued posts and whether posting is paused |
| `posts_queue` | read | `limit` 1–200 (50) | This account's posts: waiting first, then newest, with state, error, link and reported views |
| `analytics_summary` | read | `days` 1–90 (14) | Counts, reported views, best posts, daily counts and the four money numbers |
| `approvals_check` | read | `job_id`, `clip_id`, optional `account` | `can_publish`, the reason, and the newest request that covers that account |

`posts_schedule` asks `approvals.can_publish` for **each** account named and refuses the whole call with a plain
message if any account is not covered. Then it uses `posting.enqueue`, so the same rules as the dashboard apply:
no duplicate for the same clip and account, gap, daily cap, day limit, and "up to a year ahead". The upload still
asks again in `_post`.

There is no agent tool that approves a request, uploads directly, presses "Post now", cancels, pauses or changes
settings. The test pins the only post tools to `posts_schedule` and `posts_queue`.

## Analytics, and what it will not say

`analytics.summary` (`analytics_summary` tool):

| Part | Meaning |
|---|---|
| `posts` | `posted`, `waiting`, `failed`, `cancelled`, and `waiting_approval`: waiting posts that `can_publish` says may not go out now |
| `views` | `reported_total`, `posts_reported`, `posts_not_reported` |
| `by_platform`, `by_creator`, `by_campaign` | Posted count, reported views, and how many posts have no reported count |
| `daily` | The last `days` days: posts that went out and reported views |
| `top` | Up to five posted clips with the most reported views: title, platform, account, views, link |
| `earnings` | `earnings.summary`: actual views, attributed and unattributed views, estimated, confirmed and paid |
| `basis` | One sentence on where each number comes from |

What it does not do:

- **No guessed views.** A post with no reported count is left out of the totals and counted in `not_reported`.
  TikTok posts always land there, because PeakCut still does not fetch TikTok view counts (audit finding P5).
- **No mixed money figure.** Estimated, confirmed and paid stay separate; an estimate needs a real campaign with
  its own rate, as Phase 1 fixed.

## Limits, stated plainly

- **No real upload was made.** The checks use fake uploaders; no live account was touched.
- **TikTok views are still not collected** (known gap P5). Analytics count them as not reported.
- **No dashboard screen yet** for approvals or the new analytics. The owner answers at `GET /api/approvals` and
  the two `POST` routes from Phase 6; the queue card shows the "Not posted: …" reason until approved.
- **A blocked post is revisited every 10 minutes**, so a queue full of unapproved posts writes `posts.json` every
  ten minutes per post. Small in practice; not yet batched.
- **The gate is one process's view.** Like the rest of `posts.json`, two PeakCut processes on the same folder are
  kept apart by the Phase 1 lock, not by this code.
- **One extra read per upload.** `can_publish` reads the newest approval rows for that account and the job file.
  That is small next to an upload.
- **The YouTube quota pause is checked after the approval gate**, so a blocked YouTube post does not move the
  pause time.

## Checks run

| Check | Result |
|---|---|
| `tests/test_publishing.py` | **All publishing checks passed** (57 checks) |
| `tests/test_yt_limits.py` | ALL PASS (now with an approval for the test clip) |
| `tests/test_approvals.py` | All approval checks passed |
| `tests/test_agent_tools.py` | All agent checks passed (needs `PEAKCUT_STORAGE_RESERVE_GB=3` on this machine) |
| `tests/test_schedule.py`, `test_post_schedule.py`, `test_connect.py`, `test_posts_single_instance.py`, `test_youtube_processing.py`, `test_post_text.py`, `test_earnings.py`, `test_campaign_autopost.py`, `test_multistream.py`, `test_local.py` | All pass |
| `tests/run.py` (full gate) | **Run 2: 86 suites, 1,840 checks, 101 unittest cases, 0 failures, 0 errors, 0 skipped. All tests passed** (`EXIT=0`). Log: `docs/audit/artifacts/phase7_tests.log` |
| `py_compile` on every changed file | Compiles |
| Real Hermes bridge | `hermes mcp test peakcut` → connected, 22 tools discovered |

The gate ran twice. Run 1 (`phase7_tests_run1.log`) had one failed check in `tests/test_recorder_restart.py` ("app 2: it
started from where the transcript had got to": the second app picked the recording up more than 8 s after the
first, under the load of the full gate). That suite is the live recorder, which this phase does not touch; run
alone it passes every check, and run 2 of the gate was clean. The same kind of timing flake was recorded for the
recorder suites in the Phase 1 gate.

The new test pins the gate in both directions: nothing is uploaded for all three platforms without approval, while
waiting, rejected-expired or changed clips are refused, an approval for one account does not cover another, and an
approved clip uploads exactly once. It also checks that "Post now" does not skip the check, that a post whose
clip was removed still fails the plain way, that the agent tools refuse an unapproved clip at schedule time and
again in the queue, and that analytics count only reported views.

## Follow-up: one account's request cannot cancel another account's approval

Found and fixed on review:

- **Cause.** `approvals.state` always returned the newest request for a clip, whatever account it named. So after
  an approval for account A, a new request for account B became the newest row, and `can_publish(..., account=A)`
  refused A. `request` also expired every waiting request for the clip, whatever accounts it named.
- **Fix.** `state(job_id, clip_id, user, account)` now returns the newest request whose accounts cover the asked
  account (an empty list covers any). `can_publish` reads it with the account, and still says "The approval was
  for other accounts" when only another account's request exists. `request` only expires a waiting request when
  the clip changed, or when the old request covers an account the new one covers too. A request about other
  accounts (same clip) is left alone. `approvals_check` shows the request for the account it was asked about.
- **New checks.** `tests/test_approvals.py`: 7 checks (approval for A survives a request for B, B still waits, a
  waiting ask for A survives a request for B, a changed clip still replaces the old ask for the same account).
  `tests/test_publishing.py`: 2 checks (an approval still uploads to its account after a request for another
  account, and the other account's post waits).

Fresh-eyes simplification of the Phase 7 code:

- `approvals.py`: removed the account check inside `can_publish` that `state(account=...)` now makes impossible;
  one `_accounts` helper and `_covers`/`_overlaps` instead of repeated inline splitting.
- `analytics.py`: `by_creator` reuses the counter dict instead of copying its keys; the top list parses each
  reported view count once; the approvals import is at the top of the module.
- `agenttools.py`: `approvals_check` passes the account to `state` once instead of twice.

Full gate after the follow-up (`docs/audit/artifacts/phase7_followup_tests.log`): **86 suites, 1,849 checks,
101 unittest cases, 0 failures, 0 errors, 0 skipped. All tests passed** (`EXIT=0`).
