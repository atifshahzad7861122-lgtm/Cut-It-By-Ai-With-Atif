# P1.4 — OAuth Token Encryption: Architecture and Key Recovery

Status: **design only, not implemented.** The owner approved Fernet (`cryptography`) as the technology.
That approval does not authorise implementation. Nothing in this document has been executed.

Scope: `studio/accounts.py` token storage, the key hierarchy, migration of existing plaintext,
failure semantics, and the rules that keep agents away from credentials.

---

## 1. Threat model and security objectives

| # | Requirement (owner) | Design response |
|---|---|---|
| R1 | Never store an unprotected master key beside `accounts.json` | Key is DPAPI-wrapped in `%LOCALAPPDATA%` on Windows, or supplied by env/mounted secret on Linux. Never in `DATA_DIR` |
| R2 | Never silently generate a replacement key when encrypted tokens exist | Key resolution checks for existing ciphertext first; if ciphertext exists and no key resolves → hard error, no generation |
| R3 | Never fall back to plaintext if decryption fails | A `fernet:v1:` value that cannot be decrypted raises `TokenCryptoError`; ciphertext is never returned as a token |
| R4 | Back up account data before migration | `accounts.json.bak-<utcstamp>` written and fsynced before the first encrypted replace |
| R5 | Atomic file writes | write `tmp` → `flush` → `os.fsync` → `os.replace` |
| R6 | Preserve original data if migration fails | Original file is never modified until a verified replacement is ready; on failure the backup is restored and the original is left intact |
| R7 | Document key backup and recovery | §7 below |
| R8 | Handle missing keys and corrupted ciphertext safely | Distinct error classes, no crash loop, account marked `needs_reconnect`, file untouched |
| R9 | Prevent secrets in logs/API/exceptions/debug output | Redacted exceptions, no ciphertext/key in messages, response tests |
| R10 | Restrict token access to authorised services | Only `accounts._token_field()` and the three upload paths touch secrets; APIs return metadata only; agent access denied by default |

Assets protected: YouTube `refresh_token`/`access_token`, Instagram `token`, TikTok refresh/access
tokens. `DATA_DIR/apps.json` (server client secrets) is a **separate, related exposure** — see §9.

---

## 2. Key hierarchy

```
Windows:
  %LOCALAPPDATA%\CutItByAiWithAtif\keys\token.key.dpapi   (DPAPI, current user, machine-bound)
        └─ CryptUnprotectData → 32-byte Fernet key (memory only)

Linux / Docker:
  PEAKCUT_TOKEN_KEY        (base64, 32 bytes, from env or Sites/Compose secret)
  PEAKCUT_TOKEN_KEY_FILE   (mounted secret file, 0600)
        └─ read once at start → 32-byte Fernet key (memory only)
```

Rules:

1. The raw key is **never** written to `DATA_DIR`, never to `accounts.json`, never to logs.
2. The Windows blob is protected with `CryptProtectData` (user scope, `CRYPTPROTECT_UI_FORBIDDEN`).
   Copying `DATA_DIR` to another machine does not move the key.
3. `PEAKCUT_KEY_DIR` may relocate the Windows key directory (for backup/restore), but the blob stays
   DPAPI-wrapped.
4. `kid = sha256(key)[:12]` is stored with each encrypted account so a wrong or rotated key is detected
   immediately and never silently "works" on some records.
5. Key rotation is **out of scope** for P1.4 (see §9).

---

## 3. Storage format

`users/<uid>/accounts/accounts.json` keeps its current list shape; no reader outside `accounts.py`
depends on the inner fields.

```json
[
  {
    "id": "yt_UC...",
    "platform": "youtube",
    "name": "Channel",
    "added": 1765000000.0,
    "_crypto": { "v": 1, "alg": "fernet", "kid": "ab12cd34ef56" },
    "refresh_token": "fernet:v1:gAAAAAB...",
    "access_token": "fernet:v1:gAAAAAB...",
    "expires": 1765003600.0
  }
]
```

- `fernet:v1:` prefix distinguishes ciphertext from legacy plaintext deterministically.
- `_crypto.kid` lets a wrong key fail fast with a clear message instead of producing garbage.
- Non-secret fields (`id`, `platform`, `name`, `expires`, `added`, `detail`) stay readable, so the UI
  and `list_accounts()` keep working without any key.

---

## 4. Read / write behaviour

### `_write(name, data)` (all account writes)
1. Resolve the key. If none and encrypted records exist → raise `TokenKeyMissing` (no fallback).
2. Encrypt each secret field; stamp `_crypto`.
3. Serialise to `name.tmp-<pid>`, `flush`, `os.fsync`, `os.replace`.
4. On any failure: remove the temp file, leave the previous file untouched, raise.

### `_read(name, default)`
1. Parse JSON.
2. For every value with `fernet:v1:`: resolve key; decrypt; on failure raise `TokenCryptoError`
   (never return the ciphertext, never return plaintext).
3. Values without the prefix are **legacy plaintext**: accepted only by the migration path (§5), not by
   normal reads after migration is complete.

### Access restriction
- `accounts._token_field(acc, name)` is the only decrypting accessor; used by `_yt_token`, `_ig_token`,
  `_tt_token`.
- `accounts.get()` / `list_accounts()` return metadata only (unchanged contract, now enforced by test).
- No API route serialises an account dict.
- `PEAKCUT_AGENT_ACCESS=0` by default: agent headers are rejected; no agent reads `accounts.json`,
  tokens, or the owner's session.

---

## 5. Migration of existing plaintext (one-time)

Triggered at server start (before `posting.start()`) and before the first account write.

```
1. If accounts.json has no plaintext secret fields → done.
2. Resolve key (Windows: DPAPI; Linux: env/file). If none:
     - Windows: create a new DPAPI blob ONLY if no ciphertext exists anywhere (fresh install).
     - Linux : refuse; log setup instructions; leave file untouched.
3. Copy accounts.json → accounts.json.bak-<utcstamp>; fsync.
4. Build the encrypted version in memory; verify every value round-trips.
5. Write tmp → fsync → os.replace.
6. Read the new file back and verify every secret decrypts and the kid matches.
7. Delete nothing: the backup stays until the operator removes it.
```

Failure handling at every step: temp removed, original (or backup) preserved, migration marked failed,
accounts reported as `needs_reconnect`, error surfaced without secrets. **No plaintext is used
operationally after a failed migration.**

Interrupted migration (crash or power loss): the original is still in place because `os.replace` is the
only mutation; a leftover `tmp-*` file is ignored and removed at next start.

---

## 6. Failure semantics

| Situation | Behaviour |
|---|---|
| Key present, ciphertext valid | Normal operation |
| Key missing, ciphertext present | `TokenKeyMissing`; no generation; accounts unusable until key restored; UI says "token key missing" |
| Wrong key / kid mismatch | `TokenKeyMismatch`; no decryption attempt beyond the check; file untouched |
| Corrupted ciphertext | `TokenCryptoError` naming platform + account id only; account marked `needs_reconnect`; uploads for that account fail with a reconnect message |
| Fresh install, no key, no ciphertext | Windows: generate DPAPI key. Linux: refuse writes until a key is supplied |
| Backup exists, key lost | Restore the DPAPI blob (same user/machine) or re-supply the env key; otherwise reconnect accounts |
| Migration failed | Original preserved; no plaintext fallback; explicit error |

All exception messages are built from allow-listed fields (platform, account id prefix). They never
include the token, the ciphertext, the key or a file path containing a secret.

---

## 7. Key backup and recovery (documented procedure)

**Windows**
- Back up `%LOCALAPPDATA%\CutItByAiWithAtif\keys\token.key.dpapi`.
- It can only be restored by the **same Windows user on the same machine** (DPAPI user scope). A copy on
  another machine/user cannot be unwrapped — document this plainly.
- Restore = put the blob back before starting the app. If it is lost, every connected account must be
  reconnected; clip and job data are unaffected.

**Linux / Docker**
- The key lives in the deployment secret (`PEAKCUT_TOKEN_KEY` / `PEAKCUT_TOKEN_KEY_FILE`). Back it up in
  the operator's secret store, never in the repo or the data volume.
- Restore = set the same secret before start. Losing it means reconnecting accounts.

**Both**
- `kid` in the file proves which key is expected, so "wrong key" is diagnosable without decrypting.
- No recovery mechanism bypasses encryption: there is no plaintext export, by design.

---

## 8. Required tests (planned; none executed yet)

| # | Test | File | Platform |
|---|---|---|---|
| 1 | Fernet round-trip for each secret field | `tests/test_token_crypto.py` | all |
| 2 | Wrong key rejected (kid mismatch), file untouched | same | all |
| 3 | Missing key with ciphertext → hard error, no generation | same | all |
| 4 | Key loss → account `needs_reconnect`, app keeps running | same | all |
| 5 | DPAPI protect/unprotect and recovery | same | **Windows only — BLOCKED until run** |
| 6 | External secret via env and via file | same | Linux/Docker preferred; **BLOCKED for the Linux path**, logic testable on Windows |
| 7 | Legacy plaintext migrates; backup exists; no plaintext remains | same | all |
| 8 | Migration interrupted before replace → original intact | same | all |
| 9 | Leftover temp file ignored; atomic replace recovery | same | all |
| 10 | No token in API responses or logs (`/api/accounts`, `/api/status`, captured logs) | same + `tests/test_permissions.py` | all |

DPAPI and Linux-secret results may only be reported as **PASS** when they actually ran on that platform.
Until then they are **BLOCKED**.

---

## 9. Unresolved questions (need owner decision)

1. **`apps.json` client secrets.** It stores Google/Instagram/TikTok app secrets in plaintext in
   `DATA_DIR`. P1.4 as scoped covers user tokens. Should the same key protect `apps.json` (and the
   `.env`-provided secrets remain as-is)? Recommended: yes, in P1.4b, because those secrets are as
   sensitive as refresh tokens.
2. **Linux fresh install.** Proposed: refuse to save tokens until a key is supplied (no auto-generation
   outside Windows). Confirm or allow explicit generation via `PEAKCUT_ALLOW_KEY_GENERATION=1`.
3. **Key rotation.** Out of scope; a future `kid`-aware re-encrypt routine would be required.
4. **Backup retention.** Proposed: keep `.bak-*` until the operator deletes it; no automatic pruning.
5. **DPAPI scope.** Proposed: current-user scope (simple, no admin). Machine scope would survive user
   changes but weaken isolation.

---

## 10. Package interface summary (for the roadmap)

| Item | Value |
|---|---|
| New dependency | `cryptography` (Fernet) — approved |
| Files touched | `studio/accounts.py`, `studio/config.py`, `studio/server.py` (startup + response assertions), `tests/test_token_crypto.py`, `tests/test_permissions.py` |
| New config | `PEAKCUT_TOKEN_KEY`, `PEAKCUT_TOKEN_KEY_FILE`, `PEAKCUT_KEY_DIR`, `PEAKCUT_AGENT_ACCESS` |
| New exceptions | `TokenKeyMissing`, `TokenKeyMismatch`, `TokenCryptoError` |
| Effort | ~3 working days |
| Rollback | stop the app, restore `accounts.json.bak-*`, remove the key blob/secret, revert the commit. Account data is never deleted |
