"""Each user's connected social accounts and personal settings (alerts, posting pause).

Stored under users/<user>/accounts. People connect YouTube, Instagram and TikTok with one click: they sign in on the
platform's own page and come back. For that, whoever runs the server registers one app with each platform once
(its id and secret), in .env or in the dashboard (Settings, Connected apps, Set up). Those belong to the server,
never to users."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import config, crypto, ctx, safety

# Remember the real network functions before tests replace them, so test mode can tell a test double from a real call.
_REAL_HTTP = (httpx.post, httpx.get, httpx.put)


def _http_mocked() -> bool:
    return (httpx.post, httpx.get, httpx.put) != _REAL_HTTP


def _publish_guard(platform: str) -> str:
    """Fail-closed guard before any social upload. Returns 'dry_run' or 'live'."""
    return safety.require_external_write("Publishing to " + PLATFORM_NAMES.get(platform, platform),
                                         mocked=_http_mocked())

_lock = threading.RLock()
# the values that must never be written in the clear: sign-ins for the platforms, and the server's app secrets
TOKEN_FIELDS = ("refresh_token", "access_token", "token")
_states: dict = {}   # one-time values for the connect redirects: state -> (user id, when, platform)

SECRET_KEYS = ("discord_webhook", "telegram_token")
SETTING_DEFAULTS = {"discord_webhook": "", "telegram_token": "", "telegram_chat": "", "paused": False,
                    "digest_hour": 8, "last_digest": "", "tour_done": False, "os_seen": False, "rated": False, "day_limit": 3}

YT_SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
# Extra permission for profile edits. It is never added to the normal Connect button; the owner asks for it explicitly
# with the separate reauthorization link. channels.update accepts youtube, youtubepartner or youtube.force-ssl.
YT_PROFILE_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
YT_UPDATE_SCOPES = (YT_PROFILE_SCOPE, "https://www.googleapis.com/auth/youtube",
                    "https://www.googleapis.com/auth/youtubepartner")
YT_BANNER_UPLOAD_SCOPES = (YT_PROFILE_SCOPE, "https://www.googleapis.com/auth/youtube",
                            "https://www.googleapis.com/auth/youtube.upload")
IG = "https://graph.instagram.com"
FB = "https://graph.facebook.com/v21.0"      # Instagram through Facebook login lives here
IG_UPLOAD = "https://rupload.facebook.com/ig-api-upload/v21.0"
IG_SCOPES = "instagram_business_basic,instagram_business_content_publish"
TT = "https://open.tiktokapis.com/v2"
TT_SCOPES = "user.info.basic,video.publish"
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok", "twitch": "Twitch"}
PROVIDER_NAMES = {"youtube": "google", "instagram": "instagram", "tiktok": "tiktok", "twitch": "twitch"}
TW = "https://api.twitch.tv/helix"
TW_SCOPES = "user:read:email"
USE_ANOTHER_ACCOUNT_STEPS = [
    "If the Google account you want is not shown, choose 'Use another account' on Google's sign-in page.",
    "If Google still uses an existing browser session, open a private window or a separate browser profile and connect again.",
    "Sign in to the intended Google account, leave every YouTube permission ticked, then come back here.",
]


def _dir() -> Path:
    d = config.user_dir(ctx.uid()) / "accounts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _atomic_write(path: Path, data: bytes) -> None:
    """Write a file so a crash leaves either the old one or the new one, never half of each."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with tmp.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _backup(path: Path, raw: bytes) -> Path:
    """A recovery copy of the file **encrypted with the same key**. There is never a readable copy of tokens."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = path.with_name(f"{path.name}.bak-{stamp}.enc")
    _atomic_write(out, crypto.backup_bytes(raw))
    return out


def _plain_secrets(items) -> bool:
    for a in items if isinstance(items, list) else []:
        if isinstance(a, dict):
            for k in TOKEN_FIELDS:
                v = a.get(k)
                if isinstance(v, str) and v and not crypto.is_encrypted(v):
                    return True
    return False


def _seal_account(acc: dict) -> dict:
    """The account as it is written to disk: tokens encrypted, the key id stamped beside them."""
    out = dict(acc)
    for k in TOKEN_FIELDS:
        v = out.get(k)
        if isinstance(v, str) and v and not crypto.is_encrypted(v):
            out[k] = crypto.encrypt_text(v)
    if any(crypto.is_encrypted(out.get(k)) for k in TOKEN_FIELDS):
        out["_crypto"] = {"v": 1, "alg": "fernet", "kid": crypto.key_info(create=True)["kid"]}
    return out


def _open_account(acc: dict) -> dict:
    """The account as the app uses it: tokens decrypted. A damaged value raises; it is never used as it is."""
    out = dict(acc)
    out.pop("_crypto", None)
    for k in TOKEN_FIELDS:
        v = out.get(k)
        if crypto.is_encrypted(v):
            out[k] = crypto.decrypt_text(v)
    return out


def _seal_settings(data: dict) -> dict:
    """Notification credentials (a Discord webhook holds its own token, a Telegram bot token is a credential) are
    encrypted too, with the same key as the platform sign-ins."""
    out = dict(data)
    for k in SECRET_KEYS:
        v = out.get(k)
        if isinstance(v, str) and v and not crypto.is_encrypted(v):
            out[k] = crypto.encrypt_text(v)
    return out


def _open_settings(data: dict) -> dict:
    out = dict(data)
    for k in SECRET_KEYS:
        v = out.get(k)
        if crypto.is_encrypted(v):
            out[k] = crypto.decrypt_text(v)
    return out


def _read_accounts_raw() -> list:
    f = _dir() / "accounts.json"
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _migrate_accounts_file(f: Path, items: list) -> list:
    """Encrypt one old plain-text accounts.json once, after backing it up encrypted and verifying the result."""
    raw = f.read_bytes() if f.exists() else json.dumps(items).encode()
    sealed = [_seal_account(a) for a in items if isinstance(a, dict)]
    for a in sealed:                        # verify before the original is replaced
        _open_account(a)
    _backup(f, raw)
    _atomic_write(f, json.dumps(sealed, indent=1).encode())
    back = json.loads(f.read_text(encoding="utf-8"))
    for a in back:                          # verify the file that is now on disk
        _open_account(a)
    return back


def _migrate_accounts(items: list) -> list:
    return _migrate_accounts_file(_dir() / "accounts.json", items)


def _read(name, default):
    f = _dir() / name
    if not f.exists():
        return default
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    if name == "settings.json":
        return _open_settings(data) if isinstance(data, dict) else default
    if name != "accounts.json":
        return data
    if not isinstance(data, list):
        return default
    if _plain_secrets(data):
        with _lock:
            data = _read_accounts_raw()
            if _plain_secrets(data):
                data = _migrate_accounts(data)
    return [_open_account(a) for a in data if isinstance(a, dict)]


def _write(name, data):
    with _lock:
        d = _dir()
        payload = data
        if name == "accounts.json":
            payload = [_seal_account(a) for a in data]
        elif name == "settings.json":
            payload = _seal_settings(data)
        text = json.dumps(payload, indent=1)
        tmp = d / (name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        try:
            tmp.chmod(0o600)                 # readable by the app only (Windows ignores this, hence encryption)
        except OSError:
            pass
        tmp.replace(d / name)
        if name == "settings.json":
            _settings_mem[ctx.uid()] = {**SETTING_DEFAULTS, **data}
    ctx.bump()


def encrypted_values_exist() -> bool:
    """Is there already encrypted data that a new key must not silently replace? Runs without a signed-in user
    (it is called while the key is being resolved, including at start), so it reads the files directly."""
    try:
        for f in config.USERS_DIR.glob("*/accounts/accounts.json"):
            try:
                items = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if any(crypto.is_encrypted(a.get(k)) for a in items if isinstance(a, dict) for k in TOKEN_FIELDS):
                return True
    except OSError:
        pass
    try:
        return any(crypto.is_encrypted((v or {}).get("secret")) for v in _apps_raw().values() if isinstance(v, dict))
    except Exception:  # noqa: BLE001
        return False


def migrate_tokens() -> dict:
    """Encrypt anything still in plain text, for every account, at start, before posting begins. Runs outside a
    signed-in context (the server has no user yet), so it walks the users folder rather than using ctx.uid()."""
    moved = 0
    with _lock:
        for f in sorted(config.USERS_DIR.glob("*/accounts/accounts.json")):
            try:
                items = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(items, list) and _plain_secrets(items):
                _migrate_accounts_file(f, items)
                moved += 1
        _apps_saved()                      # migrates the server's app secrets too
        for sf in sorted(config.USERS_DIR.glob("*/accounts/settings.json")):
            try:
                raw = json.loads(sf.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(raw, dict) and any(isinstance(raw.get(k), str) and raw.get(k) and not crypto.is_encrypted(raw[k])
                                             for k in SECRET_KEYS):
                sealed = _seal_settings(raw)
                for k in SECRET_KEYS:
                    if crypto.is_encrypted(sealed.get(k)):
                        crypto.decrypt_text(sealed[k])
                _backup(sf, sf.read_bytes())
                _atomic_write(sf, json.dumps(sealed, indent=1).encode())
        return {"accounts_migrated": moved}


def _token_field(acc: dict, name: str) -> str:
    """The one place a token is read. Everything else sees account metadata only."""
    v = (acc or {}).get(name)
    if crypto.is_encrypted(v):
        return crypto.decrypt_text(v)
    if isinstance(v, str) and v:
        return v
    raise crypto.TokenCryptoError("That account needs to be connected again.")


# ------------------------------------------------------------------ the server's apps with each platform
# name -> (what the platform calls the id, what it calls the secret, .env names for both)
APPS = {"google": ("Client ID", "Client secret", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
        "instagram": ("Instagram app ID", "Instagram app secret", "PEAKCUT_IG_APP_ID", "PEAKCUT_IG_APP_SECRET"),
        "tiktok": ("Client key", "Client secret", "PEAKCUT_TIKTOK_CLIENT_KEY", "PEAKCUT_TIKTOK_CLIENT_SECRET"),
        "twitch": ("Client ID", "Client secret", "PEAKCUT_TWITCH_CLIENT_ID", "PEAKCUT_TWITCH_CLIENT_SECRET")}
APP_FOR = {"youtube": "google", "instagram": "instagram", "tiktok": "tiktok", "twitch": "twitch"}
_apps_seen = {"at": None, "data": {}}


def _apps_file() -> Path:
    return config.DATA_DIR / "apps.json"


def _apps_raw() -> dict:
    f = _apps_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _apps_plain(data: dict) -> bool:
    return any(isinstance(v, dict) and isinstance(v.get("secret"), str) and v["secret"]
               and not crypto.is_encrypted(v["secret"]) for v in data.values())


def _open_apps(data: dict) -> dict:
    out = {}
    for name, v in data.items():
        v = dict(v) if isinstance(v, dict) else v
        if isinstance(v, dict) and crypto.is_encrypted(v.get("secret")):
            v["secret"] = crypto.decrypt_text(v["secret"])
        out[name] = v
    return out


def _seal_apps(data: dict) -> dict:
    out = {}
    for name, v in data.items():
        v = dict(v) if isinstance(v, dict) else v
        if isinstance(v, dict) and isinstance(v.get("secret"), str) and v["secret"] and not crypto.is_encrypted(v["secret"]):
            v["secret"] = crypto.encrypt_text(v["secret"])
        if isinstance(v, dict) and crypto.is_encrypted(v.get("secret")):
            v["_crypto"] = {"v": 1, "alg": "fernet", "kid": crypto.key_info(create=True)["kid"]}
        out[name] = v
    return out


def _migrate_apps(data: dict, f: Path) -> dict:
    raw = f.read_bytes() if f.exists() else json.dumps(data).encode()
    sealed = _seal_apps(data)
    for v in sealed.values():                   # verify before replacing
        if isinstance(v, dict) and crypto.is_encrypted(v.get("secret")):
            crypto.decrypt_text(v["secret"])
    _backup(f, raw)
    _atomic_write(f, json.dumps(sealed).encode())
    return _open_apps(sealed)


def _apps_saved() -> dict:
    f = _apps_file()
    try:
        at = f.stat().st_mtime_ns
    except OSError:
        at = 0
    if _apps_seen["at"] != at:
        data = _apps_raw()
        if _apps_plain(data):
            with _lock:
                data = _migrate_apps(data, f)
            try:
                at = f.stat().st_mtime_ns
            except OSError:
                at = 0
        else:
            data = _open_apps(data)
        _apps_seen.update(at=at, data=data)
    return _apps_seen["data"]


def app_keys(name: str) -> tuple:
    """(id, secret) of the server's app with this platform: what the dashboard saved, or else .env."""
    saved = _apps_saved().get(name) or {}
    if saved.get("id") and saved.get("secret"):
        return saved["id"], saved["secret"]
    if name == "google":
        return config.google_client()
    _l1, _l2, id_env, secret_env = APPS[name]
    return (config.env(id_env) or "").strip(), (config.env(secret_env) or "").strip()


def ig_config() -> str:
    """The Facebook login configuration id for Instagram (set in the dashboard or PEAKCUT_IG_CONFIG_ID). When there
    is one, Instagram connects through Facebook login; without it, through Instagram's own login."""
    return str((_apps_saved().get("instagram") or {}).get("config") or config.env("PEAKCUT_IG_CONFIG_ID") or "").strip()


def app_open(platform: str) -> bool:
    """Is this platform's app open to everyone? Yes unless an admin unticked it: until a platform approves an app
    only its testers can sign in, so ordinary users are then not offered a Connect button that would fail; admins
    always see it to test."""
    return bool((_apps_saved().get(APP_FOR[platform]) or {}).get("open", True))


def user_is_admin(uid: str) -> bool:
    """Is this user an admin? Read from the user table, never from the request."""
    try:
        from . import auth
        row = auth.get_user(str(uid or ""))
    except Exception:  # noqa: BLE001 - a missing user is not an admin
        return False
    return bool(row and row.is_admin and not row.disabled)


def can_connect(platform: str) -> bool:
    return all(app_keys(APP_FOR[platform]))


def redirect_for(platform: str) -> str:
    return f"{config.PUBLIC_URL}/oauth/{platform}/callback"


def apps_public() -> dict:
    """For the setup panel: whether each app is set, never its secret."""
    out = {}
    for platform, name in APP_FOR.items():
        cid, secret = app_keys(name)
        out[platform] = {"ready": bool(cid and secret), "id_label": APPS[name][0], "secret_label": APPS[name][1],
                         "id_hint": cid[:6] + "…" if len(cid) > 10 else cid, "redirect": redirect_for(platform),
                         "https": config.PUBLIC_URL.startswith("https://"),
                         "from_dashboard": bool((_apps_saved().get(name) or {}).get("id")), "open": app_open(platform)}
    out["instagram"].update(config_label="Login configuration ID (Facebook login, newer Meta apps)", facebook=bool(ig_config()),
                            config_hint=ig_config()[:6] + "…" if len(ig_config()) > 10 else ig_config())
    return out


def save_app(platform: str, cid: str, secret: str, config_id=None, opened=None) -> dict:
    """Save the server's app for a platform, from the dashboard. An empty secret keeps the saved one."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    name = APP_FOR[platform]
    cid, secret = str(cid or "").strip()[:200], str(secret or "").strip()[:300]
    old = _apps_saved().get(name) or {}
    if not cid and not secret:
        raise ValueError(f"Paste the {APPS[name][0]} and {APPS[name][1]}.")
    cid = cid or old.get("id", "")                # only a new secret typed: keep the saved id
    if not re.fullmatch(r"[\w.\-]{4,200}", cid):
        raise ValueError(f"Paste the {APPS[name][0]} exactly as the platform shows it.")
    secret = secret or (old.get("secret") if old.get("id") == cid else "")
    if not secret:
        raise ValueError(f"Paste the {APPS[name][1]} too.")
    cfg = str(config_id if config_id is not None else old.get("config", "")).strip()[:60]
    if cfg and not re.fullmatch(r"\d{5,30}", cfg):
        raise ValueError("The login configuration ID is only digits. Paste it exactly as Meta shows it.")
    with _lock:
        data = dict(_apps_saved())
        was_open = (_apps_saved().get(name) or {}).get("open", True)
        data[name] = {"id": cid, "secret": secret, "open": bool(opened) if opened is not None else was_open,
                      **({"config": cfg} if cfg and platform == "instagram" else {})}
        _atomic_write(_apps_file(), json.dumps(_seal_apps(data)).encode())
        _apps_seen["at"] = None
    return apps_public()


def _new_state(platform: str, profile: bool = False) -> str:
    state = secrets.token_urlsafe(16)
    for k in [k for k, v in list(_states.items()) if time.time() - v[1] > 900]:
        _states.pop(k, None)
    _states[state] = (ctx.uid(), time.time(), platform, bool(profile))
    return state


def _take_state(state: str, platform: str):
    got = _states.pop(state or "", None)
    if not got or got[0] != ctx.uid() or got[2] != platform or time.time() - got[1] > 900:
        raise ValueError("This sign-in has expired. Press Connect again.")
    return bool(got[3]) if len(got) > 3 else False


def authorization_url(platform: str, state: str, profile: bool = False, login_hint: str = "") -> str:
    """Build the platform sign-in address for an already made OAuth state (owner or bulk connect link)."""
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if not can_connect(platform):
        raise ValueError(f"Connecting {PLATFORM_NAMES[platform]} isn't set up on this server yet.")
    cid, _ = app_keys(APP_FOR[platform])
    redirect = redirect_for(platform)
    if platform == "youtube":
        scopes = YT_SCOPES + (" " + YT_PROFILE_SCOPE if profile else "")
        params = {"client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": scopes,
                  "access_type": "offline", "prompt": "select_account consent", "state": state}
        hint = str(login_hint or "").strip()[:200]
        if hint and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", hint):
            params["login_hint"] = hint  # an optional hint only: the account chooser stays in control
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)
    if platform == "instagram" and ig_config():
        # exactly the login link Meta's dashboard gives for an "Instagram Login Compatible" configuration: the page
        # leads with "Continue with Instagram", so people sign in with Instagram, not a Facebook account
        return "https://www.facebook.com/dialog/oauth?" + urlencode({
            "client_id": cid, "config_id": ig_config(), "display": "popup", "override_default_response_type": "true",
            "redirect_uri": redirect, "response_type": "code", "state": state, "prompt": "login"})
    if platform == "instagram":
        return "https://www.instagram.com/oauth/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": IG_SCOPES, "state": state})
    if platform == "twitch":
        return "https://id.twitch.tv/oauth2/authorize?" + urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": TW_SCOPES, "state": state})
    return "https://www.tiktok.com/v2/auth/authorize/?" + urlencode({
        "client_key": cid, "redirect_uri": redirect, "response_type": "code", "scope": TT_SCOPES, "state": state,
        "disable_auto_auth": "1"})


def connect_url(platform: str, profile: bool = False, login_hint: str = "") -> str:
    """Where the Connect button sends the browser: the platform's own sign-in page.

    `profile=True` is only for the separate owner-requested YouTube reauthorization that asks for profile-edit
    permission. The normal Connect button never asks for it.
    """
    if platform not in APP_FOR:
        raise ValueError("Unknown platform.")
    if not can_connect(platform):
        raise ValueError(f"Connecting {PLATFORM_NAMES[platform]} isn't set up on this server yet.")
    return authorization_url(platform, _new_state(platform, profile), profile=profile, login_hint=login_hint)


def finish_code(platform: str, code: str) -> dict:
    """Exchange a sign-in code without reading the owner-session OAuth state. The caller must check the state."""
    code = (code or "").split("#")[0]           # Instagram adds "#_" to the code
    if not code:
        raise ValueError("The platform did not send a sign-in code. Try again.")
    return {"youtube": _youtube_finish, "instagram": _instagram_finish, "tiktok": _tiktok_finish,
            "twitch": _twitch_finish}[platform](code)


def connect_finish(platform: str, code: str, state: str) -> dict:
    _take_state(state, platform)
    return finish_code(platform, code)


# ------------------------------------------------------------------ pending sign-in confirmation (Google/YouTube)
def _pending_file() -> Path:
    return _dir() / "pending.json"


def _pending_raw() -> list:
    f = _pending_file()
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _pending_store(items: list) -> None:
    _atomic_write(_pending_file(), json.dumps(items, indent=1).encode())
    ctx.bump()


def _new_pending(platform: str, grant: dict, candidates: list, link_id: str = "") -> dict:
    now = time.time()
    pid = secrets.token_urlsafe(18)
    keep = [p for p in _pending_raw() if float(p.get("expires") or 0) > now]
    row = {"id": pid, "user": ctx.uid(), "platform": platform, "created": now, "expires": now + 900,
           "grant": _seal_account(grant), "candidates": [dict(c) for c in candidates]}
    if link_id:
        row["link_id"] = str(link_id)
    keep.append(row)
    _pending_store(keep)
    return pending_public(pid, link_id=link_id or None)


def _pending_row(pid: str, link_id=None) -> dict:
    now, uid = time.time(), ctx.uid()
    items = _pending_raw()
    row = next((p for p in items if p.get("id") == pid and p.get("user") == uid), None)
    if not row:
        raise LookupError("No sign-in is waiting for confirmation.")
    if link_id is not None and str(row.get("link_id") or "") != str(link_id):
        raise LookupError("No sign-in is waiting for confirmation.")
    if float(row.get("expires") or 0) <= now:
        _pending_store([p for p in items if p.get("id") != pid])
        raise ValueError("This sign-in confirmation expired. Press Connect again.")
    return row


def _pending_public(row: dict) -> dict:
    cands = [{"id": c.get("id", ""), "provider_account_id": c.get("provider_account_id", ""),
              "name": c.get("name", ""), "handle": c.get("handle", ""), "platform": c.get("platform", "youtube")}
             for c in (row.get("candidates") or []) if isinstance(c, dict)]
    platform = str(row.get("platform") or "youtube")
    return {"ok": True, "pending_id": row["id"], "platform": platform,
            "platform_label": PLATFORM_NAMES.get(platform, platform), "expires": row.get("expires"),
            "candidates": cands, "requires_choice": len(cands) > 1, "confirm_before_save": True,
            "use_another_account_steps": list(USE_ANOTHER_ACCOUNT_STEPS),
            "message": "Check the account or channel below before saving. Nothing is saved until you confirm."}


def pending_public(pid: str, link_id=None) -> dict:
    return _pending_public(_pending_row(str(pid or ""), link_id=link_id))


def pending_cancel(pid: str, link_id=None) -> dict:
    pid = str(pid or "")
    items = _pending_raw()
    keep = [p for p in items if not (p.get("id") == pid and p.get("user") == ctx.uid()
                                     and (link_id is None or p.get("link_id") == link_id))]
    _pending_store(keep)
    return {"ok": True, "pending_id": pid, "cancelled": True, "existing_accounts_preserved": True}


def pending_confirm(pid: str, account_ids, link_id=None) -> dict:
    row = _pending_row(str(pid or ""), link_id=link_id)
    wanted = [str(x) for x in (account_ids if isinstance(account_ids, (list, tuple)) else [account_ids]) if str(x).strip()]
    if not wanted:
        raise ValueError("Select at least one channel to connect.")
    by_id = {str(c.get("id")): c for c in (row.get("candidates") or []) if isinstance(c, dict)}
    chosen = []
    for aid in dict.fromkeys(wanted):
        if aid not in by_id:
            raise ValueError("That channel was not part of this sign-in. Start Connect again.")
        chosen.append(by_id[aid])
    if link_id:
        from . import connect_links
        existing = {str(x.get("account_id") or "") for x in (connect_links.peek_link(link_id) or {}).get("connected") or []}
        fresh = {str(c.get("id") or "") for c in chosen if str(c.get("id") or "") not in existing}
        if len(fresh) > connect_links.remaining(link_id):
            raise ValueError("This connect link does not have room for that many channels. Ask the owner for a new link.")
    old_ids = {a.get("id") for a in _all()}
    grant = _open_account(row.get("grant") or {})
    saved = []
    for c in chosen:
        saved.append(_youtube_save(c, grant))
    items = [p for p in _pending_raw() if p.get("id") != row["id"]]
    _pending_store(items)
    return {"ok": True, "pending_id": row["id"], "platform": row.get("platform"),
            "accounts": [_safe_account(a) for a in saved],
            "reconnected": [a.get("id") for a in saved if a.get("id") in old_ids],
            "connected": [a.get("platform", "") for a in saved]}


def _provider_account_id(acc: dict) -> str:
    if acc.get("provider_account_id"):
        return str(acc["provider_account_id"])
    aid, plat = str(acc.get("id") or ""), acc.get("platform")
    if plat == "youtube":
        return aid[3:] if aid.startswith("yt_") else aid
    if plat == "instagram":
        return str(acc.get("user_id") or (aid[3:] if aid.startswith("ig_") else aid))
    if plat == "tiktok":
        return str(acc.get("open_id") or (aid[3:] if aid.startswith("tt_") else aid))
    return ""


def granted_scopes(acc: dict) -> list:
    raw = (acc or {}).get("scopes") or (acc or {}).get("scope") or ""
    if isinstance(raw, (list, tuple, set)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[\s,]+", str(raw))
    return sorted({p.strip() for p in parts if p.strip()})


def account_limits(acc: dict) -> dict:
    lim = (acc or {}).get("limits") if isinstance((acc or {}).get("limits"), dict) else {}
    out = {"daily_cap": None, "min_gap_min": None}
    for key, lo, hi in (("daily_cap", 1, 20), ("min_gap_min", 0, 1440)):
        try:
            val = int(lim[key]) if lim.get(key) is not None and lim.get(key) != "" else None
        except (TypeError, ValueError):
            val = None
        if val is not None:
            out[key] = max(lo, min(hi, val))
    return out


def _connection_status(acc: dict) -> str:
    if acc.get("needs_reconnect"):
        return "needs_reconnect"
    if acc.get("needs_reauth") or acc.get("expired") or str(acc.get("status") or "").lower() in (
            "expired", "connection_expired", "reauth"):
        return "connection_expired"
    return "connected"


def _token_status(acc: dict) -> str:
    if acc.get("needs_reconnect"):
        return "needs_reconnect"
    if acc.get("needs_reauth") or acc.get("expired"):
        return "expired"
    try:
        exp = float(acc.get("expires") or 0)
    except (TypeError, ValueError):
        exp = 0.0
    if exp and exp <= time.time():
        return "expired"
    plat = acc.get("platform")
    if plat in ("youtube", "tiktok") and acc.get("refresh_token"):
        return "refreshable"
    if plat == "instagram" and acc.get("token"):
        return "renewable"
    return "active"


def _stamp(ts) -> str:
    try:
        t = float(ts or 0)
    except (TypeError, ValueError):
        t = 0.0
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t > 0 else ""


def _post_window(aid: str) -> tuple:
    try:
        from . import posting
        rows = posting._mine()
    except Exception:  # noqa: BLE001 - account metadata must never fail because of the queue
        return 0.0, "", 0.0, ""
    mine = [p for p in rows if p.get("account") == aid]
    posted = [float(p.get("posted_at") or 0) for p in mine if p.get("status") == "posted"]
    sched = [float(p.get("due_at") or 0) for p in mine if p.get("status") == "scheduled" and p.get("due_at")]
    last = max(posted or [0.0])
    nxt = min(sched) if sched else 0.0
    return last, _stamp(last), nxt, _stamp(nxt)


def _safe_account(acc: dict) -> dict:
    """Account metadata for pages, reports and agents. Token contents are never included."""
    aid, plat = acc["id"], acc["platform"]
    limits = account_limits(acc)
    allowed = [str(x) for x in (acc.get("allowed_campaigns") or []) if str(x).strip()]
    last, last_t, nxt, nxt_t = _post_window(aid)
    scopes = granted_scopes(acc)
    kits = [{"id": str(k.get("id") or ""), "campaign": str(k.get("campaign") or ""),
             "status": str(k.get("status") or ""), "updated_at": float(k.get("updated_at") or 0)}
            for k in (acc.get("brand_kits") or []) if isinstance(k, dict)]
    status = _connection_status(acc)
    name = acc.get("name") or acc.get("display_name") or aid
    handle = str(acc.get("handle") or (name if str(name).startswith("@") else ""))
    return {"id": aid, "platform": plat, "label": PLATFORM_NAMES[plat],
            "provider": acc.get("provider") or PROVIDER_NAMES.get(plat, plat),
            "provider_account_id": _provider_account_id(acc),
            "name": name, "display_name": str(acc.get("display_name") or name), "handle": handle,
            "added": float(acc.get("added") or 0), "detail": acc.get("detail", ""),
            "connection_status": status, "oauth_status": status,
            "scopes": scopes, "scopes_summary": ", ".join(scopes),
            "last_validated": float(acc.get("last_validated") or 0),
            "last_validated_text": _stamp(acc.get("last_validated")),
            "token_status": _token_status(acc),
            "expires_at": float(acc.get("expires") or 0), "expires_at_text": _stamp(acc.get("expires")),
            "refresh_available": bool(acc.get("refresh_token") or (plat == "instagram" and acc.get("token"))),
            "last_refresh_at": float(acc.get("last_refresh_at") or 0),
            "last_refresh_at_text": _stamp(acc.get("last_refresh_at")),
            "last_error": _redact(acc.get("last_error") or ""),
            "limits": limits, "daily_cap": limits.get("daily_cap"), "min_gap_min": limits.get("min_gap_min"),
            "paused": bool(acc.get("paused")),
            "approved_for_live": bool(acc.get("approved_for_live")),
            "campaign_eligibility": {"allowlist": allowed, "all_campaigns": not allowed},
            "brand_kits": kits,
            "last_post_at": last, "last_post_text": last_t,
            "next_post_at": nxt, "next_post_text": nxt_t}


# ------------------------------------------------------------------ Twitch (identity only; no video upload)
def _twitch_finish(code: str) -> dict:
    """Official Twitch OAuth code exchange and Helix channel identity, saved as one account."""
    cid, secret = app_keys("twitch")
    tok = _check(httpx.post("https://id.twitch.tv/oauth2/token", data={
        "client_id": cid, "client_secret": secret, "code": code, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("twitch")}, timeout=30), "Twitch sign-in").json()
    token = str(tok.get("access_token") or "")
    if not token:
        raise ValueError("Twitch did not return a sign-in token. Try again.")
    users = _check(httpx.get(f"{TW}/users", headers={"Client-Id": cid, "Authorization": f"Bearer {token}"},
                             timeout=30), "Reading the Twitch channel").json()
    rows = users.get("data") or []
    if not rows or not rows[0].get("id"):
        raise ValueError("That Twitch sign-in has no channel.")
    row = rows[0]
    uid = str(row["id"])
    login = str(row.get("login") or "")
    name = str(row.get("display_name") or login or "Twitch channel")
    now = time.time()
    scopes = granted_scopes({"scope": tok.get("scope")}) or TW_SCOPES.split()
    scope = " ".join(scopes)
    acc = {"id": f"tw_{uid}", "platform": "twitch", "provider": "twitch", "provider_account_id": uid,
           "name": name, "display_name": name, "handle": "@" + login if login else "", "added": now,
           "access_token": token, "refresh_token": str(tok.get("refresh_token") or ""),
           "scope": scope, "scopes": scopes,
           "expires": now + int(tok.get("expires_in") or 3600) - 120,
           "last_validated": now, "connection_status": "connected", "last_error": ""}
    _put(acc)
    return acc


def _twitch_token(acc) -> str:
    """Refresh a saved Twitch sign-in when it has expired. Keeps one account's failure local."""
    if float(acc.get("expires") or 0) > time.time():
        return _token_field(acc, "access_token")
    cid, secret = app_keys("twitch")
    try:
        tok = _check(httpx.post("https://id.twitch.tv/oauth2/token", data={
            "client_id": cid, "client_secret": secret, "grant_type": "refresh_token",
            "refresh_token": _token_field(acc, "refresh_token")}, timeout=30), "Refreshing the Twitch sign-in").json()
    except Exception as e:  # mark only this connection; other accounts keep working
        acc.update(needs_reconnect=True, connection_status="needs_reconnect", last_error=_redact(e))
        try:
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
        raise
    now = time.time()
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token") or acc.get("refresh_token"),
               expires=now + int(tok.get("expires_in") or 3600) - 120, last_refresh_at=now, last_validated=now,
               needs_reconnect=False, connection_status="connected", last_error="")
    _put(acc)
    return tok["access_token"]


def _youtube_exchange(code: str, profile: bool = False) -> dict:
    cid, secret = app_keys("google")
    tok = _check(httpx.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": cid, "client_secret": secret,
        "redirect_uri": redirect_for("youtube"), "grant_type": "authorization_code"}, timeout=30), "Google sign-in").json()
    if "refresh_token" not in tok:
        raise ValueError("Google did not return a long-lived sign-in. Remove PeakCut's access in your Google account and connect again.")
    scope = str(tok.get("scope") or "")
    granted = set(granted_scopes({"scope": scope}))
    if not granted:
        raise ValueError("Google did not return the YouTube permissions PeakCut needs. Connect again and leave every permission ticked.")
    required = set(YT_SCOPES.split()) | ({YT_PROFILE_SCOPE} if profile else set())
    if not required <= granted:
        raise ValueError("Google did not grant all the YouTube permissions PeakCut needs. Connect again and leave every permission ticked.")
    return {"refresh_token": tok["refresh_token"], "access_token": tok["access_token"],
            "scope": scope, "scopes": sorted(granted),
            "expires": time.time() + float(tok.get("expires_in", 3600) or 3600) - 60}


def _youtube_channels(access_token: str) -> list:
    ch = _check(httpx.get("https://www.googleapis.com/youtube/v3/channels",
                          params={"part": "snippet", "mine": "true"},
                          headers={"Authorization": f"Bearer {access_token}"}, timeout=30), "Reading the channels").json()
    items = ch.get("items") or []
    if not items:
        raise ValueError("That Google account has no YouTube channel. Create one on YouTube, then connect again.")
    out = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        sn = item.get("snippet") or {}
        title = str(sn.get("title") or "YouTube channel")
        handle = str(sn.get("customUrl") or "")
        out.append({"id": f"yt_{item['id']}", "provider_account_id": str(item["id"]), "name": title,
                    "display_name": title, "handle": handle, "platform": "youtube"})
    if not out:
        raise ValueError("That Google account has no YouTube channel. Create one on YouTube, then connect again.")
    return out


def _youtube_save(candidate: dict, grant: dict) -> dict:
    now = time.time()
    cid = str(candidate.get("provider_account_id") or str(candidate.get("id") or "").removeprefix("yt_"))
    name = candidate.get("name") or "YouTube channel"
    acc = {"id": f"yt_{cid}", "platform": "youtube", "provider": "google", "provider_account_id": cid,
           "name": name, "display_name": candidate.get("display_name") or name,
           "handle": str(candidate.get("handle") or ""), "added": now,
           "refresh_token": grant.get("refresh_token", ""), "access_token": grant.get("access_token", ""),
           "scope": str(grant.get("scope") or ""), "scopes": list(grant.get("scopes") or granted_scopes(grant)),
           "expires": float(grant.get("expires") or (now + 3540)),
           "last_validated": now, "connection_status": "connected", "last_error": ""}
    _put(acc)
    return acc


def youtube_prepare_grant(code: str, profile: bool = False, link_id: str = "") -> dict:
    """Exchange Google's code, list every authorized channel and wait for explicit confirmation."""
    code = (code or "").split("#")[0]
    if not code:
        raise ValueError("Google did not send a sign-in code. Try again.")
    grant = _youtube_exchange(code, profile=profile)
    candidates = _youtube_channels(grant["access_token"])
    return _new_pending("youtube", grant, candidates, link_id=link_id)


def connect_prepare_youtube(code: str, state: str) -> dict:
    """Exchange Google's code after checking the owner session's OAuth state."""
    profile = _take_state(state, "youtube")
    return youtube_prepare_grant(code, profile=profile)


def set_limits(aid: str, daily_cap=None, min_gap_min=None) -> dict:
    """Owner-configured posting limits for one account. None or empty clears that limit."""
    def _val(v, lo, hi, name):
        if v is None or v == "":
            return None
        if isinstance(v, float) and not v.is_integer():
            raise ValueError(f"{name} must be a whole number.")
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be a whole number.") from None
        if not lo <= n <= hi:
            raise ValueError(f"{name} must be between {lo} and {hi}.")
        return n
    cap = _val(daily_cap, 1, 20, "Daily cap")
    gap = _val(min_gap_min, 0, 1440, "Minimum gap")
    with _lock:
        items = _all()
        acc = next((a for a in items if a.get("id") == aid), None)
        if not acc:
            raise LookupError(aid)
        acc["limits"] = {"daily_cap": cap, "min_gap_min": gap}
        _write("accounts.json", items)
        return _safe_account(acc)


def set_campaign_eligibility(aid: str, campaigns) -> dict:
    """Owner-configured campaign allowlist for one account. An empty list means all campaigns."""
    raw = campaigns if isinstance(campaigns, (list, tuple)) else str(campaigns or "").split(",")
    allowed = []
    for x in raw:
        s = str(x or "").strip()[:120]
        if s and s not in allowed:
            allowed.append(s)
    allowed = allowed[:100]
    with _lock:
        items = _all()
        acc = next((a for a in items if a.get("id") == aid), None)
        if not acc:
            raise LookupError(aid)
        acc["allowed_campaigns"] = allowed
        _write("accounts.json", items)
        return _safe_account(acc)


def eligible_for_campaign(aid: str, campaign_key: str) -> bool:
    acc = get(aid)
    if not acc or acc.get("paused"):
        return False
    allow = [str(x) for x in (acc.get("allowed_campaigns") or []) if str(x).strip()]
    return not allow or str(campaign_key or "") in allow


def set_paused(aid: str, paused: bool) -> dict:
    """Pause or resume posting for one account. Other accounts are not changed."""
    with _lock:
        items = _all()
        acc = next((a for a in items if a.get("id") == aid), None)
        if not acc:
            raise LookupError(aid)
        acc["paused"] = bool(paused)
        _write("accounts.json", items)
        return _safe_account(acc)


def set_approved(aid: str, approved: bool) -> dict:
    """Mark one account as approved for live publishing (used by the stricter safety modes)."""
    with _lock:
        items = _all()
        acc = next((a for a in items if a.get("id") == aid), None)
        if not acc:
            raise LookupError(aid)
        acc["approved_for_live"] = bool(approved)
        _write("accounts.json", items)
    try:
        from . import events
        events.emit("account_live_approval_changed", user_id=ctx.uid(), detail=f"Account {aid}: approved_for_live={bool(approved)}")
    except Exception:  # noqa: BLE001 - audit must not block the approval change
        pass
    return _safe_account(acc)


def bulk_update(account_ids, action: str, daily_cap=None, min_gap_min=None, campaigns=None, paused=None) -> dict:
    """Change several accounts in one owner request. Each account keeps its own tokens and settings."""
    if isinstance(account_ids, str):
        account_ids = [account_ids]
    ids = list(dict.fromkeys(str(x) for x in (account_ids or []) if str(x).strip()))
    if not ids:
        raise ValueError("Pick at least one account.")
    action = str(action or "").strip().lower()
    if action not in ("limits", "eligibility", "pause", "resume", "disconnect", "approve_live", "unapprove_live"):
        raise ValueError("Unknown bulk action.")
    updated, missing = [], []
    if action == "limits":
        for aid in ids:
            try:
                updated.append(set_limits(aid, daily_cap=daily_cap, min_gap_min=min_gap_min))
            except LookupError:
                missing.append(aid)
    elif action == "eligibility":
        for aid in ids:
            try:
                updated.append(set_campaign_eligibility(aid, campaigns if campaigns is not None else []))
            except LookupError:
                missing.append(aid)
    elif action in ("pause", "resume"):
        want = action == "pause" if paused is None else bool(paused)
        for aid in ids:
            try:
                updated.append(set_paused(aid, want))
            except LookupError:
                missing.append(aid)
    elif action in ("approve_live", "unapprove_live"):
        want = action == "approve_live"
        for aid in ids:
            try:
                updated.append(set_approved(aid, want))
            except LookupError:
                missing.append(aid)
    else:
        for aid in ids:
            try:
                r = disconnect(aid, revoke=False)
                if r.get("disconnected"):
                    updated.append({"id": aid, "disconnected": True})
                else:
                    missing.append(aid)
            except LookupError:
                missing.append(aid)
    return {"ok": True, "action": action, "updated": updated, "updated_count": len(updated),
            "missing": missing, "skipped": missing}


def link_brand_kit(account_id: str, kit_id: str, campaign_key: str = "", status: str = "") -> None:
    """Record that a brand kit belongs to this account. No tokens or ownership data are changed."""
    aid, kid = str(account_id or "").strip(), str(kit_id or "").strip()
    if not aid or not kid:
        return
    try:
        with _lock:
            items = _all()
            acc = next((a for a in items if a.get("id") == aid), None)
            if not acc:
                return
            rows = [dict(r) for r in (acc.get("brand_kits") or []) if isinstance(r, dict) and r.get("id") != kid]
            rows.append({"id": kid, "campaign": str(campaign_key or ""), "status": str(status or ""),
                         "updated_at": time.time()})
            acc["brand_kits"] = rows
            _write("accounts.json", items)
    except Exception:  # noqa: BLE001 - kit association must not stop kit work
        pass


def disconnect(aid: str, revoke: bool = False) -> dict:
    """Disconnect or revoke one account only. Other accounts, including other channels on the same Google grant,
    are kept. No token secret is returned or logged."""
    aid = str(aid or "")
    shared = False
    revoked = False
    with _lock:
        items = _all()
        acc = next((a for a in items if a.get("id") == aid), None)
        if not acc:
            raise LookupError(aid)
        others = [a for a in items if a.get("id") != aid]
        if revoke:
            try:
                token = ""
                if acc.get("platform") == "youtube" and acc.get("refresh_token"):
                    token = _token_field(acc, "refresh_token")
                    shared = any(o.get("platform") == "youtube" and o.get("refresh_token") and
                                 _token_field(o, "refresh_token") == token for o in others)
                    if token and not shared:
                        httpx.post("https://oauth2.googleapis.com/revoke", data={"token": token}, timeout=15)
                        revoked = True
                elif acc.get("platform") == "tiktok" and acc.get("access_token"):
                    token = _token_field(acc, "access_token")
                    cid, secret = app_keys("tiktok")
                    httpx.post(f"{TT}/oauth/revoke/", data={"client_key": cid, "client_secret": secret,
                                                                  "token": token}, timeout=15)
                    revoked = True
                elif acc.get("platform") == "twitch" and acc.get("access_token"):
                    token = _token_field(acc, "access_token")
                    cid, _ = app_keys("twitch")
                    httpx.post("https://id.twitch.tv/oauth2/revoke", data={"client_id": cid, "token": token},
                               timeout=15)
                    revoked = True
            except Exception:  # noqa: BLE001 - local disconnect still happens; never expose token errors
                revoked = False
        _write("accounts.json", others)
    try:
        from . import opslog
        opslog.write("account_disconnected", user=ctx.uid(), account=aid, revoke=bool(revoke),
                     provider_revoked=revoked, shared_grant_preserved=bool(shared))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "id": aid, "disconnected": True, "provider_revoked": revoked,
            "shared_grant_preserved": bool(shared), "existing_accounts_preserved": True}


# ------------------------------------------------------------------ links the platforms can fetch a clip from
# Instagram takes a video by address, not as an upload. Each address works for one clip, for one hour, and is
# signed, so it cannot be guessed or changed to reach anything else.
def _link_key() -> bytes:
    f = config.DATA_DIR / "link.key"
    if not f.exists():
        with _lock:
            if not f.exists():
                f.write_bytes(secrets.token_bytes(32))
                try:
                    f.chmod(0o600)
                except OSError:
                    pass
    return f.read_bytes()


def clip_link(job_id: str, file_name: str, seconds: int = 3600) -> str:
    body = json.dumps([ctx.uid(), job_id, file_name, int(time.time() + seconds)], separators=(",", ":")).encode()
    b = base64.urlsafe_b64encode(body).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
    return f"{config.PUBLIC_URL}/pub/{b}.{sig}.mp4"


def read_clip_link(token: str):
    """(user id, job id, file name) for a valid, unexpired link, else None."""
    try:
        b, sig = token.split(".")
        want = base64.urlsafe_b64encode(hmac.new(_link_key(), b.encode(), hashlib.sha256).digest()[:18]).decode().rstrip("=")
        if not hmac.compare_digest(sig, want):
            return None
        uid, job_id, name, until = json.loads(base64.urlsafe_b64decode(b + "=" * (-len(b) % 4)))
        if time.time() > until or not re.fullmatch(r"[\w\-]+\.mp4", name):
            return None
        return uid, job_id, name
    except (ValueError, TypeError):
        return None


# ------------------------------------------------------------------ settings
_settings_mem: dict = {}


def settings() -> dict:
    u = ctx.uid()
    if u not in _settings_mem:
        _settings_mem[u] = {**SETTING_DEFAULTS, **_read("settings.json", {})}
    return dict(_settings_mem[u])


def save_settings(patch: dict) -> dict:
    with _lock:
        s = settings()
        for k, v in patch.items():
            if k not in SETTING_DEFAULTS:
                continue
            if k in ("paused", "tour_done", "os_seen", "rated"):
                v = bool(v)
            elif k == "digest_hour":
                v = max(0, min(23, int(v)))
            elif k == "day_limit":
                v = max(1, min(20, int(v)))  # most posts the schedule takes on one day
            else:
                v = str(v).strip()[:300]
                if k == "discord_webhook" and v and not v.startswith("https://discord.com/api/webhooks/"):
                    raise ValueError("That doesn't look like a Discord webhook link.")
                if k in SECRET_KEYS and v == "":
                    continue  # blank means "keep what is saved"
            s[k] = v
        _write("settings.json", s)
        return s


def public_settings() -> dict:
    s = settings()
    return {k: (bool(v) if k in SECRET_KEYS else v) for k, v in s.items()}


# ------------------------------------------------------------------ accounts
def _all() -> list:
    return [a for a in _read("accounts.json", []) if a.get("platform") in PLATFORM_NAMES]


def get(aid):
    return next((a for a in _all() if a["id"] == aid), None)


def list_accounts() -> list:
    return [_safe_account(a) for a in _all()]


def _put(acc):
    with _lock:
        acc = dict(acc)
        old = next((a for a in _all() if a["id"] == acc.get("id")), None)
        if old:
            # Reconnecting the same identity refreshes tokens and metadata but keeps owner settings and links.
            for k in ("limits", "allowed_campaigns", "brand_kits", "added", "paused", "approved_for_live"):
                if k in old and k not in acc:
                    acc[k] = old[k]
            if old.get("detail") and not acc.get("detail"):
                acc["detail"] = old["detail"]
        acc.setdefault("provider", PROVIDER_NAMES.get(acc.get("platform"), str(acc.get("platform") or "")))
        acc.setdefault("provider_account_id", _provider_account_id(acc))
        acc.setdefault("display_name", acc.get("name", ""))
        if not acc.get("handle") and str(acc.get("name") or "").startswith("@"):
            acc["handle"] = acc["name"]
        rest = [a for a in _all() if a["id"] != acc["id"]]
        _write("accounts.json", rest + [acc])


def remove(aid):
    with _lock:
        _write("accounts.json", [a for a in _all() if a["id"] != aid])


def _redact(text) -> str:
    """Strip token-like values from a platform error before it is shown, logged or stored."""
    import re as _re
    out = str(text or "")
    out = _re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/\-=]+", r"\1[redacted]", out)
    out = _re.sub(r"(?i)((?:access_token|refresh_token|id_token|client_secret|token|password|api_key|secret)"
                  r"[\"']?\s*[:=]\s*[\"']?)[^\s\"'&,}]+", "[redacted]", out)
    out = _re.sub(r"\bya29\.[A-Za-z0-9._\-]+", "[redacted]", out)
    out = _re.sub(r"\bEAA[A-Za-z0-9]{20,}", "[redacted]", out)
    return out[:300]


def _check(r, what):
    if r.status_code >= 400:
        raise RuntimeError(f"{what} failed ({r.status_code}): {_redact(r.text)}")
    return r


# ------------------------------------------------------------------ YouTube
def youtube_ready() -> bool:
    return can_connect("youtube")


def _youtube_finish(code: str) -> dict:
    grant = _youtube_exchange(code)
    candidates = _youtube_channels(grant["access_token"])
    return _youtube_save(candidates[0], grant)


def _yt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return _token_field(acc, "access_token")
    cid, secret = app_keys("google")
    try:
        tok = _check(httpx.post("https://oauth2.googleapis.com/token", data={
            "client_id": cid, "client_secret": secret,
            "refresh_token": _token_field(acc, "refresh_token"), "grant_type": "refresh_token"}, timeout=30),
            "Refreshing the YouTube sign-in").json()
    except Exception as e:  # mark only this connection; other accounts keep working
        acc.update(needs_reconnect=True, connection_status="needs_reconnect", last_error=_redact(e))
        try:
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
        raise
    now = time.time()
    acc.update(access_token=tok["access_token"], expires=now + float(tok.get("expires_in", 3600) or 3600) - 60,
               last_refresh_at=now, last_validated=now, needs_reconnect=False, connection_status="connected",
               last_error="")
    if tok.get("scope"):
        acc["scope"] = str(tok["scope"])
        acc["scopes"] = granted_scopes({"scope": acc["scope"]})
    _put(acc)
    return tok["access_token"]


def youtube_granted_scopes(acc) -> set:
    """Scopes Google actually granted this account, from the saved connect/refresh answer. Missing means none known."""
    return set(granted_scopes(acc))


def youtube_profile_reauth_steps() -> list:
    """Plain steps for the owner when the saved YouTube sign-in cannot edit the profile."""
    return [
        "PeakCut's normal Connect button asks only for YouTube upload and read-only access. It does not add "
        "profile-edit permission by itself.",
        "The person who runs this PeakCut server must turn on YouTube Data API v3 and add the "
        f"{YT_PROFILE_SCOPE} permission to the server's Google OAuth app and consent screen.",
        "Then reconnect YouTube with the separate profile-edit link (Settings -> Connected apps -> Reconnect "
        "YouTube for profile edit, or /oauth/youtube/start?profile=1) and allow the permission on Google's page.",
        "Run the profile preview again after reconnecting. Display name, handle and profile picture still change "
        "only by hand in YouTube Studio.",
    ]


def youtube_upload(acc, path: Path, title: str, description: str, tags: list, privacy: str):
    if _publish_guard("youtube") == "dry_run":
        return "dry-run-youtube", ""
    token = _yt_token(acc)
    meta = {"snippet": {"title": re.sub(r"[<>]", "", title)[:100] or "Clip", "description": re.sub(r"[<>]", "", description)[:4900],
                        "tags": tags[:15], "categoryId": "20"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False, "embeddable": True,
                       "publicStatsViewable": True, "license": "youtube", "containsSyntheticMedia": False}}
    size = path.stat().st_size
    start = _check(httpx.post("https://www.googleapis.com/upload/youtube/v3/videos",
                              params={"uploadType": "resumable", "part": "snippet,status"}, json=meta,
                              headers={"Authorization": f"Bearer {token}", "X-Upload-Content-Type": "video/mp4",
                                       "X-Upload-Content-Length": str(size)}, timeout=60), "Starting the YouTube upload")
    with path.open("rb") as f:
        done = _check(httpx.put(start.headers["Location"], content=f.read(),
                                headers={"Authorization": f"Bearer {token}", "Content-Type": "video/mp4"}, timeout=900),
                      "Uploading to YouTube").json()
    return done["id"], f"https://www.youtube.com/shorts/{done['id']}"


def youtube_states(acc, ids: list) -> dict:
    """{video id: (state, why)} for uploaded videos: "processed" once YouTube has finished with it and it can be
    watched, "uploaded" while YouTube is still processing, or "failed" / "rejected" / "deleted" (why: YouTube's reason)."""
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "status,processingDetails", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Checking the YouTube upload").json()
        seen = set()
        for it in r.get("items", []):
            st = it.get("status") or {}
            seen.add(it["id"])
            state = st.get("uploadStatus") or "uploaded"
            if (it.get("processingDetails") or {}).get("processingStatus") == "failed":
                state = "failed"
            out[it["id"]] = (state, st.get("failureReason") or st.get("rejectionReason") or "")
        for v in ids[i:i + 50]:
            if v not in seen:
                out[v] = ("deleted", "")
    return out


def youtube_views(acc, ids: list) -> dict:
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "statistics", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Reading YouTube views").json()
        for it in r.get("items", []):
            out[it["id"]] = int(it["statistics"].get("viewCount", 0))
    return out


def youtube_metrics(acc, ids: list) -> dict:
    """Reported counts per YouTube video: views, likes and comments when the API gives them."""
    out = {}
    for i in range(0, len(ids), 50):
        r = _check(httpx.get("https://www.googleapis.com/youtube/v3/videos",
                             params={"part": "statistics", "id": ",".join(ids[i:i + 50])},
                             headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30), "Reading YouTube metrics").json()
        for it in r.get("items", []):
            st = it.get("statistics") or {}
            row = {"views": int(st.get("viewCount", 0) or 0)}
            for name, key in (("likes", "likeCount"), ("comments", "commentCount")):
                if st.get(key) not in (None, ""):
                    try:
                        row[name] = int(st[key])
                    except (TypeError, ValueError):
                        pass
            out[it["id"]] = row
    return out


def youtube_analytics_metrics(acc, ids: list) -> dict:
    """Watch time and retention from the official YouTube Analytics API, only when the account granted its scope.
    The YouTube Data API does not provide these numbers, so without that permission they stay unavailable."""
    ids = [str(x) for x in ids if x]
    if not ids or "https://www.googleapis.com/auth/yt-analytics.readonly" not in granted_scopes(acc):
        return {}
    today = time.strftime("%Y-%m-%d", time.gmtime())
    out = {}
    try:
        r = httpx.get("https://youtubeanalytics.googleapis.com/v2/reports", params={
            "ids": "channel==MINE", "startDate": "2000-01-01", "endDate": today,
            "metrics": "estimatedMinutesWatched,averageViewDuration,averageViewPercentage",
            "dimensions": "video", "filters": "video==" + ",".join(ids[:50])},
            headers={"Authorization": f"Bearer {_yt_token(acc)}"}, timeout=30)
        if r.status_code != 200:
            return {}
        data = r.json()
        cols = [str(c.get("name") or "") for c in (data.get("columnHeaders") or []) if isinstance(c, dict)]
        for row in data.get("rows") or []:
            if not isinstance(row, list) or not row:
                continue
            rec = dict(zip(cols, row))
            vid = str(rec.get("video") or row[0] if "video" in cols else row[0])
            minutes = rec.get("estimatedMinutesWatched")
            avg = rec.get("averageViewDuration")
            pct = rec.get("averageViewPercentage")
            item = {}
            try:
                if minutes is not None:
                    item["watch_time_seconds"] = round(float(minutes) * 60, 2)
            except (TypeError, ValueError):
                pass
            try:
                if avg is not None:
                    item["average_view_duration_seconds"] = round(float(avg), 2)
            except (TypeError, ValueError):
                pass
            try:
                if pct is not None:
                    item["retention_percent"] = round(float(pct), 2)
            except (TypeError, ValueError):
                pass
            if item and vid:
                out[vid] = item
    except Exception:  # noqa: BLE001 - optional analytics never hide views, likes or comments
        return {}
    return out


# ------------------------------------------------------------------ Instagram (Instagram Login, professional accounts)
def _instagram_finish_fb(code: str) -> dict:
    """Facebook login: the code becomes the person's access token (swapped for a 60-day one and renewed weekly), which
    names the Instagram accounts they shared; every one of them is connected, and the first is returned."""
    cid, secret = app_keys("instagram")
    tok = _check(httpx.get(f"{FB}/oauth/access_token", params={
        "client_id": cid, "client_secret": secret, "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30),
        "Instagram sign-in").json()
    try:        # a person's token is swapped for a 60-day one; a business (system user) token never expires and stays as it is
        token = _fb_long(tok["access_token"], cid, secret)
    except Exception:  # noqa: BLE001
        token = tok["access_token"]
    ids, fb_user, scopes, page_ids = [], "", set(), []
    try:        # what was shared, from the token itself: Instagram accounts and Pages
        info = _check(httpx.get(f"{FB}/debug_token", params={"input_token": token, "access_token": f"{cid}|{secret}"}, timeout=30),
                      "Reading what was shared").json().get("data", {})
        fb_user = str(info.get("user_id") or "")
        scopes = set(info.get("scopes") or [])
        for g in info.get("granular_scopes") or []:
            sc = str(g.get("scope", ""))
            scopes.add(sc)
            if sc.startswith("instagram"):
                ids += [str(i) for i in g.get("target_ids") or []]
            elif sc.startswith("pages_"):
                page_ids += [str(i) for i in g.get("target_ids") or []]
    except Exception:  # noqa: BLE001
        pass
    fields = "instagram_business_account{id},connected_instagram_account{id}"
    pages = []
    try:        # the Pages the person manages, with the Instagram account linked to each
        pages = _check(httpx.get(f"{FB}/me/accounts", params={"fields": "id," + fields, "limit": 100, "access_token": token}, timeout=30),
                       "Reading the Instagram accounts").json().get("data", []) or []
    except Exception:  # noqa: BLE001
        pass
    seen = {str(p.get("id")) for p in pages}
    for pid in [p for p in dict.fromkeys(page_ids) if p not in seen][:20]:   # Pages shared through a business, not listed above
        try:
            pages.append(_check(httpx.get(f"{FB}/{pid}", params={"fields": "id," + fields, "access_token": token}, timeout=30),
                                "Reading a Page").json())
        except Exception:  # noqa: BLE001
            pass
    for p in pages:
        for k in ("instagram_business_account", "connected_instagram_account"):
            if (p.get(k) or {}).get("id"):
                ids.append(str(p[k]["id"]))
    ids = list(dict.fromkeys(ids))
    notes = []
    if not ids:     # a business (system user) sign-in: the Instagram account is an asset of that user, not behind a Page
        ids, notes = _ig_probe(token)
        if ids and ids[0] == "ig":      # only Instagram's own API knows this sign-in
            return _instagram_save(token)
    # what came back, for working out a failed connect (counts and permission names only, nothing personal)
    print(f"instagram connect: scopes={sorted(scopes)} pages={len(pages)} instagram={len(ids)} probe={notes}", flush=True)
    if not ids:
        why = f" (Meta shared: {', '.join(sorted(scopes)) or 'no permissions'}; Pages: {len(pages)}; {' '.join(notes)})"
        if scopes and not {"instagram_basic", "instagram_content_publish"} <= scopes:
            raise ValueError("Instagram was not shared. Connect again and leave every permission ticked." + why)
        if not pages:
            raise ValueError("No Instagram account was shared. Connect again and pick your Instagram account when Meta asks." + why)
        raise ValueError("The shared Facebook Page has no Instagram account linked. Link your Instagram Business or Creator "
                         "account to that Page (Instagram: Settings, Account type and tools, or the Page's settings), then connect again." + why)
    first = None
    for ig_id in ids[:5]:
        acc = _instagram_save_fb(token, ig_id, fb_user, scopes=sorted(scopes))
        first = first or acc
    return first


def _ig_probe(token: str):
    """Other places a sign-in can name its Instagram accounts. Returns (ids, notes): ids is ["ig"] when only
    Instagram's own API answers; notes say what each place returned (codes and counts only, nothing personal)."""
    ids, notes = [], []
    sub = "id,instagram_business_account{id},connected_instagram_account{id}"
    tries = [("me", f"{FB}/me", {"fields": "id"}),
             # where Meta's Unified login (every app made since late 2026) lists the Instagram accounts it shared
             ("assigned_ig", f"{FB}/me/assigned_instagram_accounts", {"fields": "id", "limit": 100}),
             ("assigned_pages", f"{FB}/me/assigned_pages", {"fields": sub}),
             ("ig_accounts", f"{FB}/me/instagram_accounts", {"fields": "id"}),
             ("ig_business", f"{FB}/me/instagram_business_accounts", {"fields": "id"})]
    for name, url, params in tries:
        try:
            r = httpx.get(url, params={**params, "access_token": token}, timeout=20)
        except Exception:  # noqa: BLE001
            notes.append(f"{name}:x"); continue
        try:
            j = r.json() or {}
        except Exception:  # noqa: BLE001
            j = {}
        if r.status_code >= 400:
            notes.append(f"{name}:{(j.get('error') or {}).get('code', r.status_code)}"); continue
        rows = j.get("data") if isinstance(j.get("data"), list) else None
        notes.append(f"{name}:{len(rows) if rows is not None else 'ok'}")
        for row in rows or []:
            if name == "assigned_pages":
                ids += [str((row.get(k) or {}).get("id")) for k in ("instagram_business_account", "connected_instagram_account")
                        if (row.get(k) or {}).get("id")]
            elif row.get("id"):
                ids.append(str(row["id"]))
    if not ids:
        try:
            r = httpx.get(f"{IG}/me", params={"fields": "user_id"}, headers={"Authorization": f"Bearer {token}"}, timeout=20)
            notes.append(f"instagram_api:{r.status_code}")
            if r.status_code < 400 and r.json().get("user_id"):
                return ["ig"], notes
        except Exception:  # noqa: BLE001
            notes.append("instagram_api:x")
    return list(dict.fromkeys(ids)), notes


def _fb_long(token: str, cid: str = "", secret: str = "") -> str:
    """A short-lived Facebook token swapped for a long-lived (60 day) one; the same call renews a long-lived one."""
    if not cid:
        cid, secret = app_keys("instagram")
    r = _check(httpx.get(f"{FB}/oauth/access_token", params={"grant_type": "fb_exchange_token", "client_id": cid,
                                                            "client_secret": secret, "fb_exchange_token": token}, timeout=30),
               "Keeping the Instagram sign-in").json()
    return r.get("access_token") or token


def _instagram_save_fb(token: str, ig_id: str, fb_user: str = "", scopes=None, expires_in=None) -> dict:
    # account_type only exists on Instagram's own API; asking Facebook's for it fails the whole read
    me = _check(httpx.get(f"{FB}/{ig_id}", params={"fields": "id,username", "access_token": token}, timeout=30),
                "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    now = time.time()
    uid = str(me.get("id") or ig_id)
    username = str(me.get("username") or uid)
    acc = {"id": f"ig_{uid}", "platform": "instagram", "provider": "instagram", "provider_account_id": uid,
           "api": "facebook", "name": "@" + username, "display_name": username, "handle": "@" + username,
           "added": now, "user_id": uid, "token": token, "token_time": now,
           "fb_user": fb_user, "scopes": sorted(scopes or []),
           "last_validated": now, "connection_status": "connected", "last_error": "",
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    if expires_in:
        acc["expires"] = now + int(expires_in) - 60
    _put(acc)
    return acc


def meta_user(signed_request: str) -> str:
    """The Facebook user id inside a signed request from Meta (the removal and deletion callbacks), after checking
    it was signed with this app's secret. Raises ValueError if it was not."""
    try:
        sig, payload = (signed_request or "").split(".", 1)
        want = base64.urlsafe_b64encode(hmac.new(app_keys("instagram")[1].encode(), payload.encode(), hashlib.sha256).digest()).rstrip(b"=")
        if not hmac.compare_digest(sig.encode(), want):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(data["user_id"])
    except Exception:  # noqa: BLE001
        raise ValueError("That request was not signed by Meta.") from None


def forget_facebook_user(fb_user: str) -> int:
    """Remove every Instagram account connected by this Facebook person, for whoever in PeakCut connected it."""
    if not fb_user:
        return 0
    n = 0
    users = config.DATA_DIR / "users"
    for d in users.iterdir() if users.is_dir() else []:
        f = d / "accounts" / "accounts.json"
        try:
            items = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        keep = [a for a in items if not (a.get("platform") == "instagram" and a.get("fb_user") == fb_user)]
        if len(keep) != len(items):
            with _lock:
                _atomic_write(f, json.dumps([_seal_account(a) for a in keep], indent=1).encode())
            n += len(items) - len(keep)
    return n


def _instagram_finish(code: str) -> dict:
    if ig_config():
        return _instagram_finish_fb(code)
    cid, secret = app_keys("instagram")
    short = _check(httpx.post("https://api.instagram.com/oauth/access_token", data={
        "client_id": cid, "client_secret": secret, "grant_type": "authorization_code",
        "redirect_uri": redirect_for("instagram"), "code": code}, timeout=30), "Instagram sign-in").json()
    if isinstance(short.get("data"), list) and short["data"]:
        short = short["data"][0]
    if "instagram_business_content_publish" not in str(short.get("permissions", "instagram_business_content_publish")):
        raise ValueError("Cut it by Ai With Atif needs permission to publish. Connect again and leave every box ticked.")
    long = _check(httpx.get(f"{IG}/access_token", params={"grant_type": "ig_exchange_token", "client_secret": secret,
                                                         "access_token": short["access_token"]}, timeout=30),
                  "Keeping the Instagram sign-in").json()
    perm = str(short.get("permissions") or IG_SCOPES)
    return _instagram_save(long["access_token"], scopes=[p.strip() for p in perm.split(",") if p.strip()],
                           expires_in=long.get("expires_in"))



def _instagram_save(token: str, scopes=None, expires_in=None) -> dict:
    me = _check(httpx.get(f"{IG}/me", params={"fields": "user_id,username,account_type"},
                          headers={"Authorization": f"Bearer {token}"}, timeout=30), "Reading the Instagram account").json()
    kind = str(me.get("account_type") or "")
    now = time.time()
    uid, username = str(me["user_id"]), str(me["username"])
    acc = {"id": f"ig_{uid}", "platform": "instagram", "provider": "instagram", "provider_account_id": uid,
           "name": "@" + username, "display_name": username, "handle": "@" + username,
           "added": now, "user_id": uid, "token": token, "token_time": now,
           "scopes": sorted(scopes or []), "last_validated": now, "connection_status": "connected",
           "last_error": "",
           "detail": {"BUSINESS": "Business account", "MEDIA_CREATOR": "Creator account"}.get(kind.upper(), "")}
    if expires_in:
        acc["expires"] = now + int(expires_in) - 60
    _put(acc)
    return acc


def instagram_add(token: str) -> dict:
    """An account added with a token pasted from the Meta app dashboard (older way; Connect is the normal one)."""
    return _instagram_save(token.strip())


def _ig_host(acc) -> str:
    return FB if acc.get("api") == "facebook" else IG


def _ig_token(acc) -> str:
    if acc.get("api") == "facebook":
        if time.time() - acc.get("token_time", 0) > 7 * 86400:      # renewed weekly, so it never lapses while PeakCut is used
            try:
                now = time.time()
                acc.update(token=_fb_long(_token_field(acc, "token")), token_time=now, last_refresh_at=now,
                           last_validated=now, needs_reconnect=False, connection_status="connected", last_error="")
                _put(acc)
            except Exception as e:  # noqa: BLE001 - keep using the current token until it truly expires
                acc.update(needs_reconnect=True, connection_status="needs_reconnect", last_error=_redact(e))
                try:
                    _put(acc)
                except Exception:  # noqa: BLE001
                    pass
        return _token_field(acc, "token")
    if time.time() - acc.get("token_time", 0) > 7 * 86400:  # tokens last 60 days; refresh weekly
        try:
            r = _check(httpx.get(f"{IG}/refresh_access_token", params={"grant_type": "ig_refresh_token"},
                                 headers={"Authorization": f"Bearer {_token_field(acc, 'token')}"}, timeout=30), "Refreshing").json()
            now = time.time()
            acc.update(token=r["access_token"], token_time=now, last_refresh_at=now, last_validated=now,
                       needs_reconnect=False, connection_status="connected", last_error="")
            _put(acc)
        except Exception as e:  # noqa: BLE001 - keep using the current token until it truly expires
            acc.update(needs_reconnect=True, connection_status="needs_reconnect", last_error=_redact(e))
            try:
                _put(acc)
            except Exception:  # noqa: BLE001
                pass
    return _token_field(acc, "token")


def instagram_upload(acc, path: Path, caption: str, job_id: str = ""):
    """A Reel. On a public site Instagram fetches the clip from a one-hour signed link; on a computer it cannot
    reach, the file is sent instead (only possible for some app types)."""
    if _publish_guard("instagram") == "dry_run":
        return "dry-run-instagram", ""
    token = _ig_token(acc)
    auth = {"Authorization": f"Bearer {token}"}
    uid, IG = acc["user_id"], _ig_host(acc)
    reachable = config.PUBLIC_URL.startswith("https://") and not any(h in config.PUBLIC_URL for h in ("localhost", "127.0.0.1", "[::1]", ".local", ".test"))
    if reachable and job_id:
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "video_url": clip_link(job_id, path.name),
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram post").json()
    else:
        box = _check(httpx.post(f"{IG}/{uid}/media", data={"media_type": "REELS", "upload_type": "resumable",
                                                           "caption": caption[:2200], "share_to_feed": "true"},
                                headers=auth, timeout=60), "Starting the Instagram upload").json()
        with path.open("rb") as f:
            _check(httpx.post(f"{IG_UPLOAD}/{box['id']}", content=f.read(),
                              headers={"Authorization": f"OAuth {token}", "offset": "0",
                                       "file_size": str(path.stat().st_size)}, timeout=900),
                   "Uploading to Instagram (posting from a computer needs a public https address)")
    for _ in range(90):
        st = _check(httpx.get(f"{IG}/{box['id']}", params={"fields": "status_code,status"}, headers=auth, timeout=30),
                    "Checking the Instagram upload").json()
        if st.get("status_code") in ("FINISHED", "PUBLISHED"):
            break
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram rejected the video: {st.get('status', st['status_code'])}")
        time.sleep(6)
    else:
        raise RuntimeError("Instagram took too long to process the video.")
    pub = _check(httpx.post(f"{IG}/{uid}/media_publish", data={"creation_id": box["id"]}, headers=auth, timeout=60),
                 "Publishing on Instagram").json()
    link = ""
    try:
        link = httpx.get(f"{IG}/{pub['id']}", params={"fields": "permalink"}, headers=auth, timeout=30).json().get("permalink", "")
    except Exception:  # noqa: BLE001
        pass
    return pub["id"], link


def instagram_views(acc, media_id: str):
    r = httpx.get(f"{_ig_host(acc)}/{media_id}/insights", params={"metric": "views"},
                  headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
    if r.status_code != 200:
        return None
    data = r.json().get("data", [])
    return int(data[0]["values"][0]["value"]) if data else None


def instagram_metrics(acc, media_id: str) -> dict:
    """Views plus optional likes/comments from Instagram when the API reports them."""
    out = {}
    v = instagram_views(acc, media_id)
    if v is not None:
        out["views"] = int(v)
    try:
        r = httpx.get(f"{_ig_host(acc)}/{media_id}", params={"fields": "like_count,comments_count"},
                      headers={"Authorization": f"Bearer {_ig_token(acc)}"}, timeout=30)
        if r.status_code == 200:
            data = r.json() or {}
            for name, key in (("likes", "like_count"), ("comments", "comments_count")):
                if data.get(key) is not None:
                    out[name] = int(data[key])
    except Exception:  # noqa: BLE001 - optional counts never hide views
        pass
    return out


# ------------------------------------------------------------------ TikTok (Login Kit + Content Posting API)
def _tt(r, what):
    """TikTok answers with an "error" object even on success; anything but "ok" is a failure."""
    try:
        data = r.json()
    except ValueError:
        data = {}
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    if r.status_code >= 400 or (err and err.get("code") not in (None, "ok")) or (isinstance(data.get("error"), str)):
        code = err.get("code") or data.get("error") or r.status_code
        msg = err.get("message") or data.get("error_description") or r.text[:200]
        e = RuntimeError(f"{what} failed ({code}): {msg}")
        e.code = code
        raise e
    return data


def _tt_tokens(form: dict) -> dict:
    cid, secret = app_keys("tiktok")
    return _tt(httpx.post(f"{TT}/oauth/token/", data={"client_key": cid, "client_secret": secret, **form},
                          headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "TikTok sign-in")


def _tiktok_finish(code: str) -> dict:
    tok = _tt_tokens({"code": code, "grant_type": "authorization_code", "redirect_uri": redirect_for("tiktok")})
    if "video.publish" not in str(tok.get("scope", "")):
        raise ValueError("Cut it by Ai With Atif needs permission to post videos. Connect again and allow posting.")
    now = time.time()
    scopes = [p.strip() for p in re.split(r"[\s,]+", str(tok.get("scope", ""))) if p.strip()]
    acc = {"id": f"tt_{tok['open_id']}", "platform": "tiktok", "provider": "tiktok",
           "provider_account_id": str(tok["open_id"]), "name": "TikTok account", "added": now,
           "open_id": tok["open_id"], "access_token": tok["access_token"], "refresh_token": tok["refresh_token"],
           "scope": str(tok.get("scope", "")), "scopes": scopes,
           "expires": now + int(tok.get("expires_in", 7200)) - 120,
           "last_validated": now, "connection_status": "connected", "last_error": ""}
    try:
        info = _tiktok_creator(acc)
        username = str(info.get("creator_username") or "")
        nickname = str(info.get("creator_nickname") or "")
        acc["name"] = "@" + username if username else (nickname or acc["name"])
        acc["handle"] = "@" + username if username else ""
        acc["display_name"] = nickname or username or acc["name"]
    except Exception:  # noqa: BLE001 - the name is only for showing
        pass
    _put(acc)
    return acc


def _tt_token(acc) -> str:
    if acc.get("expires", 0) > time.time():
        return _token_field(acc, "access_token")
    try:
        old_refresh = _token_field(acc, "refresh_token")
        tok = _tt_tokens({"grant_type": "refresh_token", "refresh_token": old_refresh})
    except Exception as e:  # mark only this connection; other accounts keep working
        acc.update(needs_reconnect=True, connection_status="needs_reconnect", last_error=_redact(e))
        try:
            _put(acc)
        except Exception:  # noqa: BLE001
            pass
        raise
    # every refresh hands out a new refresh token and retires the old one: keep the new one straight away
    now = time.time()
    acc.update(access_token=tok["access_token"], refresh_token=tok.get("refresh_token", old_refresh),
               expires=now + int(tok.get("expires_in", 7200)) - 120, last_refresh_at=now,
               last_validated=now, needs_reconnect=False, connection_status="connected", last_error="")
    _put(acc)
    return tok["access_token"]


def _tt_post(acc, path_, body, what):
    return _tt(httpx.post(f"{TT}{path_}", json=body, timeout=60,
                          headers={"Authorization": f"Bearer {_tt_token(acc)}", "Content-Type": "application/json; charset=UTF-8"}),
               what).get("data") or {}


def _tiktok_creator(acc) -> dict:
    return _tt_post(acc, "/post/publish/creator_info/query/", {}, "Reading the TikTok account")


def tiktok_metrics(acc, ids: list) -> dict:
    """Reported counts for TikTok videos: views, likes, comments and shares when the API gives them."""
    ids = [str(x) for x in ids if x]
    if not ids:
        return {}
    data = _tt_post(acc, "/video/query/?fields=id,view_count,like_count,comment_count,share_count",
                    {"filters": {"video_ids": ids[:20]}}, "Checking TikTok views")
    out = {}
    for item in data.get("videos") or []:
        vid = str(item.get("id") or "")
        if not vid:
            continue
        row = {}
        for name, key in (("views", "view_count"), ("likes", "like_count"), ("comments", "comment_count"),
                          ("shares", "share_count")):
            if item.get(key) is not None:
                try:
                    row[name] = int(item[key])
                except (TypeError, ValueError):
                    pass
        if row:
            out[vid] = row
    return out


def tiktok_views(acc, ids: list) -> dict:
    """Reported view count per TikTok video."""
    return {vid: row["views"] for vid, row in tiktok_metrics(acc, ids).items() if "views" in row}


# PeakCut's visibility setting -> what TikTok calls it, best first
TT_PRIVACY = {"public": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "MUTUAL_FOLLOW_FRIENDS"],
              "unlisted": ["MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"], "private": ["SELF_ONLY"]}


def _tt_chunks(size: int) -> tuple:
    """(chunk size, how many). Up to 64 MB goes in one piece; bigger files in 10 MB pieces, the last one taking the rest."""
    if size <= 64_000_000:
        return size, 1
    return 10_000_000, size // 10_000_000


def tiktok_upload(acc, path: Path, caption: str, privacy: str = "public"):
    if _publish_guard("tiktok") == "dry_run":
        return "dry-run-tiktok", ""
    info = _tiktok_creator(acc)
    options = info.get("privacy_level_options") or ["SELF_ONLY"]
    level = next((p for p in TT_PRIVACY.get(privacy, ["SELF_ONLY"]) if p in options), "SELF_ONLY" if "SELF_ONLY" in options else options[0])
    size = path.stat().st_size
    chunk, count = _tt_chunks(size)

    def init(lv):
        return _tt_post(acc, "/post/publish/video/init/", {
            "post_info": {"title": caption[:2200], "privacy_level": lv, "disable_duet": False, "disable_comment": False,
                          "disable_stitch": False, "video_cover_timestamp_ms": 1000},
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk, "total_chunk_count": count}},
            "Starting the TikTok post")
    note = ""
    try:
        box = init(level)
    except RuntimeError as e:
        # A TikTok app that has not passed TikTok's review can only post privately: post privately, and say so.
        if "unaudited" not in str(getattr(e, "code", "")) or level == "SELF_ONLY" or "SELF_ONLY" not in options:
            raise
        level, note = "SELF_ONLY", "Posted as private: this server's TikTok app hasn't passed TikTok's review yet."
        box = init(level)
    with path.open("rb") as f:
        for n in range(count):
            first = n * chunk
            last = size - 1 if n == count - 1 else first + chunk - 1
            part = f.read(last - first + 1)
            r = httpx.put(box["upload_url"], content=part, timeout=900, headers={
                "Content-Type": "video/mp4", "Content-Length": str(len(part)), "Content-Range": f"bytes {first}-{last}/{size}"})
            if r.status_code not in (200, 201, 206):
                raise RuntimeError(f"Uploading to TikTok failed ({r.status_code}): {r.text[:200]}")
    for _ in range(120):
        st = _tt_post(acc, "/post/publish/status/fetch/", {"publish_id": box["publish_id"]}, "Checking the TikTok post")
        if st.get("status") == "PUBLISH_COMPLETE":
            break
        if st.get("status") == "FAILED":
            raise RuntimeError(f"TikTok did not publish the video: {st.get('fail_reason') or 'no reason given'}")
        time.sleep(5)
    else:
        raise RuntimeError("TikTok took too long to publish the video.")
    ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
    user = info.get("creator_username") or ""
    url = f"https://www.tiktok.com/@{user}/video/{ids[0]}" if ids and user else ""
    if note:
        acc["detail"] = "Posts are private until this server's TikTok app is reviewed"
        _put(acc)
    return str(ids[0]) if ids else box["publish_id"], url
