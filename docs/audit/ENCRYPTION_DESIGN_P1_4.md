# P1.4 — OAuth Token Encryption: Architecture and Key Recovery

Status: **implemented in Phase 1 (P1.4)** on `feat/phase1-correctness`, and run by the gate. The owner
approved Fernet (`cryptography`) as the technology. Results per test group are in §11; the Linux-only paths
that were not run stay marked BLOCKED there.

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
3. Copy accounts.json → accounts.json.bak-<utcstamp>.enc, **encrypted with the same key first** (the backup never
   contains readable tokens); fsync.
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

## 8. Required tests (implemented and run — see §11 for results)

| # | Test | File | Platform |
|---|---|---|---|
| 1 | Fernet round-trip for each secret field | `tests/test_token_crypto.py` | all |
| 2 | Wrong key rejected (kid mismatch), file untouched | same | all |
| 3 | Missing key with ciphertext → hard error, no generation | same | all |
| 4 | Key loss → account `needs_reconnect`, app keeps running | same | all |
| 5 | DPAPI protect/unprotect and recovery | same | Windows only — **PASS on Windows** (§11) |
| 6 | External secret via env and via file | same | **PASS** for the env and file paths on Windows (§11); the Linux-only no-DPAPI path is **BLOCKED** (not run here) |
| 7 | Legacy plaintext migrates; backup exists; no plaintext remains | same | all |
| 8 | Migration interrupted before replace → original intact | same | all |
| 9 | Leftover temp file ignored; atomic replace recovery | same | all |
| 10 | No token in API responses or logs (`/api/accounts`, `/api/status`, captured logs) | same + `tests/test_permissions.py` | all |

DPAPI and Linux-secret results may only be reported as **PASS** when they actually ran on that platform.
Until then they are **BLOCKED**.

---

## 9. Questions resolved by the owner (Revision 4, final)

All five were decided by the owner and are implemented:

1. **`apps.json` secrets — yes.** Google, Instagram and TikTok client secrets use the same key and format;
   public client IDs stay readable. Notification credentials in `settings.json` are encrypted too.
2. **Linux fresh install — refuse.** No auto-generation outside Windows; `PEAKCUT_TOKEN_KEY` or
   `PEAKCUT_TOKEN_KEY_FILE` must supply the key before tokens can be saved.
3. **Key rotation — out of scope**, as proposed. The `kid` makes a future re-encrypt routine possible.
4. **Backup retention — keep the encrypted backup** until the operator deletes it; no automatic pruning.
5. **DPAPI scope — current user**, as proposed.

---

## 11. Implementation status (Phase 1, Revision 4)

Implemented in `studio/crypto.py` (key resolution, DPAPI, Fernet, encrypted backups) and `studio/accounts.py`
(sealing, migration for accounts, apps and notification settings), wired at server start in
`studio/server.py`. Tokens are stored as `fernet:v1:<kid>:<token>`; the key is never written beside the data
on Linux and never in plain text on Windows.

| Test group | File | Result |
|---|---|---|
| Format, round-trip, wrong key, missing key, no quiet generation | `tests/test_token_crypto.py` | PASS (34 checks) |
| Windows DPAPI protect/unprotect | `tests/test_token_crypto.py` | **PASS on Windows** |
| External secret (env and mounted file) | `tests/test_token_crypto.py` | PASS (env and file paths exercised on Windows; the Linux-only DPAPI absence path is **BLOCKED** here) |
| Legacy plaintext migration, encrypted backup, restore, interrupted migration, temp leftovers | `tests/test_token_crypto.py` | PASS |
| App secret at rest, setup panel never shows it | `tests/test_token_crypto.py` | PASS |
| No token/ciphertext in `/api/accounts`, agent headers refused | `tests/test_permissions.py`, `tests/test_connect.py` | PASS |

**Key backup/recovery** is unchanged and documented in §7. A lost key means reconnecting accounts; clips and
videos are untouched. **Rollback:** stop the app, restore the newest `accounts.json.bak-*.enc` with
`crypto.restore_backup()`, remove the key blob/secret, and revert the P1.4 commit.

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
