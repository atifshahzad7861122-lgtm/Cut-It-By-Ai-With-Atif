"""Owner-approved social profile updates through official APIs only.

Only YouTube has documented profile write fields that PeakCut can use here: the channel description (bio) through
`channels.update`, and the banner through `channelBanners.insert` followed by `channels.update`. Both need a
profile-edit OAuth scope that the normal Connect button does not request. The owner must explicitly reauthorize,
preview the exact current and proposed values, and approve each field separately. A field is marked `applied` only
after the API response confirms the new value. Instagram, TikTok and the other YouTube fields stay manual.

Nothing here calls an API in dry-run or blocked mode. Tests replace `httpx` with a local fake, so no real account is
touched. Unknown rights, stale campaign rules, a rejected kit, an expired sign-in, a missing scope, or a different
account or platform block the update before any write.
"""
import copy
import hashlib
import io
import json
import time

import httpx

from . import accounts, brand_kits, config, ctx, opslog, safety
from . import errors as error_categories

YT_CHANNELS = "https://www.googleapis.com/youtube/v3/channels"
YT_BANNER_UPLOAD = "https://www.googleapis.com/upload/youtube/v3/channelBanners/insert"

FIELD_META = {
    "bio": {
        "label": "Bio / channel description",
        "kit_field": "bio",
        "evidence": "channels.update writes brandingSettings.channel.description. The request preserves the other "
                    "writable channel fields because YouTube overwrites all writable brandingSettings.channel "
                    "properties when part=brandingSettings.",
        "url": "https://developers.google.com/youtube/data/reference/rest/v3/channels/update",
    },
    "banner": {
        "label": "Banner / cover",
        "kit_field": "display_name",
        "source_fields": ("display_name", "handle", "bio", "palette"),
        "evidence": "channelBanners.insert uploads a 16:9 PNG of at least 2048x1152 (6 MB max), then channels.update "
                    "sets brandingSettings.image.bannerExternalUrl and preserves the existing channel fields.",
        "url": "https://developers.google.com/youtube/v3/docs/channelBanners/insert",
    },
}
UPDATE_FIELDS = ("bio", "banner")


class ProfileUpdateBlocked(PermissionError):
    """The update is not allowed: missing scope, expired sign-in, wrong account/platform, policy/rights block."""

    def __init__(self, message, code="blocked", details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


class ProfileUpdateStale(ValueError):
    """The preview or kit no longer matches the current rules, kit or profile state."""

    def __init__(self, message, code="stale_preview", details=None):
        super().__init__(message)
        self.code = code
        self.details = details or {}


def _iso(ts) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts or 0)))


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def _short_error(exc) -> str:
    return accounts._redact(error_categories.safe_message(exc, 220))


def _granted(acc) -> list:
    return sorted(accounts.youtube_granted_scopes(acc))


def _scope_info(acc, include_banner=True) -> dict:
    granted = set(_granted(acc))
    update_missing = [s for s in accounts.YT_UPDATE_SCOPES if s not in granted]
    upload_missing = [s for s in accounts.YT_BANNER_UPLOAD_SCOPES if s not in granted]
    update_ok = bool(granted.intersection(accounts.YT_UPDATE_SCOPES))
    upload_ok = bool(granted.intersection(accounts.YT_BANNER_UPLOAD_SCOPES))
    required = list(accounts.YT_UPDATE_SCOPES) + (["https://www.googleapis.com/auth/youtube.upload"]
                                                   if include_banner and "https://www.googleapis.com/auth/youtube.upload"
                                                   not in accounts.YT_UPDATE_SCOPES else [])
    return {
        "granted": sorted(granted),
        "required_update_scopes": list(accounts.YT_UPDATE_SCOPES),
        "required_banner_upload_scopes": list(accounts.YT_BANNER_UPLOAD_SCOPES),
        "missing_update_scopes": update_missing,
        "missing_banner_upload_scopes": upload_missing,
        "update_ok": update_ok,
        "banner_upload_ok": upload_ok,
    }


def _kit_block(kit: dict, uid: str):
    status = kit.get("status")
    if status not in ("approved", "ready_to_apply", "manual_setup_required"):
        if status == "rejected":
            raise ProfileUpdateBlocked("This brand kit was rejected. Edit it and approve it again before a profile update.",
                                       "rejected_kit")
        raise ProfileUpdateBlocked("The owner must approve this brand kit before it can change a profile.",
                                   "approval_required")
    if not (kit.get("validation") or {}).get("ok"):
        raise ProfileUpdateBlocked("Resolve the brand-kit conflicts, missing rules and problems before a profile update.",
                                   "kit_invalid")
    assets = kit.get("assets") or {}
    if assets.get("rights") == "blocked_unknown_rights":
        raise ProfileUpdateBlocked("The brand kit's third-party asset rights are not confirmed, so profile assets are blocked.",
                                   "rights_blocked")
    approval = kit.get("approval") or {}
    if not approval or approval.get("kit_hash") != kit.get("kit_hash"):
        raise ProfileUpdateBlocked("The brand kit has no valid owner approval for this exact version.", "approval_required")
    try:
        brand_kits._check_rules_current(kit, uid)
    except ValueError as e:
        raise ProfileUpdateStale(str(e), "stale_rules") from e
    if brand_kits._kit_hash(kit) != kit.get("kit_hash"):
        raise ProfileUpdateStale("The brand kit changed after approval. Make and approve a fresh version.", "stale_kit")


def _target_account(kit: dict, account_id: str, uid: str) -> dict:
    """Find the owner's connected account and check it matches the kit's platform and saved account."""
    kit_account = kit.get("account") or {}
    asked = str(account_id or "").strip()
    if kit_account.get("id") and asked and asked != str(kit_account.get("id")):
        raise ProfileUpdateBlocked("This brand kit is for a different account. Pick the account saved on the kit.",
                                   "wrong_account")
    aid = asked or str(kit_account.get("id") or "")
    if not aid:
        raise ProfileUpdateBlocked("Choose the connected YouTube account this brand kit is for.", "missing_account")
    with ctx.as_user(uid):
        listed = {a.get("id") for a in accounts.list_accounts()}
        raw = accounts.get(aid)
    if not raw or aid not in listed:
        raise ProfileUpdateBlocked("That account is not connected for this owner.", "wrong_account")
    platform = str(raw.get("platform") or "").lower()
    kit_platform = brand_kits._platform(kit.get("platform") or kit_account.get("platform") or "")
    if platform != "youtube":
        raise ProfileUpdateBlocked("PeakCut has no verified profile-write API for " + (platform or "this platform") +
                                   ". Use the manual steps instead.", "wrong_platform")
    if kit_platform and kit_platform != platform:
        raise ProfileUpdateBlocked("The brand kit is for " + kit_platform + ", but the chosen account is " + platform + ".",
                                   "wrong_platform")
    if kit_account.get("platform") and str(kit_account.get("platform")).lower() != platform:
        raise ProfileUpdateBlocked("The brand kit's saved account platform does not match the connected account.",
                                   "wrong_account")
    return {"id": str(raw.get("id")), "platform": platform, "name": str(raw.get("name") or "")[:120],
            "label": accounts.PLATFORM_NAMES.get(platform, platform), "account": raw}


def _banner_asset(kit: dict, uid: str) -> dict:
    """Deterministic 2560x1440 YouTube banner made only from the kit's own fields and colours."""
    if (kit.get("assets") or {}).get("rights") == "blocked_unknown_rights":
        raise ProfileUpdateBlocked("The brand kit's asset rights are not confirmed.", "rights_blocked")
    kid = str(kit.get("id") or "")
    if not brand_kits.re.fullmatch(r"bk-[0-9a-f]{12}", kid):
        raise ProfileUpdateBlocked("This brand kit has no valid id for a banner asset.", "invalid_kit")
    f = kit.get("fields") or {}
    name = str((f.get("display_name") or {}).get("value") or "Your brand")
    handle = str((f.get("handle") or {}).get("value") or "")
    bio = str((f.get("bio") or {}).get("value") or "")
    palette = (f.get("palette") or {}).get("value") or {}
    primary = str(palette.get("primary") or brand_kits.DEFAULT_PRIMARY)
    accent = str(palette.get("accent") or brand_kits.DEFAULT_ACCENT)
    png = brand_kits._asset_png_bytes("cover", 2560, 1440, primary, accent, name, handle, bio)
    if len(png) > 6 * 1024 * 1024:
        raise ProfileUpdateBlocked("The generated banner is larger than YouTube's 6 MB limit.", "banner_too_large")
    base = (config.user_dir(uid) / "brand_assets" / kid).resolve()
    base.mkdir(parents=True, exist_ok=True)
    path = base / "youtube_banner.png"
    if not path.is_file() or path.read_bytes() != png:
        path.write_bytes(png)
    sha = hashlib.sha256(png).hexdigest()
    return {"name": "youtube_banner.png", "path": str(path), "sha256": sha, "width": 2560, "height": 1440,
            "mime": "image/png", "size_bytes": len(png), "rights": "generated_original_no_third_party"}


def _read_channel(token: str) -> dict:
    r = httpx.get(YT_CHANNELS, params={"part": "brandingSettings", "mine": "true"},
                  headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if r.status_code >= 400:
        raise RuntimeError(f"Reading the YouTube channel failed ({r.status_code}): {accounts._redact(r.text)}")
    items = (r.json() or {}).get("items") or []
    if not items:
        raise RuntimeError("Google did not return a YouTube channel for this sign-in.")
    item = items[0]
    return {"id": str(item.get("id") or ""), "brandingSettings": copy.deepcopy(item.get("brandingSettings") or {})}


def _read_values(channel: dict) -> dict:
    bs = (channel or {}).get("brandingSettings") or {}
    return {"bio": str((bs.get("channel") or {}).get("description") or ""),
            "banner": str((bs.get("image") or {}).get("bannerExternalUrl") or "")}


def _reauth_details() -> dict:
    return {"reauth_steps": accounts.youtube_profile_reauth_steps(),
            "reauth_url": "/oauth/youtube/start?profile=1"}


def _preview_hash(kit: dict, target: dict, fields: list, scopes: dict) -> str:
    c = kit.get("campaign") or {}
    body = {
        "kit_id": kit.get("id"), "kit_version": kit.get("version"), "kit_hash": kit.get("kit_hash"),
        "campaign": {"key": c.get("key"), "rules_version": c.get("rules_version"), "rules_hash": c.get("rules_hash")},
        "account": {"id": target["id"], "platform": target["platform"], "name": target["name"]},
        "fields": [{"field": f["field"], "current": f.get("current"), "proposed": f.get("proposed"),
                    "asset": (f.get("asset") or {}).get("sha256", "")} for f in fields],
        "scopes": {"update": scopes.get("required_update_scopes"), "banner": scopes.get("required_banner_upload_scopes")},
    }
    return _digest(body)


def _field_record(kit: dict, target: dict, field: str, current, proposed, asset, scopes: dict, ready: bool,
                  status: str, reason: str = "") -> dict:
    meta = FIELD_META[field]
    f = kit.get("fields") or {}
    kit_field = meta["kit_field"]
    val = f.get(kit_field) or {}
    source_fields = list(meta.get("source_fields") or (kit_field,))
    provenances = []
    for name in source_fields:
        prov = str((f.get(name) or {}).get("provenance") or "")
        if prov and prov not in provenances:
            provenances.append(prov)
    c = kit.get("campaign") or {}
    rec = {
        "field": field, "label": meta["label"], "current": current, "proposed": proposed,
        "source_kit_field": ", ".join(source_fields), "source_provenance": ", ".join(provenances),
        "source": val.get("source", ""), "campaign_rules_version": int(c.get("rules_version") or 0),
        "campaign_rules_hash": str(c.get("rules_hash") or ""), "kit_version": int(kit.get("version") or 1),
        "kit_hash": str(kit.get("kit_hash") or ""), "status": status, "reason": reason,
        "supported": True, "evidence": meta["evidence"], "url": meta["url"],
        "requires_owner_approval": True,
    }
    if asset:
        rec["asset"] = {k: asset.get(k) for k in ("name", "sha256", "width", "height", "mime", "size_bytes", "rights")}
    if status == "blocked":
        rec["blocked_reason"] = reason
    return rec


def _manual_fields(kit: dict, platform: str) -> list:
    cap = brand_kits.CAPABILITIES_FOR(platform)
    out = []
    f = kit.get("fields") or {}
    assets = kit.get("assets") or {}
    vals = {"display_name": (f.get("display_name") or {}).get("value") or "",
            "handle": (f.get("handle") or {}).get("value") or "",
            "avatar": (assets.get("avatar_preview") or {}).get("text") or ""}
    for key in ("display_name", "handle", "bio", "avatar", "banner"):
        if key in UPDATE_FIELDS and platform == "youtube":
            continue
        c = (cap.get("fields") or {}).get(key) or {}
        out.append({"field": key, "label": {"display_name": "Display name", "handle": "Handle",
                                             "bio": "Bio", "avatar": "Profile picture", "banner": "Cover / banner"}.get(key, key),
                    "value": vals.get(key, ""), "status": c.get("status", "not_verified"),
                    "peakcut_status": c.get("peakcut_status", "unsupported"),
                    "evidence": c.get("evidence", ""), "url": c.get("url", "")})
    return out


def _save_record(kit: dict, now: float, action: str, note: str, details: dict):
    brand_kits._save(kit, now, action, note, details)


def _log_blocked(kit: dict, uid: str, action: str, exc, now: float, extra: dict = None):
    code = str(getattr(exc, "code", "blocked"))
    c = kit.get("campaign") or {}
    try:
        brand_kits._audit(kit, "profile_update_blocked", now, str(exc)[:300],
                          {"stage": action, "reason_code": code, "account": (kit.get("account") or {}),
                           "rules_version": c.get("rules_version"), "rules_hash": c.get("rules_hash"),
                           **(extra or {})})
        brand_kits._save(kit, now, "profile_update_blocked", str(exc)[:300],
                         {"stage": action, "reason_code": code, **(extra or {})})
    except Exception:  # noqa: BLE001 - an audit write must not hide the real refusal
        pass
    opslog.write("profile_update_blocked", user=uid, kit=kit.get("id", ""), stage=action, reason_code=code,
                 account_id=(kit.get("account") or {}).get("id", ""), rules_version=c.get("rules_version"))


def dry_run(kit_id: str, account_id: str = "", now: float = None) -> dict:
    """Show current and proposed YouTube profile fields, source, rules version, target account and OAuth state.

    Nothing is sent to YouTube except a read of the channel. The preview is saved for the owner to approve.
    """
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = brand_kits.get(kit_id)
    try:
        _kit_block(kit, uid)
        target = _target_account(kit, account_id, uid)
        scopes = _scope_info(target["account"])
        current, read_error = {}, ""
        try:
            token = accounts._yt_token(target["account"])
            current = _read_values(_read_channel(token))
        except ProfileUpdateBlocked:
            raise
        except Exception as e:  # noqa: BLE001 - a read problem is shown as a blocked preview, never a write
            read_error = _short_error(e)
        try:
            banner = _banner_asset(kit, uid)
        except ProfileUpdateBlocked as e:
            raise ProfileUpdateBlocked(str(e), e.code) from e
        f = kit.get("fields") or {}
        proposed = {"bio": str((f.get("bio") or {}).get("value") or ""), "banner": "Generated preview: " + banner["name"]}
        blocked_code, blocked_reason, blocked_steps = "", "", []
        if read_error:
            blocked_code = "oauth_or_read_failed"
            blocked_reason = ("YouTube could not be read with the saved sign-in: " + read_error +
                              " Reconnect YouTube, then run the preview again.")
            blocked_steps = accounts.youtube_profile_reauth_steps()
        elif not scopes["update_ok"]:
            blocked_code = "missing_scope"
            blocked_reason = ("The saved YouTube sign-in does not include a profile-edit scope "
                              "(youtube, youtube.force-ssl or youtubepartner), so PeakCut cannot change the profile.")
            blocked_steps = accounts.youtube_profile_reauth_steps()
        ready = not blocked_code
        fields = []
        for key in UPDATE_FIELDS:
            if key == "banner" and not scopes["banner_upload_ok"]:
                reason = "The saved YouTube sign-in lacks a banner upload scope (youtube.upload, youtube or youtube.force-ssl)."
                fields.append(_field_record(kit, target, key, current.get(key, ""), proposed[key], banner, scopes,
                                            False, "blocked", reason))
                if not blocked_code:
                    blocked_code, blocked_reason = "missing_scope", reason
                    blocked_steps = accounts.youtube_profile_reauth_steps()
                continue
            fields.append(_field_record(kit, target, key, current.get(key, ""), proposed[key],
                                        banner if key == "banner" else None, scopes, ready,
                                        "proposed" if ready else "blocked",
                                        "" if ready else blocked_reason))
        preview_hash = _preview_hash(kit, target, fields, scopes)
        c = kit.get("campaign") or {}
        record = {
            "id": "pu-" + preview_hash[:12],
            "status": "blocked" if blocked_code else "preview",
            "preview_hash": preview_hash, "previewed_at": now, "previewed_at_text": _iso(now),
            "previewed_by": uid,
            "target_account": {"id": target["id"], "platform": target["platform"], "name": target["name"],
                               "label": target["label"]},
            "account": {"id": target["id"], "platform": target["platform"], "name": target["name"]},
            "platform": "youtube",
            "kit": {"id": kit.get("id"), "version": kit.get("version"), "hash": kit.get("kit_hash")},
            "campaign": {"key": c.get("key"), "name": c.get("name"), "rules_version": c.get("rules_version"),
                         "rules_hash": c.get("rules_hash")},
            "oauth": scopes, "fields": fields, "manual_fields": _manual_fields(kit, "youtube"),
            "banner_asset": {k: banner.get(k) for k in ("name", "sha256", "width", "height", "mime", "size_bytes", "rights")},
            "blocked_reason": blocked_reason, "blocked_code": blocked_code,
            "reauth_steps": blocked_steps, "reauth_url": "/oauth/youtube/start?profile=1" if blocked_steps else "",
            "requires_owner_confirmation": True,
            "confirmation_hint": "Approve each field separately. Only checked fields are sent. A field is marked applied only after the API response confirms it.",
        }
        kit["profile_update"] = record
        kit["target_capability"] = brand_kits.CAPABILITIES_FOR("youtube")
        kit.setdefault("manual_checklist", brand_kits._profile_checklist(kit, "youtube"))
        history = kit.setdefault("profile_updates", [])
        history.append({"at": now, "at_text": _iso(now), "action": "preview", "preview_hash": preview_hash,
                        "status": record["status"], "account": record["target_account"],
                        "campaign": record["campaign"], "kit_hash": kit.get("kit_hash"),
                        "oauth": {"granted": scopes["granted"], "missing_update": scopes["missing_update_scopes"]},
                        "fields": [{"field": x["field"], "current": x.get("current"), "proposed": x.get("proposed"),
                                    "status": x["status"], "asset_sha256": (x.get("asset") or {}).get("sha256", "")}
                                   for x in fields]})
        del history[:-20]
        _save_record(kit, now, "profile_update_previewed", "YouTube profile update preview",
                     {"preview_hash": preview_hash, "status": record["status"], "account": record["target_account"],
                      "campaign": record["campaign"], "oauth": {"granted": scopes["granted"],
                                                                 "missing_update": scopes["missing_update_scopes"]},
                      "fields": [x["field"] for x in fields], "blocked_code": blocked_code})
        opslog.write("profile_update_previewed", user=uid, kit=kit.get("id", ""), account_id=target["id"],
                     platform=target["platform"], rules_version=c.get("rules_version"),
                     blocked_code=blocked_code, fields=",".join(UPDATE_FIELDS))
        return brand_kits.preview(kit)
    except (ProfileUpdateBlocked, ProfileUpdateStale) as e:
        _log_blocked(kit, uid, "preview", e, now, {"account_id": account_id})
        raise


def _put_branding(token: str, channel: dict, branding: dict, timeout: int = 30):
    body = {"id": channel["id"], "brandingSettings": branding}
    return httpx.put(YT_CHANNELS, params={"part": "brandingSettings"}, json=body,
                     headers={"Authorization": f"Bearer {token}"}, timeout=timeout)


def _api_error_text(r) -> str:
    try:
        data = r.json()
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        msg = err.get("message") or data.get("error_description") or r.text[:200]
    except Exception:  # noqa: BLE001
        msg = r.text[:200]
    return accounts._redact(f"({r.status_code}): {msg}")[:220]


def _uncertain(exc) -> bool:
    return error_categories.is_ambiguous_external_error(exc) or isinstance(exc, httpx.TimeoutException)


def _update_bio(token: str, proposed: str) -> dict:
    try:
        channel = _read_channel(token)
    except Exception as e:  # noqa: BLE001
        return {"status": "failed", "verified": False, "error": "Could not read the channel before update, so no change was made: " + _short_error(e)}
    bs = copy.deepcopy(channel.get("brandingSettings") or {})
    ch = copy.deepcopy(bs.get("channel") or {})
    ch["description"] = proposed
    bs["channel"] = ch
    try:
        r = _put_branding(token, channel, bs)
    except Exception as e:  # noqa: BLE001
        if _uncertain(e):
            return {"status": "needs_manual_check", "verified": False,
                    "error": "The update answer was not received (timeout or broken connection). It may or may not have applied. Check the channel in YouTube Studio before trying again: " + _short_error(e)}
        return {"status": "needs_manual_check", "verified": False,
                "error": "The update connection failed before an answer came back. Check the channel before trying again: " + _short_error(e)}
    if r.status_code >= 500:
        return {"status": "needs_manual_check", "verified": False,
                "error": "YouTube returned a server error; the description may or may not have changed. Check the channel before trying again " + _api_error_text(r)}
    if r.status_code >= 400:
        return {"status": "failed", "verified": False, "error": "YouTube refused the description update " + _api_error_text(r)}
    try:
        got = (((r.json() or {}).get("brandingSettings") or {}).get("channel") or {}).get("description")
    except Exception:  # noqa: BLE001
        got = None
    if got != proposed:
        return {"status": "needs_manual_check", "verified": False,
                "error": "YouTube accepted the request but its response did not confirm the new description. Check the channel in YouTube Studio."}
    return {"status": "applied", "verified": True, "error": ""}


def _update_banner(token: str, proposed: str) -> dict:
    try:
        url = str(proposed or "")
        if not url.startswith("https://"):
            return {"status": "failed", "verified": False, "error": "YouTube did not return a banner image URL."}
    except Exception:  # noqa: BLE001
        return {"status": "failed", "verified": False, "error": "YouTube did not return a banner image URL."}
    try:
        channel = _read_channel(token)
    except Exception as e:  # noqa: BLE001
        return {"status": "failed", "verified": False,
                "error": "The banner image was uploaded, but the channel could not be read to set it. Check YouTube Studio: " + _short_error(e)}
    bs = copy.deepcopy(channel.get("brandingSettings") or {})
    # YouTube rejects a request with only brandingSettings.image; send the preserved channel properties too.
    bs["channel"] = copy.deepcopy(bs.get("channel") or {})
    img = copy.deepcopy(bs.get("image") or {})
    img["bannerExternalUrl"] = url
    bs["image"] = img
    try:
        r = _put_branding(token, channel, bs)
    except Exception as e:  # noqa: BLE001
        return {"status": "needs_manual_check", "verified": False,
                "error": "The banner image was uploaded, but setting it on the channel was not confirmed (timeout or broken connection). Check the banner in YouTube Studio before trying again: " + _short_error(e)}
    if r.status_code >= 400:
        return {"status": "needs_manual_check", "verified": False,
                "error": "The banner image was uploaded, but YouTube refused to set it on the channel. Check the banner in YouTube Studio " + _api_error_text(r)}
    try:
        got = ((((r.json() or {}).get("brandingSettings") or {}).get("image") or {}).get("bannerExternalUrl"))
    except Exception:  # noqa: BLE001
        got = None
    if got != url:
        return {"status": "needs_manual_check", "verified": False,
                "error": "The banner image was uploaded, but YouTube's response did not confirm the banner URL. Check the channel in YouTube Studio."}
    return {"status": "applied", "verified": True, "error": ""}


def _apply_banner(token: str, asset: dict) -> dict:
    """Upload the approved PNG, then set the returned URL on the channel."""
    path = brand_kits.Path(str(asset.get("path") or ""))
    if not path.is_file():
        return {"status": "failed", "verified": False, "error": "The approved banner image file is missing."}
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != str(asset.get("sha256") or ""):
        return {"status": "failed", "verified": False, "error": "The banner image changed after approval."}
    if len(raw) > 6 * 1024 * 1024:
        return {"status": "failed", "verified": False, "error": "The banner image is larger than YouTube's 6 MB limit."}
    try:
        r = httpx.post(YT_BANNER_UPLOAD, params={"uploadType": "media"},
                       headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                       content=raw, timeout=60)
    except Exception as e:  # noqa: BLE001
        if _uncertain(e):
            return {"status": "needs_manual_check", "verified": False,
                    "error": "The banner upload answer was not received (timeout or broken connection). It may or may not have uploaded. Check YouTube Studio before trying again: " + _short_error(e)}
        return {"status": "needs_manual_check", "verified": False,
                "error": "The banner upload connection failed before an answer came back. Check YouTube Studio before trying again: " + _short_error(e)}
    if r.status_code >= 500:
        return {"status": "needs_manual_check", "verified": False,
                "error": "YouTube returned a server error during the banner upload; it may or may not have uploaded. Check YouTube Studio before trying again " + _api_error_text(r)}
    if r.status_code >= 400:
        return {"status": "failed", "verified": False, "error": "YouTube refused the banner upload " + _api_error_text(r)}
    try:
        url = str((r.json() or {}).get("url") or "")
    except Exception:  # noqa: BLE001
        url = ""
    if not url.startswith("https://"):
        return {"status": "needs_manual_check", "verified": False,
                "error": "The banner upload response did not include a usable image URL. Check YouTube Studio."}
    result = _update_banner(token, url)
    result["banner_external_url"] = url
    return result


def _overall_status(results: list) -> str:
    sts = [r.get("status") for r in results]
    if sts and all(s == "applied" for s in sts):
        return "applied"
    if any(s == "needs_manual_check" for s in sts):
        return "needs_manual_check" if not any(s == "applied" for s in sts) else "partial"
    if any(s == "applied" for s in sts):
        return "partial"
    return "failed"


def apply(kit_id: str, approved_fields, preview_hash: str, account_id: str = "", now: float = None) -> dict:
    """Apply the exact owner-approved fields. A field becomes `applied` only after the API response verifies it."""
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = brand_kits.get(kit_id)
    try:
        _kit_block(kit, uid)
        target = _target_account(kit, account_id, uid)
        preview = kit.get("profile_update") or {}
        if not preview or str(preview.get("preview_hash") or "") != str(preview_hash or ""):
            raise ProfileUpdateStale("This profile preview is missing or out of date. Run the preview again and review it.",
                                     "stale_preview")
        if (preview.get("kit") or {}).get("hash") != kit.get("kit_hash") or \
                (preview.get("kit") or {}).get("version") != kit.get("version"):
            raise ProfileUpdateStale("The brand kit changed after this preview. Run the preview again.", "stale_kit")
        c = kit.get("campaign") or {}
        pc = preview.get("campaign") or {}
        if pc.get("rules_version") != c.get("rules_version") or pc.get("rules_hash") != c.get("rules_hash"):
            raise ProfileUpdateStale("Campaign rules changed after this preview. Make a new kit and preview.", "stale_rules")
        if (preview.get("target_account") or {}).get("id") != target["id"]:
            raise ProfileUpdateBlocked("The target account changed after this preview. Run the preview again for this account.",
                                       "wrong_account")
        if preview.get("blocked_code"):
            msg = preview.get("blocked_reason") or "This profile update is blocked."
            raise ProfileUpdateBlocked(msg + " " + " ".join(preview.get("reauth_steps") or []),
                                       preview["blocked_code"], {"reauth_steps": preview.get("reauth_steps") or []})
        fields = preview.get("fields") or []
        if not isinstance(approved_fields, (list, tuple)) or not approved_fields:
            raise ValueError("Choose at least one field to approve and update.")
        chosen = []
        for x in approved_fields:
            name = str(x or "").strip()
            if name not in UPDATE_FIELDS:
                raise ValueError(f"Unknown or manual-only profile field: {name}. Manual fields are never sent to an API.")
            if name in chosen:
                raise ValueError("Each approved field can only be listed once.")
            chosen.append(name)
        by_field = {f["field"]: f for f in fields}
        missing = [x for x in chosen if x not in by_field]
        if missing:
            raise ValueError("That field is not in this preview: " + ", ".join(missing))
        not_ready = [x for x in chosen if by_field[x].get("status") != "proposed"]
        if not_ready:
            raise ProfileUpdateBlocked("These fields cannot be approved in this preview: " + ", ".join(not_ready) +
                                       ". Run a fresh preview.", "field_blocked")
        scopes = _scope_info(target["account"], include_banner="banner" in chosen)
        if not scopes["update_ok"]:
            raise ProfileUpdateBlocked("The saved YouTube sign-in does not include a profile-edit scope. Reconnect YouTube "
                                       "with profile-edit permission, then run the preview again.", "missing_scope",
                                       _reauth_details())
        if "banner" in chosen and not scopes["banner_upload_ok"]:
            raise ProfileUpdateBlocked("The saved YouTube sign-in does not include a banner upload scope.", "missing_scope",
                                       _reauth_details())
        # Safety switch: real writes are off unless the owner explicitly turns live mode on outside tests.
        try:
            mode = safety.require_external_write("Updating the YouTube profile", mocked=accounts._http_mocked())
        except error_categories.ExternalActionBlocked as e:
            raise ProfileUpdateBlocked(str(e) + " No profile change was sent.", "external_write_blocked") from e
        if mode == "dry_run":
            raise ProfileUpdateBlocked("Profile updates are in dry-run mode, so nothing was sent to YouTube.", "dry_run")
        try:
            token = accounts._yt_token(target["account"])
            current = _read_values(_read_channel(token))
        except Exception as e:  # noqa: BLE001
            raise ProfileUpdateBlocked("The YouTube sign-in is expired or the channel could not be read. Reconnect YouTube "
                                       "and run the preview again: " + _short_error(e), "oauth_expired", _reauth_details()) from e
        changed = [f["field"] for f in fields if f["field"] in chosen and str(f.get("current") or "") != current.get(f["field"], "")]
        if changed:
            raise ProfileUpdateStale("The YouTube profile changed after this preview (" + ", ".join(changed) +
                                     "). Run the preview again so the owner sees the current value.", "current_changed")
        # Verify the approved banner asset still matches the preview before any API call.
        banner_asset = {}
        if "banner" in chosen:
            asset = by_field["banner"].get("asset") or {}
            path = (config.user_dir(uid) / "brand_assets" / str(kit.get("id") or "") / "youtube_banner.png").resolve()
            base = (config.user_dir(uid) / "brand_assets" / str(kit.get("id") or "")).resolve()
            if not path.is_file() or base not in path.parents or hashlib.sha256(path.read_bytes()).hexdigest() != str(asset.get("sha256") or ""):
                raise ProfileUpdateStale("The approved banner image changed or is missing. Run the preview again.", "asset_changed")
            banner_asset = {"path": str(path), **asset}
        attempt_id = "pa-" + _digest({"preview": preview["preview_hash"], "fields": chosen, "now": now,
                                      "uid": uid})[:12]
        approval_snapshot = {
            "attempt_id": attempt_id, "approved_at": now, "approved_at_text": _iso(now), "approved_by": uid,
            "preview_hash": preview["preview_hash"], "approved_fields": chosen,
            "target_account": preview["target_account"], "kit": preview["kit"], "campaign": preview["campaign"],
            "oauth": {"granted": scopes["granted"], "required_update_scopes": scopes["required_update_scopes"],
                      "required_banner_upload_scopes": scopes["required_banner_upload_scopes"]},
        }
        # Save owner confirmation before the first network write, so the audit trail exists even on a crash.
        _save_record(kit, now, "profile_update_approved", "Owner approved YouTube profile fields: " + ", ".join(chosen),
                     approval_snapshot)
        results = []
        for name in chosen:
            field = by_field[name]
            if name == "bio":
                out = _update_bio(token, str(field.get("proposed") or ""))
            else:
                out = _apply_banner(token, banner_asset)
            out.update(field=name, label=field["label"], proposed=field.get("proposed"),
                       source_kit_field=field.get("source_kit_field"), at=now, at_text=_iso(now))
            results.append(out)
        overall = _overall_status(results)
        for out in results:
            for item in kit["profile_update"]["fields"]:
                if item["field"] == out["field"]:
                    item["status"] = out["status"]
                    item["verified"] = bool(out.get("verified"))
                    item["applied_at"] = now if out["status"] == "applied" else 0
                    item["applied_at_text"] = _iso(now) if out["status"] == "applied" else ""
                    item["result_note"] = out.get("error") or ("Confirmed by YouTube's update response." if out["status"] == "applied" else "")
                    if out["status"] == "applied" and out["field"] == "bio":
                        item["current"] = out.get("proposed")
        result_summary = {
            "attempt_id": attempt_id, "status": overall, "at": now, "at_text": _iso(now),
            "approved_fields": chosen, "fields": [{k: x.get(k) for k in ("field", "label", "status", "verified",
                                                                          "error", "banner_external_url")} for x in results],
            "account": preview["target_account"], "kit": preview["kit"], "campaign": preview["campaign"],
            "oauth": approval_snapshot["oauth"], "preview_hash": preview["preview_hash"],
        }
        kit["profile_update"]["status"] = overall
        kit["profile_update"]["last_result"] = result_summary
        kit["profile_update"]["result_verified"] = overall == "applied"
        history = kit.setdefault("profile_updates", [])
        history.append({"at": now, "at_text": _iso(now), "action": "update", "target_account": preview["target_account"],
                        "kit_hash": kit.get("kit_hash"), "rules_version": c.get("rules_version"),
                        "rules_hash": c.get("rules_hash"), **result_summary})
        del history[:-20]
        # Update the profile summary and manual checklist. Manual fields always keep the overall profile manual.
        profile = kit.setdefault("applied", {}).setdefault("profile", {})
        pfields = profile.setdefault("fields", {})
        for out in results:
            pfields[out["field"]] = {"status": out["status"], "verified": bool(out.get("verified")),
                                     "at": now, "at_text": _iso(now), "attempt_id": attempt_id,
                                     "error": out.get("error", "")}
        profile["last_update_status"] = overall
        profile["applied_by_api"] = any(x.get("status") == "applied" for x in pfields.values())
        profile["status"] = "manual_setup_required"
        profile["manual_fields"] = preview.get("manual_fields") or []
        for row in kit.get("manual_checklist") or []:
            cap = brand_kits.CAPABILITIES_FOR("youtube").get("fields", {}).get(row.get("field")) or {}
            if cap:
                row["peakcut_status"] = cap.get("peakcut_status", row.get("peakcut_status", ""))
            st = pfields.get(row.get("field"))
            if st:
                row["done"] = st.get("status") == "applied"
                row["api_result"] = st.get("status")
                row["api_note"] = st.get("error", "")
        action = {"applied": "profile_update_applied", "partial": "profile_update_partial",
                  "failed": "profile_update_failed"}.get(overall, "profile_update_needs_manual_check")
        _save_record(kit, now, action, "YouTube profile update result: " + overall, {
            "attempt_id": attempt_id, "result_status": overall, "preview_hash": preview["preview_hash"],
            "target_account": preview["target_account"], "campaign": preview["campaign"],
            "approved_fields": chosen,
            "oauth": {"granted": scopes["granted"], "missing_update": scopes["missing_update_scopes"]},
            "fields": [{"field": x["field"], "status": x["status"], "verified": x.get("verified", False),
                        "error": x.get("error", "")[:200]} for x in results],
        })
        opslog.write("profile_update_result", user=uid, kit=kit.get("id", ""), attempt_id=attempt_id,
                     account_id=preview["target_account"]["id"], platform="youtube", result_status=overall,
                     rules_version=c.get("rules_version"), fields=",".join(chosen))
        return brand_kits.preview(kit)
    except (ProfileUpdateBlocked, ProfileUpdateStale) as e:
        _log_blocked(kit, uid, "apply", e, now, {"account_id": account_id,
                                                 "approved_fields": list(approved_fields) if isinstance(approved_fields, (list, tuple)) else [],
                                                 "preview_hash": str(preview_hash or "")})
        raise
