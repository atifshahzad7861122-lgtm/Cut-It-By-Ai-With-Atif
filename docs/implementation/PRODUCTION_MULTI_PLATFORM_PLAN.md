# Production multi-platform bulk accounts: plan, gaps and migration notes

Date: 2026-12-23

This document records the baseline of the repository before the production-readiness work, the gaps found
against the master engineering prompt, the small safe changes made, and the manual steps still needed.

## Baseline (before this work)

- Branch: `feat/phase1-correctness`. Latest commit: `2a2159b feat: bulk connect links and multi-account management`.
- Working tree already had uncommitted audit fixes and other background work from earlier tasks.
- Run: `python -m studio.server`. Framework: FastAPI + SQLAlchemy core (SQLite by default, PostgreSQL with
  `DATABASE_URL`) + a single-file dashboard `web/index.html`. No build step.
- Accounts and connect links are stored per user as encrypted JSON files (`users/<uid>/accounts/*.json` and
  `data/connect_links.json`). The owner user id is the workspace in this product: sign-in can be off (one local
  owner) or on (multi-user site), and every record is already isolated by owner id.
- Existing foundation kept as-is: shared platform app per server, hashed link tokens, hashed single-use OAuth
  states, public no-login connect page, YouTube channel choice, repeated sign-ins, duplicate reconnect preserving
  settings, bulk pause/limits/campaigns/disconnect, tester-only platform limits, publishing queue with approvals,
  idempotency keys, publish attempts, retries, events, ops log, backup, deployments docs.
- Focused baseline: `python tests/test_bulk_connect.py` = 77 checks passed (ALL PASSED).

## Gaps found against the prompt

1. Publishing modes only had `blocked`, `dry_run` and `live`; no `private_only` or `approved_accounts_only`.
2. No account-level "approved for live" mark, and no bulk action to set it.
3. No provider adapter contract or capability registry; no Twitch adapter scaffold.
4. No publish plan object that groups targets and reports partial success per target.
5. No emergency stop switch.
6. Agent tools lacked validated account, publish-plan and stop controls.
7. UI had no capability badges, approved-for-live mark or emergency stop control.

Not done on purpose (kept the existing design rather than rewriting working modules):

- No SQL rewrite of accounts/connect links into workspace tables. The owner user id is the workspace; the prompt
  says to adapt names to the existing model and not rewrite working modules.
- No Temporal, Redis/Celery or S3 layer added. The existing queue and storage work for the current scale; the
  prompt says to use the existing queue when adequate and not add services only for branding.
- No Postiz source code copied (AGPL-3.0). The adapter design is independent.

## What this work adds

### Safety modes and account approval

- `PEAKCUT_PUBLISH_MODE` now also accepts `private_only` and `approved_accounts_only`.
  - `private_only`: YouTube and TikTok posts are forced to private. Instagram posts are refused unless the account
    is marked approved for live.
  - `approved_accounts_only`: only accounts marked approved for live may post, on every platform.
  - Unknown values still mean `blocked`.
- Accounts have `approved_for_live` (default false). Single route `PUT /api/accounts/{id}/approved` and bulk
  actions `approve_live` / `unapprove_live`. The mark survives reconnect.
- The queue checks the mode before every upload. A refused post stays scheduled and is held with
  `PERMISSION_ERROR`; nothing is sent.

### Provider adapters and capability registry (`studio/adapters.py`)

- One adapter object per platform with the agreed contract: authorization URL, code exchange, refresh, revoke,
  account discovery, health, media validation, upload, status, error normalization.
- Capability registry reports only what the code supports. Instagram Stories and TikTok photo posts are `false`.
  Twitch supports OAuth, channel metadata and live clip creation, but `arbitrary_video_upload` is `false`.
- Twitch is a scaffold: official OAuth and Helix channel lookup are implemented; it is not added as a publishing
  destination because arbitrary upload is not supported.
- Provider errors are returned in one shape: safe message, code, retryable, retry-after, correlation id.

### Publish plans (`studio/publish_plans.py`, tables `publish_plans` and `publish_jobs`)

- One plan groups one clip and many target accounts. Every target is checked before scheduling: account exists,
  connected, not paused, campaign allowlist, safety mode, platform capability, media file present, duplicate post,
  approval.
- Ineligible targets go to `skipped` with a reason code; eligible targets stay in `targets`.
- Executing a plan creates one independent queue post per approved target and links it to a publish job row.
- Plan status reports total, eligible, skipped, paused, expired-token, unsupported, scheduled, successful, failed
  and retrying counts, plus a partial-success state. One failed job never hides other successful jobs.
- Approval uses the existing approvals system. A plan cannot be executed without an approval that names each
  target account.

### Emergency stop

- `POST /api/publishing/stop` holds every waiting post for the owner (`status = held`, `error_code =
  EMERGENCY_STOP`) and refuses new queue entries until `POST /api/publishing/resume`.
- Running uploads are not interrupted. No post is deleted. The switch is stored in `data/publish_stop.json`.
- Every account, plan and agent action still works; only new sends are held.

### Agent tools

New validated tools in `studio/agenttools.py`: `list_connected_accounts`, `get_account_health`,
`select_accounts`, `create_publish_plan`, `validate_publish_plan`, `request_publish_approval`,
`execute_publish_plan`, `pause_account`, `resume_account`, `retry_publish_job`, `get_publish_status`,
`stop_all_publishing`. Agents never receive tokens, refresh tokens or client secrets; all results carry account
metadata only. Write tools need the `jobs:write` permission. Approving stays owner-only on the dashboard.

### Dashboard

- Connected apps rows show capability badges from `/api/platform-capabilities`, an "Approved for live" mark with
  a toggle, and a Stop all publishing / Resume publishing control when the stop is on.

## Database migration

- New migration `0007_publish_plans` creates `publish_plans` and `publish_jobs`; its down step drops both.
- It is additive and recorded in `schema_migrations`, like the earlier migrations. No existing table or file is
  changed by the migration. Existing accounts, links and posts keep working.

## Manual verification still needed

1. Add platform app keys (Google, Meta, TikTok) in `.env` or Settings > Connected apps.
2. Keep `PEAKCUT_PUBLISH_MODE=blocked` (or `private_only`) until the OAuth smoke test passes.
3. Connect real test accounts through one bulk link, in two browser profiles; confirm reconnect does not use a
   slot and keeps settings.
4. Test one private upload per platform with `private_only`, using test accounts only.
5. For Twitch: add `PEAKCUT_TWITCH_CLIENT_ID` and `PEAKCUT_TWITCH_CLIENT_SECRET`, redirect
   `https://YOUR-DOMAIN/oauth/twitch/callback`. Connect and channel metadata still need a live check; upload is
   not offered by design.
6. Review backups, restore, TLS, reverse proxy and monitoring in `DEPLOY.md` before production.
