"""Bulk connect links: one secure owner link lets many social accounts be connected.

The raw link token is never written to disk in plain text. Only its SHA-256 hash and an encrypted copy
(for the owner's copy button) are stored. OAuth states for this flow are short-lived, hashed and single use.
A link can only start OAuth for its owner, only for its allowed platforms, and only until it expires,
is revoked or reaches its connection limit.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import config, crypto

PLATFORMS = ("youtube", "instagram", "tiktok", "twitch")
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok", "twitch": "Twitch"}
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,80}$")
STATE_RE = re.compile(r"^[A-Za-z0-9_-]{32,80}$")
STATE_SECONDS = 900
_lock = threading.RLock()


def _file() -> Path:
    return config.DATA_DIR / "connect_links.json"


def _read() -> dict:
    f = _file()
    try:
        data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    links = [x for x in data.get("links") or [] if isinstance(x, dict)]
    states = [x for x in data.get("states") or [] if isinstance(x, dict)]
    return {"links": links, "states": states}


def _write(data: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    os.replace(tmp, f)


def _hash(value: str) -> str:
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def _cleanup(data: dict, now: float) -> None:
    data["states"] = [s for s in data.get("states") or [] if float(s.get("expires") or 0) > now]


def _status(row: dict, now: float = None) -> str:
    now = time.time() if now is None else now
    if row.get("revoked_at"):
        return "revoked"
    if float(row.get("expires_at") or 0) <= now:
        return "expired"
    if len(row.get("connected") or []) >= int(row.get("max_connections") or 0):
        return "full"
    return "active"


def _url_for(row: dict) -> str:
    try:
        token = crypto.decrypt_text(str(row.get("token_enc") or ""))
    except Exception:  # noqa: BLE001 - a lost key only hides the copy button
        return ""
    if not TOKEN_RE.fullmatch(token or ""):
        return ""
    return config.PUBLIC_URL.rstrip("/") + "/connect/" + token


def link_path(row: dict):
    """The path part of this link's public address, or '' if the stored token cannot be opened."""
    url = _url_for(row)
    if not url:
        return ""
    try:
        from urllib.parse import urlparse
        path = urlparse(url).path
    except ValueError:
        return ""
    return path if path.startswith("/connect/") else ""


def _public(row: dict, now: float = None) -> dict:
    """Safe view for the owner's dashboard and the public link page. No owner id or token data."""
    now = time.time() if now is None else now
    connected = [dict(x) for x in (row.get("connected") or []) if isinstance(x, dict)]
    return {"id": row.get("id", ""), "label": row.get("label", ""),
            "platforms": [p for p in (row.get("platforms") or []) if p in PLATFORMS],
            "created_at": float(row.get("created_at") or 0), "expires_at": float(row.get("expires_at") or 0),
            "max_connections": int(row.get("max_connections") or 1), "connections": len(connected),
            "connected": connected[-20:], "last_used_at": float(row.get("last_used_at") or 0),
            "revoked_at": float(row.get("revoked_at") or 0), "status": _status(row, now),
            "reached_limit": len(connected) >= int(row.get("max_connections") or 1)}


def _audit(event: str, **kw) -> None:
    try:
        from . import opslog
        opslog.write(event, **kw)
    except Exception:  # noqa: BLE001 - audit must not block a security action
        pass


def create_link(uid: str, label: str = "", platforms=None, expires_hours=24, max_connections=100,
                admin: bool = False) -> dict:
    uid = str(uid or "").strip()
    if not uid:
        raise ValueError("A signed-in owner is needed to make a connect link.")
    plats = []
    for p in (platforms if platforms is not None else PLATFORMS):
        p = str(p or "").strip().lower()
        if p not in PLATFORMS:
            raise ValueError("Pick YouTube, Instagram, TikTok or Twitch.")
        if p not in plats:
            plats.append(p)
    if not plats:
        raise ValueError("Pick at least one platform for the link.")
    from . import accounts
    for p in plats:
        if not accounts.app_open(p) and not admin:
            raise ValueError(f"{PLATFORM_NAMES[p]} is kept to testers only right now. Only an admin can make a link for it.")
    try:
        hours = int(expires_hours if expires_hours is not None else 24)
    except (TypeError, ValueError):
        raise ValueError("Expiry must be a whole number of hours.") from None
    if not 1 <= hours <= 168:
        raise ValueError("Link expiry must be between 1 and 168 hours.")
    try:
        cap = int(max_connections if max_connections is not None else 100)
    except (TypeError, ValueError):
        raise ValueError("Connection limit must be a whole number.") from None
    if not 1 <= cap <= 500:
        raise ValueError("Connection limit must be between 1 and 500.")
    label = re.sub(r"\s+", " ", str(label or "")).strip()[:80]
    now = time.time()
    token = secrets.token_urlsafe(32)
    row = {"id": "cl_" + secrets.token_urlsafe(12), "user": uid, "label": label, "platforms": plats,
           "created_at": now, "expires_at": now + hours * 3600, "max_connections": cap,
           "token_hash": _hash(token), "token_enc": crypto.encrypt_text(token),
           "connections": [], "connected": [], "last_used_at": 0, "revoked_at": 0}
    with _lock:
        data = _read()
        _cleanup(data, now)
        data["links"].append(row)
        _write(data)
    _audit("connect_link_created", user=uid, link=row["id"], platforms=plats, max_connections=cap,
           expires_at=row["expires_at"])
    out = _public(row)
    out["url"] = _url_for(row)
    return out


def list_links(uid: str) -> list:
    now = time.time()
    with _lock:
        rows = [r for r in _read()["links"] if r.get("user") == uid]
    rows.sort(key=lambda r: -float(r.get("created_at") or 0))
    out = []
    for r in rows:
        row = _public(r, now)
        row["url"] = _url_for(r)
        out.append(row)
    return out


def get_owned(uid: str, link_id: str) -> dict:
    with _lock:
        row = next((r for r in _read()["links"] if r.get("id") == link_id and r.get("user") == uid), None)
    if not row:
        raise LookupError("That connect link was not found.")
    return row


def link_url(uid: str, link_id: str) -> dict:
    row = get_owned(uid, link_id)
    now = time.time()
    out = _public(row, now)
    out["url"] = _url_for(row)
    return out


def revoke_link(uid: str, link_id: str) -> dict:
    now = time.time()
    with _lock:
        data = _read()
        row = next((r for r in data["links"] if r.get("id") == link_id and r.get("user") == uid), None)
        if not row:
            raise LookupError("That connect link was not found.")
        if not row.get("revoked_at"):
            row["revoked_at"] = now
        data["states"] = [s for s in data.get("states") or [] if s.get("link_id") != link_id]
        _write(data)
    _audit("connect_link_revoked", user=uid, link=link_id)
    return {"ok": True, **_public(row, now)}


def _by_token(token: str):
    token = str(token or "").strip()
    if not TOKEN_RE.fullmatch(token):
        return None
    want = _hash(token)
    with _lock:
        data = _read()
        row = next((r for r in data["links"] if hmac.compare_digest(str(r.get("token_hash") or ""), want)), None)
    return dict(row) if row else None


def resolve_token(token: str):
    """Internal row for a raw link token, or None. The caller must not return owner or token fields to a browser."""
    return _by_token(token)


def public_link(token: str) -> dict:
    """Public view of a link from its raw token, or None when the token is not valid."""
    row = _by_token(token)
    if not row:
        return None
    out = _public(row)
    out["platform_names"] = [PLATFORM_NAMES.get(p, p) for p in out["platforms"]]
    return out


def start_state(token: str, platform: str, admin: bool = False):
    """Create a single-use OAuth state for an active link. Returns (state, link row) or raises ValueError."""
    platform = str(platform or "").strip().lower()
    if platform not in PLATFORMS:
        raise LookupError("Unknown platform.")
    now = time.time()
    with _lock:
        data = _read()
        _cleanup(data, now)
        token = str(token or "").strip()
        if not TOKEN_RE.fullmatch(token):
            raise LookupError("This connect link is not valid.")
        want = _hash(token)
        row = next((r for r in data["links"] if hmac.compare_digest(str(r.get("token_hash") or ""), want)), None)
        if not row:
            raise LookupError("This connect link is not valid.")
        if platform not in (row.get("platforms") or []):
            raise ValueError("This link is not allowed to connect " + PLATFORM_NAMES.get(platform, platform) + ".")
        state = _status(row, now)
        if state == "revoked":
            raise ValueError("This connect link was turned off. Ask the owner for a new link.")
        if state == "expired":
            raise ValueError("This connect link has expired. Ask the owner for a new link.")
        if state == "full":
            raise ValueError("This connect link has reached its account limit. Ask the owner for a new link.")
        from . import accounts
        if not accounts.app_open(platform) and not (admin and accounts.user_is_admin(str(row.get("user") or ""))):
            raise ValueError(f"{PLATFORM_NAMES[platform]} is kept to testers only right now. Only an admin can use a link for it.")
        raw = secrets.token_urlsafe(32)
        data["states"].append({"hash": _hash(raw), "link_id": row["id"], "user": row.get("user"),
                               "platform": platform, "created": now, "expires": now + STATE_SECONDS})
        _write(data)
    return raw, dict(row)


def consume_state(state: str, platform: str):
    """Take a link OAuth state once. Returns the link row, or None if it is not a live link state."""
    state = str(state or "").strip()
    platform = str(platform or "").strip().lower()
    if not STATE_RE.fullmatch(state):
        return None
    now = time.time()
    want = _hash(state)
    with _lock:
        data = _read()
        _cleanup(data, now)
        found = next((s for s in data["states"] if hmac.compare_digest(str(s.get("hash") or ""), want)), None)
        if not found:
            return None
        data["states"] = [s for s in data["states"] if s is not found]
        _write(data)
    if found.get("platform") != platform or float(found.get("expires") or 0) <= now:
        return None
    with _lock:
        row = next((r for r in _read()["links"] if r.get("id") == found.get("link_id")), None)
    return dict(row) if row else None


def peek_link(link_id: str):
    with _lock:
        row = next((r for r in _read()["links"] if r.get("id") == link_id), None)
    return dict(row) if row else None


def ensure_active(link_id: str) -> dict:
    row = peek_link(link_id)
    if not row:
        raise LookupError("This connect link is not valid.")
    status = _status(row)
    if status == "revoked":
        raise ValueError("This connect link was turned off. Ask the owner for a new link.")
    if status == "expired":
        raise ValueError("This connect link has expired. Ask the owner for a new link.")
    if status == "full":
        raise ValueError("This connect link has reached its account limit. Ask the owner for a new link.")
    return row


def remaining(link_id: str) -> int:
    row = peek_link(link_id) or {}
    return max(0, int(row.get("max_connections") or 0) - len(row.get("connected") or []))


def record_accounts(link_id: str, accounts: list, pending_ids=None) -> dict:
    """Remember accounts saved through a link and count unique provider accounts toward its limit."""
    now = time.time()
    with _lock:
        data = _read()
        row = next((r for r in data["links"] if r.get("id") == link_id), None)
        if not row:
            raise LookupError("This connect link is not valid.")
        rows = [dict(x) for x in (row.get("connected") or []) if isinstance(x, dict)]
        for acc in accounts:
            if not isinstance(acc, dict):
                continue
            aid = str(acc.get("id") or "")
            platform = str(acc.get("platform") or "")
            payout = {"platform": platform, "account_id": aid, "provider_account_id": str(acc.get("provider_account_id") or ""),
                      "name": str(acc.get("name") or "")[:120], "connected_at": now}
            old = next((x for x in rows if x.get("account_id") == aid), None)
            if old:
                old.update(payout)
            else:
                rows.append(payout)
        row["connected"] = rows[-500:]
        row["connections"] = len(rows)
        row["last_used_at"] = now
        _write(data)
    return _public(row, now)
