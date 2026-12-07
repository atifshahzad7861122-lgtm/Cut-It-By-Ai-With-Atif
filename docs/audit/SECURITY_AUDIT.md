# Security Audit

Phase I deliverable. Audited commit `7367508`. Read-only review: no exploit was attempted against any
system, no secret value is reproduced here, and no live account was touched.

---

## 1. Summary

Security is **substantially better than typical for a project of this size**. There is a real request
gate, scrypt password hashing, timing-safe comparisons, CSRF protection, CSP, upload caps, SSRF
allow-lists and HMAC-signed media links. The remaining problems are structural rather than sloppy:
plaintext OAuth tokens on disk, an unenforced foreign-key layer, a permissive default mode (no sign-in),
and local-machine assumptions that would become dangerous if the app were exposed beyond a LAN.

| Area | Verdict |
|---|---|
| Secret management | **Good** — env or `*_FILE`, nothing secret committed |
| Password storage | **Good** — scrypt n=2^15, r=8, p=1, 16-byte salt, constant-time verify, dummy hash for unknown emails |
| Sessions | **Good** — random 32-byte token, only sha256 stored, HttpOnly, SameSite=Lax, Secure when HTTPS |
| Authorization | **Good** — every user object is looked up inside `ctx.uid()`; cross-user access returns 404 (59 permission checks pass) |
| CSRF | **Good with a caveat** — `Sec-Fetch-Site`/`Origin` check on every unsafe method; a request with neither header is allowed when `must_say=False` |
| Command injection | **None found** — 46 `subprocess` calls, all list-form, **no `shell=True`, no `os.system`, no `eval`/`exec`** |
| Path traversal | **Good** — media names regex `[\\w\\-]+\\.(mp4|jpg)`, user ids regex `[A-Za-z0-9_]{6,40}`, jobs looked up by id |
| SSRF | **Good** — outbound fetch restricted to YouTube/Twitch/Kick (`site_allowed`), image proxy allow-lists hosts (`IMG_HOSTS`) |
| XSS | **Good** — CSP set in the Gate; SPA escapes with `esc()`; server escapes prompt input via `brain._safe` |
| Rate limiting | **Partial** — 34 throttle points in `server.py` plus auth throttles; not global, in-memory |
| Token at rest | **Weak** — OAuth refresh tokens in plaintext JSON |
| Logging of secrets | **None found** — no `print` of tokens/keys/passwords |

---

## 1.1 Mandatory security prerequisites (Revision 2)

The owner accepted the findings and made these **blocking prerequisites**: token encryption and agent
credential isolation (S-1, S-2) must exist before any agent work, and the four supporting items
(S-3…S-6) must land in Phase 1. LangGraph, Hermes, autonomous publishing and migrations cannot be
considered until they are in place.

| # | Prerequisite | Phase 1 package | Acceptance |
|---|---|---|---|
| S-1 | **OAuth tokens encrypted at rest** with Fernet (`cryptography`); Windows key protected by DPAPI; Linux/Docker key from env or mounted secret; no plaintext fallback; backed-up atomic migration | P1.4 | `accounts.json` contains no plaintext token; wrong/missing key never decrypts to plaintext; `tests/test_token_crypto.py` passes; design in `ENCRYPTION_DESIGN_P1_4.md` |
| S-2 | **Agent credential isolation**: no agent may read `accounts.json`, raw refresh tokens, or the owner's browser session | P1.4 | `PEAKCUT_AGENT_ACCESS=0` by default; agent headers rejected; no route returns token fields; metadata-only `list_accounts()` verified by test |
| S-3 | SQLite FK enforcement + orphan audit | P1.5 | `PRAGMA foreign_keys == 1`; cascade test passes; no pragma on PostgreSQL |
| S-4 | Safe multi-process publish queue | P1.3 | second process refused; multi-process test passes |
| S-5 | Dynamic disk budget (≥15 GB free) | P1.6 | no path allows usage above `free − 15 GB` |
| S-6 | Windows time robustness (`tzdata`) | P1.7 | quota recovery never crashes without a tz database |

The existing good properties stay: scrypt hashing, HttpOnly/SameSite cookies, per-user path isolation,
CSRF check, CSP, SSRF allow-lists, signed media links, no `shell=True`.

**Explicitly forbidden for any future agent:** reading `users/<uid>/accounts/accounts.json`, holding a
refresh token, or reusing the owner's session cookie. A future agent must receive a scoped service
token (Phase 3) and metadata-only account views.

---

## 2. Detailed findings

### S1 (High → **mandatory prerequisite**) — OAuth tokens stored unencrypted in JSON

`users/<uid>/accounts/accounts.json` holds YouTube `refresh_token`, Instagram long-lived `token` and
TikTok refresh tokens. `_write` attempts `chmod(0o600)`, which **does nothing on Windows**, so any
process running as the same user can read them. `DATA_DIR/apps.json` holds the server's app secrets the
same way.
**Phase 1 fix (P1.4) — technology approved:** encrypt `refresh_token`, `access_token` and `token` with
**Fernet** (`cryptography`). Key resolution order: `PEAKCUT_TOKEN_KEY` → `PEAKCUT_TOKEN_KEY_FILE` →
Windows **DPAPI** blob under `%LOCALAPPDATA%\CutItByAiWithAtif\keys\` (never inside `DATA_DIR`, never
beside `accounts.json`). Hard rules: **no plaintext fallback** (ciphertext that fails to decrypt raises,
it is never returned as a token); **no silent key generation** when encrypted tokens already exist;
backup before migration; atomic `os.replace` writes; original preserved on failure; secrets never in
logs, exceptions or API responses. Full architecture and key-recovery procedure:
`ENCRYPTION_DESIGN_P1_4.md`. Rotation guidance remains: if a data folder was ever copied or shared,
rotate the platform tokens.

### S2 (High) — SQLite foreign keys are not enabled

`PROJECT.md` claims `PRAGMA foreign_keys = ON` is implemented; **`grep -rn foreign_keys` finds nothing**.
On SQLite, cascades are inert, so user deletion depends entirely on explicit application code. This is a
data-integrity issue that can become a *privacy* issue (orphaned notices/sessions/email tokens).
**Recommendation:** enable the pragma in the connect listener, clean orphans first, then verify with a
test that deletes a user and counts rows.

### S3 (Medium) — CSRF check accepts requests with no `Origin` and no `Sec-Fetch-Site`

`server._from_here` returns `not must_say` when `Origin` is absent. For normal API routes
(`must_say=False`), a client that sends neither header passes. Modern browsers send `Origin` on
cross-site POSTs, and `Sec-Fetch-Site` cannot be forged by a page, so the residual risk is mainly
older/embedded browsers.
**Recommendation:** require one of the two headers for cookie-authenticated unsafe methods, or add a
per-session CSRF token for state-changing calls.

### S4 (Medium) — "No sign-in" default is a deliberate but sharp edge

With `PEAKCUT_ACCOUNTS=0` (the default) every request is the owner and the app warns at start that
"anyone who can reach this address can use … its AI key" (`server.py:2918`). A DNS-rebinding guard
(`_own_address`) and a bound loopback host mitigate LAN exposure, but a reverse proxy that forwards a
public hostname would make the app open.
**Recommendation for the agentic phase:** set `PEAKCUT_ACCOUNTS=1` on any host reachable by an agent or
another machine; keep the owner-only mode for `127.0.0.1` only.

### S5 (Medium) — In-memory OAuth state and rate-limit stores

`accounts._states`, `auth._states`, `auth._attempts` are process-local. Restart = lost state; two
workers = broken connect and ineffective throttling. Not exploitable today (single process), but a
constraint on any scaling plan.

### S6 (Medium) — Upload validation depends on FFprobe, not on content-type

`POST /api/upload` accepts a file, then `media.probe` rejects non-video, audio-less and >4K files. Size
is capped by `PEAKCUT_MAX_UPLOAD_MB` and chunked parts by `PEAKCUT_UPLOAD_PART_MB`; the Gate also
enforces a streaming byte counter. No extension allow-list and no malware scan. Acceptable for personal
use; for anything multi-user, add MIME sniffing + a quarantine folder.

### S7 (Medium) — Local filesystem paths leak in error messages

FFprobe stderr is surfaced through `RuntimeError` (e.g. `…ffprobe failed: <path>: No such file`), and
`safe.friendly` is applied at job level. This is convenient for a personal tool but reveals absolute
paths to any authenticated caller.

### S8 (Low) — Webhook surface

`/webhooks/meta/` is in the public `OPEN` list. It is protected by Meta's `signed_request` HMAC
(`accounts.meta_user`), verified with the app secret and constant-time comparison — good. There is no
replay window check (Meta signs `issued_at`, which is not inspected).
**Recommendation:** reject signed requests older than a few minutes.

### S9 (Low) — Signed media links

`/pub/<payload>.<hmac>.mp4` encodes `[uid, job_id, file_name, expiry]`, signed with a 32-byte key in
`DATA_DIR/link.key`, valid 1 hour, filename regex-restricted, and `hmac.compare_digest` is used. Solid.
The payload is base64, not encrypted, so a link reveals the job id — acceptable.

### S10 (Low) — No security headers on static HTML pages served through CDN?

The Gate adds CSP/HSTS/nosniff/XFO on responses it sends, including pages. Confirmed in `send_with_headers`.

---

## 3. Secret handling — what was checked

- `.env` and `.env.*` are git-ignored (`.gitignore`), with `!.env.example` explicitly allowed.
- `secrets/`, `*.pem`, `*.key`, `*service-account*.json`, `*client_secret*.json` are ignored.
- A scan for `AIza…`, `sk-…`, `ghp_…` and `BEGIN PRIVATE KEY` across tracked `.py/.html/.md/.json/.yml`
  returned **no matches**.
- `.env.example` contains only placeholders; no live values.
- `config._secret(var, var_file)` supports file-based secrets for containers (`/secrets:ro` mount in
  `docker-compose.yml`).

No exposed secret was found, so no rotation is required on this basis.

---

## 4. Threat notes for the agentic phase

1. **Agents must not inherit the owner's session.** A local agent calling `http://127.0.0.1:8765`
   would be treated as the owner when `ACCOUNTS=0`. Issue dedicated scoped service tokens per agent
   tool instead.
2. **Tool-call argument validation** is the new injection surface: campaign text and transcripts are
   untrusted and will become agent inputs. Keep the existing `brain._safe` habit for prompts, and
   validate every tool argument server-side (the server already does this for channels, colours,
   template ids, campaign keys).
3. **Approval records must be append-only** (the proposed `audit_events` / `approval_requests` tables),
   because "fully autonomous mode" means the only control is a trustworthy log.
4. **Publishing tools need a hard kill-switch** independent of the agent (the existing
   `settings.paused` flag is a good foundation).
5. **Do not let an agent read `accounts.json` directly**; expose a tool that returns non-secret account
   metadata, as `accounts.list_accounts` already does.

---

## 5. Checks executed

- `tests/test_permissions.py` — 59 checks passed (cross-user isolation, admin boundaries, role escalation, origin checks).
- `tests/test_hardening.py` — 21 checks passed (visitor address, emails, Google sign-in, prompts).
- `tests/test_abuse.py` — 44 checks passed (abuse and limits).
- `tests/test_limits.py` — 9 checks passed.
- Static greps for `shell=True`, `os.system`, `eval`, `exec`, secret patterns, and `print` of secrets.

Not performed: penetration testing, dependency CVE scan (`pip-audit` not run), TLS configuration review,
Docker image scan.
