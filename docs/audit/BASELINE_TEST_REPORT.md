# Baseline Test Report

Phase B deliverable. Audited commit `7367508`, working tree clean.

> **Audit-time snapshot, not a guarantee.** These results describe the audit host on 2026-12-07 after
> installing `yt-dlp`, `sherpa-onnx` and `tzdata`. Phase 1 (Revision 3) expects **80 suites**: the
> existing 74 stay registered, `test_whop.py` is rewritten in place, and six new suites are added
> (`earnings`, `posts_single_instance`, `token_crypto`, `sqlite_fk`, `storage_budget`, `tz_windows`).
> See `FINAL_IMPLEMENTATION_ROADMAP.md` §3.

---

## 1. How the suite runs

There is **no pytest, no tox, no CI config**. The project uses a hand-written harness:

- `python tests/run.py` starts a throwaway copy of the app (`python -m studio.server`) on
  `127.0.0.1:8799` with `PEAKCUT_DATA` pointing at a fresh temp folder and an empty database
  (`tests/run.py:23-40`).
- It forces `PEAKCUT_ACCOUNTS=1`, `PEAKCUT_VERIFY_EMAIL=1`, disables SMTP, Google, AI keys and the
  update check, and points the AI at a dead address (`http://127.0.0.1:9/v1`) so nothing external is
  contacted.
- Each test file is a script that prints `PASS …` / `FAIL …` and exits non-zero on failure. A few use
  `unittest` (`test_split_layout`, `test_neon_features`, `test_multistream`, `test_live_chat`,
  `test_e2e_suite`).
- The harness counts `PASS` lines, not assertions inside `unittest` suites, so those five report
  "0 checks passed" while their own output says `Ran N tests … OK`.

## 2. Environment used

| Item | Value |
|---|---|
| OS | Windows 10 19045 |
| Python | 3.14.8 (`py -3`) |
| FFmpeg / FFprobe | 9.0.2 |
| Node | 22.16.0 |
| Docker | 29.8.2 |
| CPU / RAM / disk | Intel i5-3320M, **2 physical cores / 4 logical processors** / 8.5 GB / 26.6 GB free on `F:` |
| Database | SQLite only (no PostgreSQL server available) |

## 3. First run (as-found environment)

The clone had no virtualenv and only some dependencies installed. Result:

- **70 suites passed**
- **4 suites failed**, all for environment reasons, not logic:

| Suite | Error | Classification |
|---|---|---|
| `test_speech.py` | `ModuleNotFoundError: sherpa_onnx` | Missing declared dependency |
| `test_live.py` | `ModuleNotFoundError: yt_dlp` | Missing declared dependency |
| `test_friendly_errors.py` | `ModuleNotFoundError: yt_dlp` | Missing declared dependency |
| `test_yt_limits.py` | `ZoneInfoNotFoundError: America/Los_Angeles` | **Real portability defect**: `tzdata` missing on Windows; not listed in `requirements.txt` |

Raw log: `docs/audit/artifacts/baseline_tests.log`.

## 4. Action taken

`yt-dlp` and `sherpa-onnx` **are** declared in `requirements.txt`. **`tzdata` is not** — its absence is
the defect behind R1, not a setup accident, and this report does not describe it as a declared
dependency. All three have wheels for Python 3.14, so they were installed to unblock the suite:

```
py -3 -m pip install "yt-dlp[default]==2026.10.26" tzdata sherpa-onnx==2.0.1
```

Installing `tzdata` is a **workaround for this audit**, not a fix: Phase 1 package **P1.7** adds it to
`requirements.txt` explicitly, adds a fixed-offset fallback in `posting._pacific_midnight`, and adds
`tests/test_tz_windows.py` so Windows timezone handling is covered. No other dependency was installed
and no project file was modified during the audit.

Re-running the four affected suites: **all pass** (`docs/audit/artifacts/followup_tests.log`, 28 PASS
lines, 0 FAIL).

## 5. Clean full run

After the dependencies were present:

- **74 of 74 suites passed**
- `All tests passed.` and process exit code **0**
- **1,417 PASS checks + 101 unittest tests** = **1,518 assertions**
- **0 failures, 0 errors, 0 skipped**

Raw log: `docs/audit/artifacts/baseline_tests_clean.log`.

Duration: the harness does not print one. Log timestamps show the first (failing) run took ~13 minutes
and the clean run ~20 minutes end to end.

### Per-suite results

| # | Suite | Checks |
|---:|---|---:|
| 1 | permissions | 59 |
| 2 | abuse and limits | 44 |
| 3 | queue under load | 17 |
| 4 | a day-long video in little memory | 5 |
| 5 | deleting and bulk actions | 19 |
| 6 | saving a video when Windows says busy | 5 |
| 7 | your own big text on the clips | 25 |
| 8 | hashtags made without an AI | 19 |
| 9 | big uploads in pieces | 27 |
| 10 | AI services | 37 |
| 11 | no sign-in, and the AI key from the dashboard | 42 |
| 12 | Hindi and Urdu captions in Roman letters | 29 |
| 13 | turning captions off and back on | 16 |
| 14 | connecting YouTube, Instagram and TikTok | 68 |
| 15 | the new-version notice | 20 |
| 16 | no limits by default | 9 |
| 17 | captions never overlap, stuck clips, sentence endings | 20 |
| 18 | ad breaks and frozen screens | 8 |
| 19 | answers that are not quite right | 11 |
| 20 | waiting out AI rate limits | 18 |
| 21 | knowing which game a stream is | 32 |
| 22 | finding the facecam in a gaming stream | 32 |
| 23 | recording time: the buffer knows where each piece sits | 19 |
| 24 | fresh installs: ffmpeg, the speech model, AI errors | 22 |
| 25 | the storage folder: full drive, open, move | 20 |
| 26 | security: visitor address, email addresses, Google sign-in, prompts | 21 |
| 27 | long logs, the machine monitor, failed recordings, admin day totals | 11 |
| 28 | speech models for other languages: Arabic, downloads, the second machine | 42 |
| 29 | post text: write again with AI, edit, post without re-making | 36 |
| 30 | live recording stops and empty stream URLs | 4 |
| 31 | deleting keeps what was not asked for; a stopped stream is skipped | 15 |
| 32 | content schedule: by day, moved, posted now, owner only | 24 |
| 33 | a campaign posts its clips by itself: score, gap, daily limit | 10 |
| 34 | templates: ready-made and own, picked per video or streamer, old looks kept | 49 |
| 35 | Twitch ads are left out of recordings | 9 |
| 36 | a YouTube post is posted once YouTube has processed it | 5 |
| 37 | caption language: picked per video or streamer, translated line by line in sync | 18 |
| 38 | a style without captions or heading: never asked of the AI | 17 |
| 39 | YouTube limits wait instead of failing; videos gone from YouTube stop showing as posted | 6 |
| 40 | video quality follows the style | 11 |
| 41 | the streamer's cam found by the AI on real frames, checked | 8 |
| 42 | admin account list, any size | 12 |
| 43 | feedback: seen on view, removable | 19 |
| 44 | channel links and auto-record back-off | 14 |
| 45 | live always gives a clip, hand clips always titled | 9 |
| 46 | live now: find a streamer, clip 24/7 | 33 |
| 47 | clip anyway when nothing was found | 17 |
| 48 | yt-dlp errors in plain words | 7 |
| 49 | live clips keep their footage while waiting | 6 |
| 50 | the recorder service runs ffmpeg apart from the app | 14 |
| 51 | a live recording carries on through an app restart | 19 |
| 52 | live recording without the recorder: drop, reconnect, end | 12 |
| 53 | a restart carries the same recording on: clock, transcript, clips | 10 |
| 54 | campaign logo, tags and sentence titles | 31 |
| 55 | campaigns to earn from, read from Content Rewards | 46 |
| 56 | each campaign's own result rules | 17 |
| 57 | YouTube keeps working when it refuses this server | 13 |
| 58 | cancelling a video while it is being made | 5 |
| 59 | the speech machine starts fresh when its memory fills | 7 |
| 60 | the AI hears each decided clip (Gemini only); chat speed on Kick too | 65 |
| 61 | live recording gets past the opening ad, and says when it is stuck | 16 |
| 62 | updating from an older PeakCut: everything is still there | 28 |
| 63 | the app icon and the updated message | 8 |
| 64 | no working AI key, no clipping | 14 |
| 65 | hardware encoder fallback | 9 |
| 66 | clip quality checks | 11 |
| 67 | exact moments, YouTube heatmap and profanity clean | 51 |
| 68 | Whop campaigns integration and earnings | 14 |
| 69 | post queue: change schedule and keep the right order | 1 |
| 70 | multi-stream studio watching and clipping | 5 unittest tests |
| 71 | neon split-screen layout and branding | 6 unittest tests |
| 72 | split layout geometry and rendering | 4 unittest tests |
| 73 | live YouTube chat spike detection | 4 unittest tests |
| 74 | end-to-end custom feature suite | 82 unittest tests |
| | **Total** | **1417 PASS checks + 101 unittest tests** |

## 6. Static checks, builds and deployment validation

| Check | Result |
|---|---|
| Linters / formatters | **None configured** (no ruff/flake8/mypy/eslint config, no npm lint script) — nothing to run |
| Type checking | **None** |
| Python syntax/import | Implicitly covered: the app starts and serves 74 suites |
| Frontend build | **No build step**: `web/index.html` is served as-is. `npm run build` is Remotion-only and was **not run** (`node_modules/` absent; a large install was not authorised) — **BLOCKED** |
| `docker compose config` | Fails without `.env` (`env file …/.env not found`), which is expected. With `POSTGRES_PASSWORD`/`PEAKCUT_DOMAIN` supplied it parses; image build not attempted |
| PostgreSQL path | **NOT EXECUTED** — no server available; all tests use SQLite. The `postgresql+psycopg` normalisation is untested at runtime — **BLOCKED** |
| Browser/E2E UI | `test_e2e_suite.py` drives the app via `TestClient`/HTTP, not a real browser. No Playwright run |

## 7. What the green suite does and does not prove

**Proves:** authentication and isolation, upload caps, queue fairness, job lifecycle and cancellation,
restart recovery for jobs and recordings, caption layout and timing, campaign parsing from fixtures,
OAuth state handling (mocked), publish queue dedupe/retry/quota logic, storage checks, admin boundaries,
security hardening, and 82 end-to-end requirement tests.

**Does not prove:**
- real speech-to-text inference (model not downloaded);
- real downloads (yt-dlp mocked, no external media);
- real publishing (all platform calls mocked);
- PostgreSQL behaviour;
- Docker image behaviour;
- the 689 KB SPA rendering in a real browser;
- anything about Content Rewards' live page (fixtures only; no network call made).

## 8. Findings from testing

| # | Severity | Finding |
|---|---|---|
| R1 | High | `tzdata` is missing from `requirements.txt`; `posting._pacific_midnight` uses `ZoneInfo("America/Los_Angeles")` and **crashes** when it is absent (Windows installs without the package). Confirmed by `test_yt_limits` failing with `ZoneInfoNotFoundError` |
| R2 | Medium | The harness reports "0 checks passed" for five `unittest`-based suites, hiding ~101 tests from its own totals and from CI output |
| R3 | Medium | No linter, type checker or CI workflow exists; regressions are only caught by this local suite |
| R4 | Medium | `test_whop.py` asserts fabricated constants as truth (see `CAMPAIGN_DISCOVERY_AUDIT.md` C1) — a green suite here is misleading |
| R5 | Low | `requirements.txt` pins `fastapi==0.162.5`/`SQLAlchemy==2.0.57`; the audit host had 0.142.2/2.1.6 installed and everything passed, so the pins are not exercised in this environment |
| R6 | Low | No test covers `PRAGMA foreign_keys` (which is not enabled at all) or orphan cleanup after user deletion |
| R7 | Low | No coverage measurement is configured, so "green" says nothing about which branches ran |
