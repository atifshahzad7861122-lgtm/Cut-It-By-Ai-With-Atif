# Bounded Autonomy Clipping Agent — Implementation Report

Date: 2026-12-19. This adds bounded autonomy inside the existing PeakCut architecture. It reuses the existing
clipper, campaign rules, approvals, publishing queue, Drive sync, learning profile, agent loop and Hermes bridge.
It does not rewrite them and does not add Postiz, LangGraph, n8n or ClipsAI.

## 1. Implemented functionality and exact files

| Area | What was added | Files |
|---|---|---|
| Bounded-autonomy engine | Owner settings/modes (`dry_run`, `approval_required`, `bounded_auto`), checkpointed stages `discover -> normalize -> rules_check -> score_select -> source_check -> clip -> qc -> schedule_publish -> analytics -> learning -> report`, campaign dedupe + provenance, rule completeness/rights checks, reproducible score explanation, final publish readiness gate | `studio/autonomy.py` (new) |
| Database | `autonomy_runs` and `learning_history` tables; Drive media metadata (`mime_type`, `checksum`, `sync_status`, `folder_path`, `permission_verified`) on `drive_files`; additive migration `0005_autonomy_and_learning` with down step | `studio/db.py`, `studio/migrations.py` |
| Drive media storage | Owner-configured folder path under PeakCut, checksum + mime + size + file/folder id + upload time + sync status, remote verification, idempotent re-upload, retry of failed rows, safe local cleanup only after verified checksum match, Drive links only when upload + permission are verified | `studio/drive.py` |
| Daily Excel report | Existing daily `.xlsx` + Drive flow extended with `Daily Summary`, richer `Campaigns`, `Clips and Videos`, `Social Accounts`, `Posts and Metrics`, `Learning`; unknown metrics blank; inline-string cells (no formulas); no tokens/secrets | `studio/autonomy.py`, `studio/drive.py`, sample `docs/implementation/sample-daily-report.xlsx` |
| Owner routes | Autonomy settings, runs, owner decide/advance, daily report; versioned learning refresh/history/rollback | `studio/server.py` |
| Agent door + Hermes | Read-only tools only (`autonomy_status`, `autonomy_runs`, `learning_history`, `autonomy_report`); no start/approve/settings/learning write tool; Hermes bridge exposes reads only | `studio/agenttools.py`, `hermes/peakcut_mcp.py` |
| Tests | 56 checks in new autonomy suite; migration test updated to five migrations | `tests/test_autonomy.py` (new), `tests/test_phase1.py`, `tests/run.py` |

ClipsAI remains closed as documentation-only (first test stopped/incomplete, no verified comparison). It is not in
the pipeline or requirements and is not a production blocker. Postiz/LangGraph/Mixpost/ShortGPT/n8n were not added.

## 2. What is autonomous now and its boundaries

- `dry_run`: discovery, rules check, scoring, plan and local report only. No clip job, no queue row, no upload.
- `approval_required`: stops at the owner gate before clipping/posting; even after owner approval, normal approval
  and publish gates still apply. Routine posting still needs the normal approval path.
- `bounded_auto`: works only when the campaign, account and platform are on the owner allowlists, required rules
  reach the owner completeness threshold, rights are confirmed allowed, deadline is valid, account OAuth is
  connected and not expired, the time is inside the schedule window, the daily cap is not reached, the clip passed
  QC, and no duplicate queue/post exists.
- Upload checks repeat before scheduling/publishing: campaign allowlist, account/platform match, connection status,
  rule completeness + rule hash, rights, deadline, schedule window, daily cap, duplicate, and the existing
  `approvals.can_publish` gate (artifact hash + rule version/hash + snapshot match). The existing queue re-checks
  again before upload.
- Anything missing/unknown becomes `needs_owner_input` or `blocked` with a plain reason. Unknown payout is never
  counted as known payout. Other eligible campaigns can still be scored/selected.
- Unknown upload outcome stays with the existing `unknown_outcome` + operator-check behavior; no blind retry.
- Existing fail-closed `PEAKCUT_PUBLISH_MODE`, test mode, idempotency keys, instance lock, restart recovery and
  `/healthz` are preserved.

## 3. Account signup / warm-up limitations and safe replacement

- PeakCut does **not** create social accounts. No phone/email signup, CAPTCHA bypass, fake identity or platform
  protection evasion exists. The owner creates the account on the platform and authorizes PeakCut through the
  official OAuth flow.
- Brand/profile suggestions are text only (`profile_kit`); PeakCut does not edit social profiles here. Any future
  official-API profile change would need owner authorization and audit logging.
- "Warm-up" is treated as genuine organic posting onboarding: owner-configured low-volume cadence, posting gaps
  and daily caps. No fake likes, follows, comments, views, browsing or engagement simulation exists.
- Excel shows real statuses: `owner_created`, `connected`, `connection_expired` (and `disconnected` where applicable),
  plus onboarding cadence `not_started / in_progress / steady / paused` derived only from actual posted history.
  "Created by PeakCut" is reported as unsupported and stays zero.

## 4. Drive storage and Excel report design

- Drive uses the existing Google OAuth connector and `drive.file` scope. Optional folder path comes from
  `settings.drive_folders` (`Campaigns`, `Sources`, `Clips`, `Thumbnails`, `Reports` under `PeakCut`).
- Each saved file records file id, folder id, SHA-256 checksum, mime type, size, upload time, sync status
  (`pending/uploaded/verified/failed`), folder path and permission verification. A failed upload keeps the local
  file and leaves a retryable row; retry uses the same key and bytes. Repeating a verified upload returns the saved
  row. Drive link is shown only when `sync_status=verified` and `permission_verified=true`.
- Local file deletion happens only when owner cleanup is allowed and a verified Drive copy has the same checksum.
- Daily report is written locally to `DATA_DIR/users/<uid>/reports/PeakCut-daily-YYYY-MM-DD.xlsx` and `.json`;
  existing Drive sync uploads it to the day folder with the same extended sheets. A synthetic sample is at
  `docs/implementation/sample-daily-report.xlsx` (no real data, links or secrets).
- Sheets:
  - `Daily Summary`: date, timezone, generated time, new vs rechecked campaigns, selected/eligible/blocked,
    campaign creator counts blank when unavailable, source videos/clips/QC/approvals, posted/failed/unknown/scheduled,
    remaining source videos, clips awaiting review/queue and scheduled videos as separate counts, account statuses,
    account creation unsupported note, Drive verified/failed/pending counts.
  - `Campaigns`: id, name, link, discovery date, creator count + source, fetch time, score + explanation, rule
    completeness, rights, platforms, deadline, selected status, blocker.
  - `Clips and Videos`: campaign, creator/source, source video, video/clip id, timecodes, file/status, QC, rules
    version, verified Drive link, post status.
  - `Social Accounts`: platform, label/handle, owner-created status, OAuth status, permitted cadence, last/next post,
    onboarding cadence status, blocker.
  - `Posts and Metrics`: post id/URL, platform, account, campaign/clip, scheduled/published times, status, error,
    views/metrics + source + timestamp (blank when unknown), payout status, unknown outcome.
  - `Learning`: date, version, changed keys, evidence/sample size, outcome source, old/new value, explanation, owner
    approval status.
- All text cells are written as inline strings through `studio/xlsx.py`; no formula cells. Secrets/tokens/keys are
  never written to the workbook or snapshot.

## 5. Hermes and learning: evidence, versioning, limits, rollback

- Learning inputs come from platform-reported post views (existing `learning.build`), plus the version history
  stores the evidence summary, sample size, outcome source, explanation and old/new value. Small samples below the
  owner `learning_min_sample` (default 5) create a recommendation only, never a policy change.
- `learning_history` is versioned. A policy update needs `apply=True` and `owner_approved=True` and only accepts
  `ranking_weights`, `preferred_clip_length`, `posting_times`, `campaign_fit`, `suggestions`. Any safety/rights/
  approval/publish-mode/allowlist/cap/account key is refused by `validate_learning_change`.
- Learning data (`learning_policy.json` + DB history) is kept separate from executable safety code and agent policy.
  Learning never edits prompts/code or deploys anything. It makes no virality or payout guarantee.
- Rollback (`/api/learning/rollback` or `rollback_learning`) restores the previous safe values and appends a
  `rolled_back` audit row; Hermes and agent tokens cannot call it.
- Hermes has read-only tools for status, runs, learning history and report summary. Every Hermes tool call goes
  through the existing agent door with scopes and audit rows; sensitive text is redacted by existing opslog/safe
  logging. Hermes cannot approve starts/clips, change rules/rights/settings/caps/accounts or publish mode.

## 6. Tests run

- New `tests/test_autonomy.py`: **56 checks passed**, exit 0. Covers discovery dedupe + provenance, deterministic
  document rules with quotes, missing rules block + eligible independent selection, reproducible score/unknown
  payout, rule-version staleness, bounded-auto allowlists/expired OAuth/cap/window/deadline/invalid mode/stale
  approval, dry_run plan only, approval_required owner gate, bounded_auto scheduling only after gate, duplicate
  post prevention, restart resume, Drive failure/retry/idempotency/verification/local cleanup, account statuses,
  learning small-sample + safety refusal + versioned apply + rollback, Excel sheets/blank unknown metrics/formula
  safety/no secrets, Hermes/agent-token read-only limits.
- Targeted existing suites: `test_phase1`, `test_production_hardening`, `test_drive`, `test_agentloop`,
  `test_phase56`, `test_campaign_rules` (with gate env), `test_agent_tools`, `test_upgrade` all passed.
- Full local gate: `Suites run: 95 (checks passed: 2531; unittest cases: 101, failures: 0, errors: 0, skipped: 0)`,
  `All tests passed.`, exit 0.
- All tests are local/mocked/blocked-mode. No live provider, OAuth connection, Drive write, social upload, paid API
  or external account action was used. Real provider/runtime behavior is **not** validated by these tests.

## 7. Remaining owner setup

1. Connect accounts with official OAuth (YouTube/Google, Instagram/Meta, TikTok) and set `PEAKCUT_TOKEN_KEY`/file.
2. Set autonomy mode and allowlists (`allow_campaigns`, `allowed_accounts`, `allowed_platforms`), minimum rules
   completeness/score, daily caps, schedule window and timezone. `bounded_auto` refuses to save without allowlists.
3. Confirm campaign rules/rights from brief/owner document; joined-only rules stay `unknown/needs_review`.
4. Connect Google Drive, choose folder permissions and folder names; keep `PEAKCUT_TEST_MODE`/blocked mode until
   private staging checks pass.
5. Keep `PEAKCUT_PUBLISH_MODE=blocked` or `dry_run` until private/unlisted staging verification is complete.
6. Review the first learning versions and only approve/apply updates after enough reported sample exists.
7. Keep backup/restore plan current (`studio.backup`); verify token key backup separately, never inside reports/Drive.

## 8. Open risks / not verified here

- No live social post, OAuth connection, Drive permission write or provider metrics check was executed. OAuth,
  Meta/TikTok review, Drive API quota/behavior and live publishing still need owner staging verification.
- PostgreSQL runtime is not verified here (no local PostgreSQL/psql; Docker daemon off). Migration `0005` is tested
  on SQLite fresh/old/up/down. Run the PostgreSQL checklist before production.
- Bounded-auto end-to-end used a precreated local job and mocked approval check; the real clip-start path calls the
  existing `production.start` and waits for the existing job/QC flow, which still relies on AI key/ffmpeg/network
  when used for real.
- Excel report "Payout status" uses "unknown" unless verified evidence is connected; it does not claim payouts.
- Account `disconnected` count is zero unless a disconnected marker exists in the account store; real disconnection
  status depends on the existing OAuth/account records and future reauth handling.
