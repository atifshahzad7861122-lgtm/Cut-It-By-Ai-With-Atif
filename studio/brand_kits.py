"""Campaign-aware brand kits for the one-owner workflow: read, draft, validate, approve, pass to the clipper.

A brand kit is built from a campaign's saved rules (exact version and hash), an optional owner brand guide, and
the owner's own input. Every value says where it came from: campaign rule, existing brand guide, owner input or
generated suggestion. Campaign rules are never rewritten by a brand preference: a clash is shown as a validation
failure for the owner to decide. Nothing here changes a social profile, signs up, verifies, posts or calls a
paid service. Optional MCP tools (studio/brand_mcp.py) are off by default and only add a draft palette; their
answer is untrusted and cannot change rules, approvals or publishing.

The flow is draft -> needs_review -> approved -> ready_to_apply -> manual_setup_required / failed. `applied` is
kept for a future platform API that can really edit a profile; current PeakCut scopes do not include one, so
profile changes always come with clipboard-ready manual steps.
"""
import copy
import hashlib
import io
import json
import re
import shutil
import threading
import time
from pathlib import Path

from . import accounts, brand_mcp, branding, campaign_rules, config, creators, ctx, opslog, templates

PROVENANCE = ("campaign rule", "existing brand guide", "owner input", "generated suggestion")
STATES = ("draft", "needs_review", "approved", "ready_to_apply", "manual_setup_required", "rejected", "applied", "failed")
TEXT_LIMITS = dict(branding.TEXT_LIMITS)
TEXT_LIMITS.update({"cta": 120, "tone": 120})
MAX_HASHTAGS = branding.MAX_HASHTAGS
DEFAULT_PRIMARY, DEFAULT_ACCENT = "#FF8B33", "#2A1A12"
OWNER_KEYS = ("display_name", "brand_name", "handle", "bio", "niche", "audience", "tone", "voice", "brand_voice", "cta",
              "primary_color", "accent_color", "watermark_text", "watermark", "captions", "hashtags", "template",
              "layout", "industry", "rights_confirmed", "third_party_assets", "guide_file", "logo", "avatar", "cover")
CAMPAIGN_FIELDS = ("duration", "aspect_ratio", "captions", "watermark", "hashtags", "mentions", "cta", "disclosure",
                   "prohibited", "platforms", "rights", "account_requirements")
# What each platform's official API can do to a profile, with the evidence we checked. `status` is the official
# API capability we could verify. `peakcut_status` is what PeakCut can do with its current code and OAuth scopes:
# YouTube bio and banner have an owner-approved adapter in `profile_updates.py`; other fields stay manual here.
# Sources checked 2026-12-20: YouTube Data API v3 channels.update / channelBanners.insert, Instagram Graph API
# IG User and /me references, TikTok API v2 user/info reference. Unknown platforms stay `not_verified`.
PROFILE_CAPABILITIES = {
    "youtube": {
        "profile_edit": "supported",
        "reason": "The official Data API can edit the channel description (bio) and banner after the owner explicitly "
                  "reauthorizes YouTube with a profile-edit scope (youtube, youtube.force-ssl or youtubepartner). "
                  "PeakCut's normal Connect button asks only for upload and read-only access. Display name, handle and "
                  "profile picture stay manual in YouTube Studio.",
        "api_fields": ["bio", "banner"],
        "manual_only_fields": ["display_name", "handle", "avatar"],
        "fields": {
            "display_name": {"status": "unsupported", "peakcut_status": "unsupported",
                             "evidence": "channels.update ignores brandingSettings.channel.title and says to update the title in YouTube Studio",
                             "url": "https://developers.google.com/youtube/data/reference/rest/v3/channels"},
            "handle": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "channels.update writable fields have no handle; the channel handle is changed in YouTube Studio",
                       "url": "https://developers.google.com/youtube/data/reference/rest/v3/channels/update"},
            "bio": {"status": "supported", "peakcut_status": "supported",
                    "evidence": "channels.update writes brandingSettings.channel.description (preserving other writable channel fields); requires one of youtube, youtube.force-ssl or youtubepartner, and owner preview + approval",
                    "required_scopes": ["https://www.googleapis.com/auth/youtube.force-ssl", "https://www.googleapis.com/auth/youtube", "https://www.googleapis.com/auth/youtubepartner"],
                    "url": "https://developers.google.com/youtube/data/reference/rest/v3/channels/update"},
            "avatar": {"status": "not_verified", "peakcut_status": "unsupported",
                       "evidence": "the channels.update writable-field list does not document an avatar/profile-picture write field",
                       "url": "https://developers.google.com/youtube/data/reference/rest/v3/channels/update"},
            "banner": {"status": "supported", "peakcut_status": "supported",
                       "evidence": "channelBanners.insert uploads a 16:9 PNG of at least 2048x1152 (6 MB max), then channels.update sets brandingSettings.image.bannerExternalUrl; upload needs youtube.upload/youtube/youtube.force-ssl, update needs one of youtube/youtube.force-ssl/youtubepartner",
                       "required_scopes": ["https://www.googleapis.com/auth/youtube.force-ssl", "https://www.googleapis.com/auth/youtube", "https://www.googleapis.com/auth/youtubepartner"],
                       "url": "https://developers.google.com/youtube/v3/docs/channelBanners/insert"},
        }},
    "instagram": {
        "profile_edit": "unsupported",
        "reason": "PeakCut asks only for basic profile read and content publish. The reviewed Instagram Graph API "
                  "references document profile reads and no profile-edit endpoint, so these steps are done by hand.",
        "fields": {
            "display_name": {"status": "unsupported", "peakcut_status": "unsupported",
                             "evidence": "IG User reference documents name as a returned field; no profile-update write operation found",
                             "url": "https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user"},
            "handle": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "the /me reference documents GET /me and says creating is not supported; no handle write found",
                       "url": "https://developers.facebook.com/docs/instagram-platform/reference/me"},
            "bio": {"status": "unsupported", "peakcut_status": "unsupported",
                    "evidence": "IG User reference lists biography as a profile field but documents no write endpoint",
                    "url": "https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user"},
            "avatar": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "IG User reference returns profile_picture_url; no profile-picture update operation found",
                       "url": "https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user"},
            "banner": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "no banner/cover update field or endpoint found in the reviewed IG User reference",
                       "url": "https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user"},
        }},
    "tiktok": {
        "profile_edit": "unsupported",
        "reason": "PeakCut asks only for basic user info and video publish. TikTok's documented user/info API is "
                  "read-only and has no profile update endpoint, so these steps are done by hand.",
        "fields": {
            "display_name": {"status": "unsupported", "peakcut_status": "unsupported",
                             "evidence": "GET /v2/user/info/ returns display_name; no documented profile update endpoint",
                             "url": "https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info"},
            "handle": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "GET /v2/user/info/ returns username; no documented profile update endpoint",
                       "url": "https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info"},
            "bio": {"status": "unsupported", "peakcut_status": "unsupported",
                    "evidence": "GET /v2/user/info/ returns bio_description; no documented profile update endpoint",
                    "url": "https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info"},
            "avatar": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "GET /v2/user/info/ returns avatar URL fields; no documented avatar write endpoint",
                       "url": "https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info"},
            "banner": {"status": "unsupported", "peakcut_status": "unsupported",
                       "evidence": "no banner/cover profile field or update endpoint found in the reviewed user/info reference",
                       "url": "https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info"},
        }},
    "unknown": {
        "profile_edit": "not_verified",
        "reason": "Profile editing on this platform has not been verified, so do these steps by hand.",
        "fields": {key: {"status": "not_verified", "peakcut_status": "not_verified",
                         "evidence": "platform not verified in PeakCut", "url": ""}
                   for key in ("display_name", "handle", "bio", "avatar", "banner")},
    },
}
_lock = threading.RLock()
_mem: dict = {}


def _iso(ts) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts or 0)))


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False).encode("utf-8")).hexdigest()


def _text(value, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(value or "")).strip()[:limit]


def _hex(value) -> str:
    text = str(value or "").strip().upper()
    if text and not text.startswith("#"):
        text = "#" + text
    return text if re.fullmatch(r"#[0-9A-F]{6}", text) else ""


def _platform(value) -> str:
    """Normalise a platform name or common short name to a lowercase key."""
    text = str(value or "").strip().lower()
    return {"yt": "youtube", "ig": "instagram", "tt": "tiktok"}.get(text, text)


def _bool(value):
    if isinstance(value, bool):
        return value
    low = str(value or "").strip().lower()
    if low in ("1", "true", "yes", "on", "required"):
        return True
    if low in ("0", "false", "no", "off", "none"):
        return False
    return None


def _tags(value) -> list:
    raw = value if isinstance(value, (list, tuple)) else re.split(r"[\s,]+", str(value or ""))
    out = []
    for item in raw:
        tag = re.sub(r"[^0-9A-Za-z_]", "", str(item or "").lstrip("#"))[:30]
        if tag and tag.lower() not in [x.lower() for x in out]:
            out.append(tag)
    return out[:MAX_HASHTAGS]


def _file():
    return config.user_dir(ctx.uid()) / "brand_kits.json"


def _read() -> dict:
    uid = ctx.uid()
    got = _mem.get(uid)
    if got is None:
        try:
            raw = json.loads(_file().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        items = raw.get("kits") if isinstance(raw, dict) else None
        got = {"kits": items if isinstance(items, dict) else {}}
        _mem[uid] = got
    return copy.deepcopy(got)


def _write(data: dict):
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
        tmp.replace(f)
        _mem[ctx.uid()] = copy.deepcopy(data)
    ctx.bump()


def _audit(kit: dict, action: str, now: float, note: str = "", details: dict = None):
    kit.setdefault("audit", []).append({
        "at": now, "at_text": _iso(now), "action": action, "note": str(note or "")[:300],
        "kit_version": int(kit.get("version") or 1), "kit_hash": kit.get("kit_hash", ""),
        "rules_version": (kit.get("campaign") or {}).get("rules_version", 0),
        "rules_hash": (kit.get("campaign") or {}).get("rules_hash", ""),
        **(details or {}),
    })


# ---------------------------------------------------------------- brand guide parsing
_GUIDE_KEYS = {
    "brand_name": "display_name", "name": "display_name", "display_name": "display_name",
    "handle": "handle", "username": "handle", "bio": "bio", "description": "bio", "tone": "tone", "voice": "tone",
    "brand_voice": "tone", "niche": "niche", "audience": "audience", "target_audience": "audience",
    "audience_positioning": "audience",
    "cta": "cta", "call_to_action": "cta", "primary_color": "primary_color", "brand_color": "primary_color",
    "primary": "primary_color", "accent_color": "accent_color", "accent": "accent_color",
    "watermark": "watermark_text", "watermark_text": "watermark_text", "captions": "captions",
    "hashtags": "hashtags", "tags": "hashtags", "template": "template", "style": "template", "layout": "layout",
    "industry": "industry", "third_party_assets": "third_party_assets", "rights_confirmed": "rights_confirmed",
    "use_logo_from": "use_logo_from", "use_photo_from": "use_photo_from",
}


def parse_guide(text: str) -> dict:
    """Plain facts from an owner-provided brand guide. Only simple `key: value` lines and colours are read;
    anything else is left for the owner. Never guesses and never touches campaign rules."""
    raw = str(text or "")[:40000]
    fields, rights = {}, {}
    for line in raw.splitlines():
        line = line.strip().lstrip("-*#").strip()
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        name = _GUIDE_KEYS.get(re.sub(r"[^a-z0-9]+", "_", key.strip().lower()).strip("_"))
        value = value.strip()
        if not name or not value:
            continue
        if name in ("third_party_assets", "rights_confirmed"):
            flag = _bool(value)
            if flag is not None:
                rights[name] = flag
        elif name in ("use_logo_from", "use_photo_from"):
            rights[name] = value[:300]
        elif name == "captions":
            flag = _bool(value)
            if flag is not None:
                fields[name] = flag
        elif name == "hashtags":
            fields[name] = _tags(value)
        elif name in ("primary_color", "accent_color"):
            fields[name] = _hex(value) or value[:20]
        else:
            fields[name] = value[:300]
    # plain line like "Brand colours: #112233 and #FFAA00" when no colour keys were given
    colors = re.findall(r"#[0-9A-Fa-f]{6}\b", raw)
    if colors and "primary_color" not in fields:
        fields["primary_color"] = _hex(colors[0])
    if len(colors) > 1 and "accent_color" not in fields:
        fields["accent_color"] = _hex(colors[1])
    raw_tags = [m.group(1) for m in re.finditer(r"(?<![\w&/])#([A-Za-z0-9_]{2,30})", raw)]
    raw_tags = [t for t in raw_tags if not re.fullmatch(r"(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{3})", t)]
    tags = _tags(raw_tags)
    if tags and "hashtags" not in fields:
        fields["hashtags"] = tags
    if not fields and re.search(r"\bcaptions?\s*(off|no)\b", raw, re.I):
        fields["captions"] = False
    return {"fields": fields, "rights": rights, "hash": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            "provided": bool(raw.strip())}


def _clean_owner_input(data) -> dict:
    if not isinstance(data, dict):
        return {}
    data = dict(data)
    if "watermark_text" not in data and data.get("watermark"):
        data["watermark_text"] = data["watermark"]
    if "display_name" not in data and data.get("brand_name"):
        data["display_name"] = data["brand_name"]
    if "tone" not in data and data.get("brand_voice"):
        data["tone"] = data["brand_voice"]
    if "tone" not in data and data.get("voice"):
        data["tone"] = data["voice"]
    out = {}
    for key in OWNER_KEYS:
        if key in ("voice", "brand_voice"):
            continue
        if key not in data or data[key] in (None, ""):
            continue
        val = data[key]
        if key in ("captions", "rights_confirmed", "third_party_assets"):
            flag = _bool(val)
            if flag is not None:
                out[key] = flag
        elif key == "hashtags":
            out[key] = _tags(val)
        elif key in ("primary_color", "accent_color"):
            out[key] = str(val).strip().upper()[:20]
        elif key == "template":
            out[key] = str(val).strip()[:20]
        elif key == "layout":
            out[key] = str(val).strip()[:30]
        elif key == "guide_file":
            out[key] = str(val).strip()[:500]
        elif key in ("logo", "avatar", "cover"):
            out[key] = str(val).strip()[:200]
        else:
            out[key] = _text(val, TEXT_LIMITS.get(key, 200))
    return out


def _campaign(key: str, uid: str) -> dict:
    key = str(key or "").strip()
    if not key:
        raise ValueError("Choose a campaign.")
    with ctx.as_user(uid):
        camp = next((e for e in creators.lib_all() if e.get("key") == key), None)
    if not camp:
        raise LookupError(key)
    return camp


def _account(account_id: str, uid: str):
    account_id = str(account_id or "").strip()
    if not account_id:
        return None
    with ctx.as_user(uid):
        acc = next((a for a in accounts.list_accounts() if a.get("id") == account_id), None)
    if not acc:
        raise LookupError(account_id)
    return {"id": str(acc.get("id") or ""), "platform": str(acc.get("platform") or "").lower(),
            "name": str(acc.get("name") or "")[:120], "label": str(acc.get("label") or "")[:60]}


def _rule_fields(rules: dict) -> dict:
    """Only allowlisted campaign rule fields, as plain data. No private logs, tokens or unrelated settings."""
    out = {}
    for name in CAMPAIGN_FIELDS:
        f = (rules.get("fields") or {}).get(name) or {}
        out[name] = {"value": copy.deepcopy(f.get("value")), "status": f.get("status") or "unknown",
                     "required": bool(f.get("required")), "source": f.get("source") or "",
                     "source_quote": str(f.get("source_quote") or "")[:200],
                     "provenance": "campaign rule"}
    return out


def _field(value, provenance: str, source: str, status: str = "draft") -> dict:
    return {"value": value, "provenance": provenance if provenance in PROVENANCE else "generated suggestion",
            "source": str(source or "")[:200], "status": status}


def _profile_and_suggestions(campaign_key: str, account_id: str):
    prof, sug = None, {}
    try:
        prof = branding.effective(campaign_key=campaign_key, account_id=account_id)
    except Exception:  # noqa: BLE001
        prof = None
    try:
        sug = branding.suggestions(scope="campaign", key=campaign_key)
    except Exception:  # noqa: BLE001
        sug = {}
    return prof, sug


def _palette_choices(owner: dict, guide: dict, prof, sug, campaign_key: str, account: dict, notes: list, issues: list,
                     toolkit: dict) -> tuple:
    """(primary, accent, provenance, source) with clear order: owner, guide, saved profile, optional tools,
    PeakCut's own generator. Tools are only asked when enabled and only get allowlisted fields."""
    primary = _hex(owner.get("primary_color") or guide["fields"].get("primary_color"))
    accent = _hex(owner.get("accent_color") or guide["fields"].get("accent_color"))
    if owner.get("primary_color") and not _hex(owner.get("primary_color")):
        issues.append({"field": "palette", "code": "invalid_color", "message": "Your primary colour must look like #RRGGBB."})
    if owner.get("accent_color") and not _hex(owner.get("accent_color")):
        issues.append({"field": "palette", "code": "invalid_color", "message": "Your accent colour must look like #RRGGBB."})
    if guide["fields"].get("primary_color") and not _hex(guide["fields"].get("primary_color")):
        issues.append({"field": "palette", "code": "invalid_color", "message": "The brand guide's primary colour must look like #RRGGBB."})
    if guide["fields"].get("accent_color") and not _hex(guide["fields"].get("accent_color")):
        issues.append({"field": "palette", "code": "invalid_color", "message": "The brand guide's accent colour must look like #RRGGBB."})
    prov = "owner input" if (primary or accent) and (owner.get("primary_color") or owner.get("accent_color")) else \
        "existing brand guide" if (primary or accent) else ""
    source = "owner input" if prov == "owner input" else "brand guide" if prov else ""
    p_prov, p_source = prov, source
    # optional BrandSystem MCP: existing brand guide through an isolated local fixture; never campaign/account data
    if (not primary or not accent) and brand_mcp.enabled("brandsystem"):
        guide_file = owner.get("guide_file")
        if guide_file:
            try:
                got = brand_mcp.brandsystem_profile(client_name=(owner.get("brand_name") or owner.get("display_name")
                                                                 or guide["fields"].get("display_name") or "Owner Brand"),
                                                    guide_path=guide_file, timeout=20)
                primary = primary or got["palette"]["primary"]
                accent = accent or got["palette"]["accent"]
                p_prov, p_source = "existing brand guide", got["package"] + " brand_start"
                toolkit["brandsystem_mcp"] = {"used": True, "package": got["package"],
                                              "fonts": got.get("fonts") or {}}
                notes.append("BrandSystem MCP read the local brand guide fixture as an existing brand foundation.")
            except Exception as e:  # noqa: BLE001 - optional tool trouble falls back to PeakCut
                toolkit["brandsystem_mcp"] = {"used": False, "error": str(e)[:200]}
                notes.append("BrandSystem MCP was not used (" + str(e)[:120] + "). PeakCut's own reading was used.")
        else:
            toolkit["brandsystem_mcp"] = {"used": False, "reason": "no local guide file was given"}
    # optional Branding MCP: palette draft only; allowlisted inputs only
    if (not primary or not accent) and brand_mcp.enabled("branding"):
        try:
            base = primary or _hex((prof or {}).get("primary_color")) or ""
            got = brand_mcp.branding_palette(brand_name=(owner.get("brand_name") or owner.get("display_name")
                                                         or guide["fields"].get("display_name") or "Owner Brand"),
                                             industry=owner.get("industry") or guide["fields"].get("industry") or "content creation",
                                             style=(owner.get("template") or guide["fields"].get("template") or "bold"),
                                             base_color=base, timeout=15)
            primary = primary or got["palette"]["primary"]
            accent = accent or got["palette"]["accent"]
            p_prov, p_source = "generated suggestion", got["package"] + " generate_brand_identity"
            toolkit["branding_mcp"] = {"used": True, "package": got["package"], "palette": got["palette"]}
            notes.append("Branding MCP was used for a palette draft; it did not touch campaign rules.")
        except Exception as e:  # noqa: BLE001
            toolkit["branding_mcp"] = {"used": False, "error": str(e)[:200]}
            notes.append("Branding MCP was not used (" + str(e)[:120] + "). PeakCut's own generator was used.")
    else:
        toolkit.setdefault("branding_mcp", {"used": False, "reason": "turned off" if not brand_mcp.enabled("branding")
                                            else "not needed"})
    # PeakCut's own generator as fallback
    if not primary or not accent:
        fb_primary = _hex((prof or {}).get("primary_color")) or _hex((sug.get("colors") or {}).get("primary")) or DEFAULT_PRIMARY
        fb_accent = _hex((prof or {}).get("accent_color")) or _hex((sug.get("colors") or {}).get("accent")) or DEFAULT_ACCENT
        if not primary:
            primary = fb_primary
            if not p_prov:
                p_prov = "owner input" if (prof or {}).get("primary_color") else "generated suggestion"
                p_source = "saved branding profile" if (prof or {}).get("primary_color") else "PeakCut branding.suggestions"
        if not accent:
            accent = fb_accent
            if not p_prov:
                p_prov = "owner input" if (prof or {}).get("accent_color") else "generated suggestion"
                p_source = "saved branding profile" if (prof or {}).get("accent_color") else "PeakCut branding.suggestions"
    return primary, accent, p_prov or "generated suggestion", p_source or "PeakCut generator"


_ASSET_SPECS = {
    "avatar_preview": ("avatar", "Avatar", 512, 512),
    "logo_preview": ("logo", "Logo wordmark", 1200, 300),
    "cover_preview": ("cover", "Cover banner", 1500, 500),
}


def _rgb(value, fallback=(255, 139, 51)):
    text = _hex(value).lstrip("#")
    if len(text) != 6:
        return fallback
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))


def _asset_svg(kind: str, width: int, height: int, primary: str, accent: str, name: str, handle: str, bio: str) -> str:
    """Plain deterministic SVG made from the owner's own text and colours. No external image or font is used."""
    def x(value):
        return str(value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    title = x(name[:60])
    sub = x((handle if kind != "cover" else bio)[:90])
    border = max(8, width // 64)
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
            f'role="img" aria-label="{x(kind)} preview for {title}">')
    if kind == "avatar":
        body = (f'<rect width="{width}" height="{height}" fill="{primary}"/>'
                f'<rect x="{border // 2}" y="{border // 2}" width="{width - border}" height="{height - border}" '
                f'fill="none" stroke="{accent}" stroke-width="{border}"/>'
                f'<text x="50%" y="48%" text-anchor="middle" dominant-baseline="middle" fill="{accent}" '
                f'font-family="Arial, sans-serif" font-weight="700" font-size="64">{title}</text>')
    elif kind == "logo":
        body = (f'<rect width="{width}" height="{height}" rx="36" fill="{primary}"/>'
                f'<rect x="24" y="24" width="{width - 48}" height="{height - 48}" rx="24" fill="none" stroke="{accent}" stroke-width="8"/>'
                f'<text x="50%" y="46%" text-anchor="middle" dominant-baseline="middle" fill="{accent}" '
                f'font-family="Arial, sans-serif" font-weight="700" font-size="88">{title}</text>'
                f'<text x="50%" y="72%" text-anchor="middle" dominant-baseline="middle" fill="{primary}" '
                f'font-family="Arial, sans-serif" font-size="34" opacity="0">{sub}</text>')
    else:
        body = (f'<rect width="{width}" height="{height}" fill="{primary}"/>'
                f'<rect x="0" y="0" width="{width * 0.18:.0f}" height="{height}" fill="{accent}"/>'
                f'<rect x="{width * 0.22:.0f}" y="{height * 0.72:.0f}" width="{width * 0.62:.0f}" height="18" fill="{accent}"/>'
                f'<text x="{width * 0.24:.0f}" y="{height * 0.42:.0f}" fill="{accent}" font-family="Arial, sans-serif" '
                f'font-weight="700" font-size="84">{title}</text>'
                f'<text x="{width * 0.24:.0f}" y="{height * 0.58:.0f}" fill="{accent}" font-family="Arial, sans-serif" '
                f'font-size="38">{sub}</text>')
    return head + body + "</svg>\n"


def _asset_png_bytes(kind: str, width: int, height: int, primary: str, accent: str, name: str, handle: str, bio: str) -> bytes:
    """Safe local PNG preview drawn with Pillow. Same inputs give the same picture."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size):
        try:
            return ImageFont.load_default(size=size)
        except TypeError:  # older Pillow has one fixed size
            return ImageFont.load_default()

    bg, fg = _rgb(primary), _rgb(accent)
    img = Image.new("RGB", (width, height), bg)
    d = ImageDraw.Draw(img)
    border = max(8, width // 64)
    title = (name or "Your brand")[:40]
    sub = ((handle if kind != "cover" else bio) or "")[:60]
    if kind == "avatar":
        d.rectangle([border // 2, border // 2, width - border // 2 - 1, height - border // 2 - 1], outline=fg, width=border)
        d.text((width // 2, height // 2), title, fill=fg, font=font(max(24, width // 10)), anchor="mm")
    elif kind == "logo":
        d.rounded_rectangle([0, 0, width - 1, height - 1], radius=36, fill=bg)
        d.rounded_rectangle([24, 24, width - 25, height - 25], radius=24, outline=fg, width=8)
        d.text((width // 2, height // 2), title, fill=fg, font=font(max(28, min(96, height // 3))), anchor="mm")
    else:
        d.rectangle([0, 0, int(width * 0.18), height], fill=fg)
        d.rectangle([int(width * 0.22), int(height * 0.72), int(width * 0.84), int(height * 0.72) + 18], fill=fg)
        d.text((int(width * 0.24), int(height * 0.42)), title, fill=fg, font=font(max(28, min(96, height // 6))), anchor="lm")
        d.text((int(width * 0.24), int(height * 0.58)), sub, fill=fg, font=font(max(18, height // 13)), anchor="lm")
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=False)
    return buf.getvalue()


def _generate_assets(kit: dict, uid: str):
    """Make safe, deterministic SVG/PNG previews from the owner's own fields. Third-party or blocked assets stay off."""
    assets = kit.get("assets") or {}
    base = config.user_dir(uid) / "brand_assets" / str(kit.get("id") or "")
    if assets.get("rights") == "blocked_unknown_rights":
        shutil.rmtree(base, ignore_errors=True)
        return
    if not re.fullmatch(r"bk-[0-9a-f]{12}", str(kit.get("id") or "")):
        return
    f = kit.get("fields") or {}
    name = str((f.get("display_name") or {}).get("value") or "Your brand")
    handle = str((f.get("handle") or {}).get("value") or "")
    bio = str((f.get("bio") or {}).get("value") or "")
    primary = str((f.get("palette") or {}).get("value", {}).get("primary") or DEFAULT_PRIMARY)
    accent = str((f.get("palette") or {}).get("value", {}).get("accent") or DEFAULT_ACCENT)
    shutil.rmtree(base, ignore_errors=True)
    base.mkdir(parents=True, exist_ok=True)
    for key, (kind, label, width, height) in _ASSET_SPECS.items():
        old = assets.get(key) if isinstance(assets.get(key), dict) else {}
        text = str(old.get("text") or "")
        try:
            svg = _asset_svg(kind, width, height, primary, accent, name, handle, bio)
            png = _asset_png_bytes(kind, width, height, primary, accent, name, handle, bio)
            svg_path, png_path = base / f"{kind}.svg", base / f"{kind}.png"
            svg_bytes = svg.encode("utf-8")
            svg_path.write_bytes(svg_bytes)          # bytes keep the hash identical on Windows and POSIX
            png_path.write_bytes(png)
            assets[key] = {
                "kind": kind, "label": label, "status": "generated_preview", "text": text, "brief": text,
                "provenance": "generated suggestion", "rights": "generated_original_no_third_party",
                "files": {
                    "png": {"name": f"{kind}.png", "path": str(png_path), "mime": "image/png", "width": width,
                            "height": height, "sha256": hashlib.sha256(png).hexdigest()},
                    "svg": {"name": f"{kind}.svg", "path": str(svg_path), "mime": "image/svg+xml", "width": width,
                            "height": height, "sha256": hashlib.sha256(svg_bytes).hexdigest()},
                },
            }
        except Exception as e:  # noqa: BLE001 - a missing preview never blocks the text kit
            assets[key] = {"kind": kind, "label": label, "status": "spec_only", "text": text, "brief": text,
                           "provenance": "generated suggestion", "rights": "generated_original_no_third_party",
                           "files": {}, "reason": "Preview image could not be made here: " + str(e)[:120]}
    assets["rights"] = "generated_original_no_third_party"
    assets["reason"] = "Generated locally from the owner's own text and colours. No third-party logo, face or name is used."


def _asset_fingerprint(kit: dict) -> dict:
    out = {}
    for key in _ASSET_SPECS:
        item = (kit.get("assets") or {}).get(key)
        files = item.get("files") if isinstance(item, dict) else {}
        out[key] = {name: str((f or {}).get("sha256") or "") for name, f in (files or {}).items() if isinstance(f, dict)}
    return out


def _stale_info(kit: dict) -> tuple:
    """True when the campaign rules moved on after this kit was made. Never changes the kit."""
    uid = ctx.uid_or_none()
    key = str((kit.get("campaign") or {}).get("key") or "")
    if not uid or not key:
        return False, ""
    try:
        with ctx.as_user(uid):
            cur = campaign_rules.current(key, user=uid)
    except Exception:  # noqa: BLE001 - a missing campaign is reported by apply/edit separately
        return False, ""
    c = kit.get("campaign") or {}
    if int(cur.get("version") or 0) != int(c.get("rules_version") or 0) or str(cur.get("hash") or "") != str(c.get("rules_hash") or ""):
        return True, (f"Campaign rules changed after this brand kit was made (kit uses version {c.get('rules_version')}, "
                      f"now version {cur.get('version')}). Edit the kit and approve it again before applying.")
    return False, ""


def _preview_text(kit: dict) -> str:
    lines = [f"Brand kit {kit.get('id')} for campaign {kit.get('campaign', {}).get('name') or kit.get('campaign', {}).get('key')}",
             f"Status: {kit.get('status')}   Kit hash: {kit.get('kit_hash', '')[:12]}...",
             f"Campaign rules: version {kit.get('campaign', {}).get('rules_version', 0)} "
             f"hash {str(kit.get('campaign', {}).get('rules_hash', ''))[:12]}..."]
    for name, item in (kit.get("fields") or {}).items():
        val = item.get("value")
        if isinstance(val, dict):
            # the field's provenance is already shown in brackets; do not repeat the inner copy on the same line
            val = ", ".join(f"{k}={v}" for k, v in val.items() if k != "provenance")
        elif isinstance(val, list):
            val = " ".join("#" + str(x) for x in val)
        lines.append(f"{name}: {val}   [{item.get('provenance')}]")
    if kit.get("validation", {}).get("conflicts"):
        lines.append("Conflicts:")
        lines += [" - " + c["message"] for c in kit["validation"]["conflicts"]]
    if kit.get("validation", {}).get("missing_required"):
        lines.append("Missing required rules: " + ", ".join(x["label"] for x in kit["validation"]["missing_required"]))
    if kit.get("validation", {}).get("issues"):
        lines.append("Problems:")
        lines += [" - " + x["message"] for x in kit["validation"]["issues"]]
    return "\n".join(lines)


def _copy_profile_text(kit: dict) -> str:
    """Plain text the owner can copy into a social profile by hand. It is never sent to a platform."""
    f = kit.get("fields") or {}
    lines = []
    for label, key in (("Display name", "display_name"), ("Handle", "handle"), ("Bio", "bio"), ("Niche", "niche"),
                       ("Audience", "audience"), ("Brand voice", "tone"), ("CTA", "cta"),
                       ("Watermark", "watermark_text")):
        val = (f.get(key) or {}).get("value")
        if val not in (None, "", []):
            lines.append(f"{label}: {val}")
    return "\n".join(lines)


def _profile_checklist(kit: dict, platform: str) -> list:
    """Checklist shown after apply. Status uses supported, unsupported or not_verified with its evidence."""
    f = kit.get("fields") or {}
    assets = kit.get("assets") or {}
    cap = CAPABILITIES_FOR(platform)
    fields = cap.get("fields") or {}
    rows = [("display_name", "Display name", (f.get("display_name") or {}).get("value") or ""),
            ("handle", "Handle", (f.get("handle") or {}).get("value") or ""),
            ("bio", "Bio", (f.get("bio") or {}).get("value") or ""),
            ("avatar", "Profile picture", (assets.get("avatar_preview") or {}).get("text") or ""),
            ("banner", "Cover / banner", (assets.get("cover_preview") or {}).get("text") or "")]
    out = []
    for key, label, value in rows:
        c = fields.get(key) or {"status": "not_verified", "peakcut_status": "not_verified", "evidence": "", "url": ""}
        out.append({"field": key, "label": label, "value": value, "status": c.get("status", "not_verified"),
                    "peakcut_status": c.get("peakcut_status", "unsupported"), "evidence": c.get("evidence", ""),
                    "url": c.get("url", ""), "done": False})
    return out


def preview(kit: dict) -> dict:
    """Owner-facing preview: values with provenance, validation result, asset rights and manual steps."""
    stale, stale_reason = _stale_info(kit)
    platform = str(kit.get("platform") or ((kit.get("account") or {}).get("platform") or ""))
    return {
        "id": kit.get("id"), "status": kit.get("status"), "version": kit.get("version"),
        "kit_hash": kit.get("kit_hash"), "campaign": kit.get("campaign"),
        "fields": kit.get("fields"), "provenance": {k: v.get("provenance") for k, v in (kit.get("fields") or {}).items()},
        "validation": kit.get("validation"), "assets": kit.get("assets"), "template": kit.get("template"),
        "clip_settings": kit.get("clip_settings"), "tools": kit.get("tools"), "identity_basis": kit.get("identity_basis"),
        "approval": kit.get("approval"), "rejected": kit.get("rejection"), "applied": kit.get("applied"),
        "target_capability": kit.get("target_capability"), "platform": platform, "account": kit.get("account"),
        "stale": stale, "stale_reason": stale_reason,
        "manual_instructions": kit.get("manual_instructions") or [],
        "manual_checklist": kit.get("manual_checklist") or _profile_checklist(kit, platform),
        "profile_text": kit.get("profile_text") or _copy_profile_text(kit), "text": _preview_text(kit),
        "profile_update": kit.get("profile_update"), "profile_updates": (kit.get("profile_updates") or [])[-5:],
        "limits": "Campaign rules and brand preferences are kept separate. A clash is a validation failure for "
                  "the owner, never a silent rule rewrite. Profile changes need a preview and owner approval.",
    }


def _build_kit(campaign_key: str, account_id: str, guide_text: str, owner_input, now: float, uid: str,
               platform: str = "", kit_id: str = "") -> dict:
    camp = _campaign(campaign_key, uid)
    key = camp["key"]
    account = _account(account_id, uid)
    submitted_platform = _platform(platform)
    target_platform = submitted_platform or ((account or {}).get("platform") or "")
    rules = campaign_rules.current(key, user=uid)
    guide = parse_guide(guide_text)
    owner = _clean_owner_input(owner_input)
    prof, sug = _profile_and_suggestions(key, account["id"] if account else "")
    notes, issues, conflicts, missing_required = [], [], [], []
    toolkit = {}

    rf = _rule_fields(rules)
    # campaign rules that are required but not confirmed stay for the owner; never guessed
    for name in CAMPAIGN_FIELDS:
        f = rf[name]
        if f["status"] != "known":
            if f["required"]:
                missing_required.append({"field": name, "label": campaign_rules.LABELS.get(name, name),
                                         "status": f["status"]})
            if f["status"] == "needs_review":
                issues.append({"field": "campaign_rules", "code": "ambiguous_rule",
                               "message": "Campaign rule needs review: " + campaign_rules.LABELS.get(name, name) + "."})

    def pref(*names):
        """Value and provenance from owner input first, then the brand guide, then a saved branding profile."""
        for n in names:
            if owner.get(n) not in (None, "", []):
                return owner[n], "owner input", "owner input"
        for n in names:
            val = guide["fields"].get(n)
            if val not in (None, "", []):
                return val, "existing brand guide", "brand guide"
        return None, "", ""

    # ---- palette
    primary, accent, pal_prov, pal_src = _palette_choices(owner, guide, prof, sug, key, account, notes, issues, toolkit)
    palette = {"primary": primary, "accent": accent}

    # ---- identity and text fields
    display_name, dn_prov, dn_src = pref("display_name", "brand_name")
    if not display_name:
        if (prof or {}).get("display_name"):
            display_name, dn_prov, dn_src = prof["display_name"], "owner input", "saved branding profile"
        else:
            display_name, dn_prov, dn_src = "Clip Highlights", "generated suggestion", "PeakCut neutral suggestion"
    display_name = _text(display_name, TEXT_LIMITS["display_name"])
    handle, h_prov, h_src = pref("handle")
    if not handle:
        if (prof or {}).get("handle"):
            handle, h_prov, h_src = prof["handle"], "owner input", "saved branding profile"
        else:
            slug = re.sub(r"[^a-z0-9]+", "", display_name.lower())[:24]
            handle, h_prov, h_src = ("@" + slug) if slug else "@clips", "generated suggestion", "PeakCut suggestion"
    handle = _text(handle, TEXT_LIMITS["handle"]).lstrip("@")
    if handle:
        handle = "@" + handle
        if not re.fullmatch(r"@[A-Za-z0-9._-]{1,39}", handle):
            issues.append({"field": "handle", "code": "invalid_handle",
                           "message": "A handle can use letters, numbers, dots, dashes and underscores (up to 39)."})
    bio, b_prov, b_src = pref("bio")
    if not bio:
        if (prof or {}).get("bio"):
            bio, b_prov, b_src = prof["bio"], "owner input", "saved branding profile"
        else:
            bio, b_prov, b_src = "Short clips of the best moments.", "generated suggestion", "PeakCut suggestion"
    bio = _text(bio, TEXT_LIMITS["bio"])
    niche, n_prov, n_src = pref("niche")
    if not niche and (prof or {}).get("niche"):
        niche, n_prov, n_src = prof["niche"], "owner input", "saved branding profile"
    if not niche:
        niche, n_prov, n_src = "", "generated suggestion", "none chosen"
    niche = _text(niche, TEXT_LIMITS["niche"])
    audience, au_prov, au_src = pref("audience")
    if not audience and (prof or {}).get("audience"):
        audience, au_prov, au_src = prof["audience"], "owner input", "saved branding profile"
    if not audience:
        audience, au_prov, au_src = "", "generated suggestion", "none chosen"
    audience = _text(audience, TEXT_LIMITS["audience"])
    tone, t_prov, t_src = pref("tone")
    if not tone and (prof or {}).get("tone"):
        tone, t_prov, t_src = prof["tone"], "owner input", "saved branding profile"
    if not tone:
        tone, t_prov, t_src = "Friendly, direct.", "generated suggestion", "PeakCut suggestion"
    tone = _text(tone, TEXT_LIMITS["tone"])

    # ---- campaign constraints against brand preferences
    captions_rule = rf["captions"]
    captions_pref, cap_prov, cap_src = pref("captions")
    if captions_pref is None and (prof or {}).get("captions") is not None:
        captions_pref, cap_prov, cap_src = bool(prof["captions"]), "owner input", "saved branding profile"
    if captions_rule["status"] == "known":
        camp_caps = bool(captions_rule["value"])
        if captions_pref is not None and bool(captions_pref) != camp_caps:
            conflicts.append({"field": "captions", "campaign_value": camp_caps, "brand_value": bool(captions_pref),
                              "message": f"Campaign rule asks for captions {'on' if camp_caps else 'off'}, but the "
                                         f"brand preference asks for {'on' if captions_pref else 'off'}. "
                                         "Choose which one the owner wants before approving."})
        captions_show, captions_prov, captions_src = camp_caps, "campaign rule", "campaign rule"
    else:
        captions_show = captions_pref if captions_pref is not None else True
        captions_prov = cap_prov if captions_pref is not None else "generated suggestion"
        captions_src = cap_src if captions_pref is not None else "PeakCut default"

    # CTA
    cta_rule = rf["cta"]
    cta_pref, cta_p, cta_s = pref("cta")
    if cta_rule["status"] == "known":
        camp_cta = _text(cta_rule["value"], TEXT_LIMITS["cta"])
        if cta_pref is not None and _text(cta_pref, TEXT_LIMITS["cta"]).lower() != camp_cta.lower():
            conflicts.append({"field": "cta", "campaign_value": camp_cta, "brand_value": cta_pref,
                              "message": f"Campaign rule asks for the CTA \"{camp_cta}\", but the brand preference "
                                         f"asks for \"{cta_pref}\". Keep the campaign rule or change it yourself."})
        cta, cta_prov, cta_src = camp_cta, "campaign rule", "campaign rule"
    else:
        cta, cta_prov, cta_src = (cta_pref, cta_p, cta_s) if cta_pref is not None else \
            ("Follow for more short clips.", "generated suggestion", "PeakCut suggestion")
        cta = _text(cta, TEXT_LIMITS["cta"])

    # hashtags: campaign tags first, brand extras after, within the kit's own limit
    htags_rule = rf["hashtags"]
    brand_tags, tag_p, tag_s = pref("hashtags")
    if brand_tags is None and (prof or {}).get("hashtags"):
        brand_tags, tag_p, tag_s = list(prof["hashtags"]), "owner input", "saved branding profile"
    brand_tags = _tags(brand_tags or [])
    if htags_rule["status"] == "known":
        camp_tags = _tags(htags_rule["value"] or [])
        if len(camp_tags) > MAX_HASHTAGS:
            issues.append({"field": "hashtags", "code": "hashtag_limit",
                           "message": f"The campaign requires more than {MAX_HASHTAGS} hashtags; the kit keeps {MAX_HASHTAGS}."})
        merged = list(camp_tags)
        for t in brand_tags:
            if t.lower() not in [x.lower() for x in merged]:
                merged.append(t)
        if len(merged) > MAX_HASHTAGS and brand_tags:
            notes.append(f"Extra brand hashtags past {MAX_HASHTAGS} were left out.")
        hashtags, tags_prov, tags_src = merged[:MAX_HASHTAGS], "campaign rule", "campaign rule + brand extras"
        if brand_tags:
            notes.append("Brand hashtags were added after the campaign's required hashtags.")
    else:
        hashtags, tags_prov, tags_src = brand_tags[:MAX_HASHTAGS], tag_p or "generated suggestion", tag_s or "PeakCut suggestion"

    mentions_rule = rf["mentions"]
    mentions = _tags(mentions_rule["value"] or []) if mentions_rule["status"] == "known" else []
    mentions_prov = "campaign rule" if mentions_rule["status"] == "known" else "generated suggestion"
    disclosure_rule = rf["disclosure"]
    disclosure = _text(disclosure_rule["value"], 120) if disclosure_rule["status"] == "known" else ""
    disclosure_prov = "campaign rule" if disclosure_rule["status"] == "known" else "generated suggestion"

    # watermark text: campaign rule wins; a brand preference that disagrees is a conflict
    wm_rule = rf["watermark"]
    wm_pref, wm_p, wm_s = pref("watermark_text", "watermark")
    if wm_rule["status"] == "known":
        wm_val = wm_rule["value"]
        camp_wm = _text((wm_val.get("text") if isinstance(wm_val, dict) else wm_val), TEXT_LIMITS["watermark_text"])
        if not camp_wm:
            issues.append({"field": "watermark_text", "code": "ambiguous_rule",
                           "message": "Campaign watermark rule is confirmed but has no text."})
        if wm_pref is not None and _text(wm_pref, TEXT_LIMITS["watermark_text"]).lower() != camp_wm.lower():
            conflicts.append({"field": "watermark_text", "campaign_value": camp_wm, "brand_value": wm_pref,
                              "message": f"Campaign rule asks for the watermark \"{camp_wm}\", but the brand "
                                         f"preference asks for \"{wm_pref}\". Keep the campaign rule or change it yourself."})
        watermark_text, wm_prov, wm_src = camp_wm, "campaign rule", "campaign rule"
    else:
        if wm_pref is not None:
            watermark_text, wm_prov, wm_src = _text(wm_pref, TEXT_LIMITS["watermark_text"]), wm_p, wm_s
        elif (prof or {}).get("watermark_text"):
            watermark_text, wm_prov, wm_src = prof["watermark_text"], "owner input", "saved branding profile"
        else:
            watermark_text, wm_prov, wm_src = "", "generated suggestion", "none chosen"
    watermark_on = bool(watermark_text) or (wm_rule["status"] == "known" and wm_rule["required"])

    # template, caption style, layout
    template_pref, tmpl_prov, tmpl_src = pref("template")
    if template_pref is None and (prof or {}).get("template"):
        template_pref, tmpl_prov, tmpl_src = prof["template"], "owner input", "saved branding profile"
    if template_pref:
        tpl = templates.get(template_pref)
        if not tpl:
            issues.append({"field": "template", "code": "unknown_template",
                           "message": f"The style \"{template_pref}\" is not in PeakCut. Pick another one."})
            tpl = templates.get(templates.default_id())
            template_id = template_pref
        else:
            template_id = tpl["id"]
    else:
        fallback_tid = ((sug.get("template") or {}).get("id")) or templates.default_id()
        tpl = templates.get(fallback_tid) or templates.get(templates.default_id())
        template_id, tmpl_prov, tmpl_src = tpl["id"], "generated suggestion", "PeakCut branding.suggestions"
    look = templates.clean_look(tpl["look"])
    layout_pref, lay_prov, lay_src = pref("layout")
    if layout_pref:
        if layout_pref not in templates.LAYOUTS:
            issues.append({"field": "layout", "code": "invalid_layout",
                           "message": f"The layout \"{layout_pref}\" is not offered by the clipper."})
            layout = look["layout"]
        else:
            layout, lay_prov, lay_src = layout_pref, lay_prov, lay_src
    else:
        layout, lay_prov, lay_src = look["layout"], "generated suggestion", "template default"
    look = {**look, "layout": layout, "cap": {**look["cap"], "color": primary.lstrip("#"), "hi": accent.lstrip("#"),
                                             "show": bool(captions_show)}}
    caption_style = {"anim": look["cap"]["anim"], "font": look["cap"]["font"], "size": look["cap"]["size"],
                     "show": bool(captions_show), "primary_color": primary, "highlight_color": accent,
                     "template_id": template_id, "provenance": captions_prov}

    # aspect ratio and duration: the clipper makes 9:16 clips only
    ar_rule = rf["aspect_ratio"]
    if ar_rule["status"] == "known" and str(ar_rule["value"]) != "9:16":
        conflicts.append({"field": "aspect_ratio", "campaign_value": ar_rule["value"], "brand_value": "9:16",
                          "message": f"Campaign rule asks for aspect ratio {ar_rule['value']}, but PeakCut's "
                                     "clipper renders 9:16 clips only."})
    dur_rule = rf["duration"]
    min_len, max_len = None, None
    if dur_rule["status"] == "known":
        try:
            lo, hi = int(dur_rule["value"]["min"]), int(dur_rule["value"]["max"])
        except (KeyError, TypeError, ValueError):
            lo, hi = 0, 0
        problem = campaign_rules.clip_length_problem(lo, hi)
        if problem:
            conflicts.append({"field": "duration", "campaign_value": dur_rule["value"], "brand_value": "5-180",
                              "message": "Campaign rule asks for " + problem})
        else:
            min_len, max_len = lo, hi

    # campaign rights and prohibited words
    rights_rule = rf["rights"]
    if rights_rule["status"] == "known":
        can = rights_rule["value"].get("can_use") if isinstance(rights_rule["value"], dict) else rights_rule["value"]
        if can is False:
            issues.append({"field": "rights", "code": "rights_not_allowed",
                           "message": "Campaign rule does not allow reusing this source content."})
    platforms_rule = rf["platforms"]
    if target_platform and platforms_rule["status"] == "known":
        allowed = [_platform(x) for x in (platforms_rule["value"] or [])]
        if allowed and target_platform not in allowed:
            conflicts.append({"field": "platforms", "campaign_value": platforms_rule["value"],
                              "brand_value": target_platform,
                              "message": f"The campaign does not list {target_platform} as a supported platform."})
    prohibited = _tags(rf["prohibited"]["value"] or []) if rf["prohibited"]["status"] == "known" else []
    check_text = " ".join([display_name, bio, niche, audience, cta, tone, watermark_text, " ".join(hashtags)]).lower()
    bad_words = [w for w in prohibited if w.lower() in check_text]
    if bad_words:
        issues.append({"field": "prohibited", "code": "prohibited_content",
                       "message": "The kit text uses words the campaign prohibits: " + ", ".join(bad_words[:5]) + "."})

    # rights risk: third-party name, logo or photo with unknown rights blocks asset generation and use
    third_party = bool(owner.get("third_party_assets") or guide["rights"].get("third_party_assets")
                       or guide["rights"].get("use_logo_from") or guide["rights"].get("use_photo_from")
                       or owner.get("logo") or owner.get("avatar") or owner.get("cover"))
    rights_confirmed = bool(owner.get("rights_confirmed") or guide["rights"].get("rights_confirmed"))
    if third_party and not rights_confirmed:
        assets = {"avatar_preview": {"kind": "avatar", "status": "blocked"}, "logo_preview": {"kind": "logo", "status": "blocked"},
                  "cover_preview": {"kind": "cover", "status": "blocked"}, "rights": "blocked_unknown_rights",
                  "reason": "Third-party name, logo or photo rights are not confirmed. PeakCut does not generate or "
                            "use them."}
        issues.append({"field": "assets", "code": "asset_rights_blocked",
                       "message": "Third-party brand asset rights are not confirmed, so asset generation and use are blocked."})
    else:
        assets = {
            "avatar_preview": {"kind": "avatar", "status": "preview_text_only",
                               "text": f"{display_name} on {primary} with a thin {accent} edge."},
            "logo_preview": {"kind": "logo", "status": "preview_text_only",
                             "text": f"Wordmark \"{display_name}\" in {accent} on {primary}."},
            "cover_preview": {"kind": "cover", "status": "preview_text_only",
                              "text": f"{display_name} banner with {primary} and {accent} blocks and \"{bio[:80]}\"."},
            "rights": "owner_confirmed" if rights_confirmed else "no_third_party_asset_requested",
            "reason": "Text preview only. PeakCut generates no pictures or logos.",
        }

    # required kit fields (PeakCut's own verified limits)
    for name, label, val in (("display_name", "display name", display_name), ("handle", "handle", handle),
                             ("bio", "bio", bio), ("hashtags", "hashtags", hashtags)):
        if not val:
            issues.append({"field": name, "code": "missing_field", "message": f"The kit has no {label}."})
    for name, val in (("primary_color", primary), ("accent_color", accent)):
        if not _hex(val):
            issues.append({"field": "palette", "code": "invalid_color", "message": f"{name} must look like #RRGGBB."})

    fields = {
        "display_name": _field(display_name, dn_prov, dn_src),
        "handle": _field(handle, h_prov, h_src),
        "bio": _field(bio, b_prov, b_src),
        "cta": _field(cta, cta_prov, cta_src),
        "niche": _field(niche, n_prov, n_src),
        "audience": _field(audience, au_prov, au_src),
        "tone": _field(tone, t_prov, t_src),
        "palette": _field(palette, pal_prov, pal_src),
        "watermark_text": _field(watermark_text, wm_prov, wm_src),
        "hashtags": _field(hashtags, tags_prov, tags_src),
        "mentions": _field(mentions, mentions_prov, "campaign rule" if mentions_prov == "campaign rule" else "none required"),
        "disclosure": _field(disclosure, disclosure_prov, "campaign rule" if disclosure_prov == "campaign rule" else "none chosen"),
        "caption_style": _field(caption_style, captions_prov, captions_src),
        "template": _field(template_id, tmpl_prov, tmpl_src),
        "layout": _field(layout, lay_prov, lay_src),
    }
    for name in ("display_name", "handle", "bio", "niche", "audience", "cta", "tone", "watermark_text"):
        fields[name]["limit"] = TEXT_LIMITS.get(name, 200)
    fields["hashtags"]["limit"] = MAX_HASHTAGS

    missing_required = [x for x in missing_required]
    optional_missing = [name for name in ("niche", "audience") if not fields[name]["value"]]
    validation = {
        "ok": not conflicts and not missing_required and not issues,
        "issues": issues, "conflicts": conflicts, "missing_required": missing_required,
        "warnings": notes,
        "optional_missing": optional_missing,
        "completeness": {"required_missing": len(missing_required), "optional_missing": optional_missing,
                         "complete": not missing_required and not optional_missing},
        "provenance": {k: v["provenance"] for k, v in fields.items()},
        "field_limits": {"source": "PeakCut verified branding limits", **{k: TEXT_LIMITS[k] for k in
                        ("display_name", "handle", "bio", "niche", "audience", "cta", "tone", "watermark_text")},
                        "hashtags": MAX_HASHTAGS},
        "platform_limits": {"status": "not_verified",
                            "note": "Platform-specific profile limits are not verified in PeakCut, so only "
                                    "PeakCut's saved limits are checked."},
    }
    clip_settings = {
        "colors": {"primary": primary, "accent": accent},
        "caption_style": caption_style,
        "template": template_id,
        "template_source_look": look,
        "layout": layout,
        "watermark": bool(watermark_on),
        "watermark_text": watermark_text,
        "captions_show": bool(captions_show),
        "min_len": min_len, "max_len": max_len,
        "campaign_rules": {"version": int(rules["version"]), "hash": str(rules["hash"])},
    }
    kit = {
        "id": kit_id or ("bk-" + hashlib.sha256(f"{key}\n{time.time()}\n{ctx.uid()}".encode()).hexdigest()[:12]),
        "version": 1, "status": "needs_review", "kind": "brand_kit",
        "campaign": {"key": key, "name": str(camp.get("name") or key)[:120], "rules_version": int(rules["version"]),
                     "rules_hash": str(rules["hash"]), "rules_updated_at": rules.get("updated_at", 0),
                     "rules_updated_at_text": rules.get("updated_at_text", ""), "source": "campaign_rules.current"},
        "campaign_constraints": rf,
        "account": account,
        "platform": target_platform,
        "platform_source": "owner request" if submitted_platform else ("account" if target_platform else ""),
        "brand_guide": {"provided": guide["provided"], "hash": guide["hash"] if guide["provided"] else "",
                        "parsed_fields": guide["fields"], "rights_flags": guide["rights"]},
        "owner_input": {k: v for k, v in owner.items() if k != "guide_file"},
        "identity_basis": "owner-provided" if dn_prov in ("owner input", "existing brand guide") else
                          "neutral generated suggestion (campaign name is not used as the owner's identity)",
        "fields": fields, "assets": assets, "template": {"id": template_id, "name": templates.label(template_id)},
        "clip_settings": clip_settings, "plan": copy.deepcopy(clip_settings),
        "validation": validation, "tools": toolkit,
        "manual_instructions": [], "audit": [], "created_at": now, "updated_at": now,
        "approved_at": 0, "approved_at_text": "", "approved_by": "", "approval": None,
        "applied_at": 0, "applied_at_text": "",
        "limits": "The kit uses saved campaign rules and your own choices. It does not change social profiles, "
                  "create accounts, verify anything or publish.",
    }
    _generate_assets(kit, uid)
    kit["kit_hash"] = _kit_hash(kit)
    _audit(kit, "created", now, details={"provider": "PeakCut"})
    _audit(kit, "validated", now, details={"ok": validation["ok"], "conflicts": len(conflicts),
                                           "missing_required": len(missing_required), "issues": len(issues)})
    return kit


def _kit_hash(kit: dict) -> str:
    return _digest({"campaign": kit["campaign"], "fields": kit["fields"], "plan": kit.get("plan") or kit["clip_settings"],
                    "guide_hash": (kit.get("brand_guide") or {}).get("hash", ""),
                    "identity_basis": kit.get("identity_basis"), "assets": _asset_fingerprint(kit)})


def create(campaign_key: str, account_id: str = "", brand_guide_text: str = "", owner_input=None, now: float = None,
           platform: str = "") -> dict:
    """Draft and validate a brand kit for a campaign. Nothing is approved or applied here."""
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = _build_kit(campaign_key, account_id, brand_guide_text, owner_input, now, uid, platform=platform)
    d = _read()
    d["kits"][kit["id"]] = kit
    _write(d)
    accounts.link_brand_kit((kit.get("account") or {}).get("id"), kit["id"], kit["campaign"]["key"], kit.get("status"))
    opslog.write("brand_kit_created", user=uid, kit=kit["id"], campaign=kit["campaign"]["key"],
                 rules_version=kit["campaign"]["rules_version"], ok=kit["validation"]["ok"])
    return copy.deepcopy(kit)


def get(kit_id: str) -> dict:
    kit = _read()["kits"].get(str(kit_id or "").strip())
    if not kit:
        raise LookupError(kit_id)
    return copy.deepcopy(kit)


_GUIDE_LINES = (("display_name", "Brand name"), ("handle", "Handle"), ("bio", "Bio"), ("niche", "Niche"),
                ("audience", "Audience"), ("tone", "Tone"),
                ("cta", "CTA"), ("primary_color", "Primary color"), ("accent_color", "Accent color"),
                ("watermark_text", "Watermark"), ("captions", "Captions"), ("hashtags", "Hashtags"),
                ("template", "Template"), ("layout", "Layout"), ("industry", "Industry"))


def _guide_text_from_kit(kit: dict) -> str:
    """Rebuild the simple guide lines stored with a kit so an edit keeps the guide fields and rights flags."""
    guide = kit.get("brand_guide") or {}
    parsed = guide.get("parsed_fields") or {}
    rights = guide.get("rights_flags") or {}
    lines = []
    for key, label in _GUIDE_LINES:
        val = parsed.get(key)
        if val in (None, "", []):
            continue
        if isinstance(val, (list, tuple)):
            val = ", ".join(str(x) for x in val)
        elif isinstance(val, bool):
            val = "true" if val else "false"
        lines.append(f"{label}: {val}")
    for key, value in rights.items():
        if isinstance(value, bool):
            value = "true" if value else "false"
        lines.append(f"{key}: {value}")
    return "\n".join(lines)


def edit(kit_id: str, changes: dict, note: str = "", now: float = None) -> dict:
    """Owner edits fields and makes a new kit version. Any old approval becomes a review again, never stale silently."""
    now = time.time() if now is None else now
    uid = ctx.uid()
    old = get(kit_id)
    raw = dict(changes or {})
    allowed = set(OWNER_KEYS)
    clean = _clean_owner_input({k: v for k, v in raw.items() if k in allowed and v not in (None, "")})
    merged = dict(old.get("owner_input") or {})
    for key in OWNER_KEYS:
        if key in raw:
            if key in clean:
                merged[key] = clean[key]
            else:
                merged.pop(key, None)
    account_id = str((old.get("account") or {}).get("id") or "")
    platform = str(old.get("platform") or "") if old.get("platform_source") == "owner request" else ""
    camp_key = str((old.get("campaign") or {}).get("key") or "")
    new = _build_kit(camp_key, account_id, _guide_text_from_kit(old), merged, now, uid, platform=platform, kit_id=old["id"])
    new["version"] = int(old.get("version") or 1) + 1
    new["created_at"] = old.get("created_at") or now
    new["audit"] = copy.deepcopy(old.get("audit") or [])
    _audit(new, "edited", now, str(note or "")[:300], {"version": new["version"],
           "fields": sorted(k for k in raw if k in allowed), "kit_hash": new.get("kit_hash", "")})
    _audit(new, "validated", now, details={"ok": new["validation"]["ok"],
           "conflicts": len(new["validation"]["conflicts"]),
           "missing_required": len(new["validation"]["missing_required"]),
           "issues": len(new["validation"]["issues"])})
    d = _read()
    d["kits"][old["id"]] = new
    _write(d)
    opslog.write("brand_kit_edited", user=uid, kit=old["id"], version=new["version"], ok=new["validation"]["ok"])
    return preview(new)


def reject(kit_id: str, note: str = "", now: float = None) -> dict:
    """Owner rejects this kit version. Editing it later makes a fresh needs_review version."""
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = get(kit_id)
    if kit.get("status") not in ("draft", "needs_review", "approved", "ready_to_apply", "manual_setup_required"):
        raise ValueError("This brand kit cannot be rejected from its current state.")
    c = kit.get("campaign") or {}
    kit.update(status="rejected", rejected_at=now, rejected_at_text=_iso(now), rejected_by=uid,
               rejection={"kit_hash": kit.get("kit_hash", ""), "rules_version": c.get("rules_version", 0),
                          "rules_hash": c.get("rules_hash", ""), "rejected_at": now,
                          "rejected_at_text": _iso(now), "rejected_by": uid, "note": str(note or "")[:300]},
               approval=None)
    _save(kit, now, "rejected", note, {"rejected_by": uid})
    opslog.write("brand_kit_rejected", user=uid, kit=kit["id"], version=kit.get("version", 1))
    return preview(kit)


def asset_path(kit_id: str, name: str):
    """A generated preview file for this kit only. Anything outside the kit's asset folder is refused."""
    kit = get(kit_id)
    name = str(name or "")
    if not re.fullmatch(r"(avatar|logo|cover)\.(png|svg)|youtube_banner\.png", name):
        raise LookupError(name)
    base = (config.user_dir(ctx.uid()) / "brand_assets" / str(kit.get("id") or "")).resolve()
    if name == "youtube_banner.png":
        banner = ((kit.get("profile_update") or {}).get("banner_asset") or {})
        path = (base / name).resolve()
        if banner.get("name") == name and banner.get("sha256") and path.is_file() and base in path.parents \
                and hashlib.sha256(path.read_bytes()).hexdigest() == banner["sha256"]:
            return path
        raise LookupError(name)
    for key in _ASSET_SPECS:
        item = (kit.get("assets") or {}).get(key)
        files = item.get("files") if isinstance(item, dict) else {}
        for f in (files or {}).values():
            if isinstance(f, dict) and f.get("name") == name:
                path = Path(str(f.get("path") or "")).resolve()
                if path.is_file() and base in path.parents:
                    return path
    raise LookupError(name)


def list_kits(campaign_key: str = "") -> list:
    kits = list(_read()["kits"].values())
    if campaign_key:
        kits = [k for k in kits if (k.get("campaign") or {}).get("key") == campaign_key]
    kits.sort(key=lambda k: -float(k.get("updated_at") or 0))
    return [preview(k) for k in kits]


def _save(kit: dict, now: float, action: str, note: str = "", details: dict = None):
    kit["updated_at"] = now
    _audit(kit, action, now, note, details)
    d = _read()
    d["kits"][kit["id"]] = copy.deepcopy(kit)
    _write(d)
    accounts.link_brand_kit((kit.get("account") or {}).get("id"), kit["id"],
                            (kit.get("campaign") or {}).get("key"), kit.get("status"))


def _check_rules_current(kit: dict, uid: str) -> dict:
    key = (kit.get("campaign") or {}).get("key") or ""
    cur = campaign_rules.current(key, user=uid)
    want_v, want_h = (kit.get("campaign") or {}).get("rules_version"), (kit.get("campaign") or {}).get("rules_hash")
    if int(cur["version"]) != int(want_v or 0) or str(cur["hash"]) != str(want_h or ""):
        raise ValueError("Campaign rules changed after this brand kit was made. Make the kit again and review it.")
    return cur


def approve(kit_id: str, note: str = "", now: float = None) -> dict:
    """Owner approval: locks this exact kit hash and campaign rule version. No account change happens."""
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = get(kit_id)
    if kit.get("status") not in ("draft", "needs_review"):
        raise ValueError("This brand kit cannot be approved from its current state.")
    if not (kit.get("validation") or {}).get("ok"):
        raise ValueError("Resolve the validation conflicts, missing required rules and problems before approving.")
    _check_rules_current(kit, uid)
    if _kit_hash(kit) != kit.get("kit_hash"):
        raise ValueError("The brand kit changed after validation. Make it again before approving.")
    kit.update(status="approved", approved_at=now, approved_at_text=_iso(now), approved_by=uid,
               approval={"kit_hash": kit["kit_hash"], "rules_version": kit["campaign"]["rules_version"],
                         "rules_hash": kit["campaign"]["rules_hash"], "approved_at": now,
                         "approved_at_text": _iso(now), "approved_by": uid, "note": str(note or "")[:300]})
    _save(kit, now, "approved", note, {"approved_by": uid})
    opslog.write("brand_kit_approved", user=uid, kit=kit["id"], kit_hash=kit["kit_hash"][:16],
                 rules_version=kit["campaign"]["rules_version"])
    return preview(kit)


def _manual_steps(kit: dict, platform: str) -> tuple:
    f = kit["fields"]
    lines = [f"Display name: {f['display_name']['value']}", f"Handle: {f['handle']['value']}",
             f"Bio: {f['bio']['value']}", f"Profile picture: {kit['assets']['avatar_preview'].get('text', '')}"]
    avatar = (kit.get("assets") or {}).get("avatar_preview") or {}
    if (avatar.get("files") or {}).get("png"):
        lines.append(f"Profile picture file: use the generated preview {avatar['files']['png']['name']}.")
    if f.get("cta", {}).get("value"):
        lines.append(f"CTA: {f['cta']['value']}")
    banner = kit["assets"]["cover_preview"].get("text", "")
    if banner:
        lines.append(f"Banner: {banner}")
    cap = CAPABILITIES_FOR(platform)
    lines.append("Do the remaining manual fields on " + (platform or "the platform") + ": " + cap["reason"])
    lines.append("PeakCut did not change your profile in this step and did not mark it as fully applied. "
                 "Nothing was sent to the platform.")
    return lines


def CAPABILITIES_FOR(platform: str) -> dict:
    return PROFILE_CAPABILITIES.get(_platform(platform) or "unknown", PROFILE_CAPABILITIES["unknown"])


def profile_capabilities() -> dict:
    """What each platform API can do to a profile with PeakCut's current scopes. No live calls."""
    return {"platforms": copy.deepcopy(PROFILE_CAPABILITIES),
            "note": "YouTube bio and banner can use the official Data API only after the owner previews the exact "
                    "fields, reauthorizes with a profile-edit scope and approves each change. Instagram, TikTok and "
                    "all other YouTube profile fields stay manual. A field is marked applied only after the API "
                    "response confirms the new value; an error, partial result or uncertain answer stays visible."}


def _approved_assets(kit: dict, uid: str) -> dict:
    """Files passed to the clipper and Drive only after approval. Each path must be inside the kit's asset folder."""
    base = (config.user_dir(uid) / "brand_assets" / str(kit.get("id") or "")).resolve()
    if not any((item.get("files") or {}) for item in (kit.get("assets") or {}).values() if isinstance(item, dict)):
        _generate_assets(kit, uid)          # rebuild deterministic previews if a previous temp copy was cleaned
    out = {}
    for key in _ASSET_SPECS:
        item = (kit.get("assets") or {}).get(key)
        files = item.get("files") if isinstance(item, dict) else {}
        if not isinstance(files, dict):
            continue
        for fmt, f in files.items():
            if not isinstance(f, dict):
                continue
            path = Path(str(f.get("path") or "")).resolve()
            if not path.is_file() or base not in path.parents:
                continue
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != str(f.get("sha256") or ""):
                continue
            out[item.get("kind", key.split("_")[0]) + "." + str(fmt)] = {
                "path": str(path), "sha256": str(f.get("sha256") or ""), "mime": str(f.get("mime") or ""),
                "name": str(f.get("name") or path.name), "width": int(f.get("width") or 0),
                "height": int(f.get("height") or 0)}
    return out


def apply(kit_id: str, note: str = "", account_id: str = "", now: float = None) -> dict:
    """After owner approval, pass the approved look to PeakCut's clipper and return manual profile steps.

    Never calls a social platform API; profile updates use `profile_updates.py` separately.
    """
    now = time.time() if now is None else now
    uid = ctx.uid()
    kit = get(kit_id)
    status = kit.get("status")
    if status not in ("approved", "ready_to_apply", "manual_setup_required"):
        raise PermissionError("The owner must approve this brand kit before it can be applied.")
    if status == "approved":
        _check_rules_current(kit, uid)
        if _kit_hash(kit) != kit.get("kit_hash"):
            raise ValueError("The brand kit changed after approval. Make it again and approve it.")
    target = kit.get("account") or (_account(account_id, uid) if account_id else None)
    if account_id and kit.get("account") and kit["account"].get("id") != str(account_id).strip():
        target = _account(account_id, uid)
    cs = kit.get("clip_settings") or {}
    try:
        # create one own template with the approved colours and caption style for the built-in clipper
        base_look = templates.clean_look(cs.get("template_source_look") or {})
        look = {**base_look, "layout": cs.get("layout") or base_look.get("layout"),
                "cap": {**base_look["cap"], "color": (cs.get("colors") or {}).get("primary", DEFAULT_PRIMARY).lstrip("#"),
                        "hi": (cs.get("colors") or {}).get("accent", DEFAULT_ACCENT).lstrip("#"),
                        "show": bool(cs.get("captions_show", True))}}
        tpl = templates.add({"name": ("Brand kit: " + kit["fields"]["display_name"]["value"])[:40], "look": look})
    except Exception as e:  # noqa: BLE001 - a failed template save is a failed apply, never a false success
        kit.update(status="failed", failed_at=now)
        _save(kit, now, "failed", note, {"error": str(e)[:200]})
        return preview(kit)
    kit.setdefault("applied", {})
    assets = _approved_assets(kit, uid)
    kit["clip_settings"] = {**cs, "template": tpl["id"], "template_name": tpl["name"],
                            "look": templates.clean_look(tpl["look"]), "assets": assets}
    kit["template"] = {"id": tpl["id"], "name": tpl["name"]}
    kit.update(status="ready_to_apply", applied_at=now, applied_at_text=_iso(now))
    _save(kit, now, "ready_to_apply", note, {"template_id": tpl["id"], "clipper_settings": True,
                                              "asset_count": len(assets)})
    platform = _platform((target or {}).get("platform") or kit.get("platform") or "")
    cap = CAPABILITIES_FOR(platform) if platform else PROFILE_CAPABILITIES["unknown"]
    kit["manual_instructions"] = _manual_steps(kit, platform)
    kit["manual_checklist"] = _profile_checklist(kit, platform)
    kit["profile_text"] = _copy_profile_text(kit)
    kit["target_capability"] = cap
    kit["applied"]["profile"] = {"status": "manual_setup_required", "platform": platform,
                                 "capability": cap["profile_edit"], "reason": cap["reason"],
                                 "applied_by_api": False}
    kit.update(status="manual_setup_required")
    _save(kit, now, "manual_setup_required", note, {"platform": platform, "capability": cap["profile_edit"]})
    opslog.write("brand_kit_applied_to_clipper", user=uid, kit=kit["id"], template=kit["template"]["id"],
                 rules_version=kit["campaign"]["rules_version"], profile_status="manual_setup_required")
    return preview(kit)


def active_for_campaign(campaign_key: str, user: str = None) -> dict:
    """The newest approved kit for this campaign whose campaign rules still match, else None.

    Used by the built-in clipper when a video is created for the campaign.
    """
    key = str(campaign_key or "").strip()
    if not key:
        return None
    uid = user or ctx.uid_or_none()
    if not uid:
        return None
    with ctx.as_user(uid):
        d = _read()
        cur = campaign_rules.current(key, user=uid)
    best = None
    for kit in d["kits"].values():
        if (kit.get("campaign") or {}).get("key") != key:
            continue
        if kit.get("status") not in ("approved", "ready_to_apply", "manual_setup_required"):
            continue
        if not (kit.get("validation") or {}).get("ok"):
            continue
        if int((kit.get("campaign") or {}).get("rules_version") or 0) != int(cur["version"]) or \
                str((kit.get("campaign") or {}).get("rules_hash") or "") != str(cur["hash"]):
            continue
        if not (kit.get("clip_settings") or {}).get("template") or not templates.get(kit["clip_settings"]["template"]):
            continue
        if best is None or float(kit.get("approved_at") or 0) > float(best.get("approved_at") or 0):
            best = kit
    if not best:
        return None
    out = copy.deepcopy(best)
    if not (out.get("clip_settings") or {}).get("assets"):
        out.setdefault("clip_settings", {})["assets"] = _approved_assets(out, uid)
    return out
