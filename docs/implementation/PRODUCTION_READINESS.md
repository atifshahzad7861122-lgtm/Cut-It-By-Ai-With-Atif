# Production readiness (single-owner self-hosted)

This change set hardens the existing architecture (FastAPI + SQLite/PostgreSQL + local files + Docker Compose)
without adding a framework, a rewrite or multi-user SaaS features.

## P0: Campaign rules and publish gate

- **`studio/campaign_rules.py`**: versioned structured rules per My campaigns key.
  - Fields: `rights`, `platforms`, `duration`, `aspect_ratio`, `captions`, `watermark`, `hashtags`, `mentions`,
    `cta`, `disclosure`, `prohibited`, `account_requirements`, `submission_method`, `payout_terms`, `deadline`.
  - Every field stores `value`, `status` (`known`, `unknown`, `needs_review`), `required`, `source`
    (`public-brief`, `document`, `owner`, `campaign-library`), `source_quote`, `source_url`, `updated_at`.
  - A record stores `version` (starts at 1 on first owner save, 0 for derived-only) and a SHA-256 `hash` of
    values/status/required flags, saved at `users/<user>/campaign_rules.json` with an atomic write.
  - Derived defaults come only from what My campaigns and the public brief already say (clip length, hashtags,
    brief mentions). Nothing is guessed; other fields stay `unknown`.
  - `document_text` extraction is deterministic regex/pattern matching: hashtags, mentions, duration range,
    aspect ratio and date become `known`; keyword hits for disclosure/watermark/CTA/prohibited/rights/submission/
    payout become `needs_review` with the quoted line for the owner to confirm.
  - `check_clip` / `evaluate` return per-field results and plain blocking reasons. An unresolved **required** rule
    blocks; a known rule must fit (duration, hashtags, mentions, CTA, disclosure, prohibited, watermark, captions,
    aspect ratio, rights, account platform, deadline).
  - Owner routes: `GET /api/my-campaigns/{key}/rules` (summary + `open_required` + `can_post`) and
    `PUT /api/my-campaigns/{key}/rules` (owner-only, throttled; accepts `fields`, `required`, `document_text`).
- **Wiring**:
  - `production.review` adds campaign rule problems (length/hashtags keep the old plain wording).
  - `approvals.request` / `auto_approve` store `rules_version` + `rules_hash` on the approval row.
  - `approvals.decide` (approve) refuses a clip that fails the rules with a plain reason.
  - `approvals.can_publish` re-checks rule version + hash and the clip against the rules for the specific account.
  - `campaign_rules.save` marks waiting/failed/dry-run posts for that campaign `rules_stale`, sets an
    `APPROVAL_REQUIRED` error and asks for a new review; `posting.retry` refuses `unknown_outcome` posts.
- **Fetcher safety**: no new fetcher bypass. Existing campaign fetcher handles timeouts, malformed/changed pages and
  errors with a plain status; rules from joins/logins/CAPTCHA are never fetched. Owner enters those by hand.

## P0: Publishing safety

- `PEAKCUT_PUBLISH_MODE` stays fail-closed: missing or unknown value = `blocked`; `PEAKCUT_TEST_MODE=1` refuses live
  writes even when mode is `live`; tests stay mocked and blocked.
- `posting._post` re-validates approval, clip snapshot, artifact hash/version, rule version/hash, rule fit for the
  account and platform before upload. Unchanged idempotency keys prevent duplicate uploads; timeout/ambiguous
  outcomes become `failed` + `unknown_outcome=True` + `NON_RETRYABLE_ERROR` and are never auto-retried.
- Quota/rate-limit stays bounded: YouTube daily allowance waits for Pacific reset; channel upload limit waits
  tomorrow up to 3 waits; other retryable errors retry at most 3 times.
- Auto-approval policy stays behind owner start gate, daily caps, audit events and pause/stop (unchanged).

## P0: Security and privacy

- `safety.validate_config()` runs at startup (`_startup`) and in `main`: warns about invalid publish mode, test
  mode, public bind with sign-in off, non-https public URL, missing token key; checks database reachability.
  It reports variable names and states only, never values.
- `accounts._redact()` strips bearer tokens, `access_token`/`refresh_token`/`secret` patterns, Google `ya29.` and
  Meta `EAA...` values from platform error text before it is raised, logged or stored.
- Existing admin/agent/CSRF/host/rate-limit protections are unchanged; tokens remain encrypted via `studio/crypto.py`.
- **Drive report exposure** (documented in `.env.example`): the daily workbook contains campaign titles/URLs,
  clip/video titles and IDs, creator names/channel, connected account platform + display name, post status and
  post URLs. It never contains tokens, keys, passwords or API credentials. Text cells are written as `inlineStr`
  only, so formula-like text (`=HYPERLINK(...)`, `+SUM(...)`, `-`, `@`) is not executed as a formula.

## P1: State, queue and recovery

- Post queue keeps its single-owner lock (`posts.lock`, `PEAKCUT_POST_LOCK`, atomic writes). Restart marks
  interrupted `posting` posts `failed` with `unknown_outcome=True` and message to check the account before retry;
  `_mark_interrupted_attempts` marks started publish attempts/idempotency keys `unknown`.
- Jobs already resume from the last finished part after restart; pending queued posts stay scheduled.
- Duplicate source URL policy: `jobs.url_key()` canonicalises host/path/query (drops `utm_*`, `si`, `feature`,
  `pp`, `t`, `igshid`); `jobs.active_url_job()` finds an active `queued`/`running` job for the same link;
  `POST /api/jobs` returns the existing job with `duplicate: true` and a plain message unless `allow_duplicate`
  is sent (body or `options.allow_duplicate`). Intentional reprocessing stays possible; internal `jobs.create`
  callers are unchanged.
- Migration `0004_approval_rules_binding` is additive (two columns with defaults) with a down step.

## P1: Operations

- `/healthz` keeps `ok` and the local-only worker fields, and adds non-sensitive `components`: `database`,
  `posting_mode`, `test_mode`, `worker`, `storage` (`free_gb`, `ok`/`low`), `drive` (`connected`/`ready`/`off`)
  and `campaign_fetcher` (`ok`/`error`/`off`, last checked time).
- Request correlation id: `RequestId` middleware accepts a safe `X-Request-Id` (or creates one), puts it in the
  context, echoes it in `x-request-id`; `opslog.write` adds `request_id` automatically. `opslog` drops secret and
  caption/transcript/description fields and caps values at 300 chars.
- Backup/restore: `studio/backup.py` (CLI `python -m studio.backup create|verify|restore`). Backs up a consistent
  SQLite snapshot (or `pg_dump` SQL for PostgreSQL) plus small state files (`.json`, `.jsonl`, `.txt`; media only
  with `--with-media`). Never includes `.env`, keys, `hermes/`, models, logs or the backups folder. `verify` checks
  paths, manifest SHA-256 checksums and SQLite `integrity_check`. `restore` refuses a non-empty target and writes
  only into a new/empty folder with `RESTORE_NOTES.txt`.
- Optional patrol: `PEAKCUT_PATROL_EVERY` seconds (default 0 = off, minimum 30 seconds). One bounded try per interval;
  failures go to `opslog` and wait for the next interval. Started from `_startup` via `operations.start()`.
- Docker: `Dockerfile` health check on `/healthz`, `docker-compose.yml` db and app health checks, `restart:
  unless-stopped`, persistent `data` and `pgdata` volumes already present; `.env.example` documents exposure,
  patrol, lock, backup and report notes.

## Migration, backup and rollback

1. Make a backup first: `python -m studio.backup create` (Docker: `docker compose exec app python -m studio.backup create --out /data/backups`).
2. Apply: start the app; `db.init()` runs additive migration `0004_approval_rules_binding` automatically.
3. Rollback code/schema: `python -m studio.migrations down 0004_approval_rules_binding` (or restore the backup into
   an empty folder and point `PEAKCUT_DATA` at it after stopping the app). Old approvals without a rule binding are
   treated as stale and ask for a fresh review, which is fail-closed by design.

## Verification

New suite `tests/test_production_hardening.py` covers: derived/document/required rules, pass/fail for disclosure,
CTA, watermark, hashtags, mentions, duration, captions, aspect ratio, platform, rights, prohibited, deadline;
unconfirmed required rule blocks review and approval; rule change makes old approval and queued post stale;
artifact mismatch blocks; missing/invalid publish mode and test mode block live writes; timeout/unknown outcome
uploads once and refuses blind retry; quota and channel-limit backoff; restart marks interrupted upload manual-check;
duplicate URL detection and route; OAuth error redaction; healthz components; request-id logs and secret/caption
redaction; config warnings; backup create/verify/restore/refuse overwrite/tamper; patrol off and floor; spreadsheet
formula injection and Drive report no-secrets.

All tests use a temporary data folder and mocked uploaders; no real account, network, AI, Drive or publish is used.
