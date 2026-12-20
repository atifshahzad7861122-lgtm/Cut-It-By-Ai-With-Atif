# PeakCut Existing Clipper — Capability Report

Date: 2026-12-19. This report describes what the clipper already built into this repository can do today.
It is based on the code and test suites in the repository. It does not claim live platform testing.

## 1. What the user can give it (inputs)

- **Video link:** YouTube, Twitch or Kick (allowed sites from `PEAKCUT_ALLOWED_SITES`). The app previews the
  title, uploader and duration, and fetches the video with `yt-dlp`.
- **Uploaded video file:** mp4, mov, mkv or webm. Large files upload in pieces (`PEAKCUT_UPLOAD_PART_MB`).
- **Live stream:** watch a creator's channel, record the stream, and cut clips while it runs. A live recording
  continues through a restart, and the recorder service can run separately from the app.
- **Existing local video / recording:** through the same job flow.
- **Clip options:** per video or per streamer/campaign — clip count, minimum/maximum length, caption style and
  language, layout, visual template, quality, hook/description text, focus words, and game rules when a game is
  known.

## 2. Finding moments ("what to clip")

- **AI moment finder (default):** PeakCut reads the timestamped transcript plus loudness marks. It asks the
  configured AI provider for the best moments and returns start/end times with titles, hooks and scores.
  The AI provider is chosen by the owner (Gemini, OpenAI, xAI, Groq, OpenRouter, Anthropic, local Ollama or a
  custom OpenAI-compatible service). Without a working AI key, clipping is refused with a plain message.
- **Sentence-aware snapping:** clip edges snap to sentence boundaries and stay inside the allowed length. A clip
  starts at the beginning of a line and ends where a sentence finishes.
- **"Clip anyway":** if nothing stood out, the owner can ask for the best available moments instead.
- **Live judging:** during a live stream, PeakCut checks the recent transcript and chat signals to pick moments
  in real time.
- **Exact moments / manual moments:** the owner can paste exact times (for example `1:05:10 - 1:06:09`) or use
  YouTube's "Most replayed" heatmap and timestamps.
- **Existing alternate finder:** a previous moment finder and evaluation rules remain in tests; the AI finder
  is the production default.

## 3. Speech and transcript

- **Speech-to-text runs locally** with sherpa-onnx models. English is the default model; other spoken languages
  (Arabic so far) are downloaded only when chosen. A second machine with a GPU can run the optional ASR worker.
- **YouTube's own transcript** can be used first when available (`PEAKCUT_YT_TRANSCRIPT`), with local
  transcription as fallback.
- **Word-level timing** is kept for captions and for snapping clip edges.
- **Caption languages:** per video or streamer; captions can be translated line by line in sync.
- **Roman Hindi/Urdu captions:** handled in Roman letters.

## 4. Rendering and editing

- **Clip making:** FFmpeg cuts the video; clips render in a short temporary folder and are moved into place, so
  long Windows paths do not break caption rendering. A stuck clip is stopped (`PEAKCUT_CLIP_MINUTES`).
- **Layouts:** several ready-made layouts (for example vertical crop, blur background, split screen, facecam
  detection) plus custom templates. The streamer's camera can be found automatically.
- **Captions and styling:** caption fonts, styles (bounce, clean, etc.), colours, emphasis, heading/hook text,
  overlays, logos and branding presets.
- **Caption editing:** after a clip is made, the owner can edit its text, rewrite it with AI, edit subtitles and
  re-render without remaking the whole clip.
- **Other renders:** hand clips from the live stream, "clip anyway", clip re-render, subtitle files, covers and
  copy/download of clips (including ZIP).
- **Quality checks:** sound/picture checks on each clip (no sound, quiet, crackling, black, frozen frames),
  plus readiness score and plain warnings.
- **Clip preview:** a browser preview and Remotion preview/render scripts exist separately.

## 5. Campaigns, rules and branding

- **Campaigns:** reads the public Content Rewards list and details, scores campaigns 0–100, shows payout,
  budget health, competition, freshness and change log. It keeps "My campaigns" with per-campaign result rules
  (length, clip count, hashtags, style, layout, logo).
- **Campaign rules (production hardening):** versioned structured rules per campaign with source, version, hash
  and required flags. Deterministic checks block approval/publish when a required rule is unknown or failed
  (disclosure, CTA, watermark, hashtags, mentions, duration, aspect ratio, captions, platforms, rights,
  prohibited content, deadline). Rules can be entered by the owner or extracted deterministically from pasted
  document text; nothing is guessed.
- **Branding:** profiles by default, campaign, streamer or account (identity text, voice notes, colours, brand
  hashtags, clip consistency checks, text ideas).
- **Source discovery:** lists candidate source links from public briefs, existing videos and streamers with a
  rights guard and duplicate check.
- **Whop integration:** live Whop clipping campaigns are supported when a key is configured; demo entries are
  excluded.

## 6. Approvals and publishing safety

- **No post without owner approval:** each clip needs an approval bound to the clip snapshot, artifact hash and
  campaign rule version/hash. A changed clip or changed rules make the approval stale.
- **Approval policy:** optional auto-approve policy behind owner start gate, daily caps, audit events and
  pause/stop. It cannot approve a run start.
- **Post queue:** scheduling with spacing and daily caps, moving posts, cancel, retry, "Post now", retry of
  dry-run posts; single-instance file lock; atomic queue writes.
- **Publishing platforms in code:** YouTube Shorts, Instagram and TikTok via official OAuth integrations. Real
  live upload has not been tested in this workspace (no account connected).
- **Fail-closed safety:** `PEAKCUT_PUBLISH_MODE` defaults to `blocked`; missing or invalid value stays blocked;
  `PEAKCUT_TEST_MODE=1` blocks real publishing and Drive writes; `dry_run` records a plan only.
- **Re-checks before upload:** approval, artifact hash, rule version, account/platform rules and limits are
  checked again just before upload.
- **Idempotency and unknown outcomes:** a duplicate request or timeout does not upload twice. An unknown outcome
  is marked failed with "check the account" and is never auto-retried.
- **Retries:** only safe errors retry (up to 3 times); quota errors wait for the YouTube daily reset; channel
  upload limits wait for tomorrow up to three times.
- **Restart recovery:** interrupted uploads become a safe manual-check state; queued jobs resume from the last
  finished part; duplicate source URL requests return the active job unless intentional reprocessing is asked.

## 7. Analytics, learning, money and operations

- **Analytics:** reported views for YouTube and Instagram are collected every 30 minutes; TikTok view counts
  are not collected yet. Summaries show only platform-reported numbers, never guessed values.
- **Publishing intelligence:** account health, queue blockers with plain reasons, best local posting times
  (minimum sample), read-only preflight for one clip.
- **Learning profile:** saved local learning by platform, streamer, campaign and posting time, with plain
  suggestions and limits.
- **Earnings and revenue:** estimated, confirmed and paid money are kept apart; confirmed/paid need owner
  evidence; CSV/row statement import skips exact duplicates and reports bad rows; no live payout or statement
  download.
- **Operations:** next actions from waiting gates, queue blockers, failures and revenue alerts; read-only plan
  per account; local patrol report; optional bounded background patrol via `PEAKCUT_PATROL_EVERY` (off by
  default, minimum 30 seconds).
- **Reports to Google Drive:** syncs recent clips with cover, caption file and subtitles; builds a daily Excel
  report (sheets for summary, campaigns, creators, clips, posts, accounts, last 14 days). Text is stored as
  inline text, so formula-like text is not run as a formula; tokens and keys never go into the report.

## 8. Agents, Hermes and integrations

- **Agent door:** token-scoped agent API (`read`, `jobs:write`, `runs:write`, etc.) with an audit call log;
  agents cannot approve starts or clips, edit policies, import revenue, run patrol or bypass publish checks.
- **In-app agent loop:** runs fixed stages, saved checkpoints, policy per account, self-check and approval gate;
  the owner can start/pause/resume/stop runs and approve run starts.
- **Hermes bridge:** MCP stdio bridge with 37 tools for inspecting runs, campaigns, sources, branding,
  publishing intelligence, learning, revenue and operations, plus limited run controls. It cannot approve,
  publish or change policy.
- **Google Drive:** OAuth connection, clip storage and daily report; writes are blocked in test mode.

## 9. Data, storage and deployment

- **Storage:** SQLite by default, PostgreSQL via `DATABASE_URL`; WAL mode and foreign keys on SQLite. Data folder
  holds videos, clips, speech models, user state files and the database.
- **Single-owner self-hosted:** local run with `python -m studio.server`; sign-in off by default for one local
  owner, or `PEAKCUT_ACCOUNTS=1` for multi-user.
- **Docker Compose:** app + PostgreSQL + optional Caddy/recorder, health checks, restart policy, persistent
  volumes, env file.
- **Backup/restore:** CLI creates a zip with a consistent SQLite snapshot (or `pg_dump` SQL) and small state
  files (`.json`, `.jsonl`, `.txt`; media with `--with-media`). It never includes `.env`, keys, Hermes folder or
  models. Verify checks checksums and database integrity; restore only writes into a new or empty folder.
- **Health and logs:** `/healthz` shows non-sensitive components (database, worker, storage, Drive, campaign
  fetcher, posting mode). Request correlation ids are in logs; logs drop tokens, captions, transcripts and
  descriptions.
- **Startup validation:** checks publish mode, test mode, public bind with sign-in off, non-https public URL,
  token key and database reachability, with plain warnings.
- **Security:** tokens encrypted at rest; platform error text redacts token-like values; CSRF/host/rate-limit
  checks; admin area; optional email verification; SMTP.

## 10. What is tested (local, mocked, blocked mode)

- Full gate: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`. Latest clean full gate
  before the ClipsAI experiment: 94 suites, 2,475 checks, 101 unittest cases, 0 failures/errors/skipped, exit 0.
- New production-hardening suite covers campaign rules, publish gate, stale approvals, fail-closed modes,
  idempotency/unknown outcome, restart recovery, OAuth redaction, quota backoff, duplicate URLs, health, logs,
  backup/restore, patrol and spreadsheet safety.
- Tests use temporary data folders and fake uploaders. No real account, live post, paid API or user media is used.

## 11. ClipsAI scope (closed — future optional benchmark only)

- The existing clipper already covers the required clipping workflow. No new clipping engine or orchestration
  framework is proposed, because there is no specific unmet capability and no measured quality gap.
- The first ClipsAI experiment (optional adapter and benchmark draft) was **stopped and left incomplete**. Its
  test suite was never finished or verified. No comparison was run on real or permissioned media, and **no
  comparative result (overlap, quality or reviewer ratings) was verified**.
- ClipsAI is documented only as a future optional benchmark idea in
  `docs/implementation/OPEN_SOURCE_TOOLS_EVALUATION.md`. No ClipsAI code is in the active tree, requirements or
  pipeline. It is not a production-readiness blocker.
- A new engine should be proposed only if a specific unmet capability or a measured quality gap appears on
  permissioned samples. Any future ClipsAI output would remain candidate time ranges only and could never bypass
  approval, campaign-rule checks or the publish gate.

## 12. Known limits (today)

- No real social account was connected and no live post was made in this workspace; OAuth/publish paths are
  code-complete and mock-tested only.
- Joined-only campaign rules, reference files, login/CAPTCHA pages and rights verification are not fetched
  automatically; the owner enters or confirms them.
- TikTok view counts are not collected. Engagement metrics and significance tests are not present.
- PostgreSQL migration and `pg_dump` backup were not run against a real PostgreSQL server here.
- The ClipsAI experiment is closed as a stopped, incomplete trial with no verified comparative result. It is a
  future optional benchmark idea only, not part of the clipper and not installed. The existing moment finder
  stays the default.
- Rate limits/policies of YouTube/Instagram/TikTok and AI providers apply; platform app review is an owner task.
- The current working tree has uncommitted changes from Phases 2–6 and production-hardening work.
