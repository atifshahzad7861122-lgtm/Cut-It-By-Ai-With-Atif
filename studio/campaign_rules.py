"""Versioned campaign rules: what a campaign asks for, where each answer came from, and whether a clip fits.

Each rule field has four things: its value, whether that value is `known`, `unknown` or `needs_review`, whether it
is `required`, and where it came from (a source URL, a quoted line, the owner's entry or an uploaded document).
Public pages and briefs give only what they plainly say. Anything that needs a person stays `unknown` or
`needs_review`; no model is asked to guess a rule.

A saved rules record has a version number and a hash. Approvals store the version and hash they were checked
against, so a rule change makes an old approval stale and asks for a new review. Checks here are deterministic:
the same clip text and rules always give the same answer. Nothing here posts, joins a campaign or opens a link.
"""
import copy
import hashlib
import json
import re
import threading
import time

from . import campaigns, config, ctx, opslog

FIELDS = (
    "rights", "platforms", "duration", "aspect_ratio", "captions", "watermark", "hashtags", "mentions",
    "cta", "disclosure", "prohibited", "account_requirements", "submission_method", "payout_terms", "deadline",
)
LABELS = {
    "rights": "allowed source/content rights",
    "platforms": "supported platforms",
    "duration": "clip duration",
    "aspect_ratio": "aspect ratio",
    "captions": "captions",
    "watermark": "watermark",
    "hashtags": "required hashtags",
    "mentions": "required mentions",
    "cta": "CTA",
    "disclosure": "sponsorship/ad disclosure",
    "prohibited": "prohibited content or edits",
    "account_requirements": "account/audience requirements",
    "submission_method": "submission method",
    "payout_terms": "payout limits/terms",
    "deadline": "deadline/expiry",
}
STATUSES = ("known", "unknown", "needs_review")
SOURCES = ("public-brief", "document", "owner", "campaign-library")
MAX_DOCUMENT = 40000
_HASHTAG = re.compile(r"(?<![\w&/])#([A-Za-z0-9_]{2,30})")
_MENTION = re.compile(r"(?<![\w/.@])@([A-Za-z0-9_][A-Za-z0-9_.]{1,29})")
_DURATION = re.compile(r"\b(\d{1,3})\s*(?:-|to|\u2013)\s*(\d{1,3})\s*(?:seconds?|secs?|s)\b", re.I)
_RATIO = re.compile(r"\b(\d{1,2}:\d{1,2})\b")
_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")
_PLATFORMS = {"youtube": "YouTube", "yt": "YouTube", "instagram": "Instagram", "ig": "Instagram",
              "tiktok": "TikTok", "tt": "TikTok", "x": "X", "facebook": "Facebook", "snapchat": "Snapchat"}
_RIGHTS_OK = ("allowed", "yes", "true", "can_use", "granted", "permitted")
_RIGHTS_NO = ("not allowed", "no", "false", "denied", "forbidden", "not permitted", "prohibited")
_lock = threading.RLock()


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _file(uid: str):
    return config.user_dir(uid) / "campaign_rules.json"


def _load(uid: str) -> dict:
    try:
        raw = json.loads(_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _write(uid: str, data: dict) -> None:
    f = _file(uid)
    f.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        tmp.replace(f)
    ctx.bump(uid)


def _field(value, status="unknown", required=False, source="", quote="", source_url="", updated_at=None) -> dict:
    status = status if status in STATUSES else "unknown"
    if status == "known" and value in (None, "", []):
        status = "unknown"
    return {"value": copy.deepcopy(value), "status": status, "required": bool(required), "source": source or "",
            "source_quote": str(quote or "")[:300], "source_url": str(source_url or "")[:400],
            "updated_at": float(updated_at if updated_at is not None else time.time())}


def _clean_list(value, strip_chars="#@ ") -> list:
    if isinstance(value, str):
        items = re.split(r"[\s,;]+", value)
    elif isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        raise ValueError("Give a list of words.")
    out = []
    for item in items:
        text = re.sub(r"[\x00-\x1f\x7f<>{}]+", " ", str(item)).strip().strip(strip_chars).strip()[:60]
        if text and text.lower() not in [x.lower() for x in out]:
            out.append(text)
    return out[:30]


def _clean_platforms(value) -> list:
    raw = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    out = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        name = _PLATFORMS.get(text.lower(), text[:30])
        if name.lower() not in [x.lower() for x in out]:
            out.append(name)
    return out[:10]


def _clean_text(value, limit=300) -> str:
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(x) for x in value)
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()[:limit]


def _norm_value(name: str, value):
    """Turn one field's value into its stored shape, or raise ValueError with plain words."""
    if name == "platforms":
        return _clean_platforms(value)
    if name in ("hashtags", "mentions", "prohibited"):
        return _clean_list(value)
    if name == "duration":
        if isinstance(value, dict):
            lo, hi = value.get("min"), value.get("max")
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            lo, hi = value
        elif isinstance(value, str):
            m = _DURATION.search(value) or re.fullmatch(r"\s*(\d{1,3})\s*-\s*(\d{1,3})\s*", value)
            if not m:
                raise ValueError("Duration must look like 20-60 seconds.")
            lo, hi = m.group(1), m.group(2)
        else:
            raise ValueError("Duration must look like 20-60 seconds.")
        try:
            lo, hi = int(float(lo)), int(float(hi))
        except (TypeError, ValueError):
            raise ValueError("Duration must look like 20-60 seconds.") from None
        if not (1 <= lo <= 600 and 1 <= hi <= 600) or lo >= hi:
            raise ValueError("Duration must be two whole seconds with the first smaller than the second.")
        return {"min": lo, "max": hi}
    if name == "aspect_ratio":
        text = str(value or "").strip()
        if not _RATIO.fullmatch(text):
            raise ValueError("Aspect ratio must look like 9:16.")
        return text
    if name == "captions":
        if isinstance(value, bool):
            return value
        low = str(value or "").strip().lower()
        if low in ("1", "true", "yes", "required", "on"):
            return True
        if low in ("0", "false", "no", "none", "off"):
            return False
        raise ValueError("Captions must be yes or no.")
    if name == "watermark":
        if isinstance(value, dict):
            return {"text": _clean_text(value.get("text"), 60)}
        return {"text": _clean_text(value, 60)}
    if name == "rights":
        if isinstance(value, bool):
            return {"can_use": value, "note": ""}
        if isinstance(value, dict) and "can_use" in value:
            can = value.get("can_use")
            return {"can_use": can if isinstance(can, bool) else None, "note": _clean_text(value.get("note"), 200)}
        low = str(value or "").strip().lower()
        if low in _RIGHTS_OK:
            return {"can_use": True, "note": _clean_text(value, 200)}
        if low in _RIGHTS_NO:
            return {"can_use": False, "note": _clean_text(value, 200)}
        return {"can_use": None, "note": _clean_text(value, 200)}
    if name == "deadline":
        text = str(value or "").strip()[:10]
        try:
            time.strptime(text, "%Y-%m-%d")
        except ValueError:
            raise ValueError("Deadline must be a date like 2026-12-31.") from None
        return text
    return _clean_text(value)


def _hash(fields: dict) -> str:
    body = {name: {"value": (fields.get(name) or {}).get("value"), "status": (fields.get(name) or {}).get("status"),
                   "required": bool((fields.get(name) or {}).get("required"))} for name in FIELDS}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _uid(user=None) -> str:
    return user or ctx.uid_or_none() or ctx.uid()


def _derive(key: str, uid: str) -> dict:
    """What the saved campaign library plainly says. Anything else stays unknown. Never writes."""
    from . import creators
    fields = {name: _field(None) for name in FIELDS}
    camp = None
    try:
        with ctx.as_user(uid):
            camp = next((e for e in creators.lib_all() if e.get("key") == key), None)
    except Exception:  # noqa: BLE001 - a missing library never invents rules
        camp = None
    if not camp:
        return fields
    name = str(camp.get("name") or key)[:120]
    rules = camp.get("rules") or {}
    lo, hi = int(rules.get("min_len") or 0), int(rules.get("max_len") or 0)
    if 1 <= lo < hi <= 600:
        fields["duration"] = _field({"min": lo, "max": hi}, "known", True, "campaign-library",
                                    f"clip length rules saved for {name}")
    tags = list(camp.get("hashtags") or [])
    fields["hashtags"] = _field(tags, "known" if tags else "unknown", bool(tags), "campaign-library",
                                f"hashtags saved for {name}")
    brief = str(camp.get("brief") or "")
    if brief:
        asks = campaigns.read_brief(brief)
        names = [str(x) for x in (asks.get("names") or [])]
        if names:
            fields["mentions"] = _field(names, "known", False, "campaign-library", "names the public brief asks for")
    url = str(camp.get("url") or "")
    if url:
        for f in fields.values():
            if not f.get("source_url"):
                f["source_url"] = url[:400]
    return fields


def current(key: str, user: str = None) -> dict:
    """The rules for one campaign now: saved record when there is one, else what the library says (version 0)."""
    key = str(key or "").strip()
    uid = _uid(user)
    derived = _derive(key, uid)
    saved = _load(uid).get(key) if key else None
    version, saved_at = 0, 0.0
    if isinstance(saved, dict):
        fields = copy.deepcopy(derived)
        for name in FIELDS:
            item = (saved.get("fields") or {}).get(name)
            if isinstance(item, dict):
                fields[name] = _field(item.get("value"), item.get("status"), item.get("required"), item.get("source"),
                                      item.get("source_quote"), item.get("source_url"), item.get("updated_at"))
        version = int(saved.get("version") or 1)
        saved_at = float(saved.get("updated_at") or 0)
    else:
        fields = derived
    return {"key": key, "version": version, "hash": _hash(fields), "saved": bool(saved), "updated_at": saved_at,
            "updated_at_text": _iso(saved_at) if saved_at else "", "fields": fields}


def binding(key: str, user: str = None) -> dict:
    """The version and hash an approval or post is checked against."""
    rec = current(key, user=user) if key else {"version": 0, "hash": ""}
    return {"rules_version": int(rec["version"]), "rules_hash": str(rec["hash"])}


def summary(key: str, user: str = None) -> dict:
    """Owner view: every field with its label, status, required flag, source and any open problem."""
    rec = current(key, user=user)
    rows = []
    for name in FIELDS:
        f = rec["fields"][name]
        rows.append({"name": name, "label": LABELS[name], "value": f["value"], "status": f["status"],
                     "required": f["required"], "source": f["source"], "source_quote": f["source_quote"],
                     "source_url": f["source_url"], "updated_at": f["updated_at"],
                     "resolved": f["status"] == "known"})
    open_required = [r["label"] for r in rows if r["required"] and not r["resolved"]]
    return {**{k: rec[k] for k in ("key", "version", "hash", "saved", "updated_at", "updated_at_text")},
            "fields": rows, "open_required": open_required,
            "can_post": not open_required,
            "basis": "Rules come from the campaign library, the public brief, an uploaded document or the owner's "
                     "own entry. Unknown or needs-review rules are never guessed. Keep required fields confirmed."}


def extract_document(text: str) -> dict:
    """Deterministic facts from a pasted brief/document. Only plain patterns; everything else stays for the owner."""
    text = str(text or "")[:MAX_DOCUMENT]
    out = {}
    quote = " ".join(text.split())[:300]

    def add(name, value):
        out[name] = (value, quote)

    tags = _clean_list([m.group(1) for m in _HASHTAG.finditer(text)])
    if tags:
        add("hashtags", tags)
    mentions = _clean_list([m.group(1) for m in _MENTION.finditer(text)])
    if mentions:
        add("mentions", [m for m in mentions if not m.lower().endswith((".com", ".net", ".org"))])
    m = _DURATION.search(text)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if 1 <= lo < hi <= 600:
            add("duration", {"min": lo, "max": hi})
    ratios = [r for r in _RATIO.findall(text) if r in ("9:16", "16:9", "1:1", "4:5", "4:3", "3:4")]
    if ratios:
        add("aspect_ratio", ratios[0])
    m = _DATE.search(text)
    if m:
        add("deadline", m.group(1))
    low = text.lower()
    for name, words in (("disclosure", ("#ad", "paid partnership", "sponsored", "ad disclosure")),
                        ("watermark", ("watermark",)),
                        ("prohibited", ("prohibited", "do not use", "must not", "not allowed")),
                        ("cta", ("call to action", "comment below", "link in bio", "follow for")),
                        ("rights", ("you own", "rights", "permission to reuse", "must be your own")),
                        ("submission_method", ("submit", "submission")),
                        ("payout_terms", ("payout", "paid within", "minimum payout", "payment"))):
        if name not in out and any(w in low for w in words):
            idx = min((low.find(w) for w in words if w in low), default=0)
            out[name] = (quote[max(0, idx - 60): idx + 180].strip(), quote)
    return out


def save(key: str, data: dict, user: str = None) -> dict:
    """Save the owner's rules for one campaign as a new version. Marks waiting posts stale and asks for new review."""
    from . import creators, posting
    key = str(key or "").strip()
    if not key:
        raise ValueError("Choose a campaign.")
    if not isinstance(data, dict):
        raise ValueError("Send the rules as an object.")
    uid = _uid(user)
    with ctx.as_user(uid):
        camp = next((e for e in creators.lib_all() if e.get("key") == key), None)
    if not camp:
        raise LookupError(key)
    old = current(key, user=uid)
    fields = copy.deepcopy(old["fields"])
    updates = data.get("fields") or {}
    if not isinstance(updates, dict):
        raise ValueError("fields must be an object of rule names.")
    bad = [name for name in updates if name not in FIELDS]
    if bad:
        raise ValueError("Unknown rule field: " + bad[0] + ". Allowed: " + ", ".join(FIELDS) + ".")
    now = time.time()
    for name, upd in updates.items():
        if isinstance(upd, dict) and ("value" in upd or "status" in upd or "required" in upd):
            status = upd.get("status")
            if status is not None and status not in STATUSES:
                raise ValueError(f"Status must be known, unknown or needs_review for {name}.")
            value = upd.get("value", fields[name]["value"])
            if status is None:
                status = "known" if value not in (None, "", []) else "unknown"
            value = _norm_value(name, value) if status == "known" else value
            required = bool(upd["required"]) if "required" in upd else bool(fields[name]["required"])
            source = str(upd.get("source") or "owner")[:30]
            if source not in SOURCES:
                source = "owner"
            fields[name] = _field(value, status, required, source, upd.get("source_quote", ""),
                                  upd.get("source_url", ""), now)
        else:
            value = _norm_value(name, upd)
            fields[name] = _field(value, "known", bool(fields[name]["required"]) or name == "rights", "owner", "", "", now)
    required_map = data.get("required")
    if isinstance(required_map, dict):
        for name, flag in required_map.items():
            if name not in FIELDS:
                raise ValueError("Unknown rule field: " + str(name) + ".")
            fields[name]["required"] = bool(flag)
    doc_text = data.get("document_text")
    if doc_text is not None:
        text = str(doc_text or "")
        if not text.strip():
            raise ValueError("The uploaded document text is empty.")
        if len(text) > MAX_DOCUMENT:
            raise ValueError(f"Put at most {MAX_DOCUMENT} characters of the document at once.")
        facts = ("hashtags", "mentions", "duration", "aspect_ratio", "deadline")
        for name, (value, quote) in extract_document(text).items():
            if name not in FIELDS or fields[name]["status"] == "known":
                continue
            if name in facts:
                fields[name] = _field(value, "known", bool(fields[name]["required"]), "document", quote,
                                      camp.get("url") or "", now)
            else:
                # A keyword in a document is a pointer for the owner, not a confirmed rule.
                fields[name] = _field(quote, "needs_review", bool(fields[name]["required"]), "document", quote,
                                      camp.get("url") or "", now)
    fields["rights"]["source_url"] = fields["rights"].get("source_url") or str(camp.get("url") or "")[:400]
    version = int(old["version"]) + 1
    digest = _hash(fields)
    stored = _load(uid)
    stored[key] = {"key": key, "version": version, "hash": digest, "updated_at": now,
                   "updated_at_text": _iso(now), "fields": fields}
    _write(uid, stored)
    try:
        posting.mark_rules_stale(key, version, digest, user=uid)
    except Exception:  # noqa: BLE001 - a locked queue never blocks saving the rules
        pass
    opslog.write("campaign_rules_updated", user=uid, key=key, version=version,
                 open_required=len([n for n in FIELDS if fields[n]["required"] and fields[n]["status"] != "known"]))
    return summary(key, user=uid)


def rights_allowed(value) -> bool:
    """True/False for a known rights value; raises ValueError when the value does not say plainly."""
    can = value.get("can_use") if isinstance(value, dict) else value
    if isinstance(can, bool):
        return can
    low = str(can or "").strip().lower()
    if low in _RIGHTS_OK:
        return True
    if low in _RIGHTS_NO:
        return False
    raise ValueError("not clear")


def evaluate(job: dict, clip: dict, account: str = None, campaign_key: str = None, skip=()) -> dict:
    """Check one clip against the campaign's rules. Returns every field result and plain blocking problems."""
    job, clip = job or {}, clip or {}
    key = campaign_key if campaign_key is not None else (job.get("campaign") or "")
    key = str(key or "").strip()
    if not key:
        return {"campaign_key": "", "rules_version": 0, "rules_hash": "", "ok": True, "problems": [], "checks": []}
    rec = current(key, user=job.get("user"))
    fields = rec["fields"]
    now = time.time()
    opts = job.get("options") if isinstance(job.get("options"), dict) else {}
    look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
    title = str(clip.get("title") or "")
    desc = str(clip.get("description") or "")
    tags = [str(t).lstrip("#") for t in (clip.get("hashtags") or []) if str(t).strip()]
    text = " ".join([title, desc] + ["#" + t for t in tags] + [str(clip.get("hook") or "")])
    text_low = text.lower()
    try:
        duration = float(clip.get("end") or 0) - float(clip.get("start") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    checks, problems = [], []

    def result(name, status, ok, reason=""):
        row = {"field": name, "label": LABELS[name], "status": status, "ok": bool(ok), "reason": reason,
               "value": fields[name].get("value"), "source": fields[name].get("source")}
        checks.append(row)
        if not ok and reason:
            problems.append(reason)

    for name in FIELDS:
        if name in skip:
            continue
        f = fields.get(name) or {}
        required = bool(f.get("required"))
        status = f.get("status") or "unknown"
        label = LABELS[name]
        if status != "known":
            if required:
                result(name, status, False, f"Campaign rule is not confirmed: {label} is "
                                            f"{status.replace('_', ' ')}. Confirm or resolve it before posting.")
            else:
                result(name, status, True)
            continue
        value = f.get("value")
        if name == "duration":
            try:
                lo, hi = int(value.get("min")), int(value.get("max"))
            except (TypeError, ValueError, AttributeError):
                result(name, status, False, "Campaign duration rule is not clear.")
                continue
            ok = lo <= duration <= hi
            result(name, status, ok, "" if ok else
                   f"Clip is {duration:g} seconds; the campaign asks for {lo} to {hi} seconds.")
        elif name == "hashtags":
            have = [t.lower() for t in tags]
            missing = [t for t in (value or []) if str(t).lower() not in have]
            result(name, status, not missing, "" if not missing else
                   "It does not carry the campaign's hashtags: " + ", ".join("#" + str(t) for t in missing[:5]) + ".")
        elif name == "mentions":
            need = [str(t).lstrip("@") for t in (value or [])]
            missing = [t for t in need if "@" + t.lower() not in text_low]
            result(name, status, not missing, "" if not missing else
                   "It is missing the campaign's mentions: " + ", ".join("@" + t for t in missing[:5]) + ".")
        elif name == "cta":
            want = _clean_text(value)
            ok = not want or want.lower() in ((desc + " " + str(clip.get("cta") or "")).lower())
            result(name, status, ok, "" if ok else f"It is missing the campaign's CTA: \"{want[:80]}\".")
        elif name == "disclosure":
            want = _clean_text(value)
            ok = not want or want.lower() in text_low
            result(name, status, ok, "" if ok else
                   f"It is missing the required sponsorship/ad disclosure: \"{want[:80]}\".")
        elif name == "prohibited":
            bad = [str(t) for t in (value or []) if str(t).lower() in text_low]
            result(name, status, not bad, "" if not bad else
                   "It contains text the campaign prohibits: " + ", ".join(bad[:5]) + ".")
        elif name == "watermark":
            want = str((value or {}).get("text") if isinstance(value, dict) else value or "").strip()
            have = " ".join(str(x or "") for x in (
                clip.get("watermark"), clip.get("watermark_text"), look.get("watermark"),
                clip.get("overlay_text"))).strip()
            ok = bool(have) and (not want or want.lower() in have.lower())
            result(name, status, ok, "" if ok else
                   "It is missing the campaign watermark" + (f": \"{want[:60]}\"" if want else "."))
        elif name == "captions":
            want = bool(value)
            on = clip.get("captions", look.get("captions", opts.get("captions", True)))
            ok = bool(on) == want
            result(name, status, ok, "" if ok else
                   ("The campaign asks for captions on the clip." if want else
                    "The campaign asks for no captions on the clip."))
        elif name == "aspect_ratio":
            want = str(value or "")
            have = str(clip.get("aspect_ratio") or clip.get("aspect") or opts.get("aspect_ratio") or "9:16")
            ok = have == want
            result(name, status, ok, "" if ok else f"Clip aspect ratio is {have}; the campaign asks for {want}.")
        elif name == "rights":
            try:
                ok = rights_allowed(value)
                reason = "" if ok else "Campaign rights rules do not allow reusing this source content."
            except ValueError:
                ok, reason = False, "Campaign rights rule is not clear. Confirm it before posting."
            result(name, status, ok, reason)
        elif name == "platforms":
            if not account:
                result(name, status, True)
                continue
            try:
                from . import accounts
                acc = accounts.get(account)
            except Exception:  # noqa: BLE001
                acc = None
            have = str((acc or {}).get("platform") or account or "").lower()
            allowed = [str(x).lower() for x in (value or [])]
            ok = bool(have) and (have in allowed or _PLATFORMS.get(have, have).lower() in allowed)
            result(name, status, ok, "" if ok else
                   f"This account's platform is not supported by the campaign ({', '.join(value or []) or 'none'}).")
        elif name == "deadline":
            try:
                end = time.mktime(time.strptime(str(value), "%Y-%m-%d")) + 86400
                ok = now < end
            except (TypeError, ValueError):
                ok = False
            result(name, status, ok, "" if ok else f"The campaign deadline ({value}) has passed.")
        else:
            result(name, status, True)
    return {"campaign_key": key, "rules_version": int(rec["version"]), "rules_hash": rec["hash"],
            "ok": not problems, "problems": problems, "checks": checks}


def check_clip(job: dict, clip: dict, account: str = None, campaign_key: str = None, skip=()) -> list:
    """Plain blocking problems for this clip, or [] when the known rules fit. Unknown non-required rules pass."""
    return evaluate(job, clip, account=account, campaign_key=campaign_key, skip=skip)["problems"]
