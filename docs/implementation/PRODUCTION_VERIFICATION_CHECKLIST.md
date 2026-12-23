# Production verification checklist (remaining items)

Date: 2026-12-19. This checklist covers the remaining production verification after the hardening work.
It does not authorize a live public post, a real account connection, a paid API or external submission. Use
mocked or private staging data only until the owner completes the items below.

## Current verification status (local machine)

| Item | Status here | Notes |
|---|---|---|
| Docker CLI and Compose plugin | Present | `docker --version` 29.8.2, `docker compose version` v5.6.0 |
| Docker daemon / container runtime | **Not verified** | Docker daemon is not running (`dockerDesktopLinuxEngine` pipe missing). Cannot build or start containers here |
| `docker compose config -q` (static parse) | Passed (exit 0) | Run with dummy `POSTGRES_PASSWORD` and `PEAKCUT_DOMAIN`; no real secret used |
| PostgreSQL server, `psql`, `pg_dump` | **Not available** | `psql` and `pg_dump` are not installed and Docker daemon is off. PostgreSQL migration and PostgreSQL backup/restore are not verified yet |
| SQLite migration `0004` up/down/up | Verified by tests | `tests/test_phase1.py` |
| SQLite backup create/verify/restore/tamper/overwrite refusal | Verified by tests | `tests/test_production_hardening.py` |
| Mocked/private publish, rules gate, fail-closed modes, idempotency, restart recovery | Verified by tests | `tests/test_production_hardening.py`, `tests/test_publishing.py`, `tests/test_phase1.py`, `tests/test_phase56.py` |
| OAuth live connect | Not verified | No real account or external app was used. Checklist below for owner |
| Live public post | **Not done (by design)** | All uploads in tests are fake; publish mode stays blocked/test |

## 1. Docker runtime checklist (owner machine, staging only)

1. Start Docker Desktop and confirm `docker info` answers.
2. Prepare a staging `.env` from `.env.example` (never commit it). Use staging values:
   `PEAKCUT_DOMAIN`, `POSTGRES_PASSWORD`, `PEAKCUT_PUBLIC_URL=https://<domain>`,
   `PEAKCUT_ACCOUNTS=1`, `PEAKCUT_PUBLISH_MODE=blocked`, `PEAKCUT_TEST_MODE=0` (keep blocked until the end),
   `PEAKCUT_DRIVE_SYNC=0` (turn on later only after OAuth check), `PEAKCUT_CAMPAIGN_REFRESH=0` if you want no
   background fetch during the first start.
3. Static parse: `docker compose config -q` must exit 0 (already passed here with dummy values).
4. Build and start: `docker compose up -d --build`.
5. Health checks: `docker compose ps` must show `db` healthy and `app` healthy. Also open
   `GET /healthz` through the local bind (`http://127.0.0.1:<PEAKCUT_BIND_PORT>/healthz`) and confirm
   `components` has `database: ok`, `posting_mode: blocked`, `worker: ok`, `storage`, `drive`, `campaign_fetcher`.
6. Restart behavior: `docker compose restart app`, then confirm `/healthz` is ok and saved state (test DB row
   or upload a small private test file) is still there.
7. Persistence: recreate the container (`docker compose up -d --force-recreate app`) and confirm the `data`
   and `pgdata` volumes kept the database and data folder.
8. Logs: `docker compose logs app` must not show startup config errors; confirm no secret values appear.
9. Do not switch `PEAKCUT_PUBLISH_MODE=live` during these checks.

## 2. PostgreSQL migration and backup/restore checklist (staging only)

1. With the Compose stack running, check the migration:
   `docker compose exec app python -c "from studio import db, migrations; db.init(); print(migrations.status(db.engine))"`
   Confirm `0004_approval_rules_binding` is applied and all earlier migrations are applied.
2. Check the columns through the db container:
   `docker compose exec db psql -U peakcut -d peakcut -c "\d approvals"`
   Confirm `rules_version` and `rules_hash` exist with defaults, and existing rows are still there.
3. Rollback test on a **staging copy**, not on real data:
   `docker compose exec app python -c "from studio import db, migrations; print(migrations.down(db.engine, '0004_approval_rules_binding'))"`
   Confirm only `rules_version` and `rules_hash` are removed, then run `db.init()` again to re-apply.
4. Backup with `pg_dump` inside the db container (no extra package needed):
   `docker compose exec -T db pg_dump -U peakcut -d peakcut --no-owner --no-privileges > /tmp/peakcut-staging.sql`
   Or install the PostgreSQL client in the app image/run `python -m studio.backup create` where `pg_dump` exists.
5. Verify a backup archive (if made by the CLI): `python -m studio.backup verify FILE.zip`.
6. Restore validation: create a new empty staging database (for example `peakcut_restore_check`), load the dump
   into it, start PeakCut pointed at that empty database, and check that accounts/approvals/campaign rules load.
   Never load over the real database. Drop the temporary staging database after the check.
7. Confirm the SQLite backup/restore path stays as tested in `tests/test_production_hardening.py` for local installs.

## 3. OAuth setup checklist (owner action, no live post yet)

Use exact redirect URLs under the final `PEAKCUT_PUBLIC_URL` (https for Meta; no trailing slash). Keep client
secrets in the environment or `*_FILE` secrets, never in tracked files or reports.

### Google (YouTube + Drive + optional Google sign-in)

- Set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, or `GOOGLE_CLIENT_FILE`.
- Authorised redirect URIs:
  `https://YOUR-DOMAIN/auth/google/callback`,
  `https://YOUR-DOMAIN/oauth/youtube/callback`,
  `https://YOUR-DOMAIN/oauth/drive/callback`.
- Enable YouTube Data API v3 and Google Drive API for the project.
- Scopes requested by the app: `https://www.googleapis.com/auth/youtube.upload`,
  `https://www.googleapis.com/auth/youtube.readonly` (Drive uses the same Google app; confirm the Drive consent
  screen scopes in Google Cloud match what the app asks).
- Add test users while the OAuth consent screen is in testing mode; complete verification if public use needs it.
- Confirm `PEAKCUT_TOKEN_KEY` or `PEAKCUT_TOKEN_KEY_FILE` is set before connecting so tokens are encrypted.

### Instagram (Meta)

- Set `PEAKCUT_IG_APP_ID` and `PEAKCUT_IG_APP_SECRET` (or configure in Settings → Connected apps), plus
  `PEAKCUT_IG_CONFIG_ID` if using Facebook login.
- Redirect URI: `https://YOUR-DOMAIN/oauth/instagram/callback`.
- Scopes requested: `instagram_business_basic,instagram_business_content_publish`.
- Connect an Instagram professional account linked to a Facebook Page.
- Meta app: complete App Review for the publish permission, switch to Live mode only when ready, and set the
  deauthorize/data-deletion webhook URLs (`/webhooks/meta/deauthorize`, `/webhooks/meta/data-deletion`) with a
  valid HTTPS domain and SSL certificate (PeakCut can serve HTTPS with `PEAKCUT_SSL_CERT`/`PEAKCUT_SSL_KEY` or a
  reverse proxy).

### TikTok

- Set `PEAKCUT_TIKTOK_CLIENT_KEY` and `PEAKCUT_TIKTOK_CLIENT_SECRET`.
- Redirect URI: `https://YOUR-DOMAIN/oauth/tiktok/callback`.
- Scopes requested: `user.info.basic,video.publish`.
- Complete TikTok developer app audit/approval for direct video publishing; test first in a private/unlisted
  account or sandbox.

### Google Drive sync

- Uses the Google app above. Redirect URI: `https://YOUR-DOMAIN/oauth/drive/callback`.
- Keep `PEAKCUT_DRIVE_SYNC=0` until the OAuth check passes; then set the sync interval if wanted.

### Domain and callbacks

- Set `PEAKCUT_PUBLIC_URL` to the exact public https URL; callbacks are built from it (`/oauth/<platform>/callback`,
  `/oauth/drive/callback`, `/auth/google/callback`).
- `PEAKCUT_HOST=127.0.0.1` with a reverse proxy (or the Compose own-https profile) is recommended; public bind with
  sign-in off prints a startup warning and must be avoided.
- After each connect, check Settings → Connected accounts shows the account and no token appears in logs or UI.

## 4. Mocked/private staging checks (can run without accounts)

Run these on a throwaway data folder; nothing is published:

```text
# safety and mocked publish checks (fake uploader, blocked publish mode, test mode on)
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/test_production_hardening.py
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/test_phase1.py

# full local gate on a throwaway server (no AI key, no network)
PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py
```

Manual private staging run (local only):

```text
PEAKCUT_DATA=<temp folder> PEAKCUT_HOST=127.0.0.1 PEAKCUT_PORT=8766 PEAKCUT_PUBLIC_URL=http://127.0.0.1:8766 ^
PEAKCUT_PUBLISH_MODE=blocked PEAKCUT_TEST_MODE=1 PEAKCUT_DRIVE_SYNC=0 PEAKCUT_CAMPAIGN_REFRESH=0 ^
python -m studio.server
```

Check in that staging server:

1. `GET /healthz` shows components and `posting_mode: blocked`.
2. Create a test campaign, add required rules, confirm a missing required rule blocks approval.
3. Confirm a queued post does not upload while publish mode is blocked/test mode is on.
4. Create a backup (`python -m studio.backup create --out <temp>`), verify it, restore it into another empty temp
   folder, and confirm the original data folder was not changed.
5. Confirm logs contain no tokens, captions or secrets.
6. Delete the temp folder after the check (never point this at real data).

## 5. Private test post (only after all checks above)

- Use a private/unlisted test account or a draft/unlisted platform setting. Do not use a public post.
- Keep `PEAKCUT_PUBLISH_MODE=blocked` until the owner explicitly decides to test publishing.
- If a live test is done, use `dry_run` first, then one private/unlisted post, verify the duplicate/timeout
  protections, and check the post URL in the queue. This was **not** done here; no real account or external
  action was used.

## 6. Scope confirmation

- ClipsAI: closed; documentation only, future optional benchmark, first trial stopped/incomplete with no verified
  comparative result, not a production blocker.
- No new clipping engine or orchestration framework is proposed without a specific unmet capability or measured
  quality gap.
- No live public post, real account connection, paid API call or external submission was made during this work.

## 7. Refinements verification plan (source checks, rules files, engagement, learning, warm-up, deployment, alerts)

Local automated checks are in `tests/test_improvements.py` (registered in `tests/run.py`). They use temporary
data, fake HTTP responses and fake alert senders; no network, AI, Drive or upload is used.

### Local / staging checks (safe, no public post)

1. Start PeakCut with `PEAKCUT_PUBLISH_MODE=blocked` and `PEAKCUT_TEST_MODE=1` on a local port.
2. Run `python tests/run.py` and confirm the improvements suite and the existing gate pass.
3. Run `python tools/verify_deployment.py --json`. Confirm config, database, data folder, video tools and publish
   mode pass or warn with plain reasons. Confirm the live publish and external PostgreSQL rows are `skip`.
4. Owner checks in the app:
   - Agents > Campaigns > Source discovery: paste a video link and press Check link. Confirm title, length and
     availability show, and a bad link is refused.
   - Campaigns > a campaign > What the brand wants: upload a small PDF/TXT rules file. Confirm a new rules
     version is saved and unknown facts (hashtags, deadline) fill in. Existing known rules stay unchanged.
   - Agents > Publishing: confirm the warm-up planner shows suggested caps within your limits, and that an
     expired account shows a reconnect blocker. Apply a learning recommendation only after enough reported
     posts exist; roll it back and confirm history shows both rows.
   - Agents > Monitor > Send report and Run patrol with no Discord/Telegram set up: confirm the report is not
     sent and the message says why. With a test webhook configured, confirm the report arrives once and a new
     high-priority alert is sent at most once a day per action.
5. Staging with Discord/Telegram test channels: run patrol twice and confirm the second run sends no duplicate
   alert. Confirm the daily digest includes the operations report section.

### Live verification (owner only; not done here)

Live publishing was **not** tested: there is no owner-connected social account or explicit authorization here.
To verify it later, the owner must first complete the OAuth checklist above, keep each platform post private or
unlisted, approve one clip explicitly, and then follow `PEAKCUT_PUBLISH_MODE=dry_run` before any `live` change.
Docker, external PostgreSQL and live OAuth callback checks also stay with the owner/operator (see sections 1 to 3).
