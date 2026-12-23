"""One common contract for each social platform adapter, plus the capability registry.

Every official platform call lives in accounts.py. This module gives those calls one shape (the adapter contract),
declares what each platform can really do, and adds the Twitch scaffold (official OAuth + Helix channel metadata,
no arbitrary video upload). A capability is only true here when code exists for it and tests cover it; the
`live_verified` flag stays false until a real platform smoke test is run by the owner.
"""
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import accounts, config, ctx, errors

TWITCH_AUTH = "https://id.twitch.tv/oauth2/authorize"
TWITCH_TOKEN = "https://id.twitch.tv/oauth2/token"
TWITCH_HELIX = "https://api.twitch.tv/helix"
TWITCH_SCOPES = "user:read:email"

VIDEO_SUFFIXES = (".mp4", ".mov", ".mkv", ".webm", ".m4v")

# Only implemented capabilities are marked true.
CAPABILITIES = {
    "youtube": {
        "connect": True, "discover_accounts": True, "upload_video": True, "schedule": True, "status": True,
        "analytics": True, "scopes": accounts.YT_SCOPES.split(), "live_verified": False,
    },
    "instagram": {
        "connect": True, "discover_accounts": True, "professional_accounts_only": True,
        "publish_reels": True, "publish_images": False, "publish_stories": False, "status": True,
        "scopes": accounts.IG_SCOPES.split(","), "live_verified": False,
    },
    "tiktok": {
        "connect": True, "discover_accounts": True, "publish_video": True, "publish_photos": False,
        "status": True, "public_posting_requires_approval": True, "scopes": accounts.TT_SCOPES.split(","),
        "live_verified": False,
    },
    "twitch": {
        "connect": True, "discover_accounts": True, "channel_metadata": True, "live_clip_creation": True,
        "arbitrary_video_upload": False, "scopes": TWITCH_SCOPES.split(" "), "live_verified": False,
    },
}

# Instagram account types that may use the official publishing API.
IG_PROFESSIONAL = ("BUSINESS", "MEDIA_CREATOR", "CREATOR")


def capabilities_public() -> dict:
    """Safe copy of the registry for the dashboard and agents."""
    return {name: dict(caps) for name, caps in CAPABILITIES.items()}


def supports_publish(platform: str) -> bool:
    """Can this platform accept a clip upload through PeakCut today?"""
    caps = CAPABILITIES.get(str(platform or "")) or {}
    return bool(caps.get("upload_video") or caps.get("publish_video") or caps.get("publish_reels"))


def normalize_error(error, *, platform: str = "", account_id: str = "") -> dict:
    """Provider-neutral error shape. Never includes a token or a raw stack trace."""
    exc = error if isinstance(error, BaseException) else RuntimeError(str(error))
    code = errors.classify_exception(exc)
    retry_after = 0
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) or {}
    try:
        retry_after = int(float(headers.get("Retry-After") or headers.get("retry-after") or 0))
    except (TypeError, ValueError):
        retry_after = 0
    provider_code = str(getattr(exc, "code", "") or "")[:80]
    if not provider_code:
        match = __import__("re").search(r"(?:failed|error)\s*\((\w+)\)", str(exc or ""))
        provider_code = match.group(1)[:80] if match else ""
    return {"message": errors.safe_message(exc), "code": code, "provider_code": provider_code,
            "retryable": bool(errors.is_retryable(code)), "retry_after": retry_after,
            "platform": str(platform or "")[:20], "account_id": str(account_id or "")[:60],
            "correlation_id": ctx.request_id()}


# ------------------------------------------------------------------ Twitch scaffold (official OAuth + Helix)
def twitch_keys() -> tuple:
    return ((config.env("PEAKCUT_TWITCH_CLIENT_ID") or "").strip(),
            (config.env("PEAKCUT_TWITCH_CLIENT_SECRET") or "").strip())


def twitch_redirect() -> str:
    return f"{config.PUBLIC_URL}/oauth/twitch/callback"


def twitch_authorization_url(state: str) -> str:
    cid, secret = twitch_keys()
    if not (cid and secret):
        raise ValueError("Twitch is not set up on this server yet. Add PEAKCUT_TWITCH_CLIENT_ID and "
                         "PEAKCUT_TWITCH_CLIENT_SECRET.")
    return TWITCH_AUTH + "?" + urlencode({"client_id": cid, "redirect_uri": twitch_redirect(),
                                          "response_type": "code", "scope": TWITCH_SCOPES, "state": state})


def twitch_exchange(code: str) -> dict:
    cid, secret = twitch_keys()
    r = httpx.post(TWITCH_TOKEN, data={"client_id": cid, "client_secret": secret, "code": code,
                                       "grant_type": "authorization_code", "redirect_uri": twitch_redirect()},
                   timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"Twitch sign-in failed ({r.status_code})")
    data = r.json() or {}
    if not data.get("access_token"):
        raise ValueError("Twitch did not return a sign-in token. Try again.")
    scopes = accounts.granted_scopes({"scope": data.get("scope")}) or TWITCH_SCOPES.split()
    return {"access_token": data["access_token"], "refresh_token": data.get("refresh_token", ""),
            "expires_in": int(data.get("expires_in") or 0), "scope": " ".join(scopes), "scopes": scopes,
            "expires": time.time() + int(data.get("expires_in") or 3600) - 60}


def twitch_channel(access_token: str) -> dict:
    """Official Helix channel identity for a Twitch token. Returns one discovered account candidate."""
    cid, _ = twitch_keys()
    r = httpx.get(f"{TWITCH_HELIX}/users", headers={"Client-Id": cid, "Authorization": f"Bearer {access_token}"},
                  timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"Reading the Twitch channel failed ({r.status_code})")
    rows = (r.json() or {}).get("data") or []
    if not rows:
        raise ValueError("That Twitch sign-in has no channel.")
    row = rows[0]
    login = str(row.get("login") or "")
    return {"id": f"tw_{row.get('id')}", "provider_account_id": str(row.get("id") or ""), "platform": "twitch",
            "name": str(row.get("display_name") or login or "Twitch channel"),
            "display_name": str(row.get("display_name") or login or "Twitch channel"),
            "login": login, "handle": "@" + login if login else ""}


# ------------------------------------------------------------------ the adapter contract
class ProviderAdapter:
    """The adapter contract for one platform. Unsupported actions raise a clear error."""

    platform = ""

    def __init__(self, platform: str):
        if platform not in CAPABILITIES:
            raise ValueError("Unknown platform.")
        self.platform = platform

    def capabilities(self) -> dict:
        return dict(CAPABILITIES[self.platform])

    def get_authorization_url(self, state: str, profile: bool = False, login_hint: str = "") -> str:
        if self.platform == "twitch":
            return twitch_authorization_url(state)
        return accounts.authorization_url(self.platform, state, profile=profile, login_hint=login_hint)

    def exchange_authorization_code(self, code: str) -> dict:
        if self.platform == "twitch":
            grant = twitch_exchange(code)
            candidate = twitch_channel(grant["access_token"])
            return {"credential": grant, "accounts": [candidate]}
        account = accounts.finish_code(self.platform, code)
        return {"credential": account, "accounts": [_account_candidate(account)]}

    def refresh_credential(self, account: dict) -> dict:
        """Refresh and persist the sign-in token for this account. Returns the updated account dict."""
        acc = account if isinstance(account, dict) else {}
        if self.platform == "youtube":
            accounts._yt_token(acc)
        elif self.platform == "tiktok":
            accounts._tt_token(acc)
        elif self.platform == "instagram":
            accounts._ig_token(acc)
        elif self.platform == "twitch":
            accounts._twitch_token(acc)
        return acc

    def revoke_credential(self, account: dict) -> dict:
        aid = str((account or {}).get("id") or "")
        if not aid:
            raise ValueError("An account id is needed to revoke a credential.")
        return accounts.disconnect(aid, revoke=True)

    def discover_accounts(self, credential: dict) -> list:
        """Find the real provider identities behind a credential or sign-in grant. Never invents a slot."""
        cred = credential if isinstance(credential, dict) else {}
        token = str(cred.get("access_token") or "")
        if self.platform == "youtube":
            token = token or str(accounts._token_field(cred, "access_token"))
            return accounts._youtube_channels(token)
        if self.platform == "tiktok":
            if not cred.get("id"):
                raise ValueError("A saved TikTok account is needed to read its identity.")
            info = accounts._tiktok_creator(cred)
            oid = str(cred.get("provider_account_id") or cred.get("open_id") or "")
            if not oid or not (info.get("creator_username") or info.get("creator_nickname")):
                raise ValueError("TikTok did not return a creator identity for this sign-in.")
            username = str(info.get("creator_username") or "")
            return [{"id": f"tt_{oid}", "provider_account_id": oid, "platform": "tiktok",
                     "name": "@" + username if username else str(info.get("creator_nickname") or "TikTok account"),
                     "handle": "@" + username if username else "",
                     "display_name": str(info.get("creator_nickname") or username or "TikTok account")}]
        if self.platform == "instagram":
            host = accounts.FB if cred.get("api") == "facebook" else accounts.IG
            token = token or str(accounts._token_field(cred, "token"))
            r = httpx.get(f"{host}/me", params={"fields": "user_id,username,account_type"},
                          headers={"Authorization": f"Bearer {token}"}, timeout=30)
            if r.status_code >= 400:
                raise RuntimeError(f"Reading the Instagram account failed ({r.status_code})")
            me = r.json() or {}
            kind = str(me.get("account_type") or "").upper()
            if kind not in IG_PROFESSIONAL:
                raise ValueError("Instagram publishing needs a Business or Creator account. Switch the account "
                                 "type in Instagram, then connect again.")
            uid = str(me.get("user_id") or me.get("id") or "")
            username = str(me.get("username") or uid)
            if not uid:
                raise ValueError("Instagram did not return an account identity for this sign-in.")
            return [{"id": f"ig_{uid}", "provider_account_id": uid, "platform": "instagram",
                     "name": "@" + username, "handle": "@" + username, "display_name": username,
                     "account_type": kind}]
        if self.platform == "twitch":
            return [twitch_channel(token)]
        raise ValueError("Unknown platform.")

    def get_account_health(self, account: dict) -> dict:
        acc = account if isinstance(account, dict) else {}
        plat = self.platform
        granted = set(accounts.granted_scopes(acc))
        required = set(CAPABILITIES[plat].get("scopes") or [])
        missing = sorted(required - granted) if granted else sorted(required)
        return {"platform": plat, "account_id": str(acc.get("id") or ""),
                "connection_status": accounts._connection_status(acc),
                "token_status": accounts._token_status(acc), "paused": bool(acc.get("paused")),
                "approved_for_live": bool(acc.get("approved_for_live")),
                "last_validated": float(acc.get("last_validated") or 0),
                "last_error": accounts._redact(acc.get("last_error") or ""),
                "scopes_granted": sorted(granted), "scopes_required": sorted(required),
                "missing_scopes": missing, "needs_reconnect": bool(missing)}

    def validate_media(self, account: dict, path) -> tuple:
        """(ok, reason). Never decodes the file; checks what the platform will refuse before uploading."""
        acc = account if isinstance(account, dict) else {}
        plat = str(acc.get("platform") or self.platform)
        if not supports_publish(plat):
            return False, "This platform does not accept video uploads from PeakCut."
        if plat == "instagram" and CAPABILITIES["instagram"].get("professional_accounts_only"):
            detail = str(acc.get("detail") or "").lower()
            if detail and "business" not in detail and "creator" not in detail:
                return False, "Instagram publishing needs a Business or Creator account."
        p = Path(str(path or ""))
        if not p.is_file():
            return False, "The clip file is missing."
        if p.stat().st_size <= 0:
            return False, "The clip file is empty."
        if p.suffix.lower() not in VIDEO_SUFFIXES:
            return False, "That file type is not a video PeakCut can upload."
        return True, ""

    def upload_media(self, account: dict, path, title: str, caption: str, tags=None, visibility: str = "private",
                     job_id: str = "") -> tuple:
        """Upload one clip. Returns (remote_id, url)."""
        acc = account if isinstance(account, dict) else {}
        if not supports_publish(self.platform):
            raise ValueError("This platform does not accept video uploads from PeakCut.")
        if self.platform == "youtube":
            return accounts.youtube_upload(acc, Path(path), title, caption, tags or [], visibility or "private")
        if self.platform == "instagram":
            return accounts.instagram_upload(acc, Path(path), caption, job_id=job_id)
        if self.platform == "tiktok":
            return accounts.tiktok_upload(acc, Path(path), caption, visibility or "private")
        raise ValueError("That platform cannot be posted to.")

    def check_publish_status(self, account: dict, remote_id: str) -> dict:
        acc = account if isinstance(account, dict) else {}
        if self.platform == "youtube" and remote_id:
            try:
                states = accounts.youtube_states(acc, [remote_id])
                state, why = states.get(remote_id, ("processed", ""))
                return {"remote_id": remote_id, "status": state, "reason": why}
            except Exception as e:  # noqa: BLE001 - status is read-only
                return {"remote_id": remote_id, "status": "unknown", "error": normalize_error(e, platform="youtube")}
        return {"remote_id": str(remote_id or ""), "status": "unknown"}

    def handle_webhook(self, payload) -> dict:
        if self.platform == "instagram":
            return {"platform": "instagram", "handled": False,
                    "note": "Meta removal webhooks are handled in server.py (/webhooks/meta/*)."}
        return {"platform": self.platform, "handled": False}

    def normalize_error(self, error) -> dict:
        return normalize_error(error, platform=self.platform)


def adapter_for(platform: str) -> ProviderAdapter:
    return ProviderAdapter(str(platform or "").strip().lower())


def _account_candidate(account: dict) -> dict:
    acc = account if isinstance(account, dict) else {}
    return {"id": str(acc.get("id") or ""), "provider_account_id": str(acc.get("provider_account_id") or ""),
            "platform": str(acc.get("platform") or ""), "name": str(acc.get("name") or ""),
            "display_name": str(acc.get("display_name") or acc.get("name") or ""),
            "handle": str(acc.get("handle") or "")}
