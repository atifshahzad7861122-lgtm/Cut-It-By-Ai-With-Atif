"""Readiness checklist for the owner: branding profile completeness, OAuth health, scopes, limits and warnings.

This module only reads saved local records: branding profiles, connected account metadata, local owner limits and
the warm-up plan. It makes no network calls, changes no account or profile, and never sends or publishes anything.
Official platform warnings, strikes and restrictions are not checked here: no official warning endpoint is
verified in PeakCut, so that item always says `not_verified` instead of guessing.
"""
import time

from . import accounts, branding, ctx, warmup

NOTE = ("This is a local readiness check built from saved profiles, account metadata, owner limits and the warm-up "
        "plan. It does not contact any platform, verify a profile, or change anything.")
LIMITS = ("Reads saved local data only. No network calls, no profile writes, no publishing. Official platform "
          "warnings are not checked and stay marked not verified.")
WARNINGS_NOTE = ("PeakCut has no verified official platform warning, strike or restriction check. This item stays "
                 "not verified (not_verified); check each platform's own dashboard for warnings.")
PLATFORM_SCOPES = {
    "youtube": sorted(set(accounts.YT_SCOPES.split())),
    "instagram": sorted({x.strip() for x in accounts.IG_SCOPES.split(",") if x.strip()}),
    "tiktok": sorted({x.strip() for x in accounts.TT_SCOPES.split(",") if x.strip()}),
}


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _profile_summary(p: dict) -> dict:
    comp = p.get("completeness") or {}
    return {"id": p.get("id"), "scope": p.get("scope"), "key": p.get("key"), "label": p.get("label"),
            "saved": bool(p.get("saved")), "ready": bool(p.get("ready")), "missing": p.get("missing") or [],
            "optional_missing": p.get("optional_missing") or [], "completeness": comp,
            "provenance": p.get("provenance") or {}, "stale": bool(p.get("stale")),
            "stale_reason": p.get("stale_reason") or "", "rules_status": p.get("rules_status") or ""}


def _item(key: str, label: str, status: str, detail: str, action: str = "", **extra) -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "action": action, **extra}


def _scope_info(acc: dict, raw: dict) -> dict:
    platform = str(acc.get("platform") or "").lower()
    required = PLATFORM_SCOPES.get(platform, [])
    granted = sorted({str(x).strip() for x in accounts.granted_scopes(raw) if str(x).strip()})
    reported = bool(granted)
    missing = [s for s in required if s not in granted] if reported else list(required)
    out = {"platform": platform, "required": required, "granted": granted, "reported": reported,
           "missing": missing, "status": "not_verified" if not reported else ("missing" if missing else "ok"),
           "profile_edit": {"status": "manual_only", "ready": False, "required_scopes": [],
                            "note": "PeakCut has no verified profile edit for this platform; profile fields are manual."}}
    if platform == "youtube":
        update = list(accounts.YT_UPDATE_SCOPES)
        have_update = [s for s in update if s in granted]
        out["profile_edit"].update(required_scopes=update)
        if not reported:
            out["profile_edit"].update(status="not_verified",
                                       note="Saved scopes are not reported, so profile-edit permission was not checked.")
        elif have_update:
            out["profile_edit"].update(status="owner_approval_required", ready=True,
                                       note="Bio can be previewed and changed only after owner approval with the "
                                            "profile-edit scope. Display name, handle and picture stay manual.")
        else:
            out["profile_edit"].update(
                status="manual_only",
                reauth_steps=accounts.youtube_profile_reauth_steps(),
                note="The normal YouTube sign-in has no profile-edit scope. Bio and banner stay manual unless the "
                     "owner explicitly reconnects with the profile-edit permission.")
    return out


def _oauth_health(acc: dict) -> dict:
    conn = str(acc.get("connection_status") or acc.get("oauth_status") or "unknown")
    token = str(acc.get("token_status") or "unknown")
    refresh = bool(acc.get("refresh_available"))
    last_error = str(acc.get("last_error") or "")
    needs_reconnect = conn in ("needs_reconnect", "connection_expired") or token in ("needs_reconnect", "needs_reauth")
    if needs_reconnect or conn != "connected":
        status = "blocked"
        detail = f"Connection is {conn}; sign in again to reconnect."
    elif token in ("active", "refreshable", "renewable"):
        status = "ok"
        detail = f"Connected. Token status is {token}."
    elif token == "expired" and refresh:
        status = "warning"
        detail = "The saved access token has expired but a refresh token is saved; PeakCut refreshes it on next use."
    elif token == "expired":
        status = "blocked"
        detail = "The saved sign-in has expired and no refresh token is saved. Reconnect the account."
    else:
        status = "warning"
        detail = f"Token status is {token}."
    if last_error and status == "ok":
        status = "warning"
        detail = detail + " Last saved error: " + last_error[:160]
    elif last_error and status == "blocked":
        detail = detail + " Last saved error: " + last_error[:160]
    return {"status": status, "healthy": status == "ok", "connection_status": conn, "token_status": token,
            "refresh_available": refresh, "last_validated_text": acc.get("last_validated_text") or "",
            "expires_at_text": acc.get("expires_at_text") or "", "last_error": last_error, "detail": detail}


def check(account: str = "", campaign_key: str = "", user: str = None) -> dict:
    """Build the read-only readiness checklist for every connected account (or one account)."""
    uid = user or ctx.uid()
    now = time.time()
    account = str(account or "").strip()
    campaign_key = str(campaign_key or "").strip()
    with ctx.as_user(uid):
        accs = accounts.list_accounts()
        try:
            raw_all = accounts._all()
        except Exception:  # noqa: BLE001 - saved raw copy is extra detail
            raw_all = []
        profiles = branding.all_profiles()
        campaign_profile = branding.profile_view("campaign", campaign_key) if campaign_key else None
        warm = warmup.plan(user=uid)
    if account:
        accs = [a for a in accs if a.get("id") == account]
        if not accs:
            raise LookupError(account)
    raw_by_id = {a.get("id"): a for a in raw_all if isinstance(a, dict)}
    warm_by_id = {r.get("account"): r for r in (warm.get("accounts") or [])}
    prof_by_id = {p.get("id"): p for p in profiles if isinstance(p, dict)}
    default_prof = prof_by_id.get("default")

    rows = []
    for acc in accs:
        aid = acc.get("id") or ""
        name = acc.get("name") or aid
        platform = str(acc.get("platform") or "").lower()
        raw = raw_by_id.get(aid, {})
        w = warm_by_id.get(aid, {})
        oauth = _oauth_health(acc)
        scopes = _scope_info(acc, raw)
        chosen = prof_by_id.get("account:" + aid) or campaign_profile or default_prof
        if chosen is None:
            prof = {"saved": False, "ready": False, "missing": list(branding.REQUIRED), "completeness":
                    {"required_present": 0, "required_total": len(branding.REQUIRED), "percent": 0, "complete": False,
                     "optional_present": [], "optional_missing": list(branding.OPTIONAL)},
                    "provenance": {}, "stale": False, "stale_reason": "", "rules_status": "not_recorded",
                    "label": "", "scope": "", "key": "", "source": "no saved profile"}
            chosen_source = "no saved profile"
        else:
            prof = _profile_summary(chosen)
            chosen_source = (chosen.get("scope") or "") + ":" + (chosen.get("key") or "") \
                if chosen.get("scope") != "default" else "default"
        limits = {"owner_day_limit": w.get("owner_day_limit"), "owner_max_posts_per_day": w.get("owner_max_posts_per_day"),
                  "suggested_daily_cap": w.get("suggested_daily_cap"),
                  "suggested_min_gap_hours": w.get("suggested_min_gap_hours"),
                  "account_limits": acc.get("limits") or {}}
        blockers = list(w.get("blockers") or [])
        local_warnings = [x for x in [acc.get("last_error")] if x]
        if w.get("paused"):
            local_warnings.append("Posting is paused by the owner.")
        platform_warnings = {"status": "not_verified", "supported": False, "items": [], "note": WARNINGS_NOTE}

        items = []
        if not prof.get("saved"):
            items.append(_item("profile_completeness", "Branding profile", "missing",
                               "No saved branding profile applies to this account.",
                               "Save a branding profile with display name, handle, bio, colours, style and hashtags."))
        elif not prof.get("ready"):
            items.append(_item("profile_completeness", "Branding profile", "missing",
                               "Missing required profile fields: " + ", ".join(prof.get("missing") or []) + ".",
                               "Add the missing fields to the branding profile.", profile=prof))
        elif prof.get("stale"):
            items.append(_item("profile_completeness", "Branding profile", "warning",
                               prof.get("stale_reason") or "Campaign rules changed after this profile was saved.",
                               "Review the profile and save it again against the current campaign rules.", profile=prof))
        else:
            opt = prof.get("optional_missing") or []
            detail = "Profile is complete for required fields."
            if opt:
                detail += " Optional fields not saved: " + ", ".join(opt) + "."
            items.append(_item("profile_completeness", "Branding profile", "ok", detail,
                               "Add niche, audience or brand voice if you want them in the kit." if opt else "",
                               profile=prof))
        items.append(_item("oauth_health", "OAuth health", oauth["status"], oauth["detail"],
                           "Reconnect the account with OAuth." if oauth["status"] != "ok" else "", oauth=oauth))
        if scopes["status"] == "ok":
            scope_detail = "All normally required scopes are granted."
        elif scopes["status"] == "missing":
            scope_detail = "Missing required scopes: " + ", ".join(scopes["missing"]) + "."
        else:
            scope_detail = "Saved sign-in scopes are not reported, so scope coverage was not verified."
        pe = scopes["profile_edit"]
        if pe["status"] == "manual_only":
            scope_detail += " " + pe["note"]
        items.append(_item("scopes", "Scopes", scopes["status"], scope_detail,
                           "Reconnect with the account's normal permissions." if scopes["status"] == "missing" else "",
                           scopes=scopes))
        limits_detail = (f"Suggested {limits['suggested_daily_cap']} post(s) a day, at least "
                         f"{limits['suggested_min_gap_hours']} hour(s) apart. Owner limits: "
                         f"{limits['owner_max_posts_per_day']} post(s) a day, day limit "
                         f"{limits['owner_day_limit']}.")
        limits_status = "warning" if w.get("paused") else "ok"
        items.append(_item("limits", "Posting limits", limits_status, limits_detail,
                           "Resume posting in Settings." if w.get("paused") else "", limits=limits))
        warning_detail = WARNINGS_NOTE
        if local_warnings:
            warning_detail += " Local notices: " + "; ".join(str(x)[:160] for x in local_warnings)
        items.append(_item("warnings", "Platform warnings", "warning" if local_warnings else "not_verified",
                           warning_detail, "Check the platform dashboard for warnings or restrictions.",
                           warnings={**platform_warnings, "local_notices": local_warnings}))
        wstatus = "blocked" if blockers else "ok"
        items.append(_item("warmup", "Warm-up plan", wstatus,
                           f"Stage: {w.get('stage', 'unknown')}." + (" " + "; ".join(blockers) if blockers else ""),
                           "Fix the warm-up blockers first." if blockers else "", warmup=w))

        statuses = {x["status"] for x in items}
        if "blocked" in statuses:
            overall = "blocked"
        elif "missing" in statuses or "warning" in statuses:
            overall = "needs_attention"
        else:
            overall = "ready"
        rows.append({"account": aid, "name": name, "platform": platform,
                     "platform_name": accounts.PLATFORM_NAMES.get(platform, platform),
                     "status": overall, "profile": prof, "profile_source": chosen_source,
                     "profile_completeness": prof.get("completeness"),
                     "oauth_health": oauth, "scopes": scopes, "limits": limits,
                     "platform_warnings": platform_warnings, "warmup": w,
                     "blockers": blockers, "warnings": local_warnings,
                     "checklist": items})

    prof_summaries = [_profile_summary(p) for p in profiles]
    stale_profiles = [p["id"] for p in prof_summaries if p.get("stale")]
    summary = {"accounts": len(rows), "ready": sum(1 for r in rows if r["status"] == "ready"),
               "needs_attention": sum(1 for r in rows if r["status"] == "needs_attention"),
               "blocked": sum(1 for r in rows if r["status"] == "blocked"),
               "profiles": len(prof_summaries),
               "profiles_complete": sum(1 for p in prof_summaries if p.get("ready")),
               "profiles_stale": len(stale_profiles)}
    return {"checked_at": now, "checked_at_text": _iso(now), "campaign_key": campaign_key if campaign_profile else "",
            "accounts": rows,
            "branding": {"profiles": prof_summaries, "stale_profiles": stale_profiles,
                         "campaign_profile": _profile_summary(campaign_profile) if campaign_profile else None},
            "summary": summary, "note": NOTE, "limits": LIMITS}
