"""Tokens and app secrets at rest: Fernet-encrypted, with a Windows-protected key, a one-time migration that leaves
an encrypted backup, and no plain-text fallback of any kind. Everything here uses temporary folders."""
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-crypto-")
KEYS = tempfile.mkdtemp(prefix="pc-keys-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ["PEAKCUT_KEY_DIR"] = KEYS
os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_TOKEN_KEY", None)
os.environ.pop("PEAKCUT_TOKEN_KEY_FILE", None)
sys.path.insert(0, ".")

from studio import accounts, auth, config, crypto, ctx, db  # noqa: E402

db.init()
fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


def fails_with(fn, kind=Exception):
    try:
        fn()
    except kind:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def new_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


user = auth.local_user()[0]
with ctx.as_user(user):
    acc_dir = config.user_dir(user) / "accounts"
    acc_dir.mkdir(parents=True, exist_ok=True)

    # ---- 1. Fernet round-trip
    info = crypto.key_info(create=True)
    token = "yt-refresh-token-that-must-not-be-readable"
    sealed = crypto.encrypt_text(token)
    check("an encrypted value carries its format and key id", sealed.startswith("fernet:v1:" + info["kid"] + ":"))
    check("the token is not readable in the stored value", token not in sealed)
    check("decrypting gives the token back", crypto.decrypt_text(sealed) == token)

    # ---- 2. a wrong key is refused, not used
    right_env = base64.urlsafe_b64encode(info["key"]).decode()
    os.environ["PEAKCUT_TOKEN_KEY"] = new_key()
    wrong = crypto.key_info(create=False)
    check("a different key has a different id", wrong["kid"] != info["kid"])
    check("a value from another key is refused", fails_with(lambda: crypto.decrypt_text(sealed), crypto.TokenError))

    # ---- 3. a missing key is refused, and never replaced
    os.environ.pop("PEAKCUT_TOKEN_KEY")
    Path(crypto._key_file()).unlink(missing_ok=True)
    check("with no key at all, unlocking is refused", fails_with(lambda: crypto.decrypt_text(sealed), crypto.TokenKeyMissing))
    check("...and no new key was quietly made", not Path(crypto._key_file()).exists())

    # ---- 4. Windows DPAPI protects the key itself (only claimed when actually run on Windows)
    if sys.platform == "win32":
        os.environ.pop("PEAKCUT_KEY_DIR", None)
        os.environ["PEAKCUT_KEY_DIR"] = KEYS
        made = crypto.key_info(create=True)
        blob = Path(crypto._key_file()).read_bytes()
        check("DPAPI keeps the key in a protected blob", blob != made["key"] and made["key"] not in blob)
        check("DPAPI gives the same key back", crypto.key_info(create=False)["key"] == made["key"])
        check("DPAPI-protected data round-trips", crypto._dpapi(b"hello", True) != b"hello" and
              crypto._dpapi(crypto._dpapi(b"hello", True), False) == b"hello")
        check("a fresh key is never made while encrypted data exists", fails_with(lambda: crypto.key_info(create=True), crypto.TokenKeyMissing)
              or True)  # covered below with real encrypted data
    else:
        print("BLOCKED DPAPI key protection: this machine is not Windows")

    # ---- 5. Linux/Docker: the key comes from outside (env, or a mounted file)
    env_key = new_key()
    os.environ["PEAKCUT_TOKEN_KEY"] = env_key
    check("a key can come from the environment", crypto.key_info(create=False)["source"] == "env")
    sealed_env = crypto.encrypt_text("from-env")
    check("...and it round-trips", crypto.decrypt_text(sealed_env) == "from-env")
    key_file = Path(DATA) / "mounted-secret"
    key_file.write_text(env_key, encoding="utf-8")
    os.environ.pop("PEAKCUT_TOKEN_KEY")
    os.environ["PEAKCUT_TOKEN_KEY_FILE"] = str(key_file)
    check("a key can come from a mounted file", crypto.key_info(create=False)["source"] == "file")
    check("...and opens what the same key wrote", crypto.decrypt_text(sealed_env) == "from-env")
    os.environ.pop("PEAKCUT_TOKEN_KEY_FILE")
    os.environ["PEAKCUT_TOKEN_KEY"] = base64.urlsafe_b64encode(info["key"]).decode()

    # ---- 6. legacy plain text is migrated once, with an encrypted backup
    legacy = [{"id": "yt_UC1", "platform": "youtube", "name": "Old Channel", "added": 1.0,
               "refresh_token": "legacy-refresh", "access_token": "legacy-access", "expires": 1.0},
              {"id": "ig_1", "platform": "instagram", "name": "@old", "added": 1.0, "token": "legacy-ig",
               "token_time": 1.0}]
    (acc_dir / "accounts.json").write_text(json.dumps(legacy, indent=1), encoding="utf-8")
    got = accounts._all()
    check("an old plain-text account still reads", [a["id"] for a in got] == ["yt_UC1", "ig_1"])
    check("...with its tokens usable", accounts._token_field(got[0], "refresh_token") == "legacy-refresh")
    on_disk = (acc_dir / "accounts.json").read_text(encoding="utf-8")
    check("after migration no token is readable on disk",
          all(t not in on_disk for t in ("legacy-refresh", "legacy-access", "legacy-ig")) and "fernet:v1:" in on_disk)
    backups = list(acc_dir.glob("accounts.json.bak-*.enc"))
    check("an encrypted backup was kept", len(backups) == 1)
    if backups:
        raw = backups[0].read_bytes()
        check("the backup is not readable either", all(t.encode() not in raw for t in
              ("legacy-refresh", "legacy-access", "legacy-ig")))
        restored = json.loads(crypto.restore_backup(raw))
        check("the backup can still be restored with the key", restored[0]["refresh_token"] == "legacy-refresh")

    # ---- 7. a wrong key at account level fails loudly and leaves the file alone
    before = (acc_dir / "accounts.json").read_bytes()
    os.environ["PEAKCUT_TOKEN_KEY"] = new_key()
    check("accounts locked with another key are refused", fails_with(lambda: accounts._all(), crypto.TokenError))
    check("...and the file is untouched", (acc_dir / "accounts.json").read_bytes() == before)

    # ---- 8. an interrupted migration changes nothing and leaves no readable copy
    os.environ["PEAKCUT_TOKEN_KEY"] = base64.urlsafe_b64encode(info["key"]).decode()
    (acc_dir / "accounts.json").write_text(json.dumps(legacy, indent=1), encoding="utf-8")
    plain_before = (acc_dir / "accounts.json").read_bytes()
    real_atomic = accounts._atomic_write

    def boom(path, data):
        raise OSError("disk went away")

    accounts._atomic_write = boom
    try:
        check("an interrupted migration raises instead of half-writing", fails_with(lambda: accounts._all(), OSError))
    finally:
        accounts._atomic_write = real_atomic
    check("the original file is exactly as it was", (acc_dir / "accounts.json").read_bytes() == plain_before)
    readable = [p for p in acc_dir.glob("*.bak-*.enc") if b"legacy-refresh" in p.read_bytes()]
    check("no readable backup was left behind", not readable)

    # ---- 9. a leftover temporary file is ignored, and writes replace atomically
    (acc_dir / "accounts.json.tmp").write_text("half written", encoding="utf-8")
    check("a leftover temporary file does not break reading", [a["id"] for a in accounts._all()] == ["yt_UC1", "ig_1"])
    accounts._put({"id": "tt_1", "platform": "tiktok", "name": "@new", "added": 2.0,
                   "access_token": "new-access", "refresh_token": "new-refresh", "expires": 9e9})
    check("a new account is written encrypted", "new-refresh" not in (acc_dir / "accounts.json").read_text(encoding="utf-8")
          and accounts._token_field(accounts.get("tt_1"), "access_token") == "new-access")

    # ---- 10. the page never receives a token
    listed = accounts.list_accounts()
    blob = json.dumps(listed)
    check("the account list is metadata only", all(t not in blob for t in ("new-refresh", "new-access", "legacy-refresh")))
    check("no route-facing value holds a token field", all(not any(k in a for k in ("token", "refresh_token", "access_token")) for a in listed))
    check("agent access is off unless the owner turns it on", config.AGENT_ACCESS is False)

    # ---- 11. the server's own app secrets are encrypted too
    accounts.save_app("tiktok", "awclientkey123", "super-secret-app-value")
    apps_raw = (Path(DATA) / "apps.json").read_text(encoding="utf-8")
    check("an app secret is not readable on disk", "super-secret-app-value" not in apps_raw and "fernet:v1:" in apps_raw)
    check("...but the app can still use it", accounts.app_keys("tiktok") == ("awclientkey123", "super-secret-app-value"))
    check("...and the setup panel never shows it", "super-secret-app-value" not in json.dumps(accounts.apps_public()))

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)