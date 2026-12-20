# Phase 5 — Clip Production and Quality Control

Date: 2026-12-14. Built on Phase 4's records and Phase 3's campaign records, on the same agent door. Nothing is
committed.

## What this phase adds

Phase 4 says what a clip **is**. Phase 5 says what a clip **will be** and whether it **may go out**.

| File | Change |
|---|---|
| `studio/production.py` | New: plan, review, start, saving |
| `studio/db.py` | New table `production_records` |
| `studio/agenttools.py` | Tools `production_plan`, `production_review` (read) and `production_start` (`jobs:write`); a tool's own `ValueError` now answers 400, not 500 |
| `hermes/peakcut_mcp.py` | The same three tools for Hermes |
| `tests/test_production.py` | New: 54 checks, no network, no ffmpeg |
| `tests/run.py` | Runs the new check file after the video checks |
| `hermes/README.md` | Three rows in the tool table |

The pipeline, the renderer and the posting queue are unchanged. Production reads their rules and calls the existing
route to start a video, so quota, the AI key and the site check are the same as on the dashboard.

## The plan

`production_plan` answers: if this streamer and this campaign make a video now, what will the clips be like, and
what stops it?

```json
{
  "key": "plan:creator:a-streamer:1a2b3c4d", "kind": "plan", "job_id": "",
  "title": "Big campaign", "status": "can start", "decision": "can start",
  "creator": {"id": "a-streamer", "name": "A streamer"},
  "campaign": {"key": "1a2b3c4d", "name": "Big campaign", "rate_per_1000": 2.5, "hashtags": ["bigclips"]},
  "what": {"max_clips": 3, "min_len": 20, "max_len": 45, "style": "bounce", "layout": "blur",
           "captions": true, "focus": "", "hashtags": ["bigclips"], "rate_per_1000": 2.5},
  "source_of_rules": "the campaign's own rules",
  "can_start": true, "blockers": [], "warnings": [], "unknowns": ["PeakCut cannot promise how many good moments…"],
  "job": null,
  "last_checked": 1765000000.0, "last_checked_text": "2025-12-06T05:46:40Z", "problem": ""
}
```

Rules are taken in this order: the campaign's own rules, then the streamer's settings, then PeakCut's defaults.
`source_of_rules` says which one was used, so a person can tell a campaign rule from a default.

**Blockers** (any one means `can_start: false`):

- no working AI key;
- the drive PeakCut saves to is almost full;
- ffmpeg is missing;
- the campaign is not set up yet (`ready: false`);
- the link is not a YouTube, Twitch or Kick link.

**Warnings** say what is missing but does not stop a start: no campaign (no campaign hashtags or small text), no
streamer (the account's default look), a campaign that asks for no hashtags.

**Unknowns** say what the plan cannot know: how many good moments a video has, the campaign's page (only the saved
campaign is read), and that the pay is a saved number, not a freshly checked one.

With `job_id`, the plan describes a video that already exists, using the campaign saved on it.

## The review

`production_review` answers, for each clip of a video: `pass`, `needs a look` or `fail`, with the reasons and the
one thing to do.

A clip **passes** only when all of these hold:

- it was made (`status: done`);
- its sound and picture were checked and no problem was found;
- its length is inside the rules (`min_len` to `max_len`);
- it carries every hashtag the campaign asks for;
- it has a heading or a title;
- its readiness score is 60 or more.

Otherwise it `needs a look`, with a named reason, such as:

- "It is 60 seconds; the rules ask for 20 to 45 seconds."
- "It does not carry the campaign's hashtags: #bigclips."
- "Its sound and picture were not checked."
- "It has no heading or title."

A clip that was not made **fails**: "It was not made: the original video is no longer kept."

`fix` is one plain instruction: "post it", "trim it to the campaign's length, or pick another moment", "add the
campaign's hashtags before posting", "check its sound and picture before posting", "listen to it and fix or replace
it", "make it again, or delete it", "give it a title", or "watch it once before posting".

If a video was made for a campaign that is no longer in My campaigns, the review says so and passes no clip: it
cannot check length or hashtags it does not have. It does not guess.

The review uses PeakCut's own sound and picture check (`clipcheck`) through Phase 4's record. It does not watch the
clip again.

## Starting a production

`production_start` (`jobs:write` only) starts a video with a streamer and a campaign, so its clips follow that
campaign's rules:

```
POST /api/agent/v1/call
{"tool": "production_start",
 "args": {"url": "https://www.youtube.com/watch?v=…", "creator_id": "a-streamer", "campaign_key": "1a2b3c4d"},
 "idempotency_key": "week-49-streamer-a"}
```

It refuses a campaign that is not there (404), a campaign that is not set up yet (400) and a link that is not a
YouTube, Twitch or Kick link (400) before anything is queued. It then calls the same route as the dashboard, so the
AI key, quota, site and slot checks are identical. The same idempotency key twice starts one video, not two.

## Storage

`production_records` in the application database:

| Column | Holds |
|---|---|
| `user_id`, `key` | Primary key: whose record, and `plan:…` or `qc:<video>:<clip>` |
| `kind`, `job_id`, `clip_id` | `plan` or `qc`, and what it is about |
| `title`, `decision` | What it is called, and `can start`, `blocked`, `pass`, `needs a look` or `fail` |
| `record` | The whole answer as it was given |
| `last_checked`, `first_seen`, `updated_at` | When it was read, first seen and last saved |

A plan is written down when it is asked for; each clip decision is written down when a review runs. `first_seen`
stays the first time it was seen.

## The tools

| Tool | Permission | Arguments | Answer |
|---|---|---|---|
| `production_plan` | read | `creator_id`, `campaign_key`, `job_id`, `url` (all optional) | The plan above |
| `production_review` | read | `job_id` (optional: the newest video) | Video, campaign, rules, one decision per clip, counts, `limits` |
| `production_start` | jobs:write | `url` (needed), `creator_id`, `campaign_key`, `style` | The new video, as `jobs_list` shows it |

A tool's own refusal (a bad link, a campaign not set up) now answers 400 with its plain sentence, not 500. A
campaign or video id that is not found answers 404.

## Limits, stated plainly

- **No videos exist on this machine.** No real rendered clip could be reviewed here. The test builds a video, a
  streamer and a campaign in the same shape the app writes (checked against `studio/jobs.py` and
  `studio/creators.py`), and the full gate still runs every suite that makes real clips.
- **The campaign page is not opened.** Hashtags and rules are the ones saved in My campaigns; the review says so.
- **A review does not watch the clip.** It trusts the sound and picture check that ran when the clip was made.
- **`pass` is not a promise of payment.** It means the clip fits the saved rules and PeakCut's own checks, not that
  a platform or a brand will accept it.
- **No publishing, deleting or editing.** No tool in this phase can post a clip or change one.
- **Starting needs an AI key and room on the drive**, like any other video.

## Checks run

| Check | Result |
|---|---|
| `tests/test_production.py` | **All production checks passed** (54 checks) |
| `tests/test_video_intel.py` | All video intelligence checks passed (68 checks, after the two fixes below) |
| `tests/test_agent_tools.py` | All agent checks passed (needs `PEAKCUT_STORAGE_RESERVE_GB=3` on this machine) |
| `tests/run.py` (full gate) | **84 suites, 1,745 checks, 101 unittest cases, 0 failures, 0 errors, 0 skipped. All tests passed** (`EXIT=0`). Log: `docs/audit/artifacts/phase5_tests.log` |
| `py_compile` on every changed file | Compiles |
| Real Hermes bridge | `hermes mcp test peakcut` → connected, 16 tools discovered |

### The two Phase 4 fixes made first

1. **`transcript.ai_listened` was worked out by searching the words in a message.** It is now a direct fact: each
   clip carries `heard_by_ai` (the AI's own words are on it and there is no listening error), and the video counts
   them (`clips_listened`) and says `ai_listened` only when every clip was heard. Four new checks cover it,
   including a clip with a listening error, which is not counted as heard.
2. **Bands mixed two sets of names** (`partly ready` for videos, `needs a look` for clips). There is now one set:
   `ready`, `needs a look`, `not ready`, plus `empty` for a video with no clips. A clip is `ready` only when it is
   done, checked, has no problem and scores 60 or more; a clip nobody checked is no longer called ready. The test
   checks that no other name appears.
