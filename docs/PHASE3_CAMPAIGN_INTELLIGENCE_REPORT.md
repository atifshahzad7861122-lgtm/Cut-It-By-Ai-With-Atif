# Phase 3 — Campaign Intelligence

Date: 2026-12-14. Built on top of Phase 2's agent door. Nothing is committed.

## What this phase adds

Before this phase, a campaign was a web page PeakCut could list. Now each campaign is a **record** that says
where it came from, whether that source proved it, when it was last checked, what it can pay, what it takes to
enter, how much work it looks like, how sure those numbers are, and one score from 0 to 100 with its four parts
shown.

Two new tools on the agent door give that to an agent: `campaigns_evaluate` (score them) and
`campaigns_strategy` (a short plan). Both are read-only. Neither joins a campaign, changes a setting or
publishes a clip.

| File | Change |
|---|---|
| `studio/campaign_intel.py` | New: records, score, saving, `evaluate`, `strategy` |
| `studio/db.py` | New table `campaign_records` |
| `studio/agenttools.py` | Tools `campaigns_evaluate`, `campaigns_strategy`; a missing campaign now answers 404, not 500 |
| `hermes/peakcut_mcp.py` | The same two tools for Hermes (`peakcut_campaigns_evaluate`, `peakcut_campaigns_strategy`) |
| `tests/test_campaign_intel.py` | New: 56 checks, no network |
| `tests/run.py` | Runs the new check file after the agent checks |
| `hermes/README.md` | Two rows in the tool table |

`studio/campaigns.py` (the Content Rewards parser, cache and stale fallback) is unchanged, as Phase 1 required.
Phase 3 wraps it.

## A record

```json
{
  "key": "content-rewards:33c3d5a9-…", "id": "33c3d5a9-…",
  "title": "TJR $50,000 Clipping Campaign", "brand": "Reach",
  "url": "https://contentrewards.com/c/campaigns/33c3d5a9-…",
  "source": "content-rewards", "source_name": "Content Rewards",
  "verification": "verified", "verified": true,
  "last_checked": 1765000000.0, "last_checked_text": "2025-12-06T05:46:40Z",
  "check": "the campaign list PeakCut keeps for up to 30 minutes",
  "payout": {"known": true, "rate_per_1000": 0.75, "pool": false, "expected_share": null,
             "budget_left": 11245.66, "creators": 516, "platforms": [], "note": ""},
  "eligibility": {"application": false, "platforms": ["Instagram", "TikTok", "YouTube"],
                  "postable": ["Instagram", "TikTok", "YouTube"], "counts_known": false},
  "effort": {"brief_chars": 34, "counts": null, "level": "medium",
             "why": "its rules and files were not read, so the work is a guess"},
  "certainty": {"confidence": 0.73, "level": "medium", "why": ["listed on Content Rewards' own page", "…"]},
  "score": 78.0, "band": "excellent",
  "score_parts": {"payout": 6.0, "eligibility": 25.0, "effort": 10.0, "certainty": 11.0},
  "reasons": ["$0.75 per 1,000 views", "PeakCut can post to Instagram, TikTok, YouTube", "no application needed"],
  "unknowns": ["its rules and reference files were not read: evaluate it with deep=true"]
}
```

`verification` is one of:

| Value | Meaning |
|---|---|
| `verified` | The source itself marks the brand as verified (Content Rewards' own tick, or Whop's field) |
| `listed` | It is on the source's page, but nothing about it was proven |
| `live` | Kept for a campaign that came from Whop's API |
| `demo` | Whop's example list: not a contract, never scored, never picked |
| `entered-by-hand` | Typed into My campaigns by the owner; never checked against the campaign page |

`last_checked` is when PeakCut read those numbers. For a list row that is the shared list PeakCut keeps for up
to 30 minutes (`check` says so). With `deep=true`, the campaign's own page is opened and `check` says
"its own page, read just now".

## The score

The score is 0–100. Each part is shown beside it, so one part can be argued with without throwing away the
whole answer.

| Part | Max | How it is earned | What lowers it |
|---|---|---|---|
| Payout | 40 | $5 per 1,000 views or more = 40. A prize pool uses the expected share (budget left ÷ creators); $1,500 or more = 40 | Unknown pay = **0** (an unknown is not an average). Pool with no share known = 16 |
| Eligibility | 25 | 25 with no gate | An application: −10. A platform PeakCut cannot post to: −25. Only one postable platform: −8. No platform list: −3 |
| Effort | 20 | 20 with no rules or files | −1 per rule (max 8), −2 per creator requirement (max 6), −1 per reference file (max 4), −2 for a brief over 2,500 characters. Reads that were never made get 10, not 20 |
| Certainty | 15 | Content Rewards page +6, Whop API +5, My campaigns +3, verified tick +2, pay known +3, rules read +3, read by this call +1 | Everything missing stays unknown and is listed by name |

Bands: `excellent` ≥ 70, `good` ≥ 50, `fair` ≥ 30, `poor` < 30.

Demo data has no score and no band. It is returned in the list with `excluded` saying why, and `campaigns_strategy`
puts it in `left_out`, never in `picks`.

## The two tools

Both need only the `read` permission. They are on `POST /api/agent/v1/call` like every other tool, and every
call is written down in `agent_calls`.

| Tool | Arguments | Answer |
|---|---|---|
| `campaigns_evaluate` | `campaign_id` (optional), `limit` 1–25 (10), `deep` (`"true"` opens up to 8 campaign pages) | `checked_at`, `count`, `campaigns` (best first), `problem`, `note` |
| `campaigns_strategy` | `top` 1–10 (5), `deep` | `picks` (score, band, parts, why, `next_step`), `left_out` with reasons, `unknowns`, `limits`, `problem` |

`next_step` is one of: "apply on the campaign page and wait to be accepted", "add it to My campaigns, then make
clips for it", or "set up a creator for it and make clips" (for a campaign already entered by hand).

If Content Rewards does not answer, the call still succeeds: `problem` says what could not be read, and the
records from Whop and My campaigns are still answered. A campaign id that is not found answers 404 with a plain
sentence.

## Storage

`campaign_records` in the application database, one row per account and campaign key:

| Column | Holds |
|---|---|
| `user_id`, `key` | Primary key: whose record, and `source:id` (the same campaign over time) |
| `source`, `external_id`, `title`, `url` | Where it came from |
| `verification` | `verified`, `listed`, `demo` or `entered-by-hand` |
| `last_checked` | When these numbers were read |
| `score`, `parts` | The score and its four parts, so the arithmetic can be checked later |
| `record` | The whole answer, as it was given |
| `first_seen`, `updated_at` | First and latest check |

`first_seen` stays the first time a campaign was seen; a later check updates the rest. This is how "last checked"
becomes a real date instead of a guess.

## Limits, stated plainly

- **The score is a guess from today's published numbers.** It is not a forecast of earnings, and nothing here
  proves that a campaign will pay. `campaigns_strategy` says this in its own answer (`limits`).
- **Running `deep` costs network time.** Up to 8 page reads per call, each with a 25-second timeout. The default
  does no page reads.
- **Freshness of a list row is limited by the 30-minute shared cache.** The record says which it was.
- **My campaigns are not proof.** Pay typed in by hand is marked `entered-by-hand` and listed as an unknown.
- **Movie/test/edit of campaign text is not done.** Titles and briefs are copied as text from the web, cut to a
  fixed length, and never followed as instructions.
- **Saving is best effort.** A busy database adds a note to `problem` but never hides the scored answer.
- **Whop's demo list is visible but worthless on purpose.** It cannot be scored, picked, or started (Phase 1 rule).
- **One process.** Records are written with plain upserts inside one transaction per record; there is no
  cross-process lock for two servers writing the same account's records at the same moment.

## Checks run

| Check | Result |
|---|---|
| `tests/test_campaign_intel.py` | **All campaign intelligence checks passed** (56 checks) |
| `tests/test_agent_tools.py` | All agent checks passed (Phase 2 still green) |
| `tests/test_local.py` | ALL PASSED |
| `tests/test_campaigns.py` | ALL PASSED (46 checks) — the Content Rewards parser is untouched |
| `tests/test_e2e_suite.py` | 82/82 tests passed |
| `tests/run.py` (full gate) | 82 suites, **1,622 checks** passed, 101 unittest cases (0 failures, 0 errors); one suite failed under load, see below. Log: `docs/audit/artifacts/phase3_tests.log` |
| `py_compile` on every changed file | Compiles |
| Real Content Rewards page | Read live: 5 campaigns scored in 1.6 s, `problem` empty |
| Real Hermes bridge | `hermes mcp test peakcut` → connected, **11 tools** discovered |

Real scores from the live page on 2026-12-14 (before any campaign page was opened, so every effort part is the
honest half-credit of 10):

```
84.0 excellent listed   Fundingpips Clipping                      payout 40, eligibility 25, effort 10, certainty 9
76.0 excellent listed   THE EXOTIC.XYZ PUBLIC LAUNCH              payout 32, eligibility 25, effort 10, certainty 9
68.0 good      listed   $3 CPM • Weight Loss Animation Clipping   payout 24, eligibility 25, effort 10, certainty 9
64.0 good      listed   Millionaire Podcast Viral Clipping …      payout 20, eligibility 25, effort 10, certainty 9
62.0 good      verified Samsung Galaxy Foldable Phone …           payout 16, eligibility 25, effort 10, certainty 11
```

A campaign whose pay is $5 or more per 1,000 views earns all 40 pay points and can reach `excellent` on pay and
entry alone. That is intended: the effort and certainty parts (35 of 100) only fall once the campaign's own page
is read.

### The one gate failure, stated honestly

The full gate ran **82 suites, 1,622 checks, 101 unittest cases, 0 unittest failures or errors**, and failed one
suite: `tests/test_recorder_restart.py`

```
FAIL app 2: it started from where the transcript had got to   got 45.285125
1 FAILED
18 checks passed
```

That check is about the milliseconds of audio a resumed recording picks up from. Run alone right after the gate,
the same suite passes **all 18 checks**, including that one. This is the same machine-load flake documented in
Phase 1 (`FINAL_IMPLEMENTATION_ROADMAP.md` §14): during the gate the machine was also running the rest of the
82 suites, the test server and ffmpeg. It does not touch campaign code, and the failing suite is not changed by
this phase.

### One environment limit found while checking

Run alone, the end-to-end suite first failed 2 tests with `507` (storage full). The cause is this machine, not
this change: the test server keeps its temporary data on `C:`, which has **15 GB free**, and PeakCut keeps a
**15 GB** reserve (`storage.reserve_gb()`), so its usable budget is 0 GB and every upload is refused. With
`PEAKCUT_STORAGE_RESERVE_GB=3` the same suite passes **82/82**. The full gate below was run with that setting for
the same reason. Nothing in this phase touches storage.

## What Phase 4 needs from this

Video intelligence and production will ask "which campaign is this clip for, and what does that campaign
require". The record's `eligibility` and `effort` fields are where the campaign's rules will land once they are
read from its page, and `url` is where the brief comes from. No new door or token is needed for that: it is one
more read tool and one more write tool on the same door.
