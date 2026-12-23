# Production closure report — beta readiness

Date: 2026-12-23. Scope: close the production gaps listed in `Picut_Next_Implementation_Prompt__Close_Production.md` without rewriting working modules, without new infrastructure, and without making real public posts.

## What changed

1. **Twitch identity persistence**
   - Added `twitch` as a first-class platform in `studio/accounts.py`, `studio/connect_links.py`, `studio/adapters.py`, `studio/server.py` and the dashboard (`web/index.html`).
   - Official Twitch OAuth + Helix `/users` exchange saves one encrypted account per channel as `tw_<channel-id>`; tokens are stored encrypted at rest.
   - Reconnect updates tokens and preserves pause, limits, campaign allowlist and "Approved for live"; link connections do not add a slot on reconnect.
   - Token refresh persists rotated tokens; disconnect can revoke through Twitch's revoke endpoint. Twitch remains identity-only: `upload_media` and plans refuse video upload.
   - Connect-link start/callback supports Twitch; single-use state, owner binding, expired/revoked/full links, capacity and invalid/reused states behave like the other platforms.
2. **Safety-mode hardening across entry points**
   - `PEAKCUT_PUBLISH_MODE=blocked` (with test mode off) now refuses `posting.enqueue` and `posting.retry`, holds due scheduled posts with `PUBLISH_BLOCKED`, skips plan targets with `PUBLISH_BLOCKED`, and refuses the HTTP posts route with a safe 400. Test mode keeps test doubles usable.
   - `private_only` / `approved_accounts_only` remain enforced through `safety.policy_for_account` before upload; visibility override cannot escape the policy.
   - Emergency stop holds waiting/due posts with `EMERGENCY_STOP`. Resume now releases only held posts that are still valid and authorized (mode/stop, approval for that clip/account, account exists, connected, unpaused, campaign-eligible, policy allowed). Invalid posts stay held with a clear `error_code` (`ACCOUNT_PAUSED`, `APPROVAL_REQUIRED`, `PERMISSION_ERROR`, `PUBLISH_BLOCKED`, etc.).
   - Live approval changes emit `account_live_approval_changed`; live upload attempts emit `live_publish_attempt` (no tokens).
3. **Publish-plan reliability and idempotency**
   - New `publish_jobs.idempotency_key` column and additive migration `0008_publish_job_idempotency` (with down step).
   - Key is a SHA-256 of owner, job, clip, account, platform and schedule slot (minute precision). Execution refuses a target with `DUPLICATE_JOB` when a job with that key already exists, so duplicate plan submission cannot create a second post/job.
   - Duplicate retry of a scheduled job is refused; zero-eligible plans are blocked; emergency stop before queueing skips targets; pausing after scheduling waits with `ACCOUNT_PAUSED`; expired tokens fail with `AUTH_ERROR` and mark only that account `needs_reconnect`; rate limits keep the post scheduled with `RATE_LIMITED`; unsupported media is rejected with `MEDIA_INVALID`; unsupported platforms (Twitch) are skipped with `UNSUPPORTED_PLATFORM`.
4. **Secret review and redaction**
   - Added `studio/errors.py:redact_secrets` covering bearer values, key=value/JSON secrets, Fernet ciphertext, `pk_...` agent tokens, Google `ya29...`, Meta `EAA...` and `x-agent-token`; applied in `safe_message` and op-log string values.
   - Tests scan `/api/accounts`, link pages, account files, terminal/ops log output and error messages for tokens/secrets/client secrets.
5. **Smoke-test tooling and docs**
   - New opt-in `tools/provider_smoke.py`: off unless `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true`; refuses test mode, blocked mode, non-private visibility and upload to unsupported platforms; prints platform/account/visibility/content preview; uploads only with `--execute`; Twitch checks identity only.
   - New docs: `PROVIDER_SMOKE_TESTS.md`, `OPERATIONS_BETA.md`, `BETA_VERIFICATION_CHECKLIST.md`, this report. `.env.example` and `CHANGELOG.md` updated.

## Files changed for this task

- Code: `studio/accounts.py`, `studio/connect_links.py`, `studio/adapters.py`, `studio/server.py`, `studio/posting.py`, `studio/publish_plans.py`, `studio/db.py`, `studio/migrations.py`, `studio/errors.py`, `studio/opslog.py`, `web/index.html`, `tools/provider_smoke.py` (new).
- Config/docs: `.env.example`, `CHANGELOG.md`, `docs/implementation/PROVIDER_SMOKE_TESTS.md` (new), `docs/implementation/OPERATIONS_BETA.md` (new), `docs/implementation/BETA_VERIFICATION_CHECKLIST.md` (new), `docs/implementation/PRODUCTION_CLOSURE_REPORT.md` (new).
- Tests: `tests/test_production_accounts.py` (extended to 103 checks), `tests/test_connect.py`, `tests/test_phase1.py`, and standalone environment alignment in `tests/test_publishing.py`, `tests/test_agent_tools.py`, `tests/test_agentloop.py`, `tests/test_multistream.py`, `tests/test_schedule.py`.

The working tree already contained uncommitted changes from earlier phases (including `studio/adapters.py`, `studio/publish_plans.py`, docs and other files). Those were kept and not reverted.

## Migration details

- New migration: `0008_publish_job_idempotency` — adds `publish_jobs.idempotency_key VARCHAR(160) NOT NULL DEFAULT ''`; down step drops the column.
- Existing migrations `0001`–`0007` unchanged. Test databases apply all eight, `down_all` reverses newest first (`0008` first), and re-applying restores all eight. Column presence is asserted in tests.
- Startup applies pending migrations automatically. **No migration was run against a real production data folder by this agent**; back up `data/app.db` before starting the updated server.

## Checks run and real results

- `python -m py_compile` on all changed Python modules and tests: exit 0.
- `tests/test_production_accounts.py`: **103 PASS, 0 FAIL**, `ALL PASSED`, exit 0.
- Focused standalone tests: `test_connect` (ALL PASSED), `test_bulk_connect` (77 checks ALL PASSED), `test_phase1` (ALL PASS), `test_publishing` (passed), `test_production_hardening` (passed), `test_multi_account` (passed), `test_agent_tools` (passed), `test_agentloop` (passed), `test_multistream` (passed), `test_schedule` (passed).
- Full suite `.venv/Scripts/python.exe tests/run.py`: **106 suites, 3150 checks passed, 101 unittest cases, failures 0, errors 0, skipped 0**, `All tests passed.`, exit 0 (final run after registering the improvements, readiness and beta verification suites).
- Failures: none in final runs. Predated failures: none observed; the working tree contains unrelated uncommitted earlier work, and no failures were hidden or skipped.
- Skipped tests: 0 reported by the suite.

## Real-provider status

**Not run.** The owner's real platform credentials, test accounts and public https callback for this server were not available to the agent. Twitch OAuth/Helix, token refresh/revoke and connect-link flows were verified with local test doubles only. No claim of real OAuth, real upload or real provider review approval is made.

## Real-post status

**No real posts were made.** All publishing tests used local fake accounts/uploaders or mocked HTTP. No public post, real upload or emergency-stop/live action hit a real platform.

## Browser-UI status

**Local browser pass: PASS with temporary data. Real-server check: PENDING_BROWSER_QA.** A local browser pass on temporary stand-in data checked the Connected apps page (four platform cards, Twitch card, filters, capability badges and Twitch identity-only wording), bulk connect links, account controls, emergency stop/resume, and the Publish plans screen. `tools/check_publish_plans_screen.py` passed 13 checks in Playwright Chromium. The full evidence is in `docs/implementation/BETA_RELEASE_REPORT.md`. No real provider sign-in or post was done. The owner must still check the real HTTPS server and real-provider OAuth with the steps in `docs/implementation/BETA_VERIFICATION_CHECKLIST.md`.

## Smoke-test instructions (for the owner, on the real server)

1. Back up data + token key and read `OPERATIONS_BETA.md`.
2. Keep `PEAKCUT_PUBLISH_MODE=blocked` normally. For a test set `PEAKCUT_TEST_MODE=0`, `PEAKCUT_PUBLISH_MODE=private_only` (Instagram test account must be marked "Approved for live"), `PEAKCUT_PUBLIC_URL=https://...`, and `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true`.
3. Preview: `python tools/provider_smoke.py --list`, then e.g. `python tools/provider_smoke.py youtube --account <id> --clip <path> --title "Private smoke test"` (add `--owner <user-id>` when accounts are on). Preview sends nothing.
4. Execute only after reading the preview: add `--execute`. For Twitch use `python tools/provider_smoke.py twitch --account <tw_id> --execute` (identity check only, no upload).
5. Verify private visibility in the provider studio, record evidence in `BETA_VERIFICATION_CHECKLIST.md`, remove test posts, set `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false` and return to `blocked`.

## Limits

- Twitch cannot accept video uploads from this server; only identity persistence/verification is supported.
- Real provider API access/review, https callbacks and valid app credentials are required before smoke tests can pass; TikTok/YouTube/Instagram may restrict visibility until review.
- Single server process and worker with file-based data; no new queue/service was added.
- Browser UI must be checked manually on the real server before beta.
- Credential/key rotation requires a tested restore/rewrap path as described in `OPERATIONS_BETA.md`; do not rotate the token key without one.

## Commit status

**Committed locally, not pushed.** The beta release preparation is in commit `702c998` ("Prepare Picut multi-platform beta release"). The test registration and browser status fix is in commit `c5b86e7` ("fix: register remaining beta test suites and update browser status"). Unrelated earlier audit, research and screenshot files in the working tree are still uncommitted.
