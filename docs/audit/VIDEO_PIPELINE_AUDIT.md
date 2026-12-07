# Video Processing Pipeline Audit

Phase D deliverable. Audited commit `7367508`.
All test media was synthetic and generated locally in a temporary folder (deleted after the audit; the
probe script is kept at `docs/audit/artifacts/probe_check.py`). No user video was processed and no
external service was called.

---

## 1. Pipeline as implemented

```
source (URL | chunked upload | live recording)
  └─ media.download / upload parts                 media.py:382, server.py:1130-1246
       └─ media.probe (ffprobe)                    media.py:422
            └─ media.extract_audio → 16 kHz mono    media.py:439
                 └─ transcribe (sherpa-onnx pool | remote ASR | YouTube transcript)
                                                    transcribe.py, media.youtube_words
                      └─ brain.find_clips (AI)      brain.py:411
                           └─ per clip: listen (Gemini) / caption fix
                                └─ render.render_clip (FFmpeg + Pillow, 1080×1920@30)
                                                    render.py:738
                                     └─ quality checks   quality.py, clipcheck.py
                                          └─ clip done → posting.on_clip_ready
```

Job statuses: `queued → running → done | stopped | error` (live jobs use `live`).
Clip statuses: `queued → rendering → done | error | dropped`.
Evidence: `jobs._run_job` (`jobs.py:1486-1778`), `jobs._worker` (`jobs.py:1780-1870`),
`jobs.render_one` (`jobs.py:758`).

### Stage detail

| Stage | Implementation notes |
|---|---|
| Ingest | yt-dlp with site allow-list (`media.site_allowed`), height cap, YouTube transcript preference (`PEAKCUT_YT_TRANSCRIPT=1`), cookies/proxy support |
| Probe | Requires a video **and an audio** stream; rejects >4K and <16 px; honours rotation metadata (`media.probe`) |
| Audio | `ffmpeg -vn -ac 1 -ar 16000 -t <max> -af aresample=async=1:first_pts=0` |
| Transcription | sherpa-onnx NeMo transducer models; per-language models; local pool or remote worker; YouTube's own words preferred when available |
| Selection | `brain.find_clips` uses loudness windows + transcript + AI, `max_clips`, `min_len`/`max_len`, and **explicit overlap rejection** (`brain._overlaps`, used at `brain.py:455,477,643`) |
| Exact cut | optional Gemini audio "listen" on the chosen stretch sets a tenth-of-a-second cut and caption words |
| Render | 1080×1920, 30 fps (`config.OUT_W/H/FPS`), layouts (blur/fit/split/facecam), ASS karaoke captions, watermark, emoji, short temp folder to dodge MAX_PATH |
| Quality | `quality.py` (static/black frames), `clipcheck.py` (output sanity), checks stored on the clip |
| Publish hook | `posting.on_clip_ready` |

---

## 2. What was actually executed

### 2.1 Synthetic media probe (new test, `docs/audit/artifacts/probe_check.py`)

| Case | Result |
|---|---|
| Valid 8 s, 640×360, with AAC audio | **OK** — `duration=8.0, width=640, height=360` |
| Valid 5 s, no audio | **Rejected** — `RuntimeError: This file has no audio track, so there is nothing to transcribe.` |
| 200 KB of random bytes named `.mp4` | **Rejected** — `ffprobe failed: … moov atom not found` |
| Text file named `.mp4` | **Rejected** — `ffprobe failed: Invalid data found` |
| Missing file | **Rejected** — `No such file or directory` |
| Valid MP4 with a `.xyz` extension | **Accepted** — FFprobe sniffs content, extension is irrelevant |

FFprobe independently confirmed the valid file: video 640×360 @30 fps, audio stream present,
`duration=8.000000`. The probe returns width/height/duration only (no fps/audio flags), which is all the
pipeline needs.

### 2.2 Real encode measurement (new test)

Source: 30 s 1920×1080 synthetic, transcoded to 1080×1920 with `libx264 -preset veryfast -crf 23`.

- Wall time: **17.7 s for 30 s of output (~1.7× realtime)** on this 4-core CPU.
- `ffprobe` on the output: **1080×1920, H.264** — the vertical format is produced correctly.

### 2.3 Repository suites covering the pipeline (executed)

| Suite | Checks | Covers |
|---|---|---|
| `test_quality.py` | 11 | quality gates follow the chosen style |
| `test_clipcheck.py` | 11 | clip quality checks |
| `test_encoders.py` | 9 | hardware encoder fallback |
| `test_longvideo.py` | 5 | day-long video in little memory |
| `test_stuck.py` | 20 | captions never overlap, stuck clips, sentence endings |
| `test_captions.py` | 16 | captions off/on, word timing |
| `test_split_layout.py`, `test_neon_features.py`, `test_multistream.py`, `test_live_chat.py` | unittest (OK) | layout geometry and rendering |
| `test_cancel.py` | 5 | cancelling mid-processing |
| `test_jobsave.py` | 5 | saving when Windows says busy |
| `test_load_queue.py` | 17 | fair queue under load |
| `test_tools.py` | 22 | missing ffmpeg, speech model, AI errors |
| `test_live_recovery.py` | 16 | stuck recordings, ad at start |
| `test_recorder*.py` | 14 / 19 / 12 / 10 | recorder service, restart, resume |
| `test_upgrade.py` | 28 | upgrading an older install |

Total baseline (first run): **74 suites, 1,366 reported PASS checks + 82 unittest tests**.

---

## 3. Pipeline failure modes and how the code behaves

| Scenario | Behaviour | Verified |
|---|---|---|
| Invalid / corrupt video | `media.probe` raises a plain message; job ends `error`; `error.log` written | **Yes** (synthetic) |
| Missing audio | Rejected at probe with a clear message | **Yes** (synthetic) |
| Unsupported format | FFprobe content-sniffs; genuinely unsupported files rejected | **Yes** (synthetic) |
| FFmpeg unavailable | `tools.missing()` prints help at start; `test_tools` covers the message | Yes (test) |
| Empty AI response / bad JSON | `ai.py` error handling + `brain` retries; `test_answer`, `test_retry` | Yes (tests) |
| Invalid timestamps | clips clamped to `job["duration"]` (`render_one`), `max_len`/`min_len` normalised at create | Yes (code) |
| Overlapping clips | Rejected by `brain._overlaps` before a clip is accepted | Yes (code + `test_stuck`) |
| Rendering failure | Clip → `error` with friendly message; job continues with other clips | Yes (`_wait_for_clips`) |
| Interrupted job | On restart, `resume` jobs are requeued; half-made clips requeued or marked `error` | Yes (`test_upgrade`, `test_recorder_restart`) |
| Job cancellation | `cancel` drops queued/rendering clips as `dropped` (not errors) | Yes (`test_cancel`) |
| Duplicate processing request | **No dedupe** — the same URL can be submitted twice on purpose; only `force` resume is guarded | By design |
| Missing output directory | `job_dir` created at `create`; moved folders repaired by `_remap`/`load_user` | Yes (code) |

## 4. Findings

| # | Severity | Finding |
|---|---|---|
| V1 | Medium | The pipeline **requires an audio track**; silent gameplay or music-only videos are rejected at probe. Correct for a caption-first product, but an agent must know it before choosing a source |
| V2 | High (process) | **No real speech inference was exercised** in this audit: the 480 MB model was not downloaded (bandwidth/time). Transcription is therefore verified by mocked tests only — **BLOCKED** |
| V3 | Medium | **No real download was exercised**: yt-dlp paths are mocked in tests and no external video was fetched (per audit rules) — **BLOCKED** |
| V4 | Medium | Render throughput is CPU-only here (no NVIDIA GPU): ~1.7× realtime for a 60 s vertical clip becomes ~35 s each, so 6 clips ≈ 3.5 min per video before transcription |
| V5 | Medium | YouTube upload reads the whole clip into memory (`accounts.youtube_upload`) — fine for shorts, not for long renders |
| V6 | Low | Caption render uses a short temp folder to avoid Windows MAX_PATH; good, but only for the render step — deeply nested data paths remain risky |
| V7 | Low | `fps` is not returned by `probe`; render assumes 30 fps output regardless of source |
| V8 | Low | No end-to-end assertion on final audio/video sync beyond `test_captions`/`test_stuck`; a long-run sync drift check would be cheap to add |

## 5. Preserve, do not rewrite

`media.py`, `transcribe.py`, `render.py` and the job lifecycle are solid, tested and handle Windows and
restart edge cases that are expensive to rediscover. Any agentic "Clip Production Agent" should call
`jobs.create`/`jobs.enqueue` and never re-implement cutting, captioning or rendering.
