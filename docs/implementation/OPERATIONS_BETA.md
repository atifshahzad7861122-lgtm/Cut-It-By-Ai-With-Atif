# Beta operations guide

This guide covers running Cut it by Ai With Atif (PeakCut) safely for a small beta: backups, keys, locking, recovery, migrations, logs, credential rotation, emergency stop, rollback and beta limits.

The code uses encrypted per-user JSON files plus a local SQLite database (`DATABASE_URL` empty means `data/app.db`). No Temporal, Redis, Celery or S3 is required. Do not add a service unless a real observed limit requires it.

## 0. Isolated staging environment

Run staging apart from the real install before any beta smoke test or upgrade. Never point staging at production
account files, the production token key or production media.

| Item | Staging setting |
|---|---|
| Data folder | Own `PEAKCUT_DATA` folder (for example `data-staging`), empty to start |
| Database | SQLite file inside that folder, or a separate staging PostgreSQL database |
| Token key | Own `PEAKCUT_TOKEN_KEY` / `PEAKCUT_TOKEN_KEY_FILE`, different from production |
| Media | Small test clips you own; no real customer media |
| Provider apps | Test/development apps for each platform where possible |
| Callback host | Separate HTTPS hostname or tunnel, matching `PEAKCUT_PUBLIC_URL` |
| Logs/audit | Separate `logs/ops.jsonl` inside the staging data folder |

Staging `.env` baseline (keep it out of git):

```env
PEAKCUT_DATA=./data-staging
PEAKCUT_ACCOUNTS=1
PEAKCUT_HOST=127.0.0.1
PEAKCUT_PUBLIC_URL=https://staging.example.com
PEAKCUT_PUBLISH_MODE=blocked
PEAKCUT_TEST_MODE=0
ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false
```

A local server needs a public HTTPS tunnel before OAuth callbacks can work, because the providers redirect the browser
to `PEAKCUT_PUBLIC_URL`. Point the tunnel at the local port, set `PEAKCUT_PUBLIC_URL` to the tunnel's HTTPS address,
and register the same redirect URLs in the provider consoles. Do not commit temporary tunnel URLs or put them in
`.env.example`; write them only in the staging `.env` and update the provider console at the same time.

Exact callback URLs (HTTPS, no trailing slash). They must match the values registered in each provider dashboard:

| Platform | Callback URL | Register in |
|---|---|---|
| YouTube | `https://YOUR-DOMAIN/oauth/youtube/callback` | Google Cloud Console → OAuth client → Authorised redirect URIs |
| Instagram | `https://YOUR-DOMAIN/oauth/instagram/callback` | Meta for Developers → Facebook Login for Business → Valid OAuth Redirect URIs |
| TikTok | `https://YOUR-DOMAIN/oauth/tiktok/callback` | TikTok for Developers → Login Kit redirect URI |
| Twitch | `https://YOUR-DOMAIN/oauth/twitch/callback` | Twitch Developer Console → OAuth Redirect URLs |

If the provider dashboards are not accessible, record the URLs the operator must register. The routes exist in
`studio/server.py` and are listed in `.env.example`.

## 1. What is on disk

| Path | Contents | Sensitivity |
|---|---|---|
| `data/users/<user-id>/accounts/accounts.json` | Encrypted connected accounts and tokens | High: tokens are encrypted, metadata is sensitive |
| `data/connect_links.json` | Bulk connect links (hashed token, encrypted link token, OAuth states) | High |
| `data/publish_stop.json` | Emergency stop flag (all/owner scope) | Medium |
| `data/logs/ops.jsonl` (+ `ops.jsonl.1`) | Operational audit log, token-shaped values redacted | Medium; no media text or secrets by design |
| `data/<job>/...` and uploads | Source clips, rendered clips, covers | Medium (private media) |
| `data/app.db` (SQLite) | Workflow, approvals, idempotency, publish plans/jobs, users, migrations | High: integrity-critical |
| `PEAKCUT_TOKEN_KEY` or `PEAKCUT_TOKEN_KEY_FILE` (e.g. `data/.token_key`) | Fernet key that encrypts account tokens and link data | **Critical**: without it encrypted accounts and links cannot be read |
| `.env` | App IDs/secrets, AI keys, SMTP, flags | High |

When `PEAKCUT_ACCOUNTS=1`, each user's workspace is isolated under their user id. Back up the **whole data folder and the key**, not just the database.

## 2. Backup (consistent copy)

Do this before migrations, key changes, beta onboarding or a platform smoke test.

1. Put publishing in a safe state: emergency stop on, or `PEAKCUT_PUBLISH_MODE=blocked`.
2. Stop the server cleanly (Ctrl+C / service stop) so SQLite WAL is flushed. If you cannot stop it, copy `data/app.db` with SQLite's backup mechanism (`sqlite3 data/app.db ".backup 'backup/app.db'"`) rather than copying the file under load.
3. Copy the full data folder to a dated folder outside the project, for example `backup/2026-12-23/`.
4. Copy the token key separately (password manager or encrypted archive). **Never store the key next to the backup in plain text.**
5. Record the current migration state: `.venv/Scripts/python.exe -c "from studio import db, migrations; db.init(); print(migrations.status(db.engine))"`.
6. Test the backup by restoring it into a scratch folder with a separate `PEAKCUT_DATA` and starting the app there before relying on it.

## 3. Restore

1. Stop the server.
2. Keep the failed data folder renamed as evidence (`data.broken-YYYYMMDD`), do not delete it first.
3. Restore the backed-up data folder and the matching token key.
4. Start the server. Startup runs additive migrations automatically; do **not** restore an older `app.db` with a newer key or vice versa.
5. Verify: sign in, open Accounts (accounts listed, no "needs reconnect" storm), open Publishing (stop state as expected), open a publish plan, check `ops.jsonl` has recent events.
6. If the key is lost, encrypted account tokens and connect link ciphertext cannot be recovered; accounts must be reconnected and links recreated. Renaming the data folder does not fix a lost key.

## 4. Token key backup and rotation

- Back up the key whenever you back up data. A data backup without the key cannot restore connected accounts.
- The key is read from `PEAKCUT_TOKEN_KEY` or `PEAKCUT_TOKEN_KEY_FILE` (or the default key file under the data folder). Keep file permissions owner-only.
- Rotation: stop the server, set the new key and keep the old key available for a migration/rewrap step; decrypt with the old key and re-encrypt with the new key for account files and connect links (do not print token values), verify by starting the server and checking accounts/links load, then retire the old key. If no rewrap tool is available in your build, do not rotate the key during beta: restore the old key instead. Schedule rotation only with a tested restore and re-connect path.
- Changing the key without rewrapping makes saved accounts and links unreadable. Never edit encrypted files by hand.

## 5. Locking and concurrent workers

- `PEAKCUT_POST_LOCK=1` (default) means one process owns the post queue; keep it on for SQLite/shared storage.
- Run **one** server process and **one** publishing worker against a data folder. Multiple workers can duplicate scheduled work or fight over SQLite locks.
- The in-process post lock plus DB idempotency protect against duplicate `publish` claims from retries or duplicate plan submissions. They do not make a shared network folder safe for multiple writers.
- If you must run a second process for read-only tasks, set `DATABASE_URL` to a real shared database only after proving SQLite is the bottleneck; do not add a queue service just for popularity.
- Background operations (patrols) are off unless `PEAKCUT_PATROL_EVERY` is set; keep it off or single-process during beta.

## 6. Corruption recovery

Symptoms: startup/migration errors, `database disk image is malformed`, JSON parse errors for accounts/connect links, missing key.

1. Stop the server and preserve a copy of the broken folder.
2. For SQLite corruption: restore the last verified `app.db` backup; otherwise run SQLite integrity check (`PRAGMA integrity_check;`) and recover into a new DB. Publish plans/jobs/approvals are reconstructable only partially; account files and media are separate.
3. For account/link JSON corruption: encrypted files are written atomically (temp file then replace). If one user's `accounts.json` is corrupt, restore that file from backup. Do not overwrite it with an empty list without telling the owner: that silently disconnects accounts.
4. If the token key is missing or wrong, do not repeatedly retry writes; restore the key or plan to reconnect accounts.
5. After recovery, verify accounts, publish plans, stop state and logs, then run one private smoke test before resuming normal posting.

## 7. Migration versioning

- Migrations are additive and tracked in the `schema_migrations` table: `0001` through `0008_publish_job_idempotency` in this build.
- `db.init()` applies pending migrations on startup. Never edit an applied migration in place; add a new numbered migration with an `apply` and `down` step.
- Before a deploy that adds migrations: back up `app.db`, stop the server, deploy, start, and check `migrations.status(db.engine)` shows all applied.
- Rollback of code across a migration: the down steps exist (`migrations.down_all` is covered by tests), but on a real beta DB prefer restoring the pre-deploy `app.db` backup instead of running destructive downs. Down steps drop columns/tables and lose that data.
- Migration `0008` adds `publish_jobs.idempotency_key`; existing rows default to empty and do not block other users or jobs.

## 8. Log retention and privacy

- `data/logs/ops.jsonl` rotates to `ops.jsonl.1` at about 1 MB; only two files are kept. Copy/archive before they rotate if you need a longer audit trail, then prune on a schedule (for example 30–90 days) consistent with your privacy policy.
- The log skips secret-looking keys and private media text (captions, transcripts, prompts), and redacts token-shaped strings (Bearer, `token=`, Fernet, `pk_...`, Google `ya29...`, Meta `EAA...`, agent headers). Do not add raw request dumps or tokens to logs.
- Platform errors shown in API responses pass through redaction; never paste raw provider responses containing tokens into docs or chat.
- Backups contain encrypted tokens and media; protect them like production data and delete expired copies.

## 9. Credential rotation

Platform app credentials (Google/Meta/TikTok/Twitch client id/secret), AI keys, SMTP passwords:

1. Rotate in the provider console first (keep old secret valid while switching if the provider allows overlap).
2. Stop the server, update `.env` or Settings → Connected apps (server app secrets are stored encrypted), start the server.
3. Verify connect flow for one test account and that existing accounts still refresh tokens. If the provider invalidated old tokens, accounts show `needs_reconnect`; reconnect only the affected accounts.
4. Revoke the old credential in the provider console after verification.
5. For a leaked token/key: immediately revoke it at the provider, rotate the server key if it was the Fernet key, disconnect/reconnect affected accounts, review `ops.jsonl` and the DB for unusual live attempts, and turn on emergency stop until resolved.

## 10. Emergency stop

- Dashboard: Publishing → red "Stop all publishing" (owner scope) / resume button. API: `POST /api/publishing/stop`, `GET /api/publishing/stop`, `POST /api/publishing/resume`.
- Agent tool: `stop_all_publishing` (write scope). There is no agent resume tool; resume is owner-only.
- Effect: stops new queue entries and retries, holds due scheduled posts with `EMERGENCY_STOP`, and skips plan targets with `EMERGENCY_STOP`.
- Resume is guarded: only held posts that are still valid and authorized are released (not blocked by mode/stop, still approved for that clip/account, account exists, connected, unpaused, eligible for campaign, allowed by policy). Invalid ones stay held with a clear `error_code` such as `ACCOUNT_PAUSED`, `APPROVAL_REQUIRED`, `ACCOUNT_RECONNECT_REQUIRED`, `PERMISSION_ERROR` or `PUBLISH_BLOCKED`.
- `PEAKCUT_PUBLISH_MODE=blocked` is a second independent brake: enqueue/retry are refused, due posts are held with `PUBLISH_BLOCKED`, plan targets are skipped with `PUBLISH_BLOCKED`. `PEAKCUT_TEST_MODE=1` bypasses the blocked-mode block only for test doubles; real uploads are still refused by the external-write guard.
- To stop a runaway process: stop the server, set `PEAKCUT_PUBLISH_MODE=blocked`, keep `data/publish_stop.json` in place (or create it through the API once back up), and investigate logs before resuming.

## 11. Rollback

- App code: redeploy the previous build; keep the data folder and key. Check whether the previous build understands the current DB migrations — if not, restore the matching pre-deploy DB backup too (preferred over running down migrations).
- Publishing incident: emergency stop + blocked mode, verify provider-side posts in each platform studio, disconnect affected account, then restore/rotate credentials.
- Bulk connect link incident: revoke the link in the dashboard (or DELETE `/api/connect-links/{id}`); already connected accounts remain until disconnected individually.
- Do not roll back by deleting `publish_jobs` or `publish_plans`: they hold idempotency and audit history. Mark/cancel posts and keep records.

## 12. Beta limits and operating rules

- Keep `PEAKCUT_PUBLISH_MODE=blocked` until each provider's app review/API access is confirmed and a private smoke test passed.
- Prefer `private_only` or `approved_accounts_only` for beta accounts; use `live` only for reviewed accounts and after the owner accepts public posting risk.
- Twitch is identity-only: no video upload. Do not present it as a publishing destination.
- Instagram publishing requires Business/Creator accounts; under `private_only` only accounts marked "Approved for live" are allowed.
- Stored tokens can expire or be revoked: one account's refresh failure marks only that account `needs_reconnect`; other accounts continue.
- Provider rate limits/quota errors schedule retries; they are not bypassed by switching modes.
- No browser-UI automation or manual browser verification was performed by the coding agent for this change; complete `BETA_VERIFICATION_CHECKLIST.md` in a real browser on the server before beta.
- One server process, one worker, one data folder during beta. No new infrastructure unless a measured limit forces it.
