# Database and Persistence Audit

Phase F deliverable. Audited commit `7367508`.

---

## 1. What is in SQL

`studio/db.py` defines **8 tables** via SQLAlchemy Core:

| Table | Purpose | Keys / indexes |
|---|---|---|
| `users` | accounts | PK `id` (String 40), unique `email`, unique `google_sub`, `is_admin`, `disabled` |
| `sessions` | sign-in sessions | PK `token_hash` (sha256), FK `user_id` → users **ON DELETE CASCADE**, index on `user_id` |
| `usage` | one row per AI call | PK autoinc, FK `user_id`, index `usage_user_t (user_id, t)` |
| `email_ok` | verified addresses | PK `user_id` |
| `email_tokens` | verify/reset links | PK `token_hash`, FK `user_id` CASCADE, index |
| `feedback` | bug reports/ideas | PK autoinc, FK `user_id` SET NULL, index `t`, index `status` |
| `notices` | in-app bell | PK autoinc, FK `user_id` CASCADE, index `notices_user_t` |
| `admin_log` | admin actions | PK autoinc, index `t` |

Engine: `pool_size=20`, `max_overflow=40`, `pool_pre_ping` on PostgreSQL. SQLite sets
`journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=30000`, `timeout=30` (`db.py:11-27`).

### Finding F1 (High): foreign keys are not enforced, despite the project claiming they are

`PROJECT.md` lists "SQLite Foreign Keys Enforcement — run `PRAGMA foreign_keys = ON`" as Feature 1,
milestone **DONE**. A repository-wide search for `foreign_keys` returns **no matches in any file**.
SQLite defaults to `foreign_keys=OFF`, so every `ON DELETE CASCADE` in `sessions`, `email_tokens` and
`notices` is inert on SQLite. PostgreSQL enforces them natively.

Impact: deleting a user can leave orphaned sessions/tokens/notices on SQLite unless application code
also deletes them row by row (`account.py` does delete much of this explicitly, which is why no test
caught it). Any future table that relies on cascade will silently accumulate orphans.

**Phase 1 fix (P1.5, SQLite-only).** Add `cur.execute("PRAGMA foreign_keys=ON")` *inside the existing
listener* `_fast_sqlite(conn, _record)` in `studio/db.py`. That listener is registered only under
`if _SQLITE:` (i.e. when `config.DATABASE_URL` starts with `sqlite`), so the pragma can never reach a
PostgreSQL connection. Enable it after a **read-only orphan report** on `sessions`, `email_tokens` and
`notices`; cleanup only with explicit approval. New tests: `tests/test_sqlite_fk.py` proves
`PRAGMA foreign_keys == 1`, that deleting a user removes children, that an unknown FK raises
`IntegrityError`, and that the listener is not registered for a PostgreSQL URL.

### Finding F2 (High): no migration system

Schema creation is `meta.create_all(engine)` (`db.py:init`). `create_all` adds missing tables but
never alters existing ones. There is no Alembic, no version table, no backfill path. Adding the agent
tables is safe; changing `users`/`usage` later is not.

### Finding F3 (Medium): no backup or restore tooling

The only "backup" is the data folder itself (`storage.py` can move it between drives at start). A
PostgreSQL deployment depends on the operator's own `pg_dump` discipline. There is no snapshot, no
retention policy, no integrity check.

---

## 2. What is in JSON (almost everything operational)

| Data | Path | Loaded at import? | Lock |
|---|---|---|---|
| Publishing queue (all users) | `DATA_DIR/posts.json` | **Yes** (`posting.py:13`) | one `RLock` |
| AI settings | `DATA_DIR/ai.json` | per read | — |
| OAuth app credentials | `DATA_DIR/apps.json` | mtime-cached | `RLock`; **still plaintext** — see roadmap §10 Q1 (proposed P1.4b) |
| Whop settings/custom campaigns | `DATA_DIR/whop.json` | per read | — |
| Data folder choice | `ROOT/storage.json` | at start | — |
| Per-user accounts + tokens | `users/<uid>/accounts/accounts.json` | per read | `RLock`; tokens encrypted by **P1.4** (Fernet, `fernet:v1:` prefix, `_crypto.kid`) |
| Per-user posting settings | `users/<uid>/accounts/settings.json` | memory-cached | `RLock` |
| Campaign library | `users/<uid>/creators/_campaigns/campaigns.json` | memory-cached per user | `RLock` |
| Creator record | `users/<uid>/creators/<cid>/creator.json` | per read | `RLock` |
| Creator activity log | `…/log.jsonl` | append | — |
| Job record | `…/<jid>/job.json` | all loaded into `_jobs` at start | `_lock` |
| Transcript | `…/<jid>/words.json` | per read | — |
| Clip post text | `…/clips/<clip>.json` | per read | — |
| Live capture state | `DATA_DIR/live/<jid>.json` / `.state.json` | polled by recorder | — |

All single-file writes use **temp file + `replace`** (`_save`, `_write`, `_lib_write`, `_put_in_place`),
which is atomic on one filesystem and protects against partial writes.

### Data consistency and concurrency

- **Single process assumption.** `posting._posts` is loaded once at import and rewritten wholesale.
  A second app process (another container, a second `python -m studio.server`, a test server pointed at
  the same data folder) would clobber the other's posts on every save. Nothing in the code enforces or
  checks a single-instance lock.
- **Interim fix (P1.3, before any SQL migration).** `DATA_DIR/posts.lock` created with
  `O_CREAT|O_EXCL` holding `{pid, host, nonce, started_at}`. `posting.start()` acquires it; every
  `_save()` re-reads the lock and refuses to write if its nonce no longer matches. A live PID on the
  same host blocks a second process; a dead/old lock is taken over. A refused process serves reads but
  runs no posting loop. `PEAKCUT_POST_LOCK=0` restores the old behaviour and is documented as unsafe.
  `tests/test_posts_single_instance.py` starts **two real subprocesses** on the same data folder and
  asserts the second is refused while the first file stays valid; it also covers stale takeover and
  nonce mismatch.
- **Cross-file atomicity absent.** A post enqueue writes `posts.json` and then mirrors state into
  `job.json` (`posting._mirror`). A crash between the two leaves the queue and the clip card
  disagreeing until the next mirror.
- **In-memory caches can go stale across processes** — `creators._lib_mem`, `accounts._settings_mem`,
  `auth._sess` are per-process.
- **User isolation** is path-based and sound: `config.user_dir(uid)` validates
  `[A-Za-z0-9_]{6,40}` before touching the filesystem (`config.py:user_dir`), and `ctx.uid()` is the
  only source of identity. `tests/test_permissions.py` (59 checks) proves cross-user 404s.
- **Deletion**: `account.delete` (via `account.py`) removes the user's folder and SQL rows. Because FK
  cascades are off on SQLite (F1), completeness depends on that explicit code path.

### Duplicate records

- Posts: `posting.enqueue` dedupes `(job, clip, account)` while the post is open or posted.
- Campaigns: deduped by uuid (`campaigns.parse`) and by `id` (`whop.list_campaigns`,
  `creators.lib_add` by `key`).
- Jobs: each job id is a timestamp + 10 hex chars; no dedupe on the same source URL, so the same video
  can be processed twice deliberately (there is a `force` resume path, not a duplicate guard).

---

## 3. Operational data integrity

| Aspect | State |
|---|---|
| Job recovery | Good: `jobs.load_all` + `_pick_up_after_restart`, `posting.start` fails half-done uploads with a clear message |
| Live recovery | Good: recorder state files, `live.recover`, tests `test_recorder_restart/resume` |
| Earnings integrity | **Poor**: see `CAMPAIGN_DISCOVERY_AUDIT.md` C2 — no ledger, no confirmed-payment records |
| Analytics | Per-post `views` in `posts.json`, 14-day window, YouTube/Instagram only |
| Audit trail | Creators have `log.jsonl`; admins have `admin_log`; posts/clips have no immutable event log |
| Earnings | **No ledger at all in production.** Phase 1 adds an append-only `users/<uid>/earnings.json` through `studio/earnings.py` with states `estimated`/`confirmed`/`paid`, attribution to a campaign, and mandatory evidence for the last two. This file is the prototype for `earnings_records` below |
| Referential integrity | None across files (delete a clip → posts referencing it are detected lazily at send time) |

---

## 4. Proposed future relational schema (proposal only — do not migrate yet)

Design goals: keep `users/sessions/usage` as-is, move operational data into SQL **additively**, keep
JSON as a compatibility mirror during migration, and make every agent action auditable.

```text
campaign_sources(id, name, kind, base_url, enabled, created_at)
  -- kind: api | scrape | manual

campaigns(
  id, source_id, external_id, title, brand, category, url,
  payout_model, cpm, budget_total, budget_spent, budget_left, currency,
  status, starts_at, ends_at, is_verified, verified_by, fetched_at,
  raw_json, UNIQUE(source_id, external_id))

campaign_evaluations(
  id, campaign_id, evaluated_at, agent_run_id, score, expected_cpm,
  budget_headroom, competition, requirements_met, risk_flags, rationale)

creators(id, user_id, name, channels_json, lang, style, layout,
  rate_per_1k, post_gap_min, daily_cap, privacy, created_at)

source_videos(id, user_id, creator_id, kind, source_url, local_path,
  duration_s, width, height, bytes, sha256, created_at)

processing_jobs(id, user_id, source_video_id, creator_id, campaign_id,
  status, stage, progress, options_json, error, started_at, finished_at)

clips(id, job_id, start_s, end_s, score, hook, status, file_path,
  version, quality_json, created_at)

quality_checks(id, clip_id, check, passed, detail, checked_at)

connected_accounts(id, user_id, platform, remote_user_id, display_name,
  token_secret_ref, token_expires_at, scopes, status, added_at)

publications(id, clip_id, account_id, creator_id, campaign_id, status,
  due_at, posted_at, remote_id, url, error, tries, views, views_at)

analytics_snapshots(id, publication_id, taken_at, views, likes, comments,
  shares, platform_raw_json)

earnings_records(id, campaign_id, publication_id, amount, currency,
  basis, state, confirmed_at, source_document)   -- state: estimated | confirmed | paid

agent_runs(id, agent, workflow, user_id, status, input_json, output_json,
  started_at, finished_at, cost_tokens, error)

workflow_checkpoints(thread_id, checkpoint_id, parent_id, state_json,
  created_at)                                    -- LangGraph checkpointer tables

approval_requests(id, workflow_id, kind, subject_type, subject_id,
  requested_at, decided_at, decision, decided_by, reason)

audit_events(id, at, actor_type, actor_id, action, subject_type,
  subject_id, detail_json, ip)

external_storage_objects(id, provider, object_id, parent_id, name,
  mime, bytes, sha256, local_cache_path, created_at, last_seen_at)
```

Notes:
- `earnings_records.state` is the single most important addition: it separates *estimated* from
  *confirmed* from *paid*, which the current UI conflates.
- `campaigns.fetched_at` + `is_verified` + `verified_by` fix the provenance gap.
- `external_storage_objects` is the anchor for Google Drive file IDs (see `GOOGLE_DRIVE_INTEGRATION_REPORT.md`).
- Checkpoint tables should be LangGraph's own `PostgresSaver` schema, not a hand-rolled one.

## 5. Migration strategy (summary; full plan in the roadmap)

1. Add tables, leave existing ones untouched (`create_all` is enough for new tables).
2. Backfill from JSON **read-only**, with a dry-run report of counts and mismatches, into
   `creators`, `processing_jobs`, `clips`, `publications`, `connected_accounts`,
   `external_storage_objects`.
3. Dual-write behind a settings flag; keep JSON as the source of truth until counts match on three
   consecutive runs.
4. Switch reads table by table; delete nothing.
5. Only then consider `PRAGMA foreign_keys=ON` (after cleaning orphans) and an Alembic baseline.

Rollback: the JSON files remain authoritative and untouched during steps 1–3; flipping the flag back
restores the old behaviour immediately.
