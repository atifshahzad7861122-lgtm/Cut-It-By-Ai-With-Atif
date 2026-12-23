"""Autonomous operations supervisor: what needs the owner now, and the best next campaign to prepare.

This module only reads local saved data and writes a local patrol report. It never opens links, verifies reuse
rights, starts a video or run, approves a clip, changes a policy or publishes. The existing owner start gate,
approval rules, policy limits and fail-closed publishing stay in force.
"""
import json
import threading
import time
from pathlib import Path

from . import config, ctx, opslog

_lock = threading.RLock()
STALE_RUN_SECONDS = 6 * 3600
ALERT_REPEAT_SECONDS = 24 * 3600
ALERT_KINDS = ("publish_unknown", "approvals", "run_start", "queue_blocked", "connect_account",
               "account_expired", "run_stale")


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _file() -> Path:
    return config.user_dir(ctx.uid()) / "operations.json"


def _read_saved() -> dict:
    f = _file()
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_saved(data: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    tmp.replace(f)
    ctx.bump()


def _action(priority: str, kind: str, title: str, why: str, where: str) -> dict:
    return {"priority": priority, "kind": kind, "title": title, "why": why, "where": where}


def _saved_campaigns(user: str, limit: int = 20) -> list:
    from . import campaign_intel
    out = []
    for row in campaign_intel.saved(limit=limit, user=user):
        rec = row.get("record") if isinstance(row.get("record"), dict) else {}
        if row.get("score") is None or rec.get("excluded"):
            continue
        out.append({"key": row["key"], "title": row.get("title") or rec.get("title") or row["key"],
                    "score": row.get("score"), "band": rec.get("band") or "",
                    "postable": (rec.get("eligibility") or {}).get("postable") or [],
                    "source": row.get("source") or "", "url": rec.get("url") or ""})
    return out


def status(user: str = None) -> dict:
    """One operations read: waiting gates, queue blockers, revenue alerts, learning and next actions."""
    from . import agentloop, approvals, autonomy, learning, publish_intel, revenue
    uid = user or ctx.uid()
    now = time.time()
    with ctx.as_user(uid):
        runs = agentloop.list_runs(limit=20, user=uid)
        waiting_aps = approvals.list_for(state="waiting", limit=100, user=uid)
        health = publish_intel.account_health(uid)
        queue = publish_intel.queue_report(user=uid, limit=50)
        rev = revenue.summary(uid)
        learn = learning.summary(user=uid)
        try:
            acc_states = autonomy.account_states(uid, now)
        except Exception:  # noqa: BLE001 - account states are extra detail for the report
            acc_states = []
        saved_report = _read_saved()
    active = [r for r in runs if r.get("state") == "running"]
    waiting_runs = [r for r in runs if r.get("state") == "waiting"]
    paused_runs = [r for r in runs if r.get("state") == "paused"]
    start_gate = [r for r in waiting_runs if r.get("gate") == "start"]
    approval_gate = [r for r in waiting_runs if r.get("gate") == "approvals"]
    stale_runs = [r for r in active if now - float(r.get("updated_at") or 0) > STALE_RUN_SECONDS]
    expired_accounts = [a for a in acc_states if a.get("connection_status") == "connection_expired"]
    counts = {"accounts": len(health["accounts"]), "accounts_expired": len(expired_accounts),
              "runs_running": len(active), "runs_stale": len(stale_runs),
              "runs_waiting": len(waiting_runs), "runs_waiting_start": len(start_gate),
              "runs_waiting_approvals": len(approval_gate), "runs_paused": len(paused_runs),
              "approvals_waiting": len(waiting_aps), "queue_waiting": queue["summary"]["waiting"],
              "queue_ready": queue["summary"]["ready"],
              "queue_waiting_approval": queue["summary"]["waiting_approval"],
              "queue_failed": queue["summary"]["failed"],
              "queue_unknown_outcome": queue["summary"]["unknown_outcome"],
              "estimated_rewards": rev.get("estimated_rewards", 0.0),
              "confirmed_rewards": rev.get("confirmed_rewards", 0.0),
              "paid_earnings": rev.get("paid_earnings", 0.0)}
    actions = []
    if counts["queue_unknown_outcome"]:
        actions.append(_action("high", "publish_unknown", "Check the account for an unknown publish outcome",
                               "A publish attempt timed out or was interrupted. PeakCut will not send it again "
                               "automatically. Check the platform account before deciding.",
                               "Agents > Publishing"))
    if counts["approvals_waiting"]:
        actions.append(_action("high", "approvals", f"Answer {counts['approvals_waiting']} waiting approval(s)",
                               "A clip cannot be queued until you approve it, as it is now, for the account.",
                               "Agents > Approvals"))
    if counts["runs_waiting_start"]:
        actions.append(_action("high", "run_start", f"Approve the start of {counts['runs_waiting_start']} run(s)",
                               "Every video in an in-app run waits for your start approval. No policy can skip it.",
                               "Agents > Automation"))
    if counts["queue_waiting_approval"]:
        first = next((r for r in queue["rows"] if r.get("status") in ("scheduled", "posting")
                      and not r.get("can_publish")), {})
        actions.append(_action("high", "queue_blocked",
                               f"{counts['queue_waiting_approval']} queued post(s) are blocked",
                               first.get("reason") or "A queued post has no valid approval for its account yet.",
                               "Agents > Approvals"))
    if counts["accounts"] == 0:
        actions.append(_action("high", "connect_account", "Connect a social account",
                               "No social account is connected, so nothing can be queued or posted.",
                               "Settings > Connected accounts"))
    if counts["accounts_expired"]:
        first = expired_accounts[0]
        actions.append(_action("high", "account_expired",
                               f"Reconnect {counts['accounts_expired']} expired account(s)",
                               f"{first.get('name') or first.get('id')} needs a new sign-in before it can post again.",
                               "Settings > Connected accounts"))
    if counts["runs_stale"]:
        first = stale_runs[0]
        actions.append(_action("high", "run_stale", f"Check {counts['runs_stale']} stale run(s)",
                               f"Run {first.get('id')} is marked running but has not moved for over "
                               f"{STALE_RUN_SECONDS // 3600} hours. Pause, resume or stop it.",
                               "Agents > Automation"))
    if health.get("paused"):
        actions.append(_action("medium", "posting_paused", "Posting is paused",
                               "The queue will not upload scheduled posts while posting is paused.",
                               "Settings > Posting"))
    if counts["queue_failed"]:
        first = next((r for r in queue["rows"] if r.get("status") == "failed"), {})
        actions.append(_action("medium", "post_failed", f"Review {counts['queue_failed']} failed post(s)",
                               first.get("error") or "Open Publishing to read why each post failed.",
                               "Agents > Publishing"))
    if counts["runs_paused"]:
        actions.append(_action("medium", "runs_paused", f"Resume or stop {counts['runs_paused']} paused run(s)",
                               "A paused run keeps its saved place and does not move until you resume it.",
                               "Agents > Automation"))
    if counts["approvals_waiting"] == 0 and counts["queue_waiting_approval"] == 0 and counts["runs_waiting"] == 0:
        camps = _saved_campaigns(uid, limit=5)
        if camps and active == [] and paused_runs == []:
            top = camps[0]
            actions.append(_action("low", "prepare_run",
                                   f"Prepare a run for {top['title']}",
                                   f"Saved campaign score {top['score']}. Confirm the campaign rules and choose a "
                                   "source you may reuse before starting a run.",
                                   "Agents > Campaigns"))
    if rev.get("confirmed_rewards", 0) > 0:
        actions.append(_action("medium", "payment_evidence",
                               "Record payment evidence for confirmed rewards",
                               f"{rev.get('currency', 'USD')} {rev.get('confirmed_rewards'):,.2f} is confirmed but "
                               "not marked paid yet.", "Agents > Monitor"))
    if rev.get("unattributed_views", 0) > 0:
        actions.append(_action("low", "unattributed_views", "Link posts to campaigns",
                               f"{rev.get('unattributed_views'):,} reported views are not linked to a campaign, "
                               "so they are left out of estimated rewards.", "Agents > Campaigns"))
    if not learn.get("saved"):
        actions.append(_action("low", "learning", "Refresh performance learning",
                               "No saved learning profile exists yet. It compares only posts with reported views.",
                               "Agents > Publishing"))
    order = {"high": 0, "medium": 1, "low": 2}
    actions.sort(key=lambda a: order.get(a["priority"], 3))
    runs_brief = [{k: r.get(k) for k in ("id", "goal", "state", "stage", "stage_title", "account",
                                         "account_name", "job_id", "reason", "gate", "updated_at")}
                  for r in runs[:6]]
    aps_brief = [{k: a.get(k) for k in ("id", "job_id", "clip_id", "title", "accounts", "state", "asked_by",
                                        "created_at")} for a in waiting_aps[:10]]
    return {"checked_at": time.time(), "counts": counts, "next_actions": actions[:12],
            "runs": runs_brief, "approvals_waiting": aps_brief, "accounts": health["accounts"],
            "queue": queue["summary"], "revenue": {"estimated_rewards": rev.get("estimated_rewards", 0.0),
                                                   "confirmed_rewards": rev.get("confirmed_rewards", 0.0),
                                                   "paid_earnings": rev.get("paid_earnings", 0.0),
                                                   "currency": rev.get("currency", "USD"),
                                                   "warnings": rev.get("warnings") or []},
            "learning": {"saved": bool(learn.get("saved")), "suggestions": learn.get("suggestions") or [],
                         "generated_at": learn.get("generated_at")},
            "last_patrol": saved_report.get("last_patrol") or 0,
            "last_patrol_text": saved_report.get("last_patrol_text") or "",
            "last_alert_at": saved_report.get("last_alert_at") or 0,
            "last_alert_text": saved_report.get("last_alert_text") or "",
            "last_report_at": saved_report.get("last_report_at") or 0,
            "last_report_sent_text": saved_report.get("last_report_to") or "",
            "basis": "Reads local saved runs, approvals, queue, accounts, revenue records and learning data. It "
                     "changes nothing and sends nothing."}


def plan(account: str = "", limit: int = 5, user: str = None) -> dict:
    """Per connected account: saved campaigns that fit its platform, source candidates, and safe next steps."""
    from . import accounts, agentloop, autonomy, source_discovery
    uid = user or ctx.uid()
    try:
        learn_pol = autonomy.learning_policy(uid)
    except Exception:  # noqa: BLE001 - a missing policy never blocks the plan
        learn_pol = {"version": 0, "applied": False, "values": {}}
    account = str(account or "").strip()
    try:
        limit = max(1, min(10, int(limit or 5)))
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.") from None
    with ctx.as_user(uid):
        accs = accounts.list_accounts()
        if account:
            chosen = [a for a in accs if a["id"] == account]
            if not chosen:
                raise LookupError(account)
        else:
            chosen = accs
        camps = _saved_campaigns(uid, limit=25)
        rows = []
        for a in chosen:
            platform_name = accounts.PLATFORM_NAMES.get(a["platform"], a["platform"])
            pol = agentloop.get_policy(a["id"], uid)
            fits = [c for c in camps
                    if not c["postable"] or platform_name in c["postable"]]
            picks = []
            for c in fits[:limit]:
                sources = []
                if c.get("key"):
                    try:
                        found = source_discovery.discover(campaign_key=c["key"], limit=2, campaigns_limit=1,
                                                          now=time.time())
                        sources = [{"url": x.get("url"), "label": x.get("label") or "",
                                    "origin": x.get("origin") or "", "can_use": False,
                                    "rights": (x.get("rights") or {}).get("plain") or "",
                                    "duplicate": bool((x.get("duplicate") or {}).get("is_duplicate")),
                                    "job_id": (x.get("duplicate") or {}).get("job_id") or ""}
                                   for x in (found.get("candidates") or [])[:2]]
                    except Exception:  # noqa: BLE001 - one bad campaign must not hide the plan
                        sources = []
                policy_text = ("Your saved policy may auto-approve clips after you approve the start of a run."
                               if pol.get("enabled") else
                               "Auto-approve is off, so every clip waits for your approval.")
                steps = [
                    "Confirm the campaign rules and that you may reuse the source; PeakCut does not verify rights.",
                    "Choose or paste a video link, then start an in-app run for this account.",
                    "Approve the start of each video in Agents > Automation. No policy skips this gate.",
                    policy_text,
                    "Clips are queued only after a valid approval, and the queue checks it again before upload.",
                ]
                blockers = []
                if not sources:
                    blockers.append("No saved source candidate is available yet; add a video link you may use.")
                times = (learn_pol.get("values") or {}).get("posting_times") or []
                if times:
                    steps.append("Saved learning suggests posting around: " + ", ".join(
                        str(t[1] if isinstance(t, (list, tuple)) and len(t) > 1 else t) for t in times[:3]) + ".")
                picks.append({"campaign_key": c["key"], "title": c["title"], "score": c["score"],
                              "band": c["band"], "postable": c["postable"], "sources": sources,
                              "blockers": blockers, "steps": steps})
            rows.append({"account": a["id"], "name": a.get("name") or a["id"], "platform": a["platform"],
                         "platform_name": platform_name, "policy": {"enabled": pol.get("enabled"),
                                                                     "min_score": pol.get("min_score"),
                                                                     "daily_cap": pol.get("daily_cap"),
                                                                     "allow_campaigns": pol.get("allow_campaigns")},
                         "learning_policy": {"version": learn_pol.get("version"),
                                             "applied": bool(learn_pol.get("applied")),
                                             "preferred_clip_length": (learn_pol.get("values") or {}).get(
                                                 "preferred_clip_length")},
                         "picks": picks,
                         "note": "" if fits else "No saved campaign matches this account's platform yet."})
    return {"checked_at": time.time(), "accounts": rows,
            "summary": {"accounts": len(rows), "with_picks": sum(1 for r in rows if r["picks"]),
                        "campaigns_saved": len(camps)},
            "limits": "This plan reads saved local campaigns, streamers, videos and policies. It does not open a "
                      "link, verify reuse rights, join a campaign, start a run, approve a clip, or publish."}


def report_text(st: dict) -> str:
    """A plain daily report the owner or Hermes can read."""
    c = st.get("counts") or {}
    cur = (st.get("revenue") or {}).get("currency", "USD")
    rev = st.get("revenue") or {}
    lines = ["PeakCut operations report (" + _iso(st.get("checked_at") or time.time()) + ")"]
    lines.append(f"- Accounts: {c.get('accounts', 0)}; runs running {c.get('runs_running', 0)}, waiting "
                 f"{c.get('runs_waiting', 0)}, paused {c.get('runs_paused', 0)}")
    if c.get("accounts_expired"):
        lines.append(f"- Expired connections: {c['accounts_expired']} (the owner must reconnect with OAuth)")
    if c.get("runs_stale"):
        lines.append(f"- Stale runs: {c['runs_stale']} running with no update for over "
                     f"{STALE_RUN_SECONDS // 3600} hours")
    lines.append(f"- Approvals waiting: {c.get('approvals_waiting', 0)}")
    lines.append(f"- Queue: waiting {c.get('queue_waiting', 0)}, ready {c.get('queue_ready', 0)}, "
                 f"blocked by approval {c.get('queue_waiting_approval', 0)}, failed {c.get('queue_failed', 0)}, "
                 f"unknown outcome {c.get('queue_unknown_outcome', 0)}")
    lines.append(f"- Money: estimated {cur} {rev.get('estimated_rewards', 0):,.2f} (not paid), confirmed "
                 f"{cur} {rev.get('confirmed_rewards', 0):,.2f}, paid {cur} {rev.get('paid_earnings', 0):,.2f}")
    actions = st.get("next_actions") or []
    if actions:
        lines.append("Next actions:")
        for a in actions[:5]:
            lines.append(f"- [{a.get('priority')}] {a.get('title')}: {a.get('why')} ({a.get('where')})")
    else:
        lines.append("No action is waiting.")
    return "\n".join(lines)


def _alert_text(st: dict, actions: list) -> str:
    lines = ["PeakCut needs you (" + _iso(time.time()) + ")"]
    for a in actions[:5]:
        lines.append(f"- [{a.get('priority')}] {a.get('title')}: {a.get('why')} ({a.get('where')})")
    return "\n".join(lines)[:1900]


def supervise(st: dict = None, user: str = None) -> dict:
    """Send new high-priority alerts to the owner's configured channels, at most once a day per action."""
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        st = st or status(uid)
        now = time.time()
        actions = [a for a in (st.get("next_actions") or [])
                   if a.get("priority") == "high" and a.get("kind") in ALERT_KINDS]
        saved = _read_saved()
        alerted = saved.get("alerted") if isinstance(saved.get("alerted"), dict) else {}
        fresh = [a for a in actions if now - float(alerted.get(a.get("kind")) or 0) >= ALERT_REPEAT_SECONDS]
        result = {"configured": False, "pending": len(fresh), "sent": 0, "kinds": [a["kind"] for a in fresh],
                  "problems": [], "checked_at": now}
        if not fresh:
            result["message"] = "No new high-priority alert."
            return result
        from . import alerts
        try:
            result["configured"] = bool(alerts.configured())
        except Exception:  # noqa: BLE001 - missing alert settings are a plain note
            result["configured"] = False
        if not result["configured"]:
            result["message"] = "No Discord webhook or Telegram bot is set up in Settings, so no alert was sent."
            return result
        try:
            problems = alerts.send(_alert_text(st, fresh)) or []
        except Exception as e:  # noqa: BLE001
            problems = ["The alert could not be sent: " + str(e)[:120]]
        result["problems"] = problems
        if problems:
            result["message"] = "; ".join(problems)[:300]
            return result
        for a in fresh:
            alerted[a["kind"]] = now
        with _lock:
            cur = _read_saved()
            cur["alerted"] = alerted
            cur["last_alert_at"] = now
            cur["last_alert_text"] = _iso(now)
            _write_saved(cur)
        result["sent"] = len(fresh)
        result["message"] = f"Sent {len(fresh)} alert(s) to the owner's configured channels."
        try:
            opslog.write("operations_alert_sent", user=uid, kinds=len(fresh))
        except Exception:  # noqa: BLE001 - a log problem must not hide the result
            pass
        return result


def send_report(user: str = None) -> dict:
    """Send the current operations report to the owner's configured Discord or Telegram channels."""
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        st = status(uid)
        text = report_text(st)
        from . import alerts
        try:
            configured = bool(alerts.configured())
        except Exception:  # noqa: BLE001
            configured = False
        if not configured:
            return {"ok": False, "configured": False, "report": text,
                    "message": "No Discord webhook or Telegram bot is set up in Settings, so the report was not sent."}
        try:
            problems = alerts.send(text) or []
        except Exception as e:  # noqa: BLE001
            problems = ["The report could not be sent: " + str(e)[:120]]
        now = time.time()
        if not problems:
            with _lock:
                cur = _read_saved()
                cur["last_report_at"] = now
                cur["last_report_to"] = _iso(now)
                _write_saved(cur)
            try:
                opslog.write("operations_report_sent", user=uid)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": not problems, "configured": True, "problems": problems, "report": text,
                "sent_at": now if not problems else 0,
                "message": "Report sent." if not problems else "; ".join(problems)[:300]}


def patrol(user: str = None) -> dict:
    """Safe local patrol: refresh the learning profile, build a report, save it, send new alerts, change nothing else."""
    from . import learning
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        learn = learning.refresh(user=uid)
        st = status(uid)
        text = report_text(st)
        now = time.time()
        saved = {"last_patrol": now, "last_patrol_text": _iso(now), "report": text,
                 "actions": st["next_actions"], "counts": st["counts"],
                 "learning_generated_at": learn.get("generated_at")}
        with _lock:
            merged = {**_read_saved(), **saved}
            _write_saved(merged)
        try:
            alerts_result = supervise(st, uid)
        except Exception as e:  # noqa: BLE001 - alerts must never hide the saved patrol report
            alerts_result = {"configured": False, "pending": 0, "sent": 0, "problems": [str(e)[:120]],
                             "message": "Alerts could not be checked just now."}
    try:
        opslog.write("operations_patrol", user=uid, actions=len(st["next_actions"]),
                     waiting_posts=st["counts"].get("queue_waiting", 0))
    except Exception:  # noqa: BLE001 - a log problem must not hide the report
        pass
    return {"ok": True, **saved, "alerts": alerts_result, "status": st}


def start():
    """Optional background patrol. Off unless PEAKCUT_PATROL_EVERY sets a number of seconds (minimum 30).

    Each run is one bounded try: a failure is logged and the next try waits for the next interval, so a broken
    network or service never turns into a tight retry loop.
    """
    raw = config.env("PEAKCUT_PATROL_EVERY", "0")
    try:
        every = int(float(raw or 0))
    except (TypeError, ValueError):
        return 0
    if every <= 0:
        return 0
    every = max(30, every)

    def loop():
        while True:
            time.sleep(every)
            try:
                from . import auth
                uid = auth.local_user().id
                with ctx.as_user(uid):
                    patrol(uid)
            except Exception as e:  # noqa: BLE001 - log safe text only and wait for the next interval
                opslog.write("operations_patrol_failed", error=str(e)[:160])

    threading.Thread(target=loop, daemon=True).start()
    return every
