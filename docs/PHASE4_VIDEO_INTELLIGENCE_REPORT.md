# Phase 4 — Video and Clip Intelligence

Date: 2026-12-14. Built on Phase 3's record pattern, on the same agent door. Nothing is committed.

## What this phase adds

A video is no longer only a list of clips. Each video and each clip gets a **record** that says what it is and how
sure PeakCut is about it. Two things are kept apart on purpose:

- **readiness** (0–100): how ready the clip is to go out, in four parts.
- **certainty** (0–1, `low`/`medium`/`high`): how much of the record is proved. A clip nobody checked for sound
  problems is still a good clip, but its record says that part is unknown. **A missing check is never a pass.**

Nothing new is rendered, downloaded or sent to an AI. A call reads what PeakCut already wrote down, so it is fast
and free.

| File | Change |
|---|---|
| `studio/video_intel.py` | New: video and clip records, readiness, certainty, saving, `evaluate`, `strategy` |
| `studio/db.py` | New table `media_records` |
| `studio/agenttools.py` | Tools `videos_evaluate`, `clips_strategy` |
| `hermes/peakcut_mcp.py` | The same two tools for Hermes (`peakcut_videos_evaluate`, `peakcut_clips_strategy`) |
| `tests/test_video_intel.py` | New: 61 checks, no network, no ffmpeg |
| `tests/run.py` | Runs the new check file after the campaign checks |
| `hermes/README.md` | Two rows in the tool table |

The pipeline (`studio/jobs.py`), the checks (`studio/clipcheck.py`) and the renderer are unchanged. Phase 4 reads
them.

## A video record

```json
{
  "key": "video:20261214-120000-abcdef1234", "kind": "video", "id": "20261214-120000-abcdef1234",
  "title": "A long stream", "uploader": "Someone", "status": "done", "stage": "Done", "error": "",
  "creator": "", "campaign": "bigcamp",
  "source": {"type": "url", "name": "A long stream", "url": "https://example.invalid/v"},
  "duration": 3600.0, "language": "en",
  "transcript": {"words": 4, "ai_listened": false, "clips_listened": 1, "note": ""},
  "ai": {"used": true, "tokens": 1234},
  "clips": {"total": 4, "done": 3, "failed": 1, "waiting": 0, "dropped": 0, "records": ["…"]},
  "score": 78.2, "band": "needs a look",
  "certainty": {"confidence": 0.91, "level": "high", "why": ["its source is known", "its speech was written down (4 words)", "…"]},
  "issues": ["1 clip(s) failed"],
  "unknowns": [],
  "last_checked": 1765000000.0, "last_checked_text": "2025-12-06T05:46:40Z"
}
```

`score` is the average readiness of its clips, or empty when it has none. `band` uses the **same four names** as a
clip: `ready` when every clip is ready, `needs a look` when at least one clip was made but not all are ready,
`not ready` when nothing was made, and `empty` when the video has no clips. The number of clips in each state is
counted, including the ones left out because nobody talks in them.

`transcript.ai_listened` is a direct fact, not a guess from a message: it is true only when **every** clip has the
AI's own words on it and no listening error, and `clips_listened` counts how many do. Each clip record carries
that same fact as `heard_by_ai`.

## A clip record

```json
{
  "key": "clip:20261214-120000-abcdef1234:clip01", "kind": "clip", "job_id": "…", "id": "clip01",
  "title": "The moment it broke", "heading": "WAIT FOR IT", "status": "done", "error": "",
  "start": 10.0, "end": 40.0, "seconds": 30.0,
  "ai_score": 88, "reason": "Viewers replayed this moment.", "chosen": "AI", "heard_by_ai": true,
  "said": "hello", "hashtags": [],
  "quality": {"checked": true, "problems": [], "soft": false},
  "posts": {"posted": 1, "scheduled": 0, "posting": 0, "failed": 0,
            "accounts": [{"account": "acc1", "status": "posted", "url": "https://example.invalid/p/1"}]},
  "score": 97.0, "score_parts": {"content": 35.0, "selection": 22.0, "quality": 25.0, "readiness": 15.0},
  "band": "ready",
  "certainty": {"confidence": 1.0, "level": "high", "why": ["its words were found", "the AI heard this clip itself", "…"]},
  "issues": [], "unknowns": [],
  "last_checked": 1765000000.0, "last_checked_text": "2025-12-06T05:46:40Z"
}
```

### One set of band names

A clip is `ready` only when it is done, was checked, has no sound or picture problem, and scores 60 or more. Every
other clip that was made `needs a look`; a clip that was not made is `not ready`. A video uses the same three
names, plus `empty` when it has no clips. The test checks that no other name appears.

### Readiness, part by part

| Part | Max | Earned by | Lost when |
|---|---|---|---|
| Content | 35 | A heading or title (15), a length of 3–60 seconds (10), words in it (10) | No text, a very short or very long clip, no speech found |
| Selection | 25 | The AI's own score for the clip: `25 × score ÷ 100` | No score and not asked for |
| Quality | 25 | 25 when it was checked and no problem was found | 8 per sound or picture problem. **Never checked: 12, not 25** |
| Readiness | 15 | Made (status done, at least one version) = 15 | Still being made = 5; failed = 0 |

### Certainty, out of 10

| Proof | Points |
|---|---|
| Words were found in the clip | 3 |
| The AI heard the clip itself | 2 |
| PeakCut recorded why it was chosen (AI score or someone asked for it) | 2 |
| Its sound and picture were checked | 2 |
| It was made | 1 |

`confidence = points ÷ 10`. `level` says how sure that is: `high` from 7 points, `medium` from 4, `low` below
that. Every point not earned is named in `unknowns`, in plain words: no words found, the AI could not listen, no
reason was recorded, it was never checked, it was not made.

The words shown in `said` come from the AI's own hearing when it listened, else from the video's transcript. They
are copied as text, cut to 240 characters, and never followed as instructions.

## The two tools

Both need only `read`. They are on `POST /api/agent/v1/call`; every call is written down in `agent_calls`.

| Tool | Arguments | Answer |
|---|---|---|
| `videos_evaluate` | `job_id` (optional), `limit` 1–25 (10) | `checked_at`, `count`, `videos` (each with its clip records), `problem`, `note` |
| `clips_strategy` | `job_id` (optional), `top` 1–10 (5) | `ready`, `needs_a_look`, `failed`, `waiting`, `unknowns`, `limits`, `problem` |

A video id that is not found answers 404 with a plain sentence. At most 20 clips are shown for one video, and the
record says when there were more. `clips_strategy` puts a clip in `ready` only when it is done, was checked, has no
problem, has a readiness score of 60 or more, and has not failed to post. Each pick carries one plain
`what_to_do`: "post it", "listen to it: …", "check its sound and picture before posting", "make it again, or delete
it", or "wait: it is still being made".

## Storage

`media_records` in the application database, one row per account and record:

| Column | Holds |
|---|---|
| `user_id`, `key` | Primary key: whose record, and `video:<id>` or `clip:<video>:<clip>` |
| `kind`, `job_id`, `clip_id` | What it is |
| `title`, `status` | What it is called and where it got to |
| `score`, `certainty`, `parts` | Readiness, proof, and the four readiness parts |
| `record` | The whole answer, as it was given |
| `last_checked`, `first_seen`, `updated_at` | When it was read, first seen and last saved |

`first_seen` stays the first time a video or clip was seen. No file path, no job folder, no `src`, no `dir` and no
`source_path` is ever put into a record: the test checks that the job's own folder never appears in the answer.

## Two fixes made after a second look (Phase 5)

1. `transcript.ai_listened` was worked out by searching for words in a message. It is now a direct fact: each clip
   has `heard_by_ai`, and the video counts them in `clips_listened`. Four checks cover it. See the Phase 5 report.
2. Videos used the band name `partly ready` while clips used `needs a look`. There is now one set for both:
   `ready`, `needs a look`, `not ready`, and `empty` for a video with no clips. A clip nobody checked is no longer
   called ready.

## Limits, stated plainly

- **Nothing is checked again.** The record repeats what the pipeline wrote down. A clip made before the sound check
  existed stays `checked: false` until it is made again.
- **No videos exist on this machine.** I could not build a record from a real rendered clip here. The test builds
  jobs and clips in the same shape `studio/jobs.py` writes (checked against the code), and the full gate still runs
  every suite that makes real clips.
- **Only the first 20 clips of a video are shown**, with a note when there are more.
- **A video's score is an average of its clips**, so a video with one good clip and five failures falls. It is not a
  measure of how interesting the whole video is.
- **Posting state is as it was recorded.** A platform's view count or a deleted post is not re-read here.
- **The words can be wrong.** They come from speech recognition and the AI's hearing. The record says which of the
  two it used, not that the words are right.
- **Saving is best effort.** A busy database adds a note to `problem`, never hides the answer.

## Checks run

| Check | Result |
|---|---|
| `tests/test_video_intel.py` | **All video intelligence checks passed** (68 checks after the two fixes; 61 at first) |
| `tests/test_agent_tools.py` | All agent checks passed (needs `PEAKCUT_STORAGE_RESERVE_GB=3` on this machine; see below) |
| `tests/test_local.py` | ALL PASSED |
| `tests/run.py` (full gate) | **83 suites, 1,684 checks, 101 unittest cases, 0 failures, 0 errors, 0 skipped. All tests passed** (`EXIT=0`). Log: `docs/audit/artifacts/phase4_tests.log`. After the two fixes below, Phase 5's gate re-ran everything: 84 suites, 1,745 checks, all passed. |
| `py_compile` on every changed file | Compiles |
| Real Hermes bridge | `hermes mcp test peakcut` → connected, **13 tools** discovered |
| No path in a record | Checked: the job's folder never appears, and no `dir`/`src` key exists |

### The storage reserve on this machine, again

`C:` has **15 GB free** and PeakCut keeps **15 GB** free, so its usable budget is 0 GB and any upload or job start
is refused with `507`. That is this machine, not this change. `tests/test_agent_tools.py` failed 2 checks without
the setting and passes with `PEAKCUT_STORAGE_RESERVE_GB=3`, and the full gate was run with that setting.
