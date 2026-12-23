# Production multi-platform bulk accounts: implementation report

Date: 2026-12-23

This report lists what changed, the checks run, known limits and the manual steps still needed. The plan and
migration notes are in `docs/implementation/PRODUCTION_MULTI_PLATFORM_PLAN.md`.

## Changed files

| File | Change |
|---|---|
| `studio/safety.py` | Added `private_only` and `approved_accounts_only` publish modes, `policy_for_account`, mode notes and updated startup warning text. Unknown modes still mean `blocked`. |
| `studio/accounts.py` | Added `approved_for_live` account flag, `set_approved`, bulk actions `approve_live` / `unapprove_live`, safe account field, reconnect keeps the flag. |
| `studio/posting.py` | Emergency stop (`stop_all`, `resume_all`, `stop_status`, `data/publish_stop.json`), queue refusal while stopped, held posts with `EMERGENCY_STOP`, policy check before upload, privacy override and optional per-post `visibility`. |
| `studio/adapters.py` | New: provider adapter contract for YouTube, Instagram, TikTok; Twitch scaffold (official OAuth + Helix channel metadata, no upload); capability registry; error normalization. |
| `studio/publish_plans.py` | New: validated publish plans, skipped targets with reasons, owner approval through existing approvals, independent per-target queue posts, per-target status with partial success, retry one job. |
| `studio/db.py` | New tables `publish_plans` and `publish_jobs`. |
| `studio/migrations.py` | New additive migration `0007_publish_plans` with a down step. |
| `studio/agenttools.py` | New tools: `list_connected_accounts`, `get_account_health`, `select_accounts`, `create_publish_plan`, `validate_publish_plan`, `request_publish_approval`, `execute_publish_plan`, `pause_account`, `resume_account`, `retry_publish_job`, `get_publish_status`, `stop_all_publishing`. |
| `studio/server.py` | New routes: `PUT /api/accounts/{id}/approved`, `GET /api/platform-capabilities`, `GET/POST /api/publishing/stop`, `POST /api/publishing/resume`, `GET/POST /api/publish-plans`, `GET /api/publish-plans/{id}`, `POST /api/publish-plans/{id}/validate|request-approval|execute|retry`. Status now reports emergency stop state. |
| `web/index.html` | Connected apps: capability badges, approved-for-live badge and toggle, publishing control box with Stop all publishing / Resume publishing. |
| `.env.example` | Documented the two new publish modes and the Twitch client key/secret and redirect URI. |
| `tests/test_production_accounts.py` | New focused suite. |
| `tests/run.py` | Added the new suite. |
| `tests/test_phase1.py` | Migration expectations updated from six to seven migrations (new additive 0007). |
| `docs/implementation/PRODUCTION_MULTI_PLATFORM_PLAN.md` | New: baseline, gap list, design decisions, migration note, manual steps. |
| `docs/implementation/PRODUCTION_MULTI_PLATFORM_REPORT.md` | This report. |

## Tests

Focused checks run and passed:

- `python -m py_compile` on every changed Python file: passed.
- `tests/test_production_accounts.py`: ALL PASSED (51 checks).
- `tests/test_bulk_connect.py`: 77 checks, ALL PASSED.
- `tests/test_phase1.py`, `tests/test_production_hardening.py`, `tests/test_publishing.py`,
  `tests/test_multi_account.py`, `tests/test_autonomy.py`, `tests/test_agent_tools.py`,
  `tests/test_token_crypto.py`, `tests/test_connect.py`: all passed.
- Full suite `python tests/run.py`: 103 suites, 2963 checks passed, 101 unittest cases, 0 failures, 0 errors,
  0 skipped, exit 0 ("All tests passed.").

## Known limits and decisions

- Workspace = owner user id. Accounts and connect links stay in the existing encrypted per-user JSON files; they
  were not rewritten into database tables. The prompt allowed adapting names to the existing model and said not
  to rewrite working modules.
- No Temporal, Celery/Redis or S3 layer was added. The existing queue and storage meet the current single-server
  scale; adding a service only for branding was explicitly discouraged.
- No Postiz source code was used (AGPL-3.0). Adapter design is independent.
- Twitch is a scaffold only: OAuth and channel metadata calls exist; it is not a publishing destination and its
  identity is not saved as a PeakCut account yet. `arbitrary_video_upload` is false.
- Capability registry flags mean "implemented and covered by mock tests"; `live_verified` is false for every
  platform until the owner runs real smoke tests.
- Agent tools never return tokens or secrets. Approving a plan or account remains owner-only on the dashboard.
- The new capability badges, approved toggle and publishing stop box in the dashboard were not viewed in a
  browser in this change.

## Manual verification steps still needed

1. Add Google, Meta and TikTok app keys and keep `PEAKCUT_PUBLISH_MODE=blocked` or `private_only`.
2. Connect real test accounts through one bulk link in two browser profiles. Confirm reconnect keeps settings and
   does not use a slot.
3. Run one private upload per platform under `private_only` with test accounts only.
4. For Twitch: set `PEAKCUT_TWITCH_CLIENT_ID` and `PEAKCUT_TWITCH_CLIENT_SECRET`, register
   `https://YOUR-DOMAIN/oauth/twitch/callback`, and check OAuth + channel lookup live.
5. Mark only the intended test accounts approved for live before using `approved_accounts_only`.
6. Review `DEPLOY.md` for backup, restore, TLS, reverse proxy and monitoring before production.
