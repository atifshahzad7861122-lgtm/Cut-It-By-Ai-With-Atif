# Beta verification checklist (manual, in a real browser)

This checklist is for the owner/operator on the real server with real accounts. A local browser pass on temporary stand-in data was completed on 2026-12-23 (Connected apps, bulk link page, account controls, publish-plan API and emergency stop; see `BETA_RELEASE_REPORT.md` section 6). Real provider OAuth sign-in, real uploads/posts and the owner steps below still need to be run and recorded before inviting beta users. No real provider smoke test was run.

Record for every step: date/time, operator, server URL, browser, mode (`PEAKCUT_PUBLISH_MODE`, `PEAKCUT_TEST_MODE`, `ENABLE_LIVE_PROVIDER_SMOKE_TESTS`), result, screenshot/log reference. Never paste tokens, cookies, client secrets or full account URLs into evidence.

## Automated release checks (run before the manual steps)

These use temporary data and local platform stand-ins. They make no real OAuth call, upload or post.

```bash
.venv/Scripts/python.exe tests/test_beta_verification.py       # migration 0008, reusable link for 4 platforms, backup/restore, secret scan
.venv/Scripts/python.exe tests/test_production_accounts.py     # safety, adapters, plans, stop/resume, smoke tool, redaction
.venv/Scripts/python.exe tests/test_bulk_connect.py            # bulk links and multi-account management
.venv/Scripts/python.exe tests/run.py                          # full local suite
.venv/Scripts/python.exe tools/provider_smoke.py --list       # local account list, no provider call
.venv/Scripts/python.exe tools/check_publish_plans_screen.py   # Playwright Chromium check of Settings > Publish plans (optional)
```

## Beta release gates

Full evidence and limitations are in `BETA_RELEASE_REPORT.md`. Status words: `PASS`, `PENDING_CREDENTIALS`,
`PENDING_CALLBACK_SETUP`, `PENDING_BROWSER_QA`, `BLOCKED`, `NOT_APPLICABLE`.

| Gate | Required result | Status in this verification |
|---|---|---|
| Focused tests | Pass | PASS |
| Full suite | Pass | PASS |
| Migration on staging | Pass | PASS on temporary SQLite staging DB; production migration not run |
| Backup and restore | Tested or limitation documented | PASS on temporary folder; token-key rotation limitation documented |
| Reusable link with two identities | Pass | PASS with local platform doubles, all four platforms |
| Duplicate reconnect | Pass | PASS with local platform doubles, all four platforms |
| YouTube private smoke test | Pass or credentials pending | PENDING_CREDENTIALS |
| TikTok private smoke test | Pass or credentials pending | PENDING_CREDENTIALS |
| Instagram test-account test | Pass or credentials pending | PENDING_CREDENTIALS |
| Twitch identity persistence | Pass | PASS with local doubles; real OAuth PENDING_CREDENTIALS |
| Browser UI QA | Pass or explicitly pending | PASS for local dashboard pass with temporary stand-in data (including Publish plans screen, 13 browser checks); PENDING_BROWSER_QA for real-provider OAuth/browser steps |
| Emergency stop | Pass | PASS |
| Idempotency | Pass | PASS |
| Secret scan | Pass | PASS |
| No public posts | Confirmed | Confirmed: none made |
| Documentation | Updated | Updated |
| Commit review | Complete | Complete; not committed or pushed in this run |

The beta must stay `blocked` or `private_only` while credentials, callbacks or approvals are missing.

## 0. Pre-checks

- [ ] Backup exists (data folder + `app.db` + token key stored separately) and a scratch restore was tested. See `OPERATIONS_BETA.md`.
- [ ] `.env` has `PEAKCUT_ACCOUNTS=1`, `PEAKCUT_PUBLIC_URL=https://...`, `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_TEST_MODE=0`, `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false`.
- [ ] One server process and one worker are running (`PEAKCUT_POST_LOCK=1`).
- [ ] `GET /api/status` shows expected `connect`, `open`, `publishing` fields; admin/owner sign-in works.
- [ ] `ops.jsonl` exists and has no token-shaped values.

## 1. Dashboard visual check (Connected accounts / Apps)

- [ ] Settings → Connected apps loads without console errors (browser devtools).
- [ ] Platform cards show YouTube, Instagram, TikTok and **Twitch**; each has the right description (Twitch says identity/live clips only, no video upload).
- [ ] Platform capability badges show supported/unsupported actions honestly (Twitch upload unavailable).
- [ ] "Approved for live" badge and toggle are visible for accounts; toggling persists after reload and writes `account_live_approval_changed` in `ops.jsonl`.
- [ ] Publishing stop box is visible; "Stop all publishing" turns the state stopped/holding; "Resume" works and reports kept-held posts.
- [ ] Bulk connect link form has Twitch checkbox/filter and creates a link; opening the public link page in a private window shows Twitch connect option with no app/account secrets.
- [ ] Account filter by platform includes Twitch; paused/needs-reconnect states render clearly.
- [ ] No secrets appear in page source or network responses (search for `access_token`, `refresh_token`, `fernet:`, client secret, `tw-` test token).

## 2. Account lifecycle

- [ ] Connect a real test account for each provider through the platform's own OAuth page. No password is entered into Cut it by Ai With Atif.
- [ ] Twitch: connecting a channel saves it as `tw_<id>` in the owner's workspace; reconnecting the same channel updates the token without adding a second slot and keeps pause/limits/campaign/approval settings.
- [ ] Twitch: a second channel on the same or another link becomes its own account; link connection count increases by one.
- [ ] Account list/API shows no tokens; `accounts.json` on disk shows encrypted token values (`fernet:`) only.
- [ ] Disconnect one account: only that account is removed/revoked; other accounts stay connected.
- [ ] Pause/resume one account; bulk pause/approve/unapprove/limits/eligibility actions work and are reflected in the UI.
- [ ] Expired/revoked OAuth state or revoked/expired/full connect link shows a clear error on the public link page and saves no account.
- [ ] Another signed-in user cannot see or complete the owner's OAuth callback state or see the owner's accounts.

## 3. Safety modes and emergency stop

- [ ] With `PEAKCUT_PUBLISH_MODE=blocked` and `PEAKCUT_TEST_MODE=0`: scheduling a post from the dashboard is refused with a clear blocked message; creating a publish plan shows targets skipped with `PUBLISH_BLOCKED`.
- [ ] Emergency stop while a post is waiting holds it with `EMERGENCY_STOP`; expired/blocked resume keeps it held with a clear reason; valid resume returns it to scheduled.
- [ ] `private_only`: YouTube/TikTok uploads stay private; Instagram only allows an account marked "Approved for live".
- [ ] `approved_accounts_only`: unapproved accounts cannot publish; approved accounts can (private smoke test).
- [ ] `PEAKCUT_TEST_MODE=1` refuses real external writes and is not used on the beta server.
- [ ] Unknown mode value behaves as blocked.
- [ ] A live-mode attempt (only if the owner explicitly tests it) writes `live_publish_attempt` in `ops.jsonl` with no tokens.

## 4. Publish plans

- [ ] Create a plan with a mix of eligible, paused, unapproved, needs-reconnect and missing accounts: skipped list shows honest reason codes; eligible target count is correct.
- [ ] Execute before approval is refused; request approval → owner approves → execute queues one independent post per target.
- [ ] One target succeeds and one fails: plan reports `partial`, `partial_success: true`, correct counts; it is not shown as simply successful.
- [ ] Retry one failed job only: that target requeues; retrying a scheduled/successful job is refused.
- [ ] Duplicate plan submission: second plan cannot create another job for the same clip/account/time slot (idempotency key).
- [ ] Zero eligible targets: plan is blocked and cannot execute.
- [ ] Emergency stop before/after queueing: plan targets skipped with `EMERGENCY_STOP`, waiting posts held.
- [ ] Pause an account after scheduling but before due time: post waits with `ACCOUNT_PAUSED` at execution time.
- [ ] Expired token during execution: post fails safely with `AUTH_ERROR`, only that account shows `needs_reconnect`.
- [ ] Rate-limit response: post stays scheduled with `RATE_LIMITED` and incremented tries; no duplicate post.
- [ ] Unsupported media file: rejected before queueing with `MEDIA_INVALID`.
- [ ] Plan status API/dashboard matches actual post states.

## 5. Private provider smoke tests

Follow `PROVIDER_SMOKE_TESTS.md`. For each platform, record: preview output, execute output, remote id/URL, visibility seen in the provider studio, mode used, account id, timestamp.

- [ ] YouTube: one private upload succeeded and is private in YouTube Studio.
- [ ] Instagram: one private/only-me Reel succeeded on a Business/Creator test account approved for live under the chosen mode.
- [ ] TikTok: one private/SELF_ONLY upload succeeded (or the exact provider refusal/audit requirement is recorded).
- [ ] Twitch: identity check succeeded and `identity_matches_saved` is true; no upload attempted.
- [ ] After tests: `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false`, mode returned to `blocked`, test posts removed/archived in provider studios.
- [ ] No token/client secret appears in terminal output, logs or screenshots.

## 6. Operations

- [ ] `GET /api/health` (or status) responds; server log has no tracebacks during the checks.
- [ ] Migration status shows `0001`–`0008` applied; startup on existing beta DB succeeded after backup.
- [ ] Log rotation works (`ops.jsonl` → `ops.jsonl.1` at ~1 MB) and archived logs contain no secrets.
- [ ] Restore drill done in scratch folder: sign-in, accounts, publish plan status and stop state all load.
- [ ] Rollback plan written down with the exact previous build/backup references.

## Evidence summary

| Step | Result (Pass/Fail/Blocked) | Evidence | Notes |
|---|---|---|---|
| Dashboard visual | | | |
| Account lifecycle | | | |
| Safety modes / stop | | | |
| Publish plans | | | |
| Provider smoke | | | |
| Operations | | | |

## Known limits to tell beta users

- Twitch is identity-only; no video uploads.
- Instagram needs Business/Creator accounts; some actions may need Meta review.
- TikTok/YouTube may restrict visibility or posting until app review/API access is approved.
- Local dashboard behavior was checked with temporary stand-in data; real-provider browser OAuth steps are verified by you on the real server.
- No public posts were made by the coding agent.
