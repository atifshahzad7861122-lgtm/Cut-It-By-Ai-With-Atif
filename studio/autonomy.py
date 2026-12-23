"""Bounded autonomy: PeakCut runs the existing campaign -> clip -> approval -> publish chain inside owner limits.

This module does not replace the clipper, campaign rules, approvals, publishing queue, Drive storage or agent loop.
It only decides what is eligible, keeps each stage checkpointed, and stops at the existing gates. Unknown rules,
unknown rights, a missing account, an expired connection, a changed rule version, a failed check, a cap or a closed
publish mode become `needs_owner_input` or `blocked` with a plain reason. Other eligible work can go on.

Modes:
    dry_run            plan and report only; nothing starts or posts.
    approval_required  the owner approves the run before clipping/posting; every post still needs normal approval.
    bounded_auto       only allowlisted campaigns/accounts/platforms, complete rules, known rights, daily caps and
                       schedule windows; the normal approval, rule-hash, artifact-hash and publish gates still run.

No account signup, warm-up engagement, CAPTCHA bypass, fake identity or platform-protection evasion is done here.
Social accounts are created by their owner on the platform and connected with the platform's official OAuth flow.
"""
import copy
import hashlib
import json
import secrets
import threading
import time
import datetime
from pathlib import Path

import sqlalchemy as sa

from . import accounts, approvals, brand_kits, campaign_intel, campaign_rules, config, ctx, db, drive, jobs, learning, opslog, posting, production, safety, xlsx

MODES = ("dry_run", "approval_required", "bounded_auto")
STAGES = ("discover", "normalize", "rules_check", "score_select", "source_check", "clip", "qc",
          "schedule_publish", "analytics", "learning", "report")
DEFAULT_SETTINGS = {
    "mode": "dry_run",
    "allow_campaigns": [],
    "allowed_accounts": [],
    "allowed_platforms": [],
    "min_rule_completeness": 100,
    "require_complete_rules": True,
    "min_score": 50,
    "max_clips_per_run": 3,
    "max_posts_per_day": 2,
    "schedule_start_hour": 8,
    "schedule_end_hour": 22,
    "timezone": "local",
    "drive_folders": {"campaigns": "Campaigns", "sources": "Sources", "clips": "Clips",
                      "thumbnails": "Thumbnails", "reports": "Reports"},
    "allow_local_cleanup": False,
    "learning_min_sample": 5,
    "onboarding_cadence": {"posts_per_day": 1, "min_gap_hours": 12},
}
SETTINGS_KEYS = tuple(DEFAULT_SETTINGS)
LEARNING_KEYS = ("ranking_weights", "preferred_clip_length", "posting_times", "campaign_fit", "suggestions")
SAFETY_WORDS = ("rights", "disclosure", "approval", "publish_mode", "policy", "allow", "cap", "deadline",
                "platform", "rules", "safety", "token", "oauth", "account")
_lock = threading.RLock()


def _uid(user=None) -> str:
    if user:
        return user
    u = ctx.uid_or_none()
    if u:
        return u
    from . import auth
    return auth.local_user().id


def _iso(ts=None, tz="UTC") -> str:
    ts = time.time() if ts is None else float(ts)
    if tz in (None, "", "local"):
        return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _today(ts=None, tz="local") -> str:
    return datetime.date.fromtimestamp(time.time() if ts is None else float(ts)).isoformat()


# ---------------------------------------------------------------- settings, kept per owner in one atomic file
def _settings_file(uid: str) -> Path:
    return config.user_dir(uid) / "autonomy.json"


def _read_settings(uid: str) -> dict:
    try:
        raw = json.loads(_settings_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    out = copy.deepcopy(DEFAULT_SETTINGS)
    if isinstance(raw, dict):
        for k in SETTINGS_KEYS:
            if k in raw:
                out[k] = raw[k]
        out["version"] = int(raw.get("version") or 0)
        out["updated_at"] = raw.get("updated_at")
    else:
        out["version"] = 0
        out["updated_at"] = None
    return out


def get_settings(user=None) -> dict:
    return _read_settings(_uid(user))


def _clean_list(value, limit=50) -> list:
    raw = value if isinstance(value, (list, tuple)) else str(value or "").split(",")
    out = []
    for x in raw:
        s = str(x or "").strip()[:120]
        if s and s not in out:
            out.append(s)
    return out[:limit]


def _whole(value, name, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number.") from None
    if not (lo <= n <= hi):
        raise ValueError(f"{name} must be from {lo} to {hi}.")
    return n


def save_settings(patch: dict, user=None) -> dict:
    """Save the owner's autonomy limits. Learning can never call this; only the owner's routes do."""
    uid = _uid(user)
    if not isinstance(patch, dict):
        raise ValueError("Send the settings as an object.")
    cur = get_settings(uid)
    new = copy.deepcopy(cur)
    bad = [k for k in patch if k not in SETTINGS_KEYS]
    if bad:
        raise ValueError("Unknown autonomy setting: " + bad[0] + ".")
    for key, value in patch.items():
        if key == "mode":
            mode = str(value or "").strip().lower()
            if mode not in MODES:
                raise ValueError("Mode must be dry_run, approval_required or bounded_auto.")
            new["mode"] = mode
        elif key in ("allow_campaigns", "allowed_accounts", "allowed_platforms"):
            new[key] = _clean_list(value)
        elif key == "min_rule_completeness":
            new[key] = _whole(value, "Minimum rule completeness", 0, 100)
        elif key == "min_score":
            new[key] = _whole(value, "Minimum score", 0, 100)
        elif key == "max_clips_per_run":
            new[key] = _whole(value, "Maximum clips per run", 1, 20)
        elif key == "max_posts_per_day":
            new[key] = _whole(value, "Maximum posts per day", 1, 50)
        elif key in ("schedule_start_hour", "schedule_end_hour"):
            new[key] = _whole(value, key.replace("_", " "), 0, 23)
        elif key in ("require_complete_rules", "allow_local_cleanup"):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false.")
            new[key] = value
        elif key == "timezone":
            new[key] = str(value or "local").strip()[:60] or "local"
        elif key == "learning_min_sample":
            new[key] = _whole(value, "Learning minimum sample", 1, 1000)
        elif key == "onboarding_cadence":
            if not isinstance(value, dict):
                raise ValueError("onboarding_cadence must be an object.")
            new[key] = {
                "posts_per_day": _whole(value.get("posts_per_day", cur["onboarding_cadence"]["posts_per_day"]),
                                        "Posts per day", 1, 10),
                "min_gap_hours": _whole(value.get("min_gap_hours", cur["onboarding_cadence"]["min_gap_hours"]),
                                        "Minimum gap in hours", 1, 72)}
        elif key == "drive_folders":
            if not isinstance(value, dict):
                raise ValueError("drive_folders must be an object.")
            folders = copy.deepcopy(cur["drive_folders"])
            for name in folders:
                if name in value:
                    folders[name] = str(value.get(name) or "").strip()[:120] or name.capitalize()
            new[key] = folders
    if new["schedule_start_hour"] == new["schedule_end_hour"]:
        raise ValueError("The schedule window needs different start and end hours.")
    if new["mode"] == "bounded_auto":
        missing = [k for k in ("allow_campaigns", "allowed_accounts", "allowed_platforms") if not new[k]]
        if missing:
            raise ValueError("bounded_auto needs an allowlist first: " + ", ".join(missing) + ".")
    new["version"] = int(cur.get("version") or 0) + 1
    new["updated_at"] = time.time()
    with _lock:
        f = _settings_file(uid)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(new, indent=1, default=str), encoding="utf-8")
        tmp.replace(f)
    ctx.bump(uid)
    opslog.write("autonomy_settings", user=uid, version=new["version"], mode=new["mode"],
                 allow_campaigns=len(new["allow_campaigns"]), allowed_accounts=len(new["allowed_accounts"]))
    return new


def profile_kit(campaign_key: str = "", user=None) -> dict:
    """Text suggestions for the owner to set up the profile. PeakCut does not edit social profiles here."""
    uid = _uid(user)
    from . import branding
    got = {}
    try:
        with ctx.as_user(uid):
            got = branding.suggestions(scope="default", campaign_key=campaign_key)
    except Exception:  # noqa: BLE001 - suggestions are optional, never an error for a run
        got = {}
    return {"suggestions": got.get("suggestions") or got.get("ideas") or [],
            "profile_changes_supported": False,
            "note": "PeakCut does not create accounts or change profiles here. The owner updates the profile on "
                    "the platform; any supported official-API change needs owner authorization and an audit row."}


# ---------------------------------------------------------------- discovery and provenance
def normalize_campaign(rec: dict) -> dict:
    """One campaign record in a steady shape with its source and fetch time kept."""
    rec = rec if isinstance(rec, dict) else {}
    source = str(rec.get("source") or "content-rewards")
    ext = str(rec.get("id") or rec.get("external_id") or rec.get("key") or "").split(":")[-1]
    key = str(rec.get("key") or (f"{source}:{ext}" if ext else ""))
    url = str(rec.get("url") or rec.get("source_url") or "").strip()[:400]
    fetched = float(rec.get("last_checked") or rec.get("fetched_at") or time.time())
    brief = str(rec.get("brief") or "")
    return {
        "key": key[:120], "id": ext[:120], "title": str(rec.get("title") or rec.get("name") or key)[:200],
        "source": source[:40], "url": url, "source_url": url, "fetched_at": fetched,
        "fetched_at_text": _iso(fetched, "UTC"),
        "raw_brief_ref": f"campaign:{key}:revision:{int(rec.get('revision') or 1)}",
        "brief": brief[:4000], "score": rec.get("score"), "score_parts": rec.get("score_parts") or {},
        "payout": rec.get("payout") or {}, "payout_known": bool((rec.get("payout") or {}).get("known")),
        "eligibility": rec.get("eligibility") or {}, "effort": rec.get("effort") or {},
        "budget": rec.get("budget") or {}, "competition": rec.get("competition") or {},
        "deadline": rec.get("deadline") or "", "platforms": rec.get("platforms") or [],
        "verification": rec.get("verification") or "unknown",
        "provenance": {"source": source[:40], "source_url": url, "fetched_at": fetched,
                       "fetched_at_text": _iso(fetched, "UTC"), "raw_brief_ref": f"campaign:{key}:revision:"
                       f"{int(rec.get('revision') or 1)}"},
    }


def _canon_url(url: str) -> str:
    u = str(url or "").strip().split("#")[0].rstrip("/")
    if "?" in u:
        base, query = u.split("?", 1)
        keep = [x for x in query.split("&") if x and not x.lower().startswith(("utm_", "ref="))]
        u = base + ("?" + "&".join(keep) if keep else "")
    return u.lower()


def discover(records=None, discover_fn=None, known=None, user=None) -> dict:
    """Read permitted campaign sources, normalize them and remove duplicates by key and canonical URL."""
    uid = _uid(user)
    problem = ""
    if records is None:
        if discover_fn is not None:
            try:
                records = discover_fn()
            except Exception as e:  # noqa: BLE001
                records, problem = [], "Campaign source did not answer: " + str(e)[:160]
        else:
            try:
                with ctx.as_user(uid):
                    got = campaign_intel.evaluate(limit=25)
                records = got.get("campaigns") or []
                problem = got.get("problem") or ""
            except Exception as e:  # noqa: BLE001
                records, problem = [], "Campaign source did not answer: " + str(e)[:160]
    if isinstance(records, dict):
        records = records.get("campaigns") or []
    if known is None:
        try:
            with ctx.as_user(uid):
                saved = campaign_intel.saved(limit=200)
            known = {r["key"]: r for r in saved}
            known_urls = {_canon_url(r.get("record", {}).get("url") or ""): r["key"] for r in saved}
        except Exception:  # noqa: BLE001
            known, known_urls = {}, {}
    else:
        known = dict(known)
        known_urls = {_canon_url(r.get("url") or r.get("record", {}).get("url") or ""): k
                      for k, r in known.items()}
    seen, seen_urls, out, new, updated, duplicates = set(), set(), [], [], [], []
    for raw in records:
        if not isinstance(raw, dict):
            continue
        rec = normalize_campaign(raw)
        if not rec["key"]:
            continue
        curl = _canon_url(rec["url"])
        if rec["key"] in seen or (curl and curl in seen_urls):
            duplicates.append({"key": rec["key"], "kept": next((x["key"] for x in out
                               if x["key"] == rec["key"] or (curl and _canon_url(x["url"]) == curl)), "")})
            continue
        seen.add(rec["key"])
        if curl:
            seen_urls.add(curl)
        out.append(rec)
        old = known.get(rec["key"]) or (known.get(known_urls.get(curl, "")) if curl else None)
        if not old:
            new.append(rec["key"])
        elif (old.get("last_checked") != rec["fetched_at"] or old.get("score") != rec["score"]
              or old.get("record", {}).get("brief") != rec["brief"]):
            updated.append(rec["key"])
    if out and records is not None and discover_fn is None:
        pass  # campaign_intel.evaluate already saved its records
    return {"campaigns": out, "new": new, "updated": updated, "duplicates": duplicates,
            "count": len(out), "problem": problem, "discovered_at": time.time()}


# ---------------------------------------------------------------- campaign rules: completeness, rights, extraction
def rule_state(key: str, user=None) -> dict:
    uid = _uid(user)
    key = str(key or "").strip()
    with ctx.as_user(uid):
        rec = campaign_rules.current(key, user=uid)
    raw_fields = rec.get("fields") or {}
    fields = ([{"name": name, "label": campaign_rules.LABELS.get(name, name), **(item or {})}
               for name, item in raw_fields.items()] if isinstance(raw_fields, dict) else list(raw_fields))
    required = [f for f in fields if f.get("required")]
    known_required = [f for f in required if f.get("status") == "known"]
    completeness = 100 if not required else int(round(100 * len(known_required) / len(required)))
    missing = [{"field": f["name"], "label": f["label"], "status": f["status"],
                "source": f.get("source", ""), "required": True} for f in required if f.get("status") != "known"]
    by_name = {f["name"]: f for f in fields}
    rights_f = by_name.get("rights") or {}
    rights_status, rights_allowed = "unknown", None
    if rights_f.get("status") == "known":
        try:
            rights_allowed = campaign_rules.rights_allowed(rights_f.get("value"))
            rights_status = "allowed" if rights_allowed else "denied"
        except ValueError:
            rights_status, rights_allowed = "needs_review", None
    blockers, needs_owner = [], []
    for m in missing:
        needs_owner.append(f"{m['label']} is {m['status'].replace('_', ' ')} (needs owner review).")
    if rights_status == "denied":
        blockers.append("Campaign rights rules do not allow reusing this source content.")
    elif rights_status != "allowed":
        needs_owner.append("Source/content rights are not confirmed by the campaign or owner.")
    deadline = (by_name.get("deadline") or {}).get("value") or ""
    if (by_name.get("deadline") or {}).get("status") == "known" and deadline:
        try:
            end = time.mktime(time.strptime(str(deadline), "%Y-%m-%d")) + 86400
            if time.time() >= end:
                blockers.append(f"The campaign deadline ({deadline}) has passed.")
        except (TypeError, ValueError):
            needs_owner.append("The campaign deadline is not a valid date.")
    platforms = (by_name.get("platforms") or {}).get("value") if (by_name.get("platforms") or {}).get("status") == "known" else []
    return {"campaign_key": key, "version": int(rec.get("version") or 0), "hash": rec.get("hash") or "",
            "completeness": completeness, "required_count": len(required), "known_required": len(known_required),
            "missing": missing, "rights_status": rights_status, "rights_allowed": rights_allowed,
            "platforms": platforms or [], "deadline": deadline,
            "provenance": [{k: f.get(k) for k in ("name", "label", "value", "status", "required", "source",
                                                    "source_quote", "source_url", "updated_at")} for f in fields],
            "status": "blocked" if blockers else ("needs_owner_input" if needs_owner else "eligible"),
            "blockers": blockers, "needs_owner_input": needs_owner}


def save_rule_document(key: str, text: str, source_url: str = "", user=None) -> dict:
    """Owner-provided document path. Only deterministic patterns with a real quote become known facts."""
    uid = _uid(user)
    text = str(text or "")
    if not text.strip():
        raise ValueError("The campaign document text is empty.")
    # Deterministic extraction: every fact must have a quote that is present in the source text.
    flat = " ".join(text.split())
    for name, (value, quote) in campaign_rules.extract_document(text).items():
        if quote and quote[:80] not in flat and flat[:80] not in quote:
            raise ValueError(f"The extracted {name} rule has no verifiable source quote.")
    with ctx.as_user(uid):
        out = campaign_rules.save(key, {"document_text": text}, user=uid)
    st = rule_state(key, user=uid)
    return {"rules": out, "state": st, "source_url": source_url[:400], "quote_checked": True}


# ---------------------------------------------------------------- scoring and selection with saved explanation
def _saved_record(key: str, user: str):
    try:
        with ctx.as_user(user):
            for r in campaign_intel.saved(limit=200):
                if r.get("key") == key:
                    return r
    except Exception:  # noqa: BLE001
        pass
    return None


def _account_match(key: str, settings: dict, accounts_list: list, rules: dict) -> tuple:
    allowed = set(settings.get("allowed_accounts") or [])
    plats = {str(p).lower() for p in (settings.get("allowed_platforms") or [])}
    camp_plats = {str(p).lower() for p in (rules.get("platforms") or [])}
    for a in accounts_list:
        if allowed and a.get("id") not in allowed:
            continue
        elig = a.get("campaign_eligibility") or {}
        camp_allow = elig.get("allowlist") if isinstance(elig, dict) else []
        if camp_allow and key not in camp_allow:
            continue
        plat = str(a.get("platform") or "").lower()
        if plats and plat not in plats:
            continue
        if camp_plats and not ({plat, accounts.PLATFORM_NAMES.get(plat, plat).lower()} & camp_plats):
            continue
        if a.get("connection_status") in ("connected", "connected_unverified"):
            return True, a.get("id", ""), ""
    if not accounts_list:
        return False, "", "No connected social account. The owner must connect an account with OAuth."
    return False, "", "No allowlisted connected account matches the campaign platform."


def score_campaign(key: str, rec: dict = None, settings: dict = None, user=None, now=None) -> dict:
    """Reproducible campaign score with every part explained. Unknown payout is never counted as known."""
    uid = _uid(user)
    now = time.time() if now is None else now
    settings = settings or get_settings(uid)
    if not rec:
        old = _saved_record(key, uid)
        rec = normalize_campaign({**((old or {}).get("record") or {}), "key": key})
    elif not rec.get("key"):
        rec = normalize_campaign({**rec, "key": key})
    rules = rule_state(key, uid)
    accs = account_states(uid, now)
    accounts_ok, account_id, account_reason = _account_match(key, settings, accs, rules)
    effort = str((rec.get("effort") or {}).get("level") or "medium").lower()
    workload = {"low": 1.0, "medium": 0.7, "high": 0.4}.get(effort, 0.6)
    payout = rec.get("payout") or {}
    payout_known = bool(payout.get("known"))
    payout_val = None
    if payout_known:
        try:
            payout_val = float(payout.get("rate_per_1000")) if payout.get("rate_per_1000") is not None else None
        except (TypeError, ValueError):
            payout_val = None
    payout_part = 0.7 if payout_val is not None else (0.4 if payout_known else 0.0)
    deadline_part, deadline_days = 0.7, None
    if rules.get("deadline"):
        try:
            end = time.mktime(time.strptime(rules["deadline"], "%Y-%m-%d")) + 86400
            deadline_days = int((end - now) // 86400)
            deadline_part = 1.0 if deadline_days >= 3 else (0.6 if deadline_days >= 1 else 0.0)
        except (TypeError, ValueError):
            deadline_part = 0.3
    budget = rec.get("budget") or {}
    ratio = budget.get("remaining_ratio")
    try:
        cap_part = max(0.0, min(1.0, float(ratio) * 2)) if ratio is not None else 0.5
    except (TypeError, ValueError):
        cap_part = 0.5
    pref_part = 1.0 if key in (settings.get("allow_campaigns") or []) else 0.5
    parts = {
        "fit": {"weight": 15, "value": round(payout_part * 100, 2),
                "why": ("payout known and used" if payout_val is not None else
                        ("payout known but no per-1k rate" if payout_known else "payout unknown, not counted"))},
        "rights": {"weight": 20, "value": 100 if rules["rights_status"] == "allowed" else 0,
                   "why": f"rights are {rules['rights_status']}"},
        "rule_completeness": {"weight": 25, "value": rules["completeness"],
                              "why": f"{rules['known_required']} of {rules['required_count']} required rules known"},
        "account_platform": {"weight": 15, "value": 100 if accounts_ok else 0,
                             "why": "allowlisted connected account matches" if accounts_ok else account_reason},
        "workload": {"weight": 10, "value": round(workload * 100, 2), "why": f"effort is {effort}"},
        "deadline": {"weight": 5, "value": round(deadline_part * 100, 2),
                     "why": (f"deadline in {deadline_days} days" if deadline_days is not None else "no deadline rule")},
        "campaign_cap": {"weight": 5, "value": round(cap_part * 100, 2),
                         "why": ("shared budget remaining" if ratio is not None else "budget/cap unknown, not counted")},
        "owner_preference": {"weight": 5, "value": round(pref_part * 100, 2),
                             "why": "campaign is allowlisted" if pref_part == 1.0 else "not on the owner allowlist"},
    }
    total = sum(round(p["weight"] * p["value"] / 100, 2) for p in parts.values())
    total = round(total, 2)
    blockers = list(rules["blockers"])
    needs = list(rules["needs_owner_input"])
    if settings.get("require_complete_rules", True) and rules["completeness"] < int(settings.get("min_rule_completeness") or 100):
        needs.append(f"Rule completeness is {rules['completeness']}%, below the owner minimum "
                     f"{settings['min_rule_completeness']}%.")
    if not accounts_ok:
        needs.append(account_reason)
    if total < float(settings.get("min_score") or 0):
        needs.append(f"Score {total} is below the owner minimum {settings.get('min_score')}.")
    status = "blocked" if blockers else ("needs_owner_input" if needs else "eligible")
    explanation = "; ".join([f"{k}: {v['value']}% x {v['weight']} ({v['why']})" for k, v in parts.items()])
    body = {"key": key, "rules_version": rules["version"], "rules_hash": rules["hash"],
            "settings_version": settings.get("version", 0), "mode": settings.get("mode"),
            "parts": {k: v["value"] for k, v in parts.items()}, "unknown_payout": not payout_known}
    reproducible = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]
    return {"campaign_key": key, "title": rec.get("title") or key, "score": total, "parts": parts,
            "explanation": explanation, "status": status, "blockers": blockers, "needs_owner_input": needs,
            "rights_status": rules["rights_status"], "rule_completeness": rules["completeness"],
            "rules_version": rules["version"], "rules_hash": rules["hash"],
            "account": account_id, "platforms": rules["platforms"], "deadline": rules["deadline"],
            "unknown_payout": not payout_known, "reproducible": reproducible,
            "source_url": rec.get("url") or "", "fetched_at": rec.get("fetched_at"),
            "provenance": rec.get("provenance") or {}}


def score_and_select(campaigns: list, settings: dict = None, user=None, now=None) -> dict:
    uid = _uid(user)
    settings = settings or get_settings(uid)
    scored = [score_campaign(c["key"], rec=c, settings=settings, user=uid, now=now) for c in campaigns]
    scored.sort(key=lambda r: (-1 if r["status"] == "eligible" else 0, -r["score"], r["campaign_key"]))
    eligible = [r for r in scored if r["status"] == "eligible"]
    pick = eligible[0] if eligible else None
    return {"scored": scored, "eligible": [r["campaign_key"] for r in eligible],
            "blocked": [r["campaign_key"] for r in scored if r["status"] == "blocked"],
            "needs_owner_input": [r["campaign_key"] for r in scored if r["status"] == "needs_owner_input"],
            "selected": pick["campaign_key"] if pick else "", "selected_detail": pick,
            "why": (pick["explanation"] if pick else "No campaign is eligible without owner input."),
            "reproducible": pick["reproducible"] if pick else ""}


# ---------------------------------------------------------------- account status and organic onboarding cadence
def account_states(user=None, now=None) -> list:
    """Real account states only. PeakCut never creates accounts and never counts fake engagement as warm-up."""
    uid = _uid(user)
    now = time.time() if now is None else now
    out = []
    try:
        with ctx.as_user(uid):
            accs = accounts.list_accounts()
            raw_all = accounts._all()
            posts = posting.queue(limit=500)
            st = accounts.settings()
    except Exception:  # noqa: BLE001
        accs, raw_all, posts, st = [], [], [], {}
    raw_by_id = {a.get("id"): a for a in raw_all}
    paused = bool(st.get("paused"))
    for a in accs:
        aid, plat = a["id"], str(a.get("platform") or "").lower()
        raw = raw_by_id.get(aid, {})
        status_now = str(a.get("connection_status") or raw.get("connection_status") or "").lower()
        expired = status_now in ("expired", "connection_expired", "needs_reconnect", "reauth") or bool(
            raw.get("needs_reconnect") or raw.get("needs_reauth") or raw.get("expired") or
            str(raw.get("status") or "").lower() in ("expired", "connection_expired", "reauth"))
        conn_status = "connection_expired" if expired else "connected"
        mine = [p for p in posts if p.get("account") == aid]
        posted = [p for p in mine if p.get("status") == "posted"]
        recent = [p for p in posted if float(p.get("posted_at") or 0) >= now - 30 * 86400]
        sched = sorted([p for p in mine if p.get("status") == "scheduled" and p.get("due_at")], key=lambda p: p["due_at"])
        last_post = max([float(p.get("posted_at") or 0) for p in posted] or [0.0])
        if paused:
            cadence = "paused"
        elif not recent:
            cadence = "not_started"
        elif len(recent) < 3:
            cadence = "in_progress"
        else:
            cadence = "steady"
        out.append({"id": aid, "platform": plat, "platform_label": a.get("label") or plat, "name": a.get("name") or "",
                    "provider": a.get("provider") or accounts.PROVIDER_NAMES.get(plat, plat),
                    "provider_account_id": a.get("provider_account_id") or accounts._provider_account_id(raw),
                    "display_name": a.get("display_name") or a.get("name") or "", "handle": a.get("handle") or "",
                    "scopes": list(a.get("scopes") or []),
                    "scopes_summary": a.get("scopes_summary") or ", ".join(a.get("scopes") or []),
                    "token_status": a.get("token_status") or "", "token_expires_at": a.get("expires_at") or 0,
                    "token_expires_at_text": a.get("expires_at_text") or "",
                    "last_validated": a.get("last_validated") or 0,
                    "last_validated_text": a.get("last_validated_text") or "",
                    "limits": a.get("limits") or {"daily_cap": None, "min_gap_min": None},
                    "daily_cap": a.get("daily_cap"), "min_gap_min": a.get("min_gap_min"),
                    "campaign_eligibility": a.get("campaign_eligibility") or {"allowlist": [], "all_campaigns": True},
                    "brand_kits": list(a.get("brand_kits") or []),
                    "owner_created": True, "created_by_peakcut": False, "account_creation_supported": False,
                    "connection_status": conn_status, "connected": conn_status == "connected",
                    "status": conn_status, "last_post": last_post, "last_post_text": _iso(last_post) if last_post else "",
                    "next_post": float(sched[0]["due_at"]) if sched else 0.0,
                    "next_post_text": _iso(sched[0]["due_at"]) if sched else "",
                    "onboarding_cadence_status": cadence, "recent_posted_30d": len(recent),
                    "blocker": ("Connection expired. The owner must reconnect with OAuth." if expired else
                                ("Posting is paused by the owner." if paused else ""))})
    return out


def account_summary(user=None, now=None) -> dict:
    rows = account_states(user, now)
    return {"accounts": rows, "connected": sum(1 for a in rows if a["connection_status"] == "connected"),
            "connection_expired": sum(1 for a in rows if a["connection_status"] == "connection_expired"),
            "disconnected": sum(1 for a in rows if a["connection_status"] == "disconnected"),
            "owner_created": len(rows), "created_by_peakcut": 0,
            "account_creation_supported": False,
            "note": "PeakCut does not create or verify social accounts. Counts show only accounts the owner connected "
                    "with official OAuth; 'created by PeakCut' is unsupported and stays zero."}


# ---------------------------------------------------------------- the publish gate wrapper
def check_publish_readiness(campaign_key: str, account_id: str, job_id: str, clip_id: str,
                            settings: dict = None, user=None, now=None, approval_check=None) -> dict:
    """Final gate before scheduling/publishing. It never approves anything itself and never weakens a gate."""
    uid = _uid(user)
    now = time.time() if now is None else now
    settings = settings or get_settings(uid)
    reasons, checks = [], {}
    rules = rule_state(campaign_key, uid)
    accs = account_states(uid, now)
    acc = next((a for a in accs if a["id"] == account_id), None)
    mode = safety.publish_mode()
    checks["publish_mode"] = mode
    try:
        checks["learning_policy_version"] = int(learning_policy(uid).get("version") or 0)
    except Exception:  # noqa: BLE001 - learning policy is informational here, never a gate
        checks["learning_policy_version"] = 0
    if mode != "live":
        reasons.append(f"Publish mode is {mode}; real posting is closed (fail-closed).")
    if settings.get("mode") != "bounded_auto":
        reasons.append("Autonomy mode is not bounded_auto.")
    if campaign_key not in (settings.get("allow_campaigns") or []):
        reasons.append("Campaign is not on the owner allowlist.")
    if account_id not in (settings.get("allowed_accounts") or []):
        reasons.append("Account is not on the owner allowlist.")
    if acc:
        if str(acc["platform"]).lower() not in [str(p).lower() for p in (settings.get("allowed_platforms") or [])]:
            reasons.append("This platform is not on the owner allowlist.")
        if acc["connection_status"] != "connected":
            reasons.append("Account connection is " + acc["connection_status"] + ".")
        checks["account_status"] = acc["connection_status"]
        camp_allow = (acc.get("campaign_eligibility") or {}).get("allowlist") or []
        checks["account_campaign_eligible"] = (not camp_allow) or (campaign_key in camp_allow)
        if camp_allow and campaign_key not in camp_allow:
            reasons.append("This account is not eligible for this campaign (owner campaign eligibility list).")
    else:
        reasons.append("Account is not connected or does not exist.")
        checks["account_status"] = "disconnected"
    if rules["status"] != "eligible":
        reasons.extend(rules["blockers"] or rules["needs_owner_input"] or ["Campaign rules are not eligible."])
    if settings.get("require_complete_rules", True) and rules["completeness"] < int(settings.get("min_rule_completeness") or 100):
        reasons.append(f"Rule completeness {rules['completeness']}% is below the owner minimum.")
    if rules["rights_status"] != "allowed":
        reasons.append("Rights are not confirmed allowed.")
    if rules.get("deadline"):
        try:
            end = time.mktime(time.strptime(rules["deadline"], "%Y-%m-%d")) + 86400
            if now >= end:
                reasons.append("The campaign deadline has passed.")
        except (TypeError, ValueError):
            reasons.append("The campaign deadline is not clear.")
    # schedule window and caps
    hour = datetime.datetime.fromtimestamp(now).hour
    start, end_h = int(settings.get("schedule_start_hour", 0)), int(settings.get("schedule_end_hour", 24))
    in_window = start <= hour < end_h if start < end_h else (hour >= start or hour < end_h)
    checks["in_schedule_window"] = in_window
    if not in_window:
        reasons.append(f"Outside the owner schedule window ({start:02d}:00 to {end_h:02d}:00).")
    with ctx.as_user(uid):
        posts = posting.queue(limit=500)
        day_limit = int(accounts.settings().get("day_limit") or 3)
        try:
            _job = jobs.get(job_id) if job_id else None
            _clip = next((c for c in ((_job or {}).get("clips") or []) if str(c.get("id")) == str(clip_id)), None)
        except Exception:  # noqa: BLE001
            _job, _clip = None, None
    day0 = datetime.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    todays = [p for p in posts if p.get("account") == account_id and float(p.get("posted_at") or p.get("due_at") or 0) >= day0
              and float(p.get("posted_at") or p.get("due_at") or 0) < day0 + 86400
              and p.get("status") in ("scheduled", "posting", "posted")]
    cap = min(int(settings.get("max_posts_per_day") or 1), day_limit)
    acc_lim = (acc or {}).get("limits") or {}
    if acc_lim.get("daily_cap") is not None:
        cap = min(cap, int(acc_lim["daily_cap"]))
    checks["account_daily_cap"] = acc_lim.get("daily_cap")
    checks["account_min_gap_min"] = acc_lim.get("min_gap_min")
    checks["daily_posts"] = len(todays)
    checks["daily_cap"] = cap
    if len(todays) >= cap:
        reasons.append(f"Daily post cap reached ({len(todays)} of {cap}).")
    if acc_lim.get("min_gap_min"):
        last_posted = max([float(p.get("posted_at") or 0) for p in posts
                           if p.get("account") == account_id and p.get("status") in ("posted", "posting")] or [0.0])
        checks["last_account_post_at"] = last_posted
        if last_posted and now - last_posted < int(acc_lim["min_gap_min"]) * 60:
            reasons.append(f"Minimum gap for this account ({acc_lim['min_gap_min']} minutes) has not passed since the last post.")
    dup = [p for p in posts if p.get("job") == job_id and p.get("clip") == clip_id and p.get("account") == account_id
           and p.get("status") in ("scheduled", "posting", "posted")]
    checks["duplicate"] = bool(dup)
    if dup:
        reasons.append("This clip is already queued or posted on this account.")
    other = [p for p in posts if p.get("job") == job_id and p.get("clip") == clip_id and p.get("account") != account_id
             and p.get("status") in ("posting", "posted")]
    checks["cross_account_duplicate"] = bool(other)
    if other and not posting._cross_post_allowed(_job or {}, _clip or {}, campaign_key):
        probe = {"job": job_id, "clip": clip_id, "account": account_id, "user": uid}
        if not posting._approval_covers_cross(probe, other[0]):
            reasons.append("This clip is already posted on another account, and the campaign does not allow cross-posting.")
    check_fn = approval_check or approvals.can_publish
    try:
        approved, why = check_fn(job_id, clip_id, user=uid, account=account_id)
    except Exception as e:  # noqa: BLE001
        approved, why = False, "Approval could not be checked: " + str(e)[:120]
    checks["approval_ok"] = bool(approved)
    if not approved:
        reasons.append("Approval gate: " + (why or "approval is missing or stale."))
    return {"ok": not reasons, "status": "eligible" if not reasons else "blocked", "reasons": reasons[:12],
            "checks": checks, "rules_version": rules["version"], "rules_hash": rules["hash"],
            "campaign_key": campaign_key, "account": account_id, "job_id": job_id, "clip_id": clip_id}


# ---------------------------------------------------------------- versioned learning, separate from executable policy
def _policy_file(uid: str) -> Path:
    return config.user_dir(uid) / "learning_policy.json"


def _read_learning_policy(uid: str) -> dict:
    try:
        raw = json.loads(_policy_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def _write_learning_policy(uid: str, data: dict):
    f = _policy_file(uid)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    tmp.replace(f)


def validate_learning_change(new_value: dict) -> dict:
    """Learning may only touch ranking, clip length/style, posting-time suggestions and campaign fit."""
    if not isinstance(new_value, dict):
        raise ValueError("A learning change must be an object.")
    clean = {}
    for k, v in new_value.items():
        low = str(k).lower()
        if k not in LEARNING_KEYS and any(w in low for w in SAFETY_WORDS):
            raise ValueError("Learning cannot change safety, rights, approval, policy, caps or account authorization.")
        if k not in LEARNING_KEYS:
            raise ValueError("Learning can only change: " + ", ".join(LEARNING_KEYS) + ".")
        if k == "preferred_clip_length":
            if not isinstance(v, dict) or not all(x in v for x in ("min", "max")):
                raise ValueError("preferred_clip_length needs min and max.")
            lo, hi = int(v["min"]), int(v["max"])
            if not (5 <= lo < hi <= 600):
                raise ValueError("preferred_clip_length needs 5 <= min < max <= 600.")
            clean[k] = {"min": lo, "max": hi}
        elif isinstance(v, (dict, list, str, int, float, bool)) or v is None:
            clean[k] = copy.deepcopy(v)
        else:
            raise ValueError(f"Unsupported value for {k}.")
    return clean


def learning_history(user=None, limit: int = 50) -> list:
    uid = _uid(user)
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.learning_history).where(db.learning_history.c.user_id == uid)
                         .order_by(db.learning_history.c.id.desc()).limit(max(1, min(int(limit or 50), 200)))).all()
    out = []
    for r in rows:
        m = r._mapping
        def _j(t, d):
            try:
                return json.loads(t or "null") or d
            except (TypeError, ValueError):
                return d
        out.append({"id": m["id"], "version": m["version"], "kind": m["kind"], "old_value": _j(m["old_value"], {}),
                    "new_value": _j(m["new_value"], {}), "evidence": _j(m["evidence"], []),
                    "sample_size": m["sample_size"], "outcome_source": m["outcome_source"],
                    "explanation": m["explanation"], "approval_status": m["approval_status"],
                    "created_at": m["created_at"], "created_at_text": _iso(m["created_at"], "UTC")})
    return out


def _append_history(uid: str, kind: str, old: dict, new: dict, evidence: list, sample_size: int,
                    source: str, explanation: str, approval_status: str = "recommended") -> dict:
    with db.engine.begin() as c:
        last = c.execute(sa.select(sa.func.max(db.learning_history.c.version)).where(
            db.learning_history.c.user_id == uid)).scalar()
        version = int(last or 0) + 1
        vals = {"user_id": uid, "version": version, "kind": kind[:40],
                "old_value": json.dumps(old, default=str)[:8000], "new_value": json.dumps(new, default=str)[:8000],
                "evidence": json.dumps(evidence, default=str)[:12000], "sample_size": int(sample_size or 0),
                "outcome_source": str(source or "")[:120], "explanation": str(explanation or "")[:600],
                "approval_status": approval_status[:20], "created_at": time.time()}
        res = c.execute(sa.insert(db.learning_history).values(**vals))
        row_id = res.inserted_primary_key[0] if res.inserted_primary_key else None
    opslog.write("learning_history", user=uid, version=version, kind=kind[:40], sample_size=int(sample_size or 0),
                 approval_status=approval_status[:20])
    return {"id": row_id, "version": version, **{k: v for k, v in vals.items() if k not in ("user_id",)}}


def refresh_learning(apply: bool = False, owner_approved: bool = False, user=None, days: int = 90) -> dict:
    """Build a versioned learning profile. Small samples only produce a recommendation, never a policy change."""
    uid = _uid(user)
    settings = get_settings(uid)
    min_sample = int(settings.get("learning_min_sample") or 5)
    with ctx.as_user(uid):
        profile = learning.build(days=days, user=uid)
    sample = int((profile.get("sample") or {}).get("reported_posts") or 0)
    enough = sample >= min_sample
    proposal = {
        "ranking_weights": {"by_platform": [r["key"] for r in (profile.get("by_platform") or []) if r.get("enough_data")],
                            "by_campaign": [r["key"] for r in (profile.get("by_campaign") or []) if r.get("enough_data")],
                            "by_creator": [r["key"] for r in (profile.get("by_creator") or []) if r.get("enough_data")]},
        "posting_times": [(t.get("kind"), t.get("name")) for t in ((profile.get("best_times") or {}).get("recommendations") or [])[:3]],
        "campaign_fit": [r["key"] for r in (profile.get("by_campaign") or []) if r.get("enough_data")],
        "suggestions": profile.get("suggestions") or [],
    }
    evidence = [{"sample": profile.get("sample") or {}, "basis": profile.get("basis", ""),
                 "limits": profile.get("limits", "")}]
    explanation = (f"{sample} posted clips with platform-reported views (minimum {min_sample}). "
                   + ("Enough data for a reviewable recommendation." if enough else
                      "Small sample: recommendation only, no policy change."))
    old = _read_learning_policy(uid)
    applied = False
    if apply and enough and owner_approved:
        clean = validate_learning_change(proposal)
        with _lock:
            version = int(old.get("version") or 0) + 1
            new_pol = {"version": version, "updated_at": time.time(), "values": clean,
                       "profile_version": int(profile.get("version") or 1), "source": "owner_approved_learning"}
            _write_learning_policy(uid, new_pol)
        record = _append_history(uid, "policy_update", old, new_pol, evidence, sample,
                                 "platform-reported views", explanation, "approved")
        applied = True
        opslog.write("learning_applied", user=uid, version=record["version"], sample_size=sample)
        return {"ok": True, "applied": True, "enough_data": True, "version": record["version"],
                "record": record, "policy": new_pol, "recommendation": proposal,
                "limits": "Learning never changes rights, disclosure, platform rules, safety limits, account "
                          "authorization, approvals, caps or publish mode."}
    record = _append_history(uid, "recommendation", old, {"proposal": proposal, "applied": False}, evidence,
                             sample, "platform-reported views", explanation, "recommended")
    with ctx.as_user(uid):
        saved = learning.refresh(days=days, user=uid)
    return {"ok": True, "applied": applied, "enough_data": enough, "version": record["version"],
            "record": record, "recommendation": proposal, "profile": saved,
            "recommendation_only": True,
            "limits": "Learning only suggests ranking, clip length/style, posting times and campaign fit. It never "
                      "changes safety, rights, approval, publishing or account settings."}


def learning_policy(user=None) -> dict:
    """The learning values the owner last approved for this account, or an empty policy. Read only."""
    uid = _uid(user)
    pol = _read_learning_policy(uid)
    values = pol.get("values") if isinstance(pol.get("values"), dict) else {}
    updated = 0.0
    try:
        updated = float(pol.get("updated_at") or 0)
    except (TypeError, ValueError):
        updated = 0.0
    return {"applied": bool(values), "version": int(pol.get("version") or 0), "updated_at": updated,
            "updated_at_text": _iso(updated, "UTC") if updated else "", "values": copy.deepcopy(values),
            "source": str(pol.get("source") or ""), "profile_version": int(pol.get("profile_version") or 0),
            "rolled_back_to": pol.get("rolled_back_to"),
            "limits": "Learning values only shape ranking, clip length/style, posting-time suggestions and campaign "
                      "fit. They never change rights, approval, caps, safety or publishing policy."}


def rollback_learning(to_version: int = None, user=None) -> dict:
    """Owner rollback: restore a previous safe learning policy value and keep an audit row."""
    uid = _uid(user)
    hist = [h for h in reversed(learning_history(uid, limit=200)) if h["kind"] == "policy_update"]
    if not hist:
        raise ValueError("There is no approved learning update to roll back.")
    target = next((h for h in hist if to_version is None or h["version"] == int(to_version)), None)
    if not target:
        raise LookupError(to_version)
    old_policy = _read_learning_policy(uid)
    value = target["old_value"].get("values") if isinstance(target["old_value"], dict) else {}
    new_pol = {"version": int(old_policy.get("version") or 0) + 1, "updated_at": time.time(),
               "values": validate_learning_change(value or {}), "source": "rollback", "rolled_back_to": target["version"]}
    with _lock:
        _write_learning_policy(uid, new_pol)
    rec = _append_history(uid, "rollback", old_policy, new_pol, [{"rolled_back_to": target["version"]}],
                          int(target.get("sample_size") or 0), "owner rollback",
                          f"Owner rolled learning back to version {target['version']}.", "rolled_back")
    return {"ok": True, "version": rec["version"], "rolled_back_to": target["version"], "policy": new_pol}


# ---------------------------------------------------------------- run persistence (restart safe)
def _run_from_row(row) -> dict:
    m = row._mapping
    def _j(t, d):
        try:
            return json.loads(t or "null") or d
        except (TypeError, ValueError):
            return d
    return {"id": m["id"], "user_id": m["user_id"], "mode": m["mode"], "stage": m["stage"], "state": m["state"],
            "goal": m["goal"], "target": _j(m["target"], {}), "context": _j(m["context"], {}), "reason": m["reason"],
            "created_at": m["created_at"], "created_at_text": _iso(m["created_at"], "UTC"),
            "updated_at": m["updated_at"], "ended_at": m["ended_at"]}


def get_run(run_id: str, user=None) -> dict:
    uid = _uid(user)
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.autonomy_runs).where(db.autonomy_runs.c.id == run_id,
                                                           db.autonomy_runs.c.user_id == uid)).first()
    return _run_from_row(row) if row else None


def list_runs(user=None, limit: int = 20) -> list:
    uid = _uid(user)
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.autonomy_runs).where(db.autonomy_runs.c.user_id == uid)
                         .order_by(db.autonomy_runs.c.created_at.desc()).limit(max(1, min(int(limit or 20), 100)))).all()
    return [_run_from_row(r) for r in rows]


def _save_run(run_id: str, **vals):
    vals["updated_at"] = time.time()
    with db.engine.begin() as c:
        c.execute(sa.update(db.autonomy_runs).where(db.autonomy_runs.c.id == run_id).values(**vals))


def create_run(mode: str = None, goal: str = "", target: dict = None, user=None) -> dict:
    """Owner starts a bounded-autonomy run. A run starts only from the owner's route; Hermes cannot start one."""
    uid = _uid(user)
    settings = get_settings(uid)
    mode = str(mode or settings.get("mode") or "dry_run").strip().lower()
    if mode not in MODES:
        raise ValueError("Mode must be dry_run, approval_required or bounded_auto.")
    if mode == "bounded_auto":
        missing = [k for k in ("allow_campaigns", "allowed_accounts", "allowed_platforms") if not settings.get(k)]
        if missing:
            raise ValueError("bounded_auto needs an allowlist first: " + ", ".join(missing) + ".")
    target = copy.deepcopy(target) if isinstance(target, dict) else {}
    now, rid = time.time(), "au" + secrets.token_hex(8)
    vals = {"id": rid, "user_id": uid, "mode": mode, "stage": "discover", "state": "running",
            "goal": str(goal or "")[:300], "target": json.dumps(target, default=str),
            "context": json.dumps({"settings_version": settings.get("version", 0)}, default=str),
            "reason": "", "created_at": now, "updated_at": now}
    with db.engine.begin() as c:
        c.execute(sa.insert(db.autonomy_runs).values(**vals))
    ctx.bump(uid)
    opslog.write("autonomy_run_started", user=uid, run=rid, mode=mode)
    return get_run(rid, uid)


def owner_decide(run_id: str, approve: bool = True, note: str = "", user=None) -> dict:
    """Owner approval/rejection for a run that waits at the owner gate. Tokens and Hermes have no route here."""
    uid = _uid(user)
    run = get_run(run_id, uid)
    if not run:
        raise LookupError(run_id)
    if run["state"] not in ("waiting", "paused"):
        raise ValueError("That run is not waiting for owner input.")
    target = dict(run["target"] or {})
    target["owner_approved"] = bool(approve)
    target["owner_note"] = str(note or "")[:300]
    target["owner_decided_at"] = time.time()
    if not approve:
        _save_run(run_id, target=json.dumps(target, default=str), state="stopped", reason="Owner rejected the run.")
        opslog.write("autonomy_run_rejected", user=uid, run=run_id)
        return get_run(run_id, uid)
    _save_run(run_id, target=json.dumps(target, default=str), state="running", reason="")
    opslog.write("autonomy_run_approved", user=uid, run=run_id)
    return advance_run(run_id, uid)


def _stop_run(run: dict, state: str, reason: str):
    _save_run(run["id"], state=state, reason=(reason or "")[:400], ended_at=time.time())
    opslog.write("autonomy_run_" + state, user=run["user_id"], run=run["id"], stage=run["stage"],
                 reason=(reason or "")[:240])


def _next(run: dict, stage: str, context: dict, state: str = "running", reason: str = "") -> dict:
    _save_run(run["id"], stage=stage, context=json.dumps(context, default=str)[:60000], state=state,
              reason=(reason or "")[:400])
    return get_run(run["id"], run["user_id"])


def advance_run(run_id: str, user=None, discover_fn=None, clip_starter=None, approval_check=None, now=None) -> dict:
    """Move a run forward from its saved stage until done or a gate. Safe to call again after restart."""
    uid = _uid(user)
    run = get_run(run_id, uid)
    if not run:
        raise LookupError(run_id)
    if run["state"] not in ("running", "waiting"):
        return run
    settings = get_settings(uid)
    now = time.time() if now is None else now
    context = copy.deepcopy(run["context"] or {})
    target = copy.deepcopy(run["target"] or {})
    stage = run["stage"]
    if stage not in STAGES:
        _stop_run(run, "failed", "The run stage is not known.")
        return get_run(run_id, uid)
    with ctx.as_user(uid):
        while stage in STAGES:
            if stage == "discover":
                got = discover(discover_fn=discover_fn, user=uid)
                context["discovered"] = {"count": got["count"], "new": got["new"], "updated": got["updated"],
                                         "duplicates": got["duplicates"], "problem": got["problem"]}
                context["campaigns"] = got["campaigns"]
                stage = "normalize"
            elif stage == "normalize":
                context["normalized"] = [{"key": c["key"], "title": c["title"], "source": c["source"],
                                          "source_url": c["source_url"], "fetched_at": c["fetched_at"],
                                          "raw_brief_ref": c["raw_brief_ref"]} for c in context.get("campaigns", [])]
                stage = "rules_check"
            elif stage == "rules_check":
                context["rules"] = {c["key"]: rule_state(c["key"], uid) for c in context.get("campaigns", [])}
                stage = "score_select"
            elif stage == "score_select":
                sel = score_and_select(context.get("campaigns", []), settings=settings, user=uid, now=now)
                context["selection"] = sel
                context["selected"] = sel["selected"]
                if not sel["selected"]:
                    context["outcome"] = "blocked" if sel["blocked"] and not sel["needs_owner_input"] else "needs_owner_input"
                    context["outcome_reason"] = "No eligible campaign: " + ("; ".join(
                        (sel["scored"][0]["blockers"] or sel["scored"][0]["needs_owner_input"] or [])[:2])
                        if sel["scored"] else "no campaigns were discovered.")
                    stage = "report"
                else:
                    stage = "source_check"
            elif stage == "source_check":
                key = context.get("selected") or target.get("campaign_key") or ""
                detail = (context.get("selection") or {}).get("selected_detail") or {}
                rec = next((c for c in context.get("campaigns", []) if c["key"] == key), None)
                source_url = target.get("source_url") or (rec or {}).get("source_url") or ""
                rights = (context.get("rules", {}).get(key) or {}).get("rights_status")
                if not key:
                    context["outcome"], context["outcome_reason"] = "needs_owner_input", "No campaign was selected."
                    stage = "report"
                elif rights != "allowed":
                    context["outcome"], context["outcome_reason"] = "blocked", "Source/content rights are not allowed."
                    stage = "report"
                elif target.get("source_url") and not _allowed_source_url(target["source_url"]):
                    context["outcome"], context["outcome_reason"] = "blocked", "The source link is not from a permitted source site."
                    stage = "report"
                else:
                    context["source"] = {"campaign_key": key, "source_url": source_url,
                                         "rights_status": rights, "checked_at": now}
                    stage = "clip"
            elif stage == "clip":
                if run["mode"] == "dry_run" or settings.get("mode") == "dry_run" and run["mode"] != "bounded_auto":
                    context["clip_plan"] = {"status": "planned", "campaign_key": context.get("selected"),
                                            "max_clips": settings.get("max_clips_per_run", 3),
                                            "note": "dry_run: plan only, no clip job started."}
                    context["outcome"], context["outcome_reason"] = "planned", "dry_run: plan and report only."
                    stage = "report"
                elif run["mode"] == "approval_required" and not target.get("owner_approved"):
                    return _next(run, "clip", context, "waiting",
                                 "Owner approval is needed before clipping or posting this campaign.")
                else:
                    if target.get("job_id"):
                        context["job_id"] = str(target["job_id"])
                        context["clip_ids"] = list(target.get("clip_ids") or ([target["clip_id"]] if target.get("clip_id") else []))
                        stage = "qc"
                    elif target.get("source_url"):
                        starter = clip_starter or (lambda url, key: production.start(url, campaign_key=key))
                        try:
                            job = starter(target["source_url"], context.get("selected") or "")
                            jid = str((job or {}).get("id") or "")
                            if not jid:
                                raise RuntimeError("The clipper did not return a job id.")
                            context["job_id"] = jid
                            context["clip_ids"] = []
                            context["started_at"] = now
                            return _next(run, "qc", context, "waiting",
                                         "Clip job started. Wake the run when the clips are ready.")
                        except Exception as e:  # noqa: BLE001
                            context["outcome"], context["outcome_reason"] = "blocked", "Clip job could not start: " + str(e)[:200]
                            stage = "report"
                    else:
                        context["outcome"], context["outcome_reason"] = "needs_owner_input", "No source link or existing video was given for clipping."
                        stage = "report"
            elif stage == "qc":
                jid = context.get("job_id") or target.get("job_id") or ""
                cids = context.get("clip_ids") or []
                with ctx.as_user(uid):
                    from . import jobs
                    job = jobs.get(jid) if jid else None
                if not job:
                    context["outcome"], context["outcome_reason"] = "blocked", "The video job was not found."
                    stage = "report"
                elif job.get("status") in ("queued", "running", "live"):
                    return _next(run, "qc", context, "waiting", "Waiting for the clip job to finish.")
                else:
                    if not cids:
                        cids = [str(c.get("id")) for c in (job.get("clips") or []) if isinstance(c, dict)]
                    context["clip_ids"] = cids
                    qc = []
                    for cid in cids:
                        clip = next((c for c in (job.get("clips") or []) if str(c.get("id")) == str(cid)), None)
                        if not clip or clip.get("status") != "done":
                            qc.append({"clip_id": cid, "decision": "fail", "reason": "Clip is missing or not finished."})
                            continue
                        with ctx.as_user(uid):
                            rev = production.review(job_id=jid, now=now)
                        row = next((r for r in (rev.get("clips") or []) if str(r.get("clip_id")) == str(cid)), None)
                        if row and row.get("decision") == "pass":
                            qc.append({"clip_id": cid, "decision": "pass", "reasons": row.get("reasons") or []})
                        else:
                            qc.append({"clip_id": cid, "decision": "fail",
                                       "reason": "; ".join((row or {}).get("reasons") or ["QC did not pass."])[:300]})
                    context["qc"] = qc
                    passed = [q["clip_id"] for q in qc if q["decision"] == "pass"]
                    if not passed:
                        context["outcome"], context["outcome_reason"] = "blocked", "No clip passed QC."
                        stage = "report"
                    else:
                        context["clip_ids"] = passed[:int(settings.get("max_clips_per_run") or 3)]
                        stage = "schedule_publish"
            elif stage == "schedule_publish":
                key = context.get("selected") or target.get("campaign_key") or ""
                acct = target.get("account") or (context.get("selection") or {}).get("selected_detail", {}).get("account") or ""
                jid = context.get("job_id") or target.get("job_id") or ""
                results = []
                for cid in (context.get("clip_ids") or [])[:int(settings.get("max_clips_per_run") or 3)]:
                    ready = check_publish_readiness(key, acct, jid, cid, settings=settings, user=uid, now=now,
                                                    approval_check=approval_check)
                    results.append({"clip_id": cid, **ready})
                context["publish_checks"] = results
                blocked = [r for r in results if not r["ok"]]
                queued = []
                if run["mode"] == "bounded_auto" and not blocked:
                    with ctx.as_user(uid):
                        job = jobs.get(jid)
                        for r in results:
                            clip = next((c for c in (job or {}).get("clips") or [] if str(c.get("id")) == str(r["clip_id"])), None)
                            if job and clip:
                                try:
                                    made = posting.enqueue(job, clip, [acct])
                                    queued.extend([{"post_id": p["id"], "clip_id": r["clip_id"], "status": p["status"]}
                                                   for p in made])
                                except Exception as e:  # noqa: BLE001
                                    r["ok"], r["status"] = False, "blocked"
                                    r["reasons"] = [str(e)[:240]]
                                    blocked.append(r)
                    context["queued_posts"] = queued
                    if blocked:
                        first = blocked[0]
                        context["outcome"] = "blocked" if any("Approval gate" not in x for x in (first.get("reasons") or [])) else "needs_owner_input"
                        context["outcome_reason"] = "; ".join((first.get("reasons") or ["Blocked."])[:4])
                        stage = "report"
                    elif not queued:
                        context["outcome"], context["outcome_reason"] = "blocked", "No post was queued."
                        stage = "report"
                    else:
                        stage = "analytics"
                else:
                    first = blocked[0] if blocked else {"reasons": ["Owner approval is needed before posting."]}
                    context["outcome"] = ("needs_owner_input" if any("Approval gate" in x or "Owner approval" in x
                                           for x in (first.get("reasons") or [])) else "blocked")
                    context["outcome_reason"] = "; ".join((first.get("reasons") or ["Owner approval is needed."])[:4])
                    if run["mode"] == "approval_required" and not target.get("approval_required_checked"):
                        target["approval_required_checked"] = True
                    stage = "report"
            elif stage == "analytics":
                with ctx.as_user(uid):
                    posts = posting.queue(limit=200)
                rows = []
                for qp in context.get("queued_posts") or []:
                    p = next((x for x in posts if x.get("id") == qp.get("post_id")), None)
                    rows.append({"post_id": qp.get("post_id"), "status": (p or {}).get("status", "scheduled"),
                                 "url": (p or {}).get("url", ""), "views": (p or {}).get("views"),
                                 "views_source": "platform" if p and p.get("views") is not None else "",
                                 "checked_at": now})
                context["analytics"] = rows
                stage = "learning"
            elif stage == "learning":
                got = refresh_learning(apply=False, user=uid)
                context["learning"] = {"version": got.get("version"), "enough_data": got.get("enough_data"),
                                       "applied": got.get("applied"),
                                       "recommendation_only": got.get("recommendation_only", True)}
                stage = "report"
            elif stage == "report":
                report = _write_report(uid, context, settings, now)
                context["report"] = report
                _save_run(run["id"], target=json.dumps(target, default=str), context=json.dumps(context, default=str)[:60000],
                          stage="report", state="done", reason=(context.get("outcome_reason") or "Run finished.")[:400],
                          ended_at=time.time())
                ctx.bump(uid)
                opslog.write("autonomy_run_done", user=uid, run=run["id"], mode=run["mode"],
                             outcome=context.get("outcome") or "done", report=report.get("xlsx", ""))
                return get_run(run_id, uid)
            run = get_run(run_id, uid)
    return get_run(run_id, uid)


def _allowed_source_url(url: str) -> bool:
    from . import media
    return media.site_allowed(str(url or ""))


# ---------------------------------------------------------------- daily Excel report (extends the existing flow)
def _safe_cell(v):
    """Spreadsheet-safe text. xlsx.build writes inline strings, never formulas; this also trims dangerous prefixes."""
    if isinstance(v, (int, float, bool)) or v is None:
        return v
    s = str(v)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        s = "'" + s
    return s[:32000]


def _sheets(uid: str, date: str, base: dict, now: float) -> list:
    """The required six sheets, built from real local records. Unknown numbers stay blank, never zero."""
    start, end = drive._bounds(date)
    from . import creators, earnings, revenue, source_discovery, warmup
    with ctx.as_user(uid):
        saved = [r for r in campaign_intel.saved(limit=200)
                 if float(r.get("first_seen") or 0) < end]
        all_jobs = jobs_list()
        posts = posting.queue(limit=500)
        acc_sum = account_summary(uid, now)
        hist = learning_history(uid, limit=100)
        raw_drive_rows = drive._rows(uid)
        try:
            kit_list = brand_kits.list_kits()
        except Exception:  # noqa: BLE001 - a brand-kit read problem never breaks the report
            kit_list = []
        try:
            mine_campaigns = creators.lib_all()
        except Exception:  # noqa: BLE001
            mine_campaigns = []
        try:
            warmup_plan = warmup.plan(user=uid)
        except Exception:  # noqa: BLE001
            warmup_plan = {"accounts": []}
        try:
            prod_saved = production.saved(limit=200, user=uid)
        except Exception:  # noqa: BLE001
            prod_saved = []
        try:
            earn_records = earnings.records()
        except Exception:  # noqa: BLE001
            earn_records = []
        try:
            rev_summary = revenue.summary(uid)
        except Exception:  # noqa: BLE001
            rev_summary = {}
        try:
            source_disc = source_discovery.discover(limit=50, campaigns_limit=20, now=now)
        except Exception:  # noqa: BLE001
            source_disc = {"candidates": [], "ignored": []}
    rule_cache = {}

    def _rs(key):
        key = str(key or "")
        if key not in rule_cache:
            try:
                rule_cache[key] = rule_state(key, uid)
            except Exception:  # noqa: BLE001
                rule_cache[key] = {"version": 0, "hash": "", "completeness": 0,
                                   "rights_status": "unknown", "status": "unknown"}
        return rule_cache[key]

    # campaigns
    camp_rows = []
    today = _today(now, get_settings(uid).get("timezone", "local"))
    new_today = 0
    rechecked_today = 0
    for r in saved:
        rec = r.get("record") or {}
        rs = _rs(r["key"])
        sc = score_campaign(r["key"], rec=normalize_campaign(rec), user=uid, now=now)
        first = float(r.get("first_seen") or 0)
        last = float(r.get("last_checked") or 0)
        if _today(first) == today or (start <= first < end):
            new_today += 1
        if start <= last < end and not (start <= first < end):
            rechecked_today += 1
        platform = ", ".join(str(p) for p in (sc.get("platforms") or (rec.get("eligibility") or {}).get("postable") or []))
        creators_count = (rec.get("competition") or {}).get("creators")
        camp_rows.append([r["key"], r.get("title", ""), r.get("url", ""), _iso(first, "UTC"), creators_count if creators_count is not None else "",
                          r.get("source", ""), _iso(last, "UTC"), sc["score"], sc["explanation"],
                          f"{rs['completeness']}%", rs["rights_status"], platform, rs.get("deadline") or "",
                          ("selected" if sc["status"] == "eligible" else sc["status"]),
                          "; ".join((sc["blockers"] + sc["needs_owner_input"])[:3]),
                          r.get("source", ""), (rec.get("budget") or {}).get("remaining_ratio") if isinstance(rec.get("budget"), dict) else None])
    selected = sum(1 for c in camp_rows if c[13] == "selected")
    eligible = sum(1 for c in camp_rows if c[13] == "selected")
    blocked = sum(1 for c in camp_rows if c[13] == "blocked")
    needing = sum(1 for c in camp_rows if c[13] == "needs_owner_input")
    # clips/videos
    media = {m["key"]: m for m in raw_drive_rows}
    clip_rows, clips_today, clips_qc = [], 0, 0
    approval_counts = {"pending": 0, "approved": 0, "rejected": 0}
    try:
        with ctx.as_user(uid):
            aps = approvals.list_for(user=uid, limit=500)
        for a in aps:
            st = a.get("state")
            if st == "waiting":
                approval_counts["pending"] += 1
            elif st == "approved":
                approval_counts["approved"] += 1
            elif st in ("rejected", "expired"):
                approval_counts["rejected"] += 1
    except Exception:  # noqa: BLE001
        pass
    posts_by_clip = {}
    for p in posts:
        posts_by_clip.setdefault((p.get("job"), p.get("clip")), []).append(p)
    sources_today = 0
    for j in all_jobs:
        if start <= float(j.get("created") or 0) < end:
            sources_today += 1
        for k in j.get("clips") or []:
            made = float(k.get("made_at") or j.get("created") or 0)
            if not (start <= made < end) or k.get("status") != "done":
                continue
            clips_today += 1
            key = drive.clip_key(j["id"], k["id"])
            m = media.get(key) or {}
            qc = "pass" if k.get("status") == "done" and not (k.get("checks") or {}).get("problems") else "check"
            if qc == "pass":
                clips_qc += 1
            rs = _rs(j.get("campaign") or "")
            link = drive.verified_link(uid, key) if m.get("sync_status") == "verified" and m.get("permission_verified") else ""
            post_st = ", ".join(sorted({p.get("status", "") for p in posts_by_clip.get((j["id"], k["id"]), [])})) or "not queued"
            bk = k.get("brand_kit") if isinstance(k.get("brand_kit"), dict) else {}
            clip_rows.append([j.get("campaign") or "", j.get("creator") or j.get("uploader") or "", j.get("title") or "",
                              j["id"], k["id"], f"{k.get('start', 0):g}-{k.get('end', 0):g}s", k.get("file", ""),
                              k.get("status", ""), qc, rs.get("version", 0), bk.get("version", ""), bk.get("hash", ""),
                              link, post_st])
    # accounts: full owner-facing registry metadata, never tokens
    acct_rows = []
    for a in acc_sum["accounts"]:
        elig = a.get("campaign_eligibility") or {}
        allow = elig.get("allowlist") or []
        kits_for_acc = a.get("brand_kits") or []
        bk_status = ", ".join(f"{x.get('id', '')}:{x.get('status', '')}" for x in kits_for_acc[:5]) or "none"
        acct_rows.append([a.get("provider", ""), a["platform_label"], a.get("handle") or a.get("name") or a["id"],
                          a.get("name") or a["id"], a.get("provider_account_id", ""), a["id"],
                          a.get("oauth_status") or a["connection_status"], a["connection_status"],
                          a.get("scopes_summary", ""), a.get("token_status", ""), a.get("token_expires_at_text", ""),
                          a.get("last_validated_text", ""), a.get("daily_cap"), a.get("min_gap_min"),
                          ", ".join(str(x) for x in allow) if allow else "all campaigns", bk_status,
                          a["last_post_text"], a["next_post_text"], a["blocker"] or ""])
    # brand kits: account + campaign + version/hash + approval + manual fields + clipper handoff + Drive assets
    bk_drive = {}
    for m in raw_drive_rows:
        key = str(m.get("key") or "")
        if key.startswith("brandasset:"):
            parts = key.split(":", 2)
            if len(parts) == 3:
                link = drive.verified_link(uid, key) if m.get("sync_status") == "verified" and m.get("permission_verified") else ""
                bk_drive.setdefault(parts[1], []).append((parts[2], m.get("file_id", ""), m.get("sync_status", ""),
                                                           m.get("checksum", ""), link))
    kit_rows = []
    for k in kit_list:
        camp = k.get("campaign") or {}
        acc_info = k.get("account") or {}
        checklist = k.get("manual_checklist") or []
        supported = [str(x.get("field") or "") for x in checklist
                     if x.get("status") == "supported" and x.get("peakcut_status") == "supported"]
        manual = [str(x.get("field") or "") for x in checklist
                  if not (x.get("status") == "supported" and x.get("peakcut_status") == "supported")]
        cs = k.get("clip_settings") or {}
        handoff = ("ready" if cs.get("template") and k.get("status") in ("ready_to_apply", "manual_setup_required")
                   else ("approved, apply to clipper" if k.get("status") == "approved" else "pending approval"))
        files = bk_drive.get(str(k.get("id") or ""), [])
        links = [x[4] for x in files if x[4]]
        appr = k.get("approval") or {}
        kit_rows.append([k.get("id", ""), acc_info.get("id", ""), acc_info.get("name", ""), k.get("platform", ""),
                         camp.get("key", ""), camp.get("rules_version", 0), camp.get("rules_hash", ""),
                         k.get("version", 0), k.get("kit_hash", ""), k.get("status", ""),
                         appr.get("approved_at_text") or appr.get("approved_at") or "",
                         "yes" if k.get("stale") else "no", ", ".join(supported) or "none", ", ".join(manual),
                         handoff, str((k.get("template") or {}).get("id") or cs.get("template") or ""),
                         ", ".join(links),
                         "; ".join(f"{x[0]} file={x[1]} status={x[2]} sha256={x[3]}" for x in files),
                         k.get("stale_reason") or ""])
    # posts and metrics
    post_rows = []
    for p in posts:
        shown = p.get("status") in ("scheduled", "posting", "posted", "failed") and (
            (start <= float(p.get("posted_at") or p.get("due_at") or 0) < end) or
            (p.get("status") in ("scheduled", "failed")))
        if not shown:
            continue
        v = p.get("views")
        post_rows.append([p.get("id", ""), p.get("url") or "", p.get("platform", ""), p.get("account_name", ""),
                          p.get("campaign") or "", p.get("job", "") + "/" + p.get("clip", ""),
                          _iso(p.get("due_at"), "UTC") if p.get("due_at") else "",
                          _iso(p.get("posted_at"), "UTC") if p.get("posted_at") else "",
                          p.get("status", ""), p.get("error") or "", v if v is not None else "",
                          "platform reported" if v is not None else "", _iso(p.get("views_checked_at") or now, "UTC") if v is not None else "",
                          "unknown", "unknown" if p.get("error_code") == "UNKNOWN_OUTCOME" else "",
                          int(p.get("tries") or 0),
                          json.dumps(p.get("stats") or {}, sort_keys=True) if p.get("stats") else ""])
    def _nonneg(v):
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n >= 0 else None

    def _ts_text(ts):
        try:
            t = float(ts or 0)
        except (TypeError, ValueError):
            t = 0.0
        return _iso(t, "UTC") if t > 0 else ""

    # ---- Campaign database: the Campaigns columns plus rules traceability
    campaign_db_rows = []
    for r, row in zip(saved, camp_rows):
        rs = _rs(r["key"])
        campaign_db_rows.append(list(row) + [rs.get("version", 0), rs.get("hash", "")])
    campaign_db_header = ["Campaign ID", "Name", "Link", "Discovery date", "Creator count", "Creator count source",
                          "Fetch timestamp", "Score", "Score explanation", "Rule completeness", "Rights status",
                          "Platforms", "Deadline", "Selected status", "Blocker", "Source", "Budget remaining ratio",
                          "Rules version", "Rules hash"]

    # ---- Campaign rules: every field with status, provenance and quote
    rule_rows = []
    seen_rules = set()
    rule_camps = [(r["key"], r.get("title") or "") for r in saved] + \
                 [(e.get("key") or "", e.get("name") or "") for e in mine_campaigns]
    for rkey, rtitle in rule_camps:
        if not rkey or rkey in seen_rules:
            continue
        seen_rules.add(rkey)
        try:
            rec = campaign_rules.current(rkey, user=uid)
            st = _rs(rkey)
        except Exception:  # noqa: BLE001
            continue
        for name in campaign_rules.FIELDS:
            f = (rec.get("fields") or {}).get(name) or {}
            val = f.get("value")
            if val is None or val == "":
                val_text = ""
            elif isinstance(val, (dict, list, bool)):
                val_text = json.dumps(val, sort_keys=True, ensure_ascii=False)
            else:
                val_text = str(val)
            rule_rows.append([rkey, rtitle, name, campaign_rules.LABELS.get(name, name), val_text,
                              f.get("status", ""), "yes" if f.get("required") else "no", f.get("source", ""),
                              f.get("source_quote", ""), f.get("source_url", ""),
                              _ts_text(f.get("updated_at") or rec.get("updated_at")), rec.get("version", 0),
                              rec.get("hash", ""), st.get("completeness", 0), st.get("rights_status", ""),
                              st.get("status", "")])

    # ---- Connected accounts and readiness (account registry + warm-up blockers)
    warm_by_id = {w.get("account"): w for w in (warmup_plan.get("accounts") or []) if isinstance(w, dict)}
    ready_rows = []
    for a in acc_sum["accounts"]:
        w = warm_by_id.get(a.get("id"), {})
        elig = a.get("campaign_eligibility") or {}
        allow = elig.get("allowlist") or []
        kits_for_acc = a.get("brand_kits") or []
        bk_status = ", ".join(f"{x.get('id', '')}:{x.get('status', '')}" for x in kits_for_acc[:5]) or "none"
        ready_rows.append([a["id"], a.get("provider", ""), a["platform_label"], a.get("handle") or a.get("name") or a["id"],
                           a.get("name") or a["id"], a.get("provider_account_id", ""),
                           a.get("oauth_status") or a["connection_status"], a["connection_status"],
                           a.get("scopes_summary", ""), a.get("token_status", ""), a.get("token_expires_at_text", ""),
                           a.get("last_validated_text", ""), a.get("daily_cap"), a.get("min_gap_min"),
                           ", ".join(str(x) for x in allow) if allow else "all campaigns", bk_status,
                           a["last_post_text"], a["next_post_text"], a["blocker"] or "",
                           w.get("stage", ""), w.get("age_days"), w.get("suggested_daily_cap"),
                           w.get("suggested_min_gap_hours"), w.get("owner_day_limit"), w.get("owner_max_posts_per_day"),
                           w.get("posted_7d"), w.get("posted_30d"), w.get("waiting"),
                           "yes" if w.get("connection_expired") else "no", "yes" if w.get("paused") else "no",
                           "; ".join(w.get("blockers") or []), "; ".join(w.get("steps") or []),
                           (warmup_plan.get("note") or "") if warmup_plan else ""])

    # ---- Source video records: URLs, rights evidence and duplicate evidence
    src_rows = []
    for c in (source_disc.get("candidates") or []):
        dup = c.get("duplicate") if isinstance(c.get("duplicate"), dict) else {}
        rights = c.get("rights") if isinstance(c.get("rights"), dict) else {}
        ev = rights.get("evidence") if isinstance(rights.get("evidence"), dict) else {}
        lc = c.get("link_check") if isinstance(c.get("link_check"), dict) else {}
        rk = c.get("ranking") if isinstance(c.get("ranking"), dict) else {}
        src_rows.append([c.get("campaign_key", ""), c.get("campaign_title", ""), c.get("url", ""),
                         c.get("platform", ""), c.get("kind", ""), c.get("label", ""), c.get("origin", ""),
                         c.get("source_text", ""), "yes" if dup.get("is_duplicate") else "no",
                         dup.get("job_id", ""), dup.get("job_title", ""), ", ".join(dup.get("in_campaigns") or []),
                         rights.get("state", ""), "yes" if rights.get("can_use") else "no", rights.get("plain", ""),
                         ev.get("reference", ""), ev.get("note", ""), ev.get("confirmed_by", ""),
                         ev.get("confirmed_at_text", ""), rk.get("score"),
                         json.dumps(rk.get("parts") or {}, sort_keys=True), "; ".join(rk.get("why") or []),
                         "yes" if lc.get("checked") else "no", lc.get("ok") if lc.get("checked") else "",
                         lc.get("length_seconds") if lc.get("length_seconds") is not None else "",
                         c.get("recommendation", ""), "; ".join(c.get("unknowns") or [])])
    for ig in (source_disc.get("ignored") or []):
        src_rows.append([ig.get("campaign_key", ""), ig.get("campaign_title", ""), ig.get("url", ""), "", "ignored",
                         "", "", "", "no", "", "", "", "ignored", "no", ig.get("why") or ig.get("reason") or "",
                         "", "", "", "", None, "", "", "no", "", "", "", ""])

    # ---- Generated clips and clip quality reports (all jobs, plus saved QC where present)
    gen_clip_rows, qc_rows = [], []
    qc_by_key = {}
    for rec in prod_saved:
        body = rec.get("record") if isinstance(rec.get("record"), dict) else {}
        if rec.get("kind") == "qc" and body.get("decision") in ("pass", "needs a look", "fail"):
            qc_by_key[(str(rec.get("job_id") or ""), str(rec.get("clip_id") or ""))] = (rec, body)
    for j in all_jobs:
        rsj = _rs(j.get("campaign") or "")
        for k in (j.get("clips") or []):
            ckey = drive.clip_key(j["id"], k["id"])
            m = media.get(ckey) or {}
            link = drive.verified_link(uid, ckey) if m.get("sync_status") == "verified" and m.get("permission_verified") else ""
            bk = k.get("brand_kit") if isinstance(k.get("brand_kit"), dict) else {}
            fmt = k.get("format") if isinstance(k.get("format"), dict) else {}
            kposts = posts_by_clip.get((j["id"], k["id"]), [])
            post_st = ", ".join(sorted({p.get("status", "") for p in kposts})) or "not queued"
            post_ids = ", ".join(str(p.get("id") or "") for p in kposts)
            made = float(k.get("made_at") or j.get("created") or 0)
            try:
                dur = round(float(k.get("end") or 0) - float(k.get("start") or 0), 2)
            except (TypeError, ValueError):
                dur = ""
            gen_clip_rows.append([j.get("campaign") or "", rsj.get("version", 0), rsj.get("hash", ""),
                                  j.get("creator") or j.get("uploader") or "", j.get("title") or "", j["id"], k["id"],
                                  k.get("title") or k.get("hook") or "", f"{k.get('start', 0):g}-{k.get('end', 0):g}s", dur,
                                  k.get("file", ""), k.get("status", ""), _ts_text(made), k.get("version", 0),
                                  k.get("content_hash", ""), json.dumps(fmt, sort_keys=True) if fmt else "",
                                  bk.get("id", ""), bk.get("version", ""), bk.get("hash", ""), link, post_ids, post_st])
            rec_pair = qc_by_key.get((str(j.get("id")), str(k.get("id"))))
            if rec_pair:
                rec, q = rec_pair
                reasons = "; ".join(q.get("reasons") or [])
                fix = q.get("fix") or ""
                decision = q.get("decision") or ""
                status = q.get("status") or k.get("status", "")
                score = q.get("score")
                band = q.get("band") or ""
                branding = q.get("branding") if isinstance(q.get("branding"), dict) else {}
                brandkit = q.get("brand_kit") if isinstance(q.get("brand_kit"), dict) else {}
                chash = q.get("content_hash") or k.get("content_hash", "")
                dup = q.get("duplicate") if isinstance(q.get("duplicate"), dict) else {}
                qfmt = q.get("format") if isinstance(q.get("format"), dict) else fmt
                checks = q.get("checks") if isinstance(q.get("checks"), list) else (k.get("checks") or [])
                comp = q.get("compliance") if isinstance(q.get("compliance"), dict) else {}
                unknown_qc = "; ".join(q.get("unknowns") or [])
                last_c, first_s = q.get("last_checked"), rec.get("first_seen")
            else:
                raw_checks = k.get("checks") if isinstance(k.get("checks"), list) else []
                problems = []
                for ch in raw_checks:
                    if isinstance(ch, dict) and ch.get("problems"):
                        problems.append(str(ch.get("name") or ch.get("kind") or "check") + ": " + str(ch.get("problems")))
                decision = "not reviewed"
                if k.get("status") == "error":
                    decision, problems = "fail", [k.get("error") or "Clip failed."]
                reasons = "; ".join(problems) or "Not reviewed yet."
                fix = "open Clip Quality review" if decision == "not reviewed" else "make it again"
                status, score, band = k.get("status", ""), k.get("score"), ""
                branding, brandkit, chash = {}, {}, k.get("content_hash", "")
                dup, qfmt, checks, comp = {}, fmt, raw_checks, {}
                unknown_qc, last_c, first_s = "", None, None
            qc_rows.append([j.get("campaign") or "", j.get("title") or "", j["id"], k["id"],
                            k.get("title") or k.get("hook") or "", decision, status, score if score is not None else "",
                            band, reasons, fix, "yes" if branding.get("matched") else ("no" if branding.get("matched") is False else ""),
                            "; ".join(branding.get("issues") or []),
                            "yes" if brandkit.get("matched") else ("no" if brandkit.get("matched") is False else ""),
                            "; ".join(brandkit.get("issues") or []), chash,
                            "yes" if dup.get("checked") else "no", "yes" if dup.get("is_duplicate") else "no",
                            "; ".join(f"{x.get('job_id', '')}/{x.get('clip_id', '')}" for x in (dup.get("matches") or [])),
                            json.dumps(qfmt, sort_keys=True) if qfmt else "", "yes" if qfmt.get("checked") else "no",
                            "; ".join(str(fp.get("text") or fp.get("code") or fp) for fp in (qfmt.get("problems") or [])),
                            json.dumps(checks, sort_keys=True)[:2000] if checks else "",
                            str(comp.get("text_checked", "")), str(comp.get("visual_checked", "")),
                            str(comp.get("audio_checked", "")), comp.get("note", ""), unknown_qc,
                            _ts_text(last_c), _ts_text(first_s)])

    # ---- Publishing records (every queued or posted row with IDs and outcome flags)
    pub_records = []
    for p in posts:
        pub_records.append([p.get("id", ""), p.get("job", "") + "/" + p.get("clip", ""), p.get("campaign") or "",
                            p.get("creator") or "", p.get("platform", ""), p.get("account", ""),
                            p.get("account_name", ""), p.get("remote_id") or "", p.get("status", ""),
                            _ts_text(p.get("created")), _ts_text(p.get("due_at")), _ts_text(p.get("posted_at")),
                            _ts_text(p.get("uploaded_at")), int(p.get("tries") or 0), p.get("error_code") or "",
                            p.get("error") or "",
                            "yes" if (p.get("unknown_outcome") or p.get("error_code") == "UNKNOWN_OUTCOME") else "no",
                            "yes" if p.get("dry_run") else "no", p.get("url") or "", p.get("artifact_id") or ""])

    # ---- Post performance (reported metrics only; missing watch/retention is explicit)
    post_perf_rows = []
    pt_watch_reported = 0
    pt_ret_reported = 0
    miss_text = "not reported/unavailable"
    for p in posts:
        if p.get("status") != "posted":
            continue
        stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
        v = _nonneg(p.get("views"))
        wt = _nonneg(stats.get("watch_time_seconds"))
        raw_ret = stats.get("retention_percent") if stats.get("retention_percent") is not None else stats.get("average_view_percentage")
        ret = _nonneg(raw_ret)
        avg = _nonneg(stats.get("average_view_duration_seconds"))
        if wt is not None:
            pt_watch_reported += 1
        if ret is not None:
            pt_ret_reported += 1

        def _shown(x):
            if x is None:
                return miss_text
            return int(x) if float(x).is_integer() else x

        post_perf_rows.append([p.get("id", ""), p.get("job", "") + "/" + p.get("clip", ""), p.get("campaign") or "",
                               p.get("platform", ""), p.get("account", ""), p.get("account_name", ""),
                               _ts_text(p.get("posted_at")), _shown(v), "platform reported" if v is not None else miss_text,
                               _ts_text(p.get("views_checked_at") or stats.get("fetched_at")),
                               _shown(_nonneg(stats.get("likes"))), _shown(_nonneg(stats.get("comments"))),
                               _shown(_nonneg(stats.get("shares"))), _shown(wt),
                               "reported" if wt is not None else miss_text, _shown(ret),
                               "reported" if ret is not None else miss_text, _shown(avg),
                               "reported" if avg is not None else miss_text,
                               stats.get("source") or ("platform API" if stats else ""),
                               json.dumps(stats, sort_keys=True)[:2000] if stats else ""])

    # ---- Earnings: automatic estimates (from views x rate) and evidence records kept separate
    name_by_cid = {str(c.get("campaign_id") or ""): c.get("name", "") for c in (rev_summary.get("campaigns") or [])}
    earn_sheet_rows = []
    for c in (rev_summary.get("campaigns") or []):
        auto_amt = float(c.get("estimated_auto") or 0)
        if auto_amt > 0:
            earn_sheet_rows.append(["auto:" + str(c.get("campaign_id") or ""), "estimated", c.get("campaign_id"),
                                    c.get("name", ""), "", "", auto_amt, c.get("currency") or "USD", c.get("views", 0),
                                    c.get("rate_per_1000", 0),
                                    "worked out from attributed views x campaign rate ("
                                    + str(c.get("rate_source") or "no known rate") + ")",
                                    "", "", "", "", "", "", "", "", "", "", _ts_text(now)])
    for r in earn_records:
        ev = r.get("evidence") if isinstance(r.get("evidence"), dict) else {}
        pay = r.get("payment") if isinstance(r.get("payment"), dict) else {}
        cid = str(r.get("campaign_id") or "")
        earn_sheet_rows.append([r.get("id", ""), r.get("state", ""), cid, name_by_cid.get(cid, ""),
                                r.get("creator_id", ""), r.get("account_id", ""), r.get("amount"),
                                r.get("currency") or "USD", "", "", r.get("note") or "", ev.get("reference", ""),
                                ev.get("date", ""), ev.get("amount", ""), ev.get("currency", ""), ev.get("file", ""),
                                pay.get("reference", ""), pay.get("date", ""), pay.get("amount", ""),
                                pay.get("currency", ""), pay.get("file", ""), _ts_text(r.get("created"))])

    # ---- Operational errors: failed posts, jobs, clips, Drive uploads and refused/failed log events
    err_rows = []

    def _add_err(ts, kind, status, camp, job, clip, post, acct, code, msg, ref, nxt=""):
        err_rows.append([_ts_text(ts), kind, status, camp or "", job or "", clip or "", post or "", acct or "",
                         code or "", msg or "", ref or "", nxt or ""])

    for p in posts:
        if p.get("status") == "failed" or p.get("error_code") == "UNKNOWN_OUTCOME" or p.get("unknown_outcome") or p.get("status") == "unknown":
            _add_err(p.get("updated_at") or p.get("posted_at") or p.get("created") or now, "post", p.get("status", ""),
                     p.get("campaign") or "", p.get("job") or "", p.get("clip") or "", p.get("id") or "",
                     p.get("account") or "", p.get("error_code") or "", p.get("error") or "", p.get("remote_id") or "",
                     "check the account before retrying" if p.get("error_code") == "UNKNOWN_OUTCOME" else "review the queue")
    for j in all_jobs:
        if str(j.get("status") or "") in ("failed", "error") or j.get("error_code"):
            _add_err(j.get("updated_at") or j.get("created") or now, "video job", j.get("status", ""),
                     j.get("campaign") or "", j.get("id") or "", "", "", "", j.get("error_code") or "",
                     j.get("error") or "", j.get("source", {}).get("url", "") if isinstance(j.get("source"), dict) else "",
                     "check the video source")
        for k in (j.get("clips") or []):
            if k.get("status") == "error":
                _add_err(k.get("updated_at") or k.get("made_at") or j.get("created") or now, "clip", "error",
                         j.get("campaign") or "", j.get("id") or "", k.get("id") or "", "", "",
                         k.get("error_code") or "", k.get("error") or "", k.get("file") or "", "make or delete the clip")
    for m in raw_drive_rows:
        if m.get("sync_status") == "failed":
            _add_err(m.get("updated_at") or m.get("created_at") or now, "drive upload", "failed", "", "", "", "",
                     "", m.get("error_code") or "", m.get("error") or "Drive upload failed", m.get("key") or "",
                     "retry Drive sync")
    try:
        log_file = config.DATA_DIR / "logs" / "ops.jsonl"
        if log_file.is_file():
            for line in log_file.read_text(encoding="utf-8").splitlines()[-300:]:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                ev = str(rec.get("event") or "")
                detail = json.dumps({k: v for k, v in rec.items() if k not in ("t", "event", "request_id")}, default=str)
                if any(w in (ev + " " + detail).lower() for w in ("fail", "error", "refused", "blocked", "denied")):
                    _add_err(rec.get("t") or now, "ops log", ev, rec.get("campaign_key") or "",
                             rec.get("job_id") or rec.get("run") or "", "", "", "", rec.get("error_code") or "",
                             detail[:500], rec.get("request_id") or "", "")
    except Exception:  # noqa: BLE001 - a log read problem never breaks the report
        pass
    err_rows.sort(key=lambda row: str(row[0]), reverse=True)
    err_rows = err_rows[:500]

    # ---- Weekly summary rows (last 7 days ending report date, from local records)
    weekly_rows = []
    try:
        d_end = datetime.date.fromisoformat(date)
    except ValueError:
        d_end = datetime.date.today()
    day_counts = []
    for offset in range(6, -1, -1):
        day = (d_end - datetime.timedelta(days=offset)).isoformat()
        s, e = drive._bounds(day)
        made = sum(1 for j in all_jobs for k in (j.get("clips") or [])
                   if k.get("status") == "done" and s <= float(k.get("made_at") or j.get("created") or 0) < e)
        posted_d = [p for p in posts if p.get("status") == "posted" and s <= float(p.get("posted_at") or 0) < e]
        failed_d = [p for p in posts if p.get("status") == "failed"
                    and s <= float(p.get("updated_at") or p.get("posted_at") or p.get("created") or 0) < e]
        known = [x for p in posted_d if (x := _nonneg(p.get("views"))) is not None]
        dc = {"clips": made, "posted": len(posted_d), "failed": len(failed_d),
              "views": sum(known), "known": len(known), "not_reported": len(posted_d) - len(known)}
        day_counts.append((day, dc))
        for metric, key in (("Clips generated", "clips"), ("Posts published", "posted"),
                            ("Failed posts", "failed"), ("Reported views (known posts)", "views"),
                            ("Posts without reported views", "not_reported")):
            weekly_rows.append(["Weekly day", day, metric, dc[key], ""])
    if day_counts:
        total_views = sum(dc["views"] for _, dc in day_counts)
        period = f"{day_counts[0][0]} to {day_counts[-1][0]}"
        for metric, val, note in (("Clips generated", sum(dc["clips"] for _, dc in day_counts), ""),
                                  ("Posts published", sum(dc["posted"] for _, dc in day_counts), ""),
                                  ("Failed posts", sum(dc["failed"] for _, dc in day_counts), ""),
                                  ("Reported views (known posts)", total_views,
                                   f"{sum(dc['known'] for _, dc in day_counts)} post(s) reported views"),
                                  ("Posts without reported views", sum(dc["not_reported"] for _, dc in day_counts), "")):
            weekly_rows.append(["Weekly total", period, metric, val, note])

    # learning
    learn_rows = []
    for h in reversed(hist):
        learn_rows.append([h["created_at_text"], h["version"], h["kind"],
                           ", ".join(sorted((h["new_value"] or {}).keys())) if isinstance(h["new_value"], dict) else "",
                           (h["evidence"] or [{}])[0].get("sample", {}).get("reported_posts", h["sample_size"])
                           if isinstance(h["evidence"], list) and h["evidence"] else h["sample_size"],
                           h["sample_size"], h["outcome_source"], json.dumps(h["old_value"], default=str)[:300],
                           json.dumps(h["new_value"], default=str)[:400], h["explanation"], h["approval_status"]])
    # daily summary
    posted_today = [p for p in posts if p.get("status") == "posted" and start <= float(p.get("posted_at") or 0) < end]
    failed_today = [p for p in posts if p.get("status") == "failed" and start <= float(p.get("updated_at") or p.get("created") or 0) < end]
    unknown = [p for p in posts if p.get("error_code") == "UNKNOWN_OUTCOME" or p.get("status") == "unknown"]
    future_sched = [p for p in posts if p.get("status") == "scheduled" and float(p.get("due_at") or 0) >= end]
    waiting_posts = [p for p in posts if p.get("status") in posting.OPEN]
    source_waiting = sum(1 for j in all_jobs if j.get("status") in ("queued", "running", "live"))
    clips_waiting = sum(1 for j in all_jobs for k in (j.get("clips") or []) if k.get("status") in ("queued", "rendering", "done")
                        and not posts_by_clip.get((j["id"], k["id"])))
    remaining_sched = len([p for p in posts if p.get("status") == "scheduled"])
    drive_media = [m for m in media.values() if str(m.get("key", "")).startswith("media:") or m.get("folder_path")]
    drive_ok = sum(1 for m in drive_media if m.get("sync_status") == "verified")
    drive_failed = sum(1 for m in drive_media if m.get("sync_status") == "failed")
    drive_pending = sum(1 for m in drive_media if m.get("sync_status") in ("pending", "uploaded"))
    st = get_settings(uid)
    summary_rows = [
        ["Field", "Value"],
        ["Report date", date], ["Timezone", st.get("timezone", "local")],
        ["Generated time", _iso(now, st.get("timezone", "local"))],
        ["Newly discovered campaigns today", new_today],
        ["Rechecked/updated campaigns today", rechecked_today],
        ["Selected/eligible campaigns", eligible], ["Blocked campaigns", blocked],
        ["Campaigns needing owner input", needing],
        ["Source videos added today", sources_today], ["Clips generated today", clips_today],
        ["Clips passed QC today", clips_qc],
        ["Approvals pending", approval_counts["pending"]], ["Approvals approved", approval_counts["approved"]],
        ["Approvals rejected/expired", approval_counts["rejected"]],
        ["Successfully posted today", len(posted_today)], ["Failed posts today", len(failed_today)],
        ["Unknown upload outcomes", len(unknown)], ["Future scheduled posts", len(future_sched)],
        ["Remaining: source videos waiting", source_waiting],
        ["Remaining: clips awaiting review/queue", clips_waiting],
        ["Remaining: scheduled videos", remaining_sched],
        ["Connected accounts", acc_sum["connected"]],
        ["Owner-created accounts", acc_sum["owner_created"]],
        ["Expired account connections", acc_sum["connection_expired"]],
        ["Disconnected accounts", acc_sum["disconnected"]],
        ["Accounts created by PeakCut (unsupported)", 0],
        ["Drive verified uploads", drive_ok], ["Drive failed uploads", drive_failed],
        ["Drive pending uploads", drive_pending],
        ["Account creation note", acc_sum["note"]],
        ["Scheduled posts still waiting", len(waiting_posts)],
        ["Unknown upload outcomes (manual check)", len(unknown)],
        ["Drive sync status", f"verified={drive_ok}; pending={drive_pending}; failed={drive_failed}"],
        ["Estimated rewards (views x rate plus manual estimates)", rev_summary.get("estimated_rewards", 0)],
        ["Confirmed rewards (statement evidence)", rev_summary.get("confirmed_rewards", 0)],
        ["Paid earnings (payment evidence)", rev_summary.get("paid_earnings", 0)],
        ["Post performance: watch time reported posts", pt_watch_reported],
        ["Post performance: retention reported posts", pt_ret_reported],
        ["Post performance note", "Watch time and retention stay 'not reported/unavailable' unless the platform's official API reports them."],
        ["Operational error rows", len(err_rows)],
    ]
    daily_weekly_rows = [["Scope", "Date or period", "Metric", "Value", "Note"]]
    for row in summary_rows[1:]:
        daily_weekly_rows.append(["Daily", date, row[0], row[1], "Report date"])
    daily_weekly_rows.extend(weekly_rows)
    out = [
        ("Daily Summary", summary_rows),
        ("Campaigns", [["Campaign ID", "Name", "Link", "Discovery date", "Creator count", "Creator count source",
                        "Fetch timestamp", "Score", "Score explanation", "Rule completeness", "Rights status",
                        "Platforms", "Deadline", "Selected status", "Blocker", "Source", "Budget remaining ratio"]]
         + camp_rows),
        ("Videos and Clips", [["Campaign", "Creator/Source", "Source video", "Video ID", "Clip ID", "Timecodes",
                               "File", "Status", "QC", "Rules version", "Brand kit version", "Brand kit hash",
                               "Drive link", "Post status"]] + clip_rows),
        ("Accounts", [["Provider", "Platform", "Display label/handle", "Name", "Provider account ID", "Account ID",
                       "OAuth status", "Connection status", "Scopes summary", "Token status", "Token expiry",
                       "Last validation", "Daily cap", "Minimum gap (min)", "Campaign eligibility",
                       "Brand-kit status", "Last post", "Next post", "Blocker"]] + acct_rows),
        ("Brand Kits", [["Kit ID", "Account ID", "Account", "Platform", "Campaign", "Campaign rules version",
                         "Campaign rules hash", "Kit version", "Kit hash", "Approval status", "Approval timestamp",
                         "Stale", "Profile fields supported", "Profile fields manual", "Clipper handoff status",
                         "Clipper template", "Drive asset links", "Drive asset files", "Stale reason"]] + kit_rows),
        ("Posts and Metrics", [["Post ID", "URL", "Platform", "Account", "Campaign", "Clip", "Scheduled time",
                                "Published time", "Status", "Error", "Views/metrics", "Metrics source",
                                "Metrics timestamp", "Payout status", "Unknown outcome", "Retries",
                                "Metrics details"]] + post_rows),
        ("Learning", [["Date", "Version", "Kind", "Changed keys", "Evidence sample size", "Sample size",
                       "Outcome source", "Old value", "New value", "Explanation", "Owner approval status"]]
         + learn_rows),
        ("Campaign database", [campaign_db_header] + campaign_db_rows),
        ("Campaign rules", [["Campaign ID", "Campaign", "Field", "Label", "Value", "Status", "Required",
                              "Source", "Source quote", "Source URL", "Updated", "Rules version", "Rules hash",
                              "Rule completeness", "Rights status", "Rule state"]] + rule_rows),
        ("Connected accounts readiness", [["Account ID", "Provider", "Platform", "Handle/name", "Name",
                                            "Provider account ID", "OAuth status", "Connection status", "Scopes summary",
                                            "Token status", "Token expiry", "Last validation", "Daily cap",
                                            "Min gap (min)", "Campaign eligibility", "Brand-kit status", "Last post",
                                            "Next post", "Account blocker", "Warm-up stage", "Age (days)",
                                            "Suggested daily cap", "Suggested min gap (hours)", "Owner day limit",
                                            "Owner max posts/day", "Posted last 7 days", "Posted last 30 days",
                                            "Waiting posts", "Connection expired", "Paused", "Warm-up blockers",
                                            "Warm-up steps", "Warm-up note"]] + ready_rows),
        ("Source video records", [["Campaign ID", "Campaign", "Source URL", "Platform", "Kind", "Label", "Origin",
                                    "Source text", "Duplicate", "Duplicate job ID", "Duplicate job title",
                                    "Duplicate in campaigns", "Rights state", "Rights can use", "Rights note",
                                    "Rights reference", "Rights note detail", "Rights confirmed by",
                                    "Rights confirmed at", "Rank score", "Rank parts", "Rank why", "Link checked",
                                    "Link ok", "Link length (s)", "Recommendation", "Unknowns"]] + src_rows),
        ("Generated clips", [["Campaign ID", "Rules version", "Rules hash", "Creator/Source", "Source video",
                               "Video ID", "Clip ID", "Title", "Timecodes", "Duration (s)", "File", "Status",
                               "Made at", "Clip version", "Content hash", "Format", "Brand kit ID",
                               "Brand kit version", "Brand kit hash", "Drive link", "Post IDs", "Post status"]]
         + gen_clip_rows),
        ("Clip quality reports", [["Campaign ID", "Source video", "Video ID", "Clip ID", "Title", "Decision",
                                    "Status", "Score", "Band", "Reasons", "Fix", "Branding matched",
                                    "Branding issues", "Brand kit matched", "Brand kit issues", "Content hash",
                                    "Duplicate checked", "Is duplicate", "Duplicate matches", "Format detail",
                                    "Format checked", "Format problems", "Checks", "Text checked", "Visual checked",
                                    "Audio checked", "Compliance note", "Unknowns", "Last checked", "First seen"]]
         + qc_rows),
        ("Publishing records", [["Post ID", "Job/Clip ID", "Campaign ID", "Creator ID", "Platform", "Account ID",
                                  "Account", "Provider post ID", "Status", "Created", "Scheduled", "Published",
                                  "Uploaded", "Retries", "Error code", "Error", "Unknown outcome", "Dry run",
                                  "URL", "Artifact ID"]] + pub_records),
        ("Post performance", [["Post ID", "Job/Clip ID", "Campaign ID", "Platform", "Account ID", "Account",
                                "Published at", "Views", "Views source", "Metrics timestamp", "Likes", "Comments",
                                "Shares", "Watch time (s)", "Watch time status", "Retention (%)",
                                "Retention status", "Average view duration (s)", "Average view duration status",
                                "Stats source", "Metrics detail"]] + post_perf_rows),
        ("Earnings", [["Record ID", "State", "Campaign ID", "Campaign", "Creator ID", "Account ID", "Amount",
                       "Currency", "Views basis", "Rate per 1,000", "Basis/note", "Evidence reference",
                       "Evidence date", "Evidence amount", "Evidence currency", "Evidence file",
                       "Payment reference", "Payment date", "Payment amount", "Payment currency", "Payment file",
                       "Created at"]] + earn_sheet_rows),
        ("Operational errors", [["Time", "Type", "Status/event", "Campaign ID", "Video ID", "Clip ID", "Post ID",
                                  "Account ID", "Error code", "Message", "Reference", "Next step"]] + err_rows),
        ("Daily and weekly summaries", daily_weekly_rows),
    ]
    return [(name, [[_safe_cell(c) for c in row] for row in rows]) for name, rows in out]


def jobs_list():
    from . import jobs
    return jobs.list_jobs()


def extend_sheets(uid: str, date: str, report: dict, sheets: list, now: float = None) -> list:
    """Add the required six sheets to the existing daily workbook without removing the old sheets."""
    now = time.time() if now is None else now
    names = {str(n).lower() for n, _ in sheets}
    out = list(sheets)
    for extra_name, extra_rows in _sheets(uid, date, report, now):
        low = str(extra_name).lower()
        if low in names:
            # Replace the older Campaigns and Accounts sheets with the required richer ones; other old sheets stay.
            out = [(n, extra_rows) if str(n).lower() == low else (n, rows) for n, rows in out]
            continue
        out.append((extra_name, extra_rows))
    return out


def daily_report(uid: str = None, date: str = None, now: float = None) -> dict:
    uid = uid or ctx.uid()
    date = date or _today(now)
    now = time.time() if now is None else now
    with ctx.as_user(uid):
        base = drive.day_report(uid, date)
    sheets = extend_sheets(uid, date, base, base.get("sheets") or [], now)
    base["sheets"] = sheets
    base["sheet_names"] = [s[0] for s in sheets]
    return base


def _write_report(uid: str, context: dict, settings: dict, now: float) -> dict:
    """Write today's local Excel snapshot and store it to Drive when connected. Never blocks the run."""
    date = _today(now, settings.get("timezone", "local"))
    try:
        base = daily_report(uid, date, now)
        book = xlsx.build(base["sheets"])
        folder = config.user_dir(uid) / "reports"
        folder.mkdir(parents=True, exist_ok=True)
        snap = folder / f"PeakCut-daily-{date}.json"
        xpath = folder / f"PeakCut-daily-{date}.xlsx"
        snap.write_text(json.dumps({**base, "autonomy": context}, indent=1, default=str), encoding="utf-8")
        xpath.write_bytes(book)
        out = {"date": date, "xlsx": str(xpath), "json": str(snap), "sheets": base["sheet_names"],
               "drive": {"ok": False, "note": "Drive not connected or write closed."}}
    except Exception as e:  # noqa: BLE001
        return {"date": date, "error": str(e)[:200], "drive": {"ok": False}}
    try:
        with ctx.as_user(uid):
            conn = drive._conn(uid)
        if conn and not safety.test_mode() and not safety.dry_run_mode():
            folder_path = str((settings.get("drive_folders") or {}).get("reports") or "Reports")
            got = drive.store_media(uid, "report", xpath.name, data=book,
                                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                    key=f"media:report:{date}:{xpath.name}", date=date, folder_path=folder_path)
            gotj = drive.store_media(uid, "report", snap.name, data=snap.read_bytes(), mime="application/json",
                                     key=f"media:report:{date}:{snap.name}", date=date, folder_path=folder_path)
            out["drive"] = {"ok": bool(got.get("ok") and gotj.get("ok")),
                            "xlsx_sync": got.get("sync_status"), "json_sync": gotj.get("sync_status"),
                            "xlsx_link": drive.verified_link(uid, f"media:report:{date}:{xpath.name}"),
                            "errors": [x for x in (got.get("error"), gotj.get("error")) if x]}
        else:
            out["drive"]["note"] = "Drive sync skipped (not connected, test mode or dry_run)."
    except Exception as e:  # noqa: BLE001
        out["drive"] = {"ok": False, "note": "Drive upload failed: " + str(e)[:160]}
    return out
