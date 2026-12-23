# Beta release report — verification and release preparation

Date: 2026-12-23. Scope: verify the existing production-closure implementation safely, prepare staging and
release documentation, run offline migration/link/backup/secret checks, and record honest provider, browser and
commit status. No feature code was added for this phase; only verification tooling, a focused verification test,
and documentation were added or updated.

Status words used below: `PASS`, `PENDING_CREDENTIALS`, `PENDING_CALLBACK_SETUP`, `PENDING_BROWSER_QA`,
`BLOCKED`, `NOT_APPLICABLE`.

## 1. Baseline status

- Branch: `feat/phase1-correctness`; HEAD: `2a2159b feat: bulk connect links and multi-account management`.
- `git diff --check`: exit 0 (only CRLF warnings from Git on Windows; no whitespace errors).
- Working tree: uncommitted changes from this and earlier phases (safety modes, adapters, publish plans,
  Twitch identity, smoke tool, beta docs, and earlier uncommitted audit/research/experiment files). Nothing was
  reverted.
- Migration version: `0001_agent_steps_video` through `0008_publish_job_idempotency` are the eight migrations in
  `studio/migrations.py`; a temp-DB apply showed all eight applied. The real local data folder uses
  `data/peakcut.db` (no `data/app.db`); **no production migration was run**.
- Safety mode default: `PEAKCUT_PUBLISH_MODE` defaults to `blocked`; unknown values are treated as `blocked`.
  `PEAKCUT_TEST_MODE` blocks real external writes. The local `.env` contains no provider client ids/secrets and no
  staging values (only a local agent token key name was visible; values were not printed).
- Staging credentials: **none available** to the agent. No connected accounts were present locally
  (`tools/provider_smoke.py --list` returned `{"accounts": []}`).
- Public HTTPS callback: **not available / not configured** for this verification. No temporary tunnel URL was
  written into the repository.
- Browser environment: Playwright Chromium is available. A local real-browser pass on temporary stand-in data was
  completed on 2026-12-23 (see section 6). Real provider sign-in browser QA was not performed (see section 6).

## 2. Files changed

Added for this verification phase:

- `tests/test_beta_verification.py` — 43 offline checks: migration 0008 on a DB with existing rows plus
  rollback/re-apply; one reusable connect link for YouTube, Instagram, TikTok and Twitch with two accounts,
  reconnect preserving settings/limits/campaigns/brand kits/live approval without consuming a slot, replay
  rejection, allowlist, capacity/full, expiry, revoke, owner isolation, wrong-workspace account refusal, failed
  provider callback handling, token secrecy; backup/restore drill including tamper refusal.
- `tools/check_publish_plans_screen.py` — small real-browser check for Settings > Publish plans on temporary data;
  13 checks pass in Playwright Chromium (no real OAuth, upload or post).
- `docs/implementation/BETA_RELEASE_REPORT.md` — this report.

Updated for this phase:

- `web/index.html` — added the Settings > Publish plans tab. It lists plans and shows the selected plan's eligible
  targets, skipped targets and reasons, approval request state, counts and posting results, with Refresh and
  Check again buttons. It only reads and validates plans; it does not post.
- `docs/implementation/OPERATIONS_BETA.md` — added an isolated staging environment section with staging env values,
  HTTPS tunnel note, and exact callback URLs for YouTube, Instagram, TikTok and Twitch.
- `docs/implementation/BETA_VERIFICATION_CHECKLIST.md` — added automated check commands and the beta release gate
  table with status words.

Earlier production-closure files in the working tree (kept unchanged from the previous phase): `studio/accounts.py`,
`studio/connect_links.py`, `studio/adapters.py`, `studio/server.py`, `studio/posting.py`,
`studio/publish_plans.py`, `studio/db.py`, `studio/migrations.py`, `studio/errors.py`, `studio/opslog.py`,
`web/index.html`, `tools/provider_smoke.py`, `.env.example`, `CHANGELOG.md`,
`docs/implementation/PROVIDER_SMOKE_TESTS.md`, `docs/implementation/PRODUCTION_CLOSURE_REPORT.md`, and the
related tests. The working tree also contains earlier uncommitted files that are unrelated to this verification and
were not removed.

## 3. Migration status

- `0008_publish_job_idempotency` applied successfully on a **temporary SQLite database** that already had
  `0001`–`0007` recorded and existing `publish_plans`/`publish_jobs` rows without the column.
- Existing rows stayed readable with an empty `idempotency_key`; a 64-character key could be stored.
- Rollback (`migrations.down`) removed only the column and kept rows readable; re-apply worked cleanly.
- Migration ordering is `0001`…`0008` (sorted); `0008` is last.
- Duplicate plan submission is deduplicated by the job idempotency key (`DUPLICATE_JOB`) and duplicate retry of a
  scheduled job is refused; these are covered by `tests/test_production_accounts.py`.
- **Production data migration: NOT_APPLICABLE / not run.** No production backup/approval was supplied. Forward-only
  policy and recovery via pre-deploy DB backup are documented in `OPERATIONS_BETA.md`.

## 4. Test commands and results

All commands used the project Python `.venv/Scripts/python.exe` from the repository root.

| Command | Result | Counts / notes |
|---|---|---|
| `python -m py_compile` on changed Python modules/tests/tools | PASS, exit 0 | accounts, connect_links, adapters, server, posting, publish_plans, db, migrations, errors, opslog, safety, tools/provider_smoke.py, tests/test_beta_verification.py and modified tests |
| `python tests/test_production_accounts.py` | PASS (`ALL PASSED`), exit 0 | 103 checks |
| `python tests/test_bulk_connect.py` | PASS (`ALL PASSED`), exit 0 | 77 checks |
| `python tests/test_beta_verification.py` | PASS (`ALL PASSED`), exit 0 | 43 checks |
| `python tools/check_publish_plans_screen.py` | PASS (`ALL PASSED`), exit 0 | 13 Playwright browser checks for Settings > Publish plans; no real OAuth or post |
| `python tools/provider_smoke.py --help` | PASS, exit 0 | tool help printed; no provider call |
| `python tools/provider_smoke.py --list` | PASS, exit 0 | `{"accounts": []}`; no provider call |
| `python tests/run.py` | PASS (`All tests passed.`), exit 0 | 106 suites, 3150 checks, 101 unittest cases, 0 failures, 0 errors, 0 skipped (final run log) |

Failures: none in the final runs above. Skipped tests: 0 reported by the suite. No failures were hidden or weakened.
The full suite was run on the working tree during this verification session; the final result is recorded above.
Provider smoke tests, live OAuth and the production migration were not run. A local browser pass on temporary
stand-in data was completed (see sections 5–7).

## 5. Provider smoke-test results

Status: **PENDING_CREDENTIALS** and **PENDING_CALLBACK_SETUP** for all real platform checks.

- `tools/provider_smoke.py` was inspected (`--help`) and its local refusal/preview gates are covered by
  `tests/test_production_accounts.py` (flag off, blocked mode, test mode, non-private visibility, unsupported
  Twitch upload, preview with no execute, Twitch identity check with fake network).
- No real provider OAuth, channel discovery, upload, post or token refresh was run. Reasons: no provider app
  credentials in the local environment, no connected test accounts, no public HTTPS callback, and explicit rules
  forbid public/live posting and provider-login browser automation.

| Provider | Smoke test status | Notes |
|---|---|---|
| YouTube private upload | PENDING_CREDENTIALS / PENDING_CALLBACK_SETUP | Needs test account, Google app credentials, HTTPS `/oauth/youtube/callback`; private-only mode |
| TikTok private post | PENDING_CREDENTIALS / PENDING_CALLBACK_SETUP | Needs test account, TikTok app credentials, HTTPS `/oauth/tiktok/callback`; policy forces private/SELF_ONLY in safety modes |
| Instagram test account | PENDING_CREDENTIALS / PENDING_CALLBACK_SETUP | Needs Business/Creator test account; under `private_only` the account must be marked "Approved for live"; no bypass attempted |
| Twitch identity persistence | PASS with local doubles; real OAuth PENDING_CREDENTIALS | Official OAuth/Helix flow, encrypted persistence, refresh, revoke, reconnect preservation and unsupported upload refusal verified offline; no video upload attempted |

## 6. Browser QA results

Status: **PASS** for the local dashboard browser pass below; **PENDING_BROWSER_QA** for real provider sign-in and
OAuth steps, which need provider credentials, callbacks and test accounts.

Local pass on 2026-12-23 in the packaged Chromium browser, against a temporary isolated server
(`http://127.0.0.1:8791`, temporary data folder outside the repository, stand-in accounts only):
- Connected apps page: loaded with no browser console errors and showed four platform cards (YouTube,
  Instagram, TikTok, Twitch), four stand-in accounts, honest platform capability badges, Twitch identity-only
  wording, account rows, filters, bulk action controls and the publishing control box.
- Bulk connect link: created "Manual QA Link" from the form with all four platforms, 24-hour expiry and a limit of
  5 accounts; the public page at `/connect/<token>` showed the label, remaining slots, all four platform
  instructions and the honest "Not set up on this server yet" state (no provider apps configured). Turning the link
  off in the dashboard changed it to "Turned off" and the public page then said "This connect link was turned off
  by its owner." No app or account secrets appeared on the page.
- Account controls: TikTok Resume removed the Paused badge and Pause restored it; Instagram "Approve for live"
  changed to "Remove live approval" and persisted after redraw; Limits saved daily cap 4 and minimum gap 60;
  Campaigns saved `camp-qa, camp-other`; Disconnect on Twitch removed that account and the card changed to
  no connected count. The native browser prompt for Limits/Campaigns was answered by a script stub so the UI
  button, API call and redraw were exercised; a person should still try the native prompt by hand.
- Publish plans: Settings > Publish plans now has a dashboard screen. It lists plans and shows the selected plan's
  details: eligible targets (platform, account, visibility, schedule), skipped targets with reason code and plain
  reason, approval request state and note, totals (total, eligible, skipped, scheduled, running, successful, failed,
  held/retrying/duplicates when present) and posting results per account. Refresh reloads the data and Check again
  runs plan validation. A browser pass on temporary data created plan `pp_a48157f9c603c362e819` with state `ready`,
  eligible YouTube `yt_qa1` and Instagram `ig_qa1`, skipped TikTok `tt_qa1` (`ACCOUNT_PAUSED`) and Twitch `tw_qa1`
  (`UNSUPPORTED_PLATFORM`); execute before approval returned HTTP 400 "No target has an approval yet";
  request-approval returned state `awaiting_approval` with a waiting approval. `tools/check_publish_plans_screen.py`
  re-checked the screen in Playwright Chromium with 13 PASS checks (list, targets, skipped reasons, approval wait,
  execution counts/empty results, Check again, no console errors). No post was queued or sent.
- Emergency stop: "Stop all publishing" opened the confirm dialog and, after confirmation, the page showed
  "Emergency stop is ON. Started by u_local." with "Resume publishing"; `/api/publishing/stop` returned
  `stopped: true`. With the stop on, plan validation marked every target `EMERGENCY_STOP` and plan state `blocked`,
  and execute was refused with HTTP 400 "No target in this plan is eligible to be scheduled." "Resume publishing"
  restored `stopped: false`, the "Stop all publishing" button appeared, and plan validation returned to `ready`.
  No real upload or post was made; publishing mode stayed `blocked` with `PEAKCUT_TEST_MODE=1`.
- Not covered by this local pass: real provider OAuth login and account connect, real uploads/posts, and the
  owner checklist on the real HTTPS staging server. Those remain **PENDING_BROWSER_QA** / **PENDING_CREDENTIALS** /
  **PENDING_CALLBACK_SETUP**.
- Equivalent automated API/integration checks also passed with local doubles in
  `tests/test_beta_verification.py`, `tests/test_production_accounts.py` and `tests/test_bulk_connect.py`.

## 7. Backup/restore results

Status: **PASS** on a temporary folder, with limitations documented.

- Drill (`tests/test_beta_verification.py`): created a backup zip from temporary data with encrypted accounts, the
  SQLite database, publish-plan state and connect links. Confirmed the zip excludes `.env`, token keys and
  `logs/`; `backup.verify` checked checksums and SQLite integrity; restore into an empty folder preserved the
  database, all eight migration rows, the `publish_jobs.idempotency_key` column and byte-identical encrypted
  accounts; a tampered zip failed verification and restore refused it.
- What is on disk, backup steps, restore steps, locking, corruption recovery, migration tracking, credential
  rotation, emergency stop and rollback are documented in `OPERATIONS_BETA.md`.
- Concurrency protection: `PEAKCUT_POST_LOCK=1` plus one server/worker and atomic JSON writes; file-based storage
  is not claimed safe for multiple writers on a network share.
- Token-key rotation has no tested rewrap tool in this build; limitation documented — keep the key backed up and do
  not rotate without a tested restore/reconnect path.
- Production backup/restore and PostgreSQL backup/restore were not run here (no production data or PostgreSQL
  service in scope).

## 8. Security and secret-scan results

Status: **PASS** for the checks run.

- `tests/test_beta_verification.py` confirmed that saved provider tokens are encrypted at rest (`fernet:` on
  disk), and that seeded raw tokens, refresh tokens, app client secrets, owner email and ciphertext do not appear
  in `/api/accounts`, `/api/connect-links`, public connect pages, collected page responses or `ops.jsonl`.
- `tests/test_production_accounts.py` covers `redact_secrets` (Bearer, key=value/JSON secrets, Fernet, `pk_...`,
  Google `ya29...`, Meta `EAA...`, agent headers), Twitch token/client-secret/log checks and smoke refusal gates.
- Repository scan of `studio/` for real-looking secret patterns (`AIza…` long keys, `ya29…`, `EAA…`, private key
  blocks, `ghp_…`, `sk-…`, `xox…`, Fernet values) found 0 matches. A broader scan only matched deliberately fake
  test strings in `tests/test_production_hardening.py` (`ya29.SECRET-ACCOUNT-TOKEN`).
- `.env` is ignored by `.gitignore` and is not tracked (`git ls-files .env` empty).
- Failure/security cases verified in tests: expired link, revoked link, invalid/reused OAuth state, wrong
  workspace account target, expired provider token, missing scope/health reporting, rate limit, unsupported media,
  unsupported platform (Twitch upload), paused account, duplicate plan, duplicate retry, emergency stop before and
  after queueing, resume after stop with invalid posts kept held, provider callback/error redaction.

## 9. Known limitations

- Real provider OAuth, uploads and reviews are unverified; TikTok/YouTube/Instagram may restrict visibility or
  posting until app review/API access is approved. Twitch is identity-only and does not accept video uploads.
- Instagram needs Business/Creator accounts; under `private_only`, only accounts marked "Approved for live" may
  post. No safety bypass was attempted.
- Local dashboard browser QA passed with temporary stand-in data; real provider OAuth/browser steps remain
  pending credentials and callbacks.
- Production/staging PostgreSQL migration and backup/restore were not run; migration 0008 was tested on temp SQLite.
- Token-key rotation needs a tested rewrap/restore procedure; not available as an automated tool.
- `.env` has no provider credentials or connected accounts in this workspace; staging must supply its own.

## 10. Provider approval requirements

- **Google/YouTube**: OAuth client with exact HTTPS redirect `https://YOUR-DOMAIN/oauth/youtube/callback`; enable
  YouTube Data API v3; test users while in testing; verification for public use. Uploads stay private until
  verified/approved as applicable.
- **Meta/Instagram**: Business app with Instagram publishing use case; redirect
  `https://YOUR-DOMAIN/oauth/instagram/callback`; Business/Creator account linked to a Page; App Review and live
  mode when ready.
- **TikTok**: app with Login Kit and Content Posting API (Direct Post); redirect
  `https://YOUR-DOMAIN/oauth/tiktok/callback`; scopes `user.info.basic,video.publish`; audit/approval for direct
  posting; unaudited apps may only post privately.
- **Twitch**: app with redirect `https://YOUR-DOMAIN/oauth/twitch/callback`; identity/channel metadata only.
- Keep `PEAKCUT_PUBLISH_MODE=blocked` (or at most `private_only` for approved smoke tests) until credentials,
  callbacks and approvals are complete. `ENABLE_LIVE_PROVIDER_SMOKE_TESTS` stays `false` outside a smoke test.

## 11. Were any real posts made?

**No.** All publishing tests used local doubles/mocks. No real upload, real post or external provider action was
made, and no provider token was printed or stored in the repository.

## 12. Were any public posts made?

**No.** No public post was created; publishing modes in tests were `blocked` or test-mode doubles, and no live/public
mode upload was run.

## 13. Commit hash

**Not committed and not pushed.** The working tree still holds this phase's verification files plus earlier
uncommitted production-closure work and unrelated earlier files. Commit only after the owner confirms the scope;
suggested title: `Prepare Picut multi-platform beta release`.

## 14. Exact next operator actions

1. Review `git status` and decide the commit scope; commit when ready (do not commit `.env`, keys or temporary
   tunnel URLs).
2. Create an isolated staging folder and staging key as in `OPERATIONS_BETA.md` section 0. Keep
   `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_TEST_MODE=0`, `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false`.
3. Put the staging server behind an HTTPS tunnel/domain, set `PEAKCUT_PUBLIC_URL`, and register the exact callback
   URLs for YouTube, Instagram, TikTok and Twitch in the provider consoles.
4. Back up data and the token key; run migration on the staging copy and confirm `migrations.status()` shows all
   eight migrations applied. Never run it on production without a verified production backup and approval.
5. Run the focused tests and full suite; local dashboard browser checks are in section 6. Complete the remaining
   real-provider OAuth/browser steps in `BETA_VERIFICATION_CHECKLIST.md` on the HTTPS staging server.
6. When provider test apps/test accounts are ready: back up, set `PEAKCUT_PUBLISH_MODE=private_only`, enable
   `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true` for the run only, preview each command, then execute one private test
   per platform with `--execute`; verify private visibility in the provider studio, record evidence, delete/archive
   test posts, disable the smoke flag and return the mode to `blocked`.
7. Only after provider reviews/approvals and the manual checklist pass should the beta open. Keep Twitch
   presented as identity-only (no video upload).
