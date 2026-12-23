"""Account branding: saved look and voice choices, text ideas, and checks against saved clips.

A branding profile can belong to the whole account (the default), one campaign, one streamer or one connected
social account. It holds identity text (display name, handle, bio, link), a voice note (niche, audience, tone),
a look (style, caption colour, highlight colour) and brand hashtags and watermark text.

Branding checks compare a saved profile with what PeakCut already wrote down for a video and its clips. They do
not watch a clip again, change a clip, create an account, reserve a handle, make pictures or publish anything.
Text ideas are suggestions built from saved campaign, streamer and style details. They are not checked against
any social platform and are not promises about availability.
"""
import copy
import json
import re
import threading
import time

from . import accounts, campaign_rules, config, creators, ctx, jobs, templates

FIELDS = ("display_name", "handle", "bio", "niche", "audience", "tone", "link",
          "primary_color", "accent_color", "template", "hashtags", "watermark_text")
TEXT_LIMITS = {"display_name": 60, "handle": 40, "bio": 200, "niche": 80, "audience": 120,
               "tone": 120, "link": 200, "watermark_text": 60}
REQUIRED = ("display_name", "handle", "bio", "primary_color", "accent_color", "template", "hashtags")
OPTIONAL = ("niche", "audience", "tone")
PROVENANCE = ("owner input", "existing brand guide", "campaign rule", "generated suggestion")
SCOPES = ("default", "campaign", "creator", "account")
LABELS = {"display_name": "display name", "handle": "handle", "bio": "bio", "niche": "niche",
          "audience": "audience", "tone": "tone", "link": "link", "primary_color": "caption colour",
          "accent_color": "highlight colour", "template": "style", "hashtags": "brand hashtags",
          "watermark_text": "watermark text"}
CHECKLIST = ("display_name", "handle", "bio", "link", "primary_color", "accent_color", "template",
             "hashtags", "watermark_text")
MAX_HASHTAGS = 8
LIMITS = ("Branding checks compare the saved profile with saved clips. They do not watch a clip again, change a "
          "clip, create an account or publish anything. Text ideas are suggestions, not facts.")
_lock = threading.RLock()
_mem: dict = {}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _text(value, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()[:limit]


def _clean(data) -> dict:
    """Tidy the fields given. Empty values clear a field; fields left out are cleared too."""
    if not isinstance(data, dict):
        raise ValueError("Send the branding fields as a JSON object.")
    out = {}
    for name in ("display_name", "bio", "niche", "audience", "tone", "link", "watermark_text"):
        if name not in data:
            continue
        value = _text(data.get(name), TEXT_LIMITS[name])
        if name == "link" and value and not re.fullmatch(r"https?://\S{1,196}", value):
            raise ValueError("The link must start with http:// or https://.")
        if value:
            out[name] = value
    if "handle" in data:
        handle = _text(data.get("handle"), TEXT_LIMITS["handle"]).lstrip("@")
        if handle:
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,39}", handle):
                raise ValueError("A handle can use letters, numbers, dots, dashes and underscores (up to 39).")
            out["handle"] = "@" + handle
    for name in ("primary_color", "accent_color"):
        if name not in data:
            continue
        color = str(data.get(name) or "").strip().upper()
        if color:
            if not color.startswith("#"):
                color = "#" + color
            if not re.fullmatch(r"#[0-9A-F]{6}", color):
                raise ValueError("Colours must look like #RRGGBB.")
            out[name] = color
    if "template" in data:
        tid = str(data.get("template") or "").strip()
        if tid:
            if not templates.get(tid):
                raise ValueError("That style isn't there any more. Pick another one.")
            out["template"] = tid
    if "hashtags" in data:
        raw = data.get("hashtags")
        text = " ".join(str(x or "") for x in raw) if isinstance(raw, list) else str(raw or "")
        tags = []
        for item in re.split(r"[\s,]+", text):
            tag = re.sub(r"[^0-9A-Za-z_]", "", item.lstrip("#"))[:30]
            if tag and tag.lower() not in [x.lower() for x in tags]:
                tags.append(tag)
        if tags:
            out["hashtags"] = tags[:MAX_HASHTAGS]
    return out


def _sid(scope: str, key: str) -> str:
    return "default" if scope == "default" else scope + ":" + key


def _check_scope(scope, key):
    scope = str(scope or "default").strip().lower()
    key = str(key or "").strip()
    if scope not in SCOPES:
        raise ValueError("Scope must be default, campaign, creator or account.")
    if scope == "default":
        return "default", ""
    if not key:
        raise ValueError(f"Choose which {scope} this branding profile is for.")
    if scope == "campaign":
        if not any(e["key"] == key for e in creators.lib_all()):
            raise LookupError(key)
    elif scope == "creator":
        if not creators.get(key):
            raise LookupError(key)
    elif not any(a["id"] == key for a in accounts.list_accounts()):
        raise LookupError(key)
    return scope, key


def _label(scope: str, key: str) -> str:
    if scope == "default":
        return "Default"
    try:
        if scope == "campaign":
            e = next((x for x in creators.lib_all() if x["key"] == key), None)
            return "Campaign: " + (e["name"] if e else key)
        if scope == "creator":
            c = creators.get(key)
            return "Streamer: " + (c["name"] if c else key)
        a = next((x for x in accounts.list_accounts() if x["id"] == key), None)
        return "Account: " + ((a.get("label") or a.get("platform") or "") + " · " + (a.get("name") or key) if a else key)
    except Exception:  # noqa: BLE001 - a label must never stop a profile from showing
        return key


def _file():
    return config.user_dir(ctx.uid()) / "branding.json"


def _read() -> dict:
    uid = ctx.uid()
    got = _mem.get(uid)
    if got is None:
        try:
            raw = json.loads(_file().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            raw = {}
        profiles = {}
        items = raw.get("profiles") if isinstance(raw, dict) else None
        if isinstance(items, dict):
            for sid, item in items.items():
                if not isinstance(sid, str) or not isinstance(item, dict):
                    continue
                try:
                    clean = _clean(item)
                except ValueError:
                    continue
                if clean:
                    clean["updated_at"] = float(item.get("updated_at") or 0)
                    prov = item.get("provenance") if isinstance(item.get("provenance"), dict) else {}
                    clean["provenance"] = {k: str(v) for k, v in prov.items()
                                           if k in FIELDS and str(v) in PROVENANCE}
                    if scope_of(sid) == "campaign":
                        try:
                            clean["rules_version"] = int(item.get("rules_version") or 0)
                        except (TypeError, ValueError):
                            clean["rules_version"] = 0
                        clean["rules_hash"] = str(item.get("rules_hash") or "")
                        clean["rules_saved_at"] = float(item.get("rules_saved_at") or 0)
                    profiles[sid] = clean
        got = {"profiles": profiles}
        _mem[uid] = got
    return copy.deepcopy(got)


def _write(data: dict):
    with _lock:
        f = _file()
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(f)
        _mem[ctx.uid()] = copy.deepcopy(data)
    ctx.bump()


def scope_of(sid: str) -> str:
    return "default" if sid == "default" else sid.split(":", 1)[0]


def style_name(tid: str) -> str:
    return (templates.get(tid) or {}).get("name") or str(tid or "")


def _view(scope: str, key: str, stored: dict) -> dict:
    stored = stored or {}
    out = {"id": _sid(scope, key), "scope": scope, "key": key, "label": _label(scope, key),
           "saved": bool(stored), "display_name": "", "handle": "", "bio": "", "niche": "", "audience": "",
           "tone": "", "link": "", "primary_color": "", "accent_color": "", "template": "",
           "template_name": "", "hashtags": [], "watermark_text": "", "updated_at": 0}
    for name in FIELDS:
        if name == "hashtags":
            out[name] = [str(t) for t in (stored.get(name) or [])][:MAX_HASHTAGS]
        else:
            out[name] = str(stored.get(name) or "")
    out["template_name"] = style_name(out["template"]) if out["template"] else ""
    out["updated_at"] = stored.get("updated_at") or 0
    missing = [LABELS[name] for name in REQUIRED if not out.get(name)]
    optional_missing = [LABELS[name] for name in OPTIONAL if not out.get(name)]
    have = len(REQUIRED) - len(missing)
    out["missing"] = missing
    out["ready"] = bool(stored) and not missing
    out["optional_missing"] = optional_missing
    out["completeness"] = {"required_present": have, "required_total": len(REQUIRED),
                           "percent": round(100 * have / len(REQUIRED)), "complete": out["ready"],
                           "optional_present": [name for name in OPTIONAL if out.get(name)],
                           "optional_missing": optional_missing}
    prov = stored.get("provenance") if isinstance(stored.get("provenance"), dict) else {}
    out["provenance"] = {name: (str(prov.get(name)) if str(prov.get(name)) in PROVENANCE else "owner input")
                         if out.get(name) not in (None, "", []) else "" for name in FIELDS}
    out["field_limits"] = {name: TEXT_LIMITS[name] for name in TEXT_LIMITS}
    out["rules_version"] = int(stored.get("rules_version") or 0) if scope == "campaign" else 0
    out["rules_hash"] = str(stored.get("rules_hash") or "") if scope == "campaign" else ""
    out["rules_saved_at"] = float(stored.get("rules_saved_at") or 0) if scope == "campaign" else 0
    out["stale"] = False
    out["stale_reason"] = ""
    out["rules_status"] = "not_applicable"
    if scope == "campaign":
        if not stored:
            out["rules_status"] = "not_applicable"
        elif not out["rules_hash"] or not out["rules_version"]:
            out["rules_status"] = "not_recorded"
        else:
            try:
                cur = campaign_rules.current(key, user=ctx.uid())
                if int(cur.get("version") or 0) != out["rules_version"] or str(cur.get("hash") or "") != out["rules_hash"]:
                    out["stale"] = True
                    out["rules_status"] = "stale"
                    out["stale_reason"] = (f"Campaign rules changed after this branding profile was saved (saved version "
                                           f"{out['rules_version']}, now version {cur.get('version')}). Review it and "
                                           "save it again.")
                else:
                    out["rules_status"] = "current"
            except Exception:  # noqa: BLE001 - a missing rule record must not stop a profile from showing
                out["rules_status"] = "unavailable"
                out["stale_reason"] = "Campaign rules could not be read, so freshness was not checked."
    return out


def profile_view(scope: str = "default", key: str = "") -> dict:
    scope, key = _check_scope(scope, key)
    return _view(scope, key, _read()["profiles"].get(_sid(scope, key)) or {})


def all_profiles() -> list:
    d = _read()["profiles"]
    out = []
    for sid in sorted(d, key=lambda x: (x != "default", x)):
        scope, key = (sid, "") if sid == "default" else (sid.split(":", 1) + [""])[:2]
        if scope in SCOPES:
            out.append(_view(scope, key, d[sid]))
    return out


def effective(campaign_key: str = "", creator_id: str = "", account_id: str = ""):
    """The first saved profile for this video: campaign, then streamer, then account, then the default."""
    d = _read()["profiles"]
    for scope, key in (("campaign", campaign_key), ("creator", creator_id),
                       ("account", account_id), ("default", "")):
        if scope != "default" and not key:
            continue
        sid = _sid(scope, key)
        if sid in d:
            return _view(scope, key, d[sid])
    return None


def save_profile(scope: str = "default", key: str = "", data=None) -> dict:
    scope, key = _check_scope(scope, key)
    settings = _clean(data or {})
    if not settings:
        raise ValueError("Choose at least one branding setting.")
    now = time.time()
    saved = {**settings, "updated_at": now,
             "provenance": {name: "owner input" for name in settings if name in FIELDS}}
    if scope == "campaign":
        rules = campaign_rules.current(key, user=ctx.uid())
        saved.update(rules_version=int(rules.get("version") or 0), rules_hash=str(rules.get("hash") or ""),
                     rules_saved_at=now)
    d = _read()
    d["profiles"][_sid(scope, key)] = saved
    _write(d)
    return profile_view(scope, key)


def clear_profile(scope: str = "default", key: str = "") -> dict:
    scope, key = _check_scope(scope, key)
    d = _read()
    sid = _sid(scope, key)
    if sid not in d["profiles"]:
        raise LookupError(sid)
    del d["profiles"][sid]
    _write(d)
    return profile_view(scope, key)


# ---------------------------------------------------------------- text ideas
def _unique(items):
    out = []
    for item in items:
        if item and str(item).lower() not in [str(x).lower() for x in out]:
            out.append(str(item))
    return out


def suggestions(scope: str = "default", key: str = "", campaign_key: str = "", creator_id: str = "") -> dict:
    """Plain text ideas for an account: names, handles, bios, look, hashtags and a short checklist."""
    profile = profile_view(scope, key)
    if scope == "campaign" and key:
        campaign_key = key
    if scope == "creator" and key:
        creator_id = key
    camp, creator = None, None
    if campaign_key:
        camp = next((e for e in creators.lib_all() if e["key"] == campaign_key), None)
        if not camp:
            raise LookupError(campaign_key)
    if creator_id:
        creator = creators.get(creator_id)
        if not creator:
            raise LookupError(creator_id)
    base = profile["display_name"] or (creator["name"] if creator else (camp["name"] if camp else ""))
    names = _unique([base, base + " Clips", base + " Highlights"])[:3] if base else []
    slug = re.sub(r"[^a-z0-9]+", "", base.lower())[:18]
    handles = _unique([("@" + slug) if slug else "", ("@" + slug + "clips") if slug else ""])[:2]
    bios = []
    if camp:
        bios.append("Clips from " + camp["name"] + ".")
    if creator:
        bios.append("Daily clips from " + creator["name"] + "'s streams.")
    niche, audience = profile["niche"], profile["audience"]
    if niche:
        bios.append(niche[:1].upper() + niche[1:] + (" clips for " + audience if audience else " clips, cut short."))
    if not bios:
        bios.append("Short clips of the best moments.")
    bios = _unique(bios)[:3]
    tags = []
    for tag in list(profile["hashtags"]) + list((camp or {}).get("hashtags") or []):
        tag = str(tag).lstrip("#")
        if tag and tag.lower() not in [x.lower() for x in tags]:
            tags.append(tag)
    tid, _look = templates.pick(profile["template"] or None, creator)
    primary = profile["primary_color"] or "#FF8B33"
    accent = profile["accent_color"] or "#2A1A12"
    shown = profile["display_name"] or base or "Your channel name"
    assets = [
        {"name": "Profile picture", "idea": f"A close-up face or logo on {primary}, with a thin {accent} edge."},
        {"name": "Banner", "idea": f"{shown} in large letters on {accent}, with {primary} stripes."},
        {"name": "Pinned clip", "idea": "Pin the clip that best shows your style so new visitors see it first."},
    ]
    checklist = [{"item": LABELS[name], "done": bool(profile.get(name))} for name in CHECKLIST]
    return {"profile": {"id": profile["id"], "scope": profile["scope"], "key": profile["key"],
                        "label": profile["label"], "saved": profile["saved"]},
            "based_on": {"campaign": camp["name"] if camp else "", "creator": creator["name"] if creator else ""},
            "names": names, "handles": handles, "bios": bios, "hashtags": tags[:MAX_HASHTAGS],
            "template": {"id": tid, "name": style_name(tid)},
            "colors": {"primary": primary, "accent": accent,
                       "from_profile": bool(profile["primary_color"] or profile["accent_color"])},
            "assets": assets, "checklist": checklist,
            "limits": "These are text ideas from saved campaign, streamer and style details. PeakCut does not "
                      "create accounts, reserve handles, make pictures or publish anything."}


def info(scope: str = "default", key: str = "", campaign_key: str = "", creator_id: str = "") -> dict:
    """What the owner view and agent tool return: this profile, all saved profiles, ideas and style choices."""
    profile = profile_view(scope, key)
    return {"profile": profile, "profiles": all_profiles(),
            "suggestions": suggestions(scope=scope, key=key, campaign_key=campaign_key, creator_id=creator_id),
            "styles": templates.choices(), "limits": LIMITS}


# ---------------------------------------------------------------- consistency checks
def _hex(value) -> str:
    text = str(value or "").strip().lstrip("#").upper()
    return "#" + text if re.fullmatch(r"[0-9A-F]{6}", text) else ""


def issues_for_clip(job: dict, clip: dict, profile: dict = None) -> list:
    """Each branding difference as (plain reason, one thing to do). Empty when the clip matches."""
    if not profile or not isinstance(clip, dict):
        return []
    out = []
    tid = str(clip.get("template") or (job.get("options") or {}).get("template") or "")
    want = profile.get("template") or ""
    if want and tid != want:
        if not tid:
            out.append(("Its style is not recorded, so it cannot be matched to your brand style '"
                        + style_name(want) + "'.", "make it again with your brand style, or check it by hand"))
        else:
            out.append((f"Its style is '{style_name(tid)}', not your brand style '{style_name(want)}'.",
                        f"make it with your brand style '{style_name(want)}'"))
    have = [str(t).lstrip("#").lower() for t in (clip.get("hashtags") or [])]
    missing = [t for t in (profile.get("hashtags") or []) if str(t).lower() not in have]
    if missing:
        out.append(("It is missing your brand hashtags: " + ", ".join("#" + str(t) for t in missing[:5]) + ".",
                    "add your brand hashtags before posting"))
    pc, ac = profile.get("primary_color") or "", profile.get("accent_color") or ""
    if pc or ac:
        look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
        cap = look.get("cap") if isinstance(look.get("cap"), dict) else None
        if cap is None:
            out.append(("Its caption colours are not recorded, so they cannot be matched to your brand colours.",
                        "check its colours by hand, or make it again"))
        else:
            if pc and _hex(cap.get("color")) != pc:
                out.append((f"Its caption colour is {_hex(cap.get('color')) or 'not set'}, not your brand colour {pc}.",
                            "use your brand caption colour"))
            if ac and _hex(cap.get("hi")) != ac:
                out.append((f"Its highlight colour is {_hex(cap.get('hi')) or 'not set'}, not your brand colour {ac}.",
                            "use your brand highlight colour"))
    return out


def check(job_id: str = "", now: float = None) -> dict:
    """Compare a video's clips with the saved branding profile for its campaign, streamer or account."""
    now = time.time() if now is None else now
    base = {"checked_at": now, "checked_at_text": _iso(now), "active": False, "profile": None, "video": None,
            "clips": [], "matched": 0, "need_a_look": 0, "problem": "", "limits": LIMITS}
    jid = str(job_id or "").strip()
    if jid:
        job = jobs.get(jid)
        if not job:
            raise LookupError(jid)
    else:
        all_jobs = jobs.list_jobs()
        if not all_jobs:
            return {**base, "note": "No videos yet, so there is nothing to check against branding."}
        job = all_jobs[0]
    base["video"] = {"id": str(job.get("id") or ""), "title": str(job.get("title") or "")[:200],
                     "campaign": str(job.get("campaign") or ""), "creator": str(job.get("creator") or "")}
    profile = effective(campaign_key=job.get("campaign") or "", creator_id=job.get("creator") or "")
    if not profile:
        return {**base, "note": "No branding profile is saved for this video yet. Save one for its campaign, "
                                "its streamer or as the default."}
    clips, matched = [], 0
    for raw in job.get("clips") or []:
        if not isinstance(raw, dict) or raw.get("status") == "dropped":
            continue
        issues = issues_for_clip(job, raw, profile)
        title = raw.get("title") or raw.get("hook") or raw.get("id") or "Clip"
        if not issues:
            matched += 1
        clips.append({"clip_id": str(raw.get("id") or ""), "title": str(title)[:200],
                      "status": str(raw.get("status") or ""), "matched": not issues,
                      "issues": [reason for reason, _fix in issues],
                      "fix": issues[0][1] if issues else "keep it as it is"})
    return {**base, "active": True,
            "profile": {name: profile.get(name) for name in
                        ("id", "scope", "key", "label", "display_name", "handle", "template", "template_name",
                         "hashtags", "primary_color", "accent_color", "ready", "missing")},
            "clips": clips, "matched": matched, "need_a_look": len(clips) - matched}
