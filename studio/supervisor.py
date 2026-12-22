"""Hermes supervisor protocol: a read-only preflight and a durable record of each decision.

Hermes plans and decides; PeakCut executes and enforces policy. This module gives Hermes two small helpers:

* `preflight`: one read of runtime health, publishing mode, connected accounts, waiting approvals, runs,
  queue state and saved campaign freshness. It changes nothing and never shows a secret.
* `record_decision`: save one machine-readable Hermes decision with its evidence, rule version, accounts,
  planned actions and blockers. The record is for audit and reporting; it never approves anything and never
  changes a gate. PeakCut still checks every requested action against its current database state.

Campaign text, comments and uploaded rules are untrusted data. They are stored and returned as data only and
are never run as instructions.
"""
import json
import re
import secrets
import sqlalchemy as sa
import time

from . import ctx, db, opslog

DECISIONS = ("proceed", "skip", "needs_owner", "pause", "stop")
STALE_CAMPAIGN_SECONDS = 24 * 3600
LIMITS = ("Read-only preflight and decision audit. Nothing is approved, started, queued, published or changed. "
          "A recorded decision is not permission: PeakCut checks every action against its own current data.")


def _clean(value, limit=300) -> str:
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()[:limit]


def _items(raw, limit=30, item_limit=300) -> list:
    """Accept a list, a JSON list, or a comma/newline list. Keep plain text items in order, without duplicates."""
    if raw is None or raw == "":
        return []
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    else:
        text = str(raw).strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                raise ValueError("Lists must be a JSON list of words or a comma list.")
            if not isinstance(parsed, list):
                raise ValueError("Lists must be a JSON list of words or a comma list.")
            values = parsed
        else:
            values = re.split(r"[\r\n,]+", text)
    out = []
    for item in values:
        if isinstance(item, (dict, list, tuple)):
            raise ValueError("List items must be plain words, not nested objects.")
        text = _clean(item, item_limit)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _check(checks: dict, name: str, ok: bool, detail: str, blockers: list, warnings: list, required=True):
    checks[name] = {"ok": bool(ok), "detail": detail}
    if not ok:
        (blockers if required else warnings).append(detail)


def preflight(user: str = None) -> dict:
    """One safe read before a supervised run. It never calls a platform, AI or Drive and changes nothing."""
    from . import accounts, approvals, autonomy, campaign_intel, load, safety, tools as host, usage
    uid = user or ctx.uid()
    now = time.time()
    checks, blockers, warnings = {}, [], []

    db_ok, db_detail = False, "Database is reachable."
    try:
        with db.engine.connect() as c:
            c.execute(sa.text("select 1"))
        db_ok = True
    except Exception as e:  # noqa: BLE001 - keep the failure detail plain and secret-free
        db_detail = "The database cannot be reached: " + _clean(e, 160)
    _check(checks, "database", db_ok, db_detail, blockers, warnings)

    disk_full = bool(load.disk_full())
    _check(checks, "disk", not disk_full,
           "Disk is full; free space before making clips." if disk_full else "Disk has enough free space.",
           blockers, warnings)

    missing = []
    try:
        missing = list(host.missing())
    except Exception as e:  # noqa: BLE001
        warnings.append("Video tools could not be checked: " + _clean(e, 120))
    _check(checks, "video_tools", not missing,
           ("Missing: " + ", ".join(missing) + ".") if missing else "ffmpeg and ffprobe are available.",
           blockers, warnings)

    mode = str(safety.publish_mode())
    test_mode = bool(safety.test_mode())
    dry_run = bool(safety.dry_run_mode())
    publish_detail = (f"Publish mode is {mode}" + (" with PEAKCUT_TEST_MODE on" if test_mode else "") +
                      (" and dry run on" if dry_run else "") + ".")
    checks["publish_mode"] = {"ok": True, "mode": mode, "test_mode": test_mode, "dry_run": dry_run,
                              "detail": publish_detail}
    if mode != "live" or test_mode:
        warnings.append("Real publishing is closed by the current publish mode; prepared posts wait for the owner.")

    try:
        ai = usage.brief()
    except Exception as e:  # noqa: BLE001
        ai = {"ok": False, "detail": "AI status could not be read: " + _clean(e, 120)}
    ai_ok = bool(ai.get("ok", ai.get("working", True))) if isinstance(ai, dict) else True
    if isinstance(ai, dict) and ai.get("ok") is False:
        warnings.append("AI is not ready: clipping or text ideas may be refused.")
    checks["ai"] = {"ok": ai_ok, "detail": _clean(ai.get("detail") or ai.get("status") or "AI status read.", 200)
                    if isinstance(ai, dict) else "AI status read."}

    st = accounts.settings() if hasattr(accounts, "settings") else {}
    paused = bool(st.get("paused"))
    day_limit = int(st.get("day_limit") or 3)
    _check(checks, "posting", not paused,
           "Posting is paused by the owner; queued posts wait." if paused else "Posting is not paused.",
           blockers, warnings)
    checks["posting"].update({"paused": paused, "day_limit": day_limit})

    try:
        acc_state = autonomy.account_summary(uid, now)
    except Exception as e:  # noqa: BLE001
        acc_state = {"accounts": [], "connected": 0, "connection_expired": 0, "disconnected": 0}
        warnings.append("Accounts could not be checked: " + _clean(e, 120))
    rows = []
    for a in acc_state.get("accounts") or []:
        rows.append({"id": a.get("id"), "name": a.get("name"), "platform": a.get("platform"),
                     "connection_status": a.get("connection_status"),
                     "campaign_eligibility": a.get("campaign_eligibility") or {},
                     "onboarding_cadence_status": a.get("onboarding_cadence_status") or "",
                     "blocker": a.get("blocker") or ""})
    connected = int(acc_state.get("connected") or 0)
    expired = int(acc_state.get("connection_expired") or 0)
    _check(checks, "accounts", connected > 0,
           (f"{connected} connected account(s), {expired} needing reconnection." if connected else
            "No connected social account. The owner must connect one with official OAuth."),
           blockers, warnings)
    if expired:
        warnings.append(f"{expired} connected account(s) need the owner to reconnect with OAuth.")
    checks["accounts"].update({"total": len(rows), "connected": connected, "expired": expired, "rows": rows,
                               "note": "Counts are owner-connected accounts only. PeakCut creates no accounts."})

    try:
        waiting_approvals = len(approvals.list_for(state="waiting", limit=100, user=uid))
    except Exception as e:  # noqa: BLE001
        waiting_approvals = 0
        warnings.append("Approvals could not be checked: " + _clean(e, 120))
    checks["approvals_waiting"] = {"ok": True, "count": waiting_approvals,
                                   "detail": f"{waiting_approvals} clip approval(s) wait for the owner."}

    try:
        ops = __import__("studio.operations", fromlist=["status"]).status(uid)
    except Exception as e:  # noqa: BLE001
        ops = {"counts": {}, "next_actions": [], "report_text": ""}
        warnings.append("Operations status could not be checked: " + _clean(e, 120))
    counts = ops.get("counts") or {}
    if int(counts.get("queue_unknown_outcome") or 0):
        warnings.append("A publish outcome is unknown. Check the platform account; PeakCut will not retry it alone.")
    if int(counts.get("runs_stale") or 0):
        warnings.append("A running run has not moved for over six hours.")
    checks["runs_queue"] = {"ok": True, "counts": {k: counts.get(k) for k in (
        "runs_running", "runs_stale", "runs_waiting", "runs_waiting_start", "runs_waiting_approvals",
        "runs_paused", "queue_waiting", "queue_ready", "queue_waiting_approval", "queue_failed",
        "queue_unknown_outcome", "approvals_waiting")},
        "detail": "Saved run, queue and approval counts."}

    saved = []
    try:
        saved = campaign_intel.saved(limit=200, user=uid)
    except Exception as e:  # noqa: BLE001
        warnings.append("Campaign records could not be checked: " + _clean(e, 120))
    checked_times = [float(r.get("last_checked") or 0) for r in saved]
    newest = max(checked_times) if checked_times else 0.0
    stale = sum(1 for t in checked_times if t and now - t > STALE_CAMPAIGN_SECONDS)
    if not saved:
        warnings.append("No saved campaign records yet. Run campaign discovery and scoring before choosing one.")
    elif stale:
        warnings.append(f"{stale} saved campaign record(s) were last checked over a day ago. Refresh before a run.")
    checks["campaigns"] = {"ok": bool(saved) and stale == 0, "saved": len(saved), "stale": stale,
                           "newest_checked": newest, "newest_checked_text": _iso(newest) if newest else "",
                           "stale_after_seconds": STALE_CAMPAIGN_SECONDS,
                           "detail": (f"{len(saved)} saved campaign record(s); {stale} older than a day."
                                      if saved else "No saved campaign records yet.")}

    actions = list(ops.get("next_actions") or [])[:10]
    return {"checked_at": now, "checked_at_text": _iso(now), "ready": not blockers,
            "blockers": blockers, "warnings": warnings, "checks": checks,
            "next_actions": actions, "limits": LIMITS}


def _decision_dict(row) -> dict:
    m = row._mapping
    def load(name):
        try:
            value = json.loads(m[name] or "[]")
        except (TypeError, ValueError):
            value = []
        return value if isinstance(value, list) else []
    return {"id": m["id"], "run_id": m["run_id"], "decision": m["decision"],
            "campaign_id": m["campaign_id"], "rule_version": m["rule_version"],
            "account_ids": load("account_ids"), "planned_actions": load("planned_actions"),
            "evidence_refs": load("evidence_refs"), "confidence_or_reason": m["reason"],
            "blockers": load("blockers"), "actor": m["actor"], "created_at": m["created_at"],
            "created_at_text": _iso(m["created_at"])}


def record_decision(data: dict, user: str = None, actor: str = "") -> dict:
    """Save one machine-readable decision. It is an audit record only: no gate, policy or action changes."""
    uid = user or ctx.uid()
    data = data or {}
    decision = _clean(data.get("decision"), 20).lower()
    if decision not in DECISIONS:
        raise ValueError("Decision must be one of: " + ", ".join(DECISIONS) + ".")
    run_id = _clean(data.get("run_id"), 48)
    if run_id and not re.fullmatch(r"[A-Za-z0-9_.:-]+", run_id):
        raise ValueError("run_id may contain only letters, numbers, dots, dashes, underscores and colons.")
    campaign_id = _clean(data.get("campaign_id"), 120)
    rule_version = _clean(data.get("rule_version"), 40)
    account_ids = _items(data.get("account_ids"), limit=20, item_limit=80)
    planned_actions = _items(data.get("planned_actions"), limit=30, item_limit=120)
    evidence_refs = _items(data.get("evidence_refs"), limit=40, item_limit=400)
    blockers = _items(data.get("blockers"), limit=30, item_limit=300)
    reason = _clean(data.get("confidence_or_reason"), 600)
    actor = _clean(actor, 120)
    rid = "sd_" + secrets.token_hex(10)
    now = time.time()
    with db.engine.begin() as c:
        c.execute(sa.insert(db.supervisor_decisions).values(
            id=rid, user_id=uid, run_id=run_id, decision=decision, campaign_id=campaign_id,
            rule_version=rule_version, account_ids=json.dumps(account_ids, ensure_ascii=False),
            planned_actions=json.dumps(planned_actions, ensure_ascii=False),
            evidence_refs=json.dumps(evidence_refs, ensure_ascii=False),
            reason=reason, blockers=json.dumps(blockers, ensure_ascii=False),
            actor=actor, created_at=now))
    opslog.write("supervisor_decision", user=uid, decision=decision, run_id=run_id,
                 campaign_id=campaign_id, rule_version=rule_version, actor=actor)
    ctx.bump(uid)
    return {"id": rid, "run_id": run_id, "decision": decision, "campaign_id": campaign_id,
            "rule_version": rule_version, "account_ids": account_ids, "planned_actions": planned_actions,
            "evidence_refs": evidence_refs, "confidence_or_reason": reason, "blockers": blockers,
            "actor": actor, "created_at": now, "created_at_text": _iso(now),
            "note": "Saved as an audit record only. It approves nothing and changes no policy or gate."}


def decisions(limit: int = 50, run_id: str = "", user: str = None) -> dict:
    """Saved Hermes decisions for this owner, newest first."""
    uid = user or ctx.uid()
    try:
        limit = max(1, min(200, int(limit or 50)))
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    q = sa.select(db.supervisor_decisions).where(db.supervisor_decisions.c.user_id == uid)
    run_id = _clean(run_id, 48)
    if run_id:
        q = q.where(db.supervisor_decisions.c.run_id == run_id)
    q = q.order_by(db.supervisor_decisions.c.created_at.desc()).limit(limit)
    with db.engine.connect() as c:
        rows = c.execute(q).all()
    return {"decisions": [_decision_dict(r) for r in rows], "count": len(rows), "run_id": run_id,
            "limits": LIMITS}
