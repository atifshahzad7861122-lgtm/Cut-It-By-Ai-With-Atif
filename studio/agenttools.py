"""A controlled door for another program (an agent) to use PeakCut.

An agent gets a token, never the owner's password or browser session. The token belongs to one user and says
what that agent may do: `read` (look at things), `jobs:write` (give PeakCut a video, stop one, start one
again, ask the owner to approve a clip, and put an approved clip in the post queue), and `runs:write` (start,
pause, resume and stop in-app agent runs), plus read-only publishing intelligence, learning, revenue and
operations views. Nothing else is possible through it: no approving (only the owner
approves), no approve-start, no policy changes, no deleting, no settings, no sign-in tokens, no account
details. The post queue asks for the approval again before it uploads anything.

Every call is written down: which tool, which arguments, how long it took and whether it worked. A call may
also carry an idempotency key. Call twice with the same key and the work is done once: the second answer comes
from the record, so a retried request never makes a second video.

The tools call PeakCut's own route functions, so an agent gets exactly the same checks, limits and messages as
the dashboard. Only files in this module decide what an agent can reach.
"""
import contextvars
import hashlib
import json
import re
import secrets
import threading
import time

import sqlalchemy as sa
from fastapi import HTTPException

from . import ctx, db, opslog

PATH = "/api/agent/v1/"                 # everything under this address is for agents; nothing else is
SCOPES = ("read", "jobs:write", "runs:write", "supervisor:write")    # what a token may be given
_KEEP_RESULT = 20000                    # an answer longer than this is cut in the record, not in the reply
_lock = threading.Lock()                # one call per idempotency key, even when two arrive together


class Refused(Exception):
    """A call that must not run, with a message a person can read."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# which token is making this call (set by the gate in server.py for each request)
_who = contextvars.ContextVar("peakcut_agent", default=None)


def current() -> dict:
    who = _who.get()
    if not who:
        raise Refused("This address is only for an agent token.", 401)
    return who


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- tokens
def identify(token: str):
    """The token's row, as a dict, when the token is real and switched on. None for anything else."""
    token = (token or "").strip()
    if not token.startswith("pk_") or len(token) < 24:
        return None
    with db.engine.connect() as c:
        r = c.execute(sa.select(db.agent_tokens).where(db.agent_tokens.c.token_hash == _hash(token),
                                                      db.agent_tokens.c.revoked_at.is_(None))).first()
    if not r:
        return None
    row = r._mapping                      # by name, because a Row's own attributes (like .t) would get in the way
    who = {"id": row["id"], "user_id": row["user_id"], "label": row["label"],
           "scopes": [s for s in (row["scopes"] or "").split(",") if s], "last_used": row["last_used"]}
    if not who["last_used"] or time.time() - who["last_used"] > 30:
        try:                                     # "last used" is for the owner to see, never a reason to fail a call
            with db.engine.begin() as c:
                c.execute(sa.update(db.agent_tokens).where(db.agent_tokens.c.id == who["id"])
                          .values(last_used=time.time()))
        except Exception:  # noqa: BLE001
            pass
    return who


def create_token(label: str, scopes, user: str = None) -> dict:
    """A new token. The token itself is answered once and never stored, so it cannot be shown again."""
    user = user or ctx.uid()
    wanted = list(dict.fromkeys(s.strip() for s in (scopes or []) if s and s.strip())) or ["read"]
    bad = [s for s in wanted if s not in SCOPES]
    if bad:
        raise ValueError(f"Unknown permission: {bad[0]}. Use: {', '.join(SCOPES)}.")
    label = (label or "").strip()[:80] or "Agent"
    token, now = "pk_" + secrets.token_urlsafe(32), time.time()
    tid = secrets.token_hex(8)
    with db.engine.begin() as c:
        c.execute(sa.insert(db.agent_tokens).values(id=tid, user_id=user, label=label, token_hash=_hash(token),
                                                    hint=token[-4:], scopes=",".join(wanted), created_at=now))
    if ctx.uid_or_none():
        ctx.bump()
    return {"id": tid, "label": label, "scopes": wanted, "hint": token[-4:], "created_at": now, "token": token,
            "note": "Keep this token now. PeakCut does not keep it and cannot show it again."}


def list_tokens(user: str = None) -> list:
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.agent_tokens).where(db.agent_tokens.c.user_id == user)
                         .order_by(db.agent_tokens.c.created_at.desc())).all()
    return [{"id": r._mapping["id"], "label": r._mapping["label"],
             "scopes": [s for s in (r._mapping["scopes"] or "").split(",") if s], "hint": r._mapping["hint"],
             "created_at": r._mapping["created_at"], "last_used": r._mapping["last_used"],
             "revoked": bool(r._mapping["revoked_at"])} for r in rows]


def builtin_token(user: str = None, create: bool = True) -> dict:
    """The token the in-app agent loop uses for its calls. One per owner, shown as "In-app agent" so the owner
    can see it and turn it off, and every call goes through the same door, permissions and call log."""
    user = user or ctx.uid()
    key = _hash("peakcut-in-app-agent:" + user)
    with db.engine.connect() as c:
        r = c.execute(sa.select(db.agent_tokens).where(db.agent_tokens.c.user_id == user,
                                                       db.agent_tokens.c.token_hash == key)).first()
    if r and r._mapping["revoked_at"]:
        raise Refused("The in-app agent is turned off. Start a new run on the Agents page to make a new one.", 403)
    if not r:
        if not create:
            return None
        tid, now = secrets.token_hex(8), time.time()
        try:
            with db.engine.begin() as c:
                c.execute(sa.insert(db.agent_tokens).values(
                    id=tid, user_id=user, label="In-app agent", token_hash=key, hint="loop",
                    scopes="read,jobs:write", created_at=now))
            ctx.bump(user)
        except sa.exc.IntegrityError:
            with db.engine.connect() as c:
                r = c.execute(sa.select(db.agent_tokens).where(db.agent_tokens.c.user_id == user,
                                                               db.agent_tokens.c.token_hash == key)).first()
            tid = r._mapping["id"]
        return {"id": tid, "user_id": user, "label": "In-app agent", "scopes": ["read", "jobs:write"], "last_used": None}
    row = r._mapping
    return {"id": row["id"], "user_id": user, "label": "In-app agent",
            "scopes": [s for s in (row["scopes"] or "").split(",") if s], "last_used": row["last_used"]}


def call_builtin(user: str, name: str, args, key: str = "") -> dict:
    """Run one tool for the in-app loop as the owner's built-in agent token."""
    who = builtin_token(user)
    token = _who.set(who)
    try:
        with ctx.as_user(user):
            return call(name, args, key)
    finally:
        _who.reset(token)


def revoke(tid: str, user: str = None):
    """Turn a token off for good. The record of what it did stays."""
    user = user or ctx.uid()
    with db.engine.begin() as c:
        got = c.execute(sa.update(db.agent_tokens).where(db.agent_tokens.c.id == tid, db.agent_tokens.c.user_id == user,
                                                         db.agent_tokens.c.revoked_at.is_(None))
                        .values(revoked_at=time.time()))
    if not got.rowcount:
        raise Refused("No such token, or it is already turned off.", 404)
    ctx.bump()


# ---------------------------------------------------------------- the tools an agent may use
def _system_status(args):
    from . import jobs, load, posting, usage, tools as host
    js = jobs.list_jobs()
    return {"disk_full": load.disk_full(), "no_ffmpeg": bool(host.missing()), "ai": usage.brief(),
            "jobs": {"total": len(js), "queued": sum(1 for j in js if j.get("status") == "queued"),
                     "running": sum(1 for j in js if j.get("status") == "running"),
                     "failed": sum(1 for j in js if j.get("status") == "failed")},
            "waiting_posts": posting.waiting(), "posted_posts": posting.posted()}


def _jobs_list(args):
    from . import jobs
    out = []
    for j in jobs.list_jobs():
        clips = j.get("clips") or []
        out.append({"id": j.get("id"), "title": j.get("title") or j.get("name"), "status": j.get("status"),
                    "error": j.get("error"), "created": j.get("created"), "clips": len(clips),
                    "done_clips": sum(1 for c in clips if c.get("status") == "done")})
    return out


def _job_get(args):
    from . import jobs
    job = jobs.get(args["job_id"])
    if not job:
        raise Refused("No video with that id.", 404)
    return jobs.public(job)


def _job_start(args):
    from . import server
    options = {}
    if args.get("style"):
        options["style"] = args["style"]
    if args.get("details"):
        options["details"] = args["details"]
    return server.create_from_link(body={"url": args["url"], "options": options})


def _job_cancel(args):
    from . import server
    return server.cancel_job(args["job_id"])


def _job_retry(args):
    from . import server
    return server.retry_job(args["job_id"])


def _campaigns(args):
    from . import server
    return server.campaign_list()


def _live_streams(args):
    from . import server
    return server.discover_live(args.get("lang") or "en", args.get("kind") or "gaming")


def _earnings(args):
    from . import earnings
    return earnings.summary()


def _campaigns_evaluate(args):
    from . import campaign_intel
    return campaign_intel.evaluate(limit=args.get("limit") or 10, campaign_id=args.get("campaign_id") or "",
                                   deep=_yes(args.get("deep")))


def _campaigns_strategy(args):
    from . import campaign_intel
    return campaign_intel.strategy(top=args.get("top") or 5, deep=_yes(args.get("deep")),
                                   platform=args.get("platform") or "", min_score=args.get("min_score") or None,
                                   max_effort=args.get("max_effort") or "",
                                   no_application=_yes(args.get("no_application")), source=args.get("source") or "")


def _campaigns_changes(args):
    from . import campaign_intel
    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    return campaign_intel.changes(limit=limit)


def _sources_discover(args):
    from . import source_discovery
    return source_discovery.discover(campaign_key=args.get("campaign_key") or "", limit=args.get("limit") or 20)


def _sources_rights(args):
    from . import source_discovery
    return source_discovery.rights_records(campaign_key=args.get("campaign_key") or "")


def _videos_evaluate(args):
    from . import video_intel
    return video_intel.evaluate(job_id=args.get("job_id") or "", limit=args.get("limit") or 10)


def _clips_strategy(args):
    from . import video_intel
    return video_intel.strategy(top=args.get("top") or 5, job_id=args.get("job_id") or "")


def _production_plan(args):
    from . import production
    return production.plan(creator_id=args.get("creator_id") or "", campaign_key=args.get("campaign_key") or "",
                           job_id=args.get("job_id") or "", url=args.get("url") or "")


def _production_review(args):
    from . import production
    return production.review(job_id=args.get("job_id") or "")


def _production_start(args):
    from . import production
    return production.start(url=args["url"], creator_id=args.get("creator_id") or "",
                           campaign_key=args.get("campaign_key") or "", style=args.get("style") or "")


def _branding_profile(args):
    from . import branding
    return branding.info(scope=args.get("scope") or "default", key=args.get("key") or "",
                         campaign_key=args.get("campaign_key") or "", creator_id=args.get("creator_id") or "")


def _branding_check(args):
    from . import branding
    return branding.check(job_id=args.get("job_id") or "")


def _approvals_request(args):
    from . import approvals
    return approvals.request(args["job_id"], args["clip_id"], accounts=args.get("accounts") or "",
                             note=args.get("note") or "", asked_by=current()["label"])


def _approvals_list(args):
    from . import approvals
    return {"approvals": approvals.list_for(args.get("state") or "", limit=args.get("limit") or 50)}


def _approvals_check(args):
    from . import approvals
    account = args.get("account") or None
    ok, why = approvals.can_publish(args["job_id"], args["clip_id"], account=account)
    return {"job_id": args["job_id"], "clip_id": args["clip_id"], "account": args.get("account") or "",
            "can_publish": ok, "reason": why,
            "approval": approvals.state(args["job_id"], args["clip_id"], account=account)}


def _posts_schedule(args):
    from . import accounts, approvals, jobs, posting
    job = jobs.get(args["job_id"])
    if not job:
        raise LookupError(args["job_id"])
    clip = next((c for c in (job.get("clips") or []) if c.get("id") == args["clip_id"]), None)
    if not clip:
        raise LookupError(args["clip_id"])
    if clip.get("status") != "done":
        raise ValueError("That clip is not made yet, so there is nothing to post.")
    ids = [a.strip() for a in str(args.get("accounts") or "").split(",") if a.strip()][:20]
    if not ids:
        raise ValueError("Name at least one account to post to.")
    for aid in ids:
        ok, why = approvals.can_publish(job["id"], clip["id"], account=aid)
        if not ok:
            raise ValueError(f"Not scheduled: {why}")
    made = posting.enqueue(job, clip, ids, now=_yes(args.get("now")), at=args.get("at") or None)
    if not made:
        raise ValueError("Nothing was queued. Pick at least one account this clip has not already gone to.")
    return {"queued": [{"id": p["id"], "account": p["account"], "account_name": p["account_name"],
                        "platform": p["platform"], "due_at": p["due_at"], "status": p["status"]} for p in made],
            "paused": accounts.settings()["paused"]}


def _posts_queue(args):
    from . import accounts, posting
    return {"posts": posting.queue(args.get("limit") or 50), "paused": accounts.settings()["paused"]}


def _analytics_summary(args):
    from . import analytics
    return analytics.summary(days=args.get("days") or 14)


def _publish_intel(args):
    from . import publish_intel
    return publish_intel.intelligence(days=args.get("days") or 90)


def _learning_summary(args):
    from . import learning
    return learning.summary(days=args.get("days") or 90)


def _revenue_summary(args):
    from . import revenue
    return revenue.summary()


def _operations_status(args):
    from . import operations
    return operations.status()


def _operations_plan(args):
    from . import operations
    return operations.plan(account=args.get("account") or "", limit=args.get("limit") or 5)


def _autonomy_status(args):
    from . import autonomy
    return {"settings": autonomy.get_settings(), "accounts": autonomy.account_summary(),
            "runs": autonomy.list_runs(limit=10), "note": "Read only. Hermes cannot start/approve runs, change "
            "settings, rules, accounts or publishing policy."}


def _autonomy_runs(args):
    from . import autonomy
    try:
        limit = int(args.get("limit") or 10)
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    return {"runs": autonomy.list_runs(limit=max(1, min(50, limit)))}


def _learning_history(args):
    from . import autonomy
    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    return {"history": autonomy.learning_history(limit=max(1, min(100, limit))),
            "note": "Versioned learning history. Read only; Hermes cannot apply or roll back learning."}


def _autonomy_report(args):
    from . import autonomy
    rep = autonomy.daily_report()
    return {"summary": rep.get("summary"), "sheet_names": rep.get("sheet_names") or [],
            "campaigns": len(rep.get("campaigns") or []), "clips": len(rep.get("clips") or [])}


def _warmup_plan(args):
    from . import warmup
    return warmup.plan(account=args.get("account") or "")


def _readiness_check(args):
    from . import readiness
    return readiness.check(account=args.get("account") or "", campaign_key=args.get("campaign_key") or "")


def _deployment_verify(args):
    from . import deployment
    return deployment.verify()


def _accounts_list(args):
    from . import autonomy
    return autonomy.account_summary()


def _list_connected_accounts(args):
    """Safe account metadata with simple filters. Never includes tokens, refresh tokens or client secrets."""
    from . import accounts, adapters
    platform = str(args.get("platform") or "").strip().lower()
    status = str(args.get("status") or "").strip().lower()
    campaign = str(args.get("campaign") or "").strip()
    search = str(args.get("search") or "").strip().lower()
    wants_paused = _yes(args.get("include_paused"))
    out = []
    for a in accounts.list_accounts():
        if platform and a.get("platform") != platform:
            continue
        if status == "paused" and not a.get("paused"):
            continue
        if status and status != "paused" and (a.get("connection_status") or "") != status:
            continue
        if not wants_paused and status != "paused" and a.get("paused"):
            continue
        allow = (a.get("campaign_eligibility") or {}).get("allowlist") or []
        if campaign and allow and campaign not in allow:
            continue
        if search and search not in str(a.get("name") or "").lower() and search not in str(a.get("handle") or "").lower():
            continue
        caps = adapters.CAPABILITIES.get(a.get("platform"), {})
        out.append({"id": a.get("id"), "platform": a.get("platform"), "name": a.get("name"),
                    "handle": a.get("handle") or "", "connection_status": a.get("connection_status"),
                    "token_status": a.get("token_status"), "paused": bool(a.get("paused")),
                    "approved_for_live": bool(a.get("approved_for_live")),
                    "limits": a.get("limits"), "campaign_eligibility": a.get("campaign_eligibility"),
                    "scopes": a.get("scopes") or [], "last_error": a.get("last_error") or "",
                    "capabilities": sorted(k for k, v in caps.items() if v is True)})
    return {"accounts": out, "count": len(out)}


def _get_account_health(args):
    from . import accounts, adapters
    acc = accounts.get(args["account_id"])
    if not acc:
        raise LookupError(args["account_id"])
    health = adapters.adapter_for(acc.get("platform")).get_account_health(acc)
    health["name"] = acc.get("name") or acc.get("id")
    health["capabilities"] = adapters.capabilities_public().get(acc.get("platform"), {})
    return health


def _select_accounts(args):
    """Pick accounts that match simple criteria, with the reason each skipped one is left out."""
    from . import accounts, adapters
    platform = str(args.get("platform") or "").strip().lower()
    campaign = str(args.get("campaign") or "").strip()
    include_paused = _yes(args.get("include_paused"))
    try:
        limit = int(args.get("limit") or 100)
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    limit = max(1, min(500, limit))
    chosen, left_out = [], []
    for a in accounts.list_accounts():
        aid = a.get("id")
        if platform and a.get("platform") != platform:
            continue
        reason = ""
        if accounts._connection_status(a) != "connected":
            reason = "ACCOUNT_CONNECTION_EXPIRED"
        elif a.get("paused") and not include_paused:
            reason = "ACCOUNT_PAUSED"
        elif campaign and not accounts.eligible_for_campaign(aid, campaign):
            reason = "ACCOUNT_NOT_ELIGIBLE"
        elif not adapters.supports_publish(a.get("platform")):
            reason = "UNSUPPORTED_PLATFORM"
        if reason:
            left_out.append({"id": aid, "name": a.get("name"), "platform": a.get("platform"), "reason": reason})
            continue
        if len(chosen) < limit:
            chosen.append({"id": aid, "name": a.get("name"), "platform": a.get("platform"),
                           "approved_for_live": bool(a.get("approved_for_live"))})
    return {"accounts": chosen, "ids": [a["id"] for a in chosen], "skipped": left_out,
            "note": "Selection only; nothing was queued or approved."}


def _create_publish_plan(args):
    from . import publish_plans
    ids = [a.strip() for a in str(args.get("accounts") or "").split(",") if a.strip()]
    if not ids:
        raise ValueError("Name at least one account for the publish plan.")
    sched = args.get("scheduled_at") or None
    targets = [{"account_id": aid, "visibility": args.get("visibility") or "", "scheduled_at": sched}
               for aid in ids[:500]]
    return publish_plans.create_plan(args["job_id"], args["clip_id"], targets,
                                    requires_approval=(args.get("requires_approval") or "true").strip().lower()
                                    not in ("0", "false", "no"),
                                    visibility=args.get("visibility") or "")


def _validate_publish_plan(args):
    from . import publish_plans
    return publish_plans.validate_plan(args["plan_id"])


def _request_publish_approval(args):
    from . import publish_plans
    return publish_plans.request_approval(args["plan_id"], note=args.get("note") or "",
                                          asked_by=current().get("label") or "Agent")


def _execute_publish_plan(args):
    from . import publish_plans
    return publish_plans.execute_plan(args["plan_id"])


def _pause_account(args):
    from . import accounts
    return accounts.set_paused(args["account_id"], True)


def _resume_account(args):
    from . import accounts
    return accounts.set_paused(args["account_id"], False)


def _retry_publish_job(args):
    from . import posting, publish_plans
    if args.get("plan_id"):
        return publish_plans.retry_job(args["plan_id"], account_id=args.get("account_id") or "",
                                       post_id=args.get("job_id") or "")
    if not args.get("job_id"):
        raise ValueError("Give the queue post id in job_id, or a plan_id with account_id.")
    posting.retry(args["job_id"])
    return {"ok": True, "job_id": args["job_id"], "state": "scheduled"}


def _get_publish_status(args):
    from . import publish_plans
    return publish_plans.status(args["plan_id"])


def _stop_all_publishing(args):
    from . import posting
    return posting.stop_all(scope=args.get("scope") or "all", user=ctx.uid())


def _campaign_rules_get(args):
    from . import campaign_rules
    return campaign_rules.summary(args["campaign_key"])


def _supervisor_preflight(args):
    from . import supervisor
    return supervisor.preflight()


def _supervisor_decisions(args):
    from . import supervisor
    return supervisor.decisions(limit=args.get("limit") or 50, run_id=args.get("run_id") or "")


def _supervisor_decision_record(args):
    from . import supervisor
    who = current()
    return supervisor.record_decision({
        "run_id": args.get("run_id") or "", "decision": args.get("decision") or "",
        "campaign_id": args.get("campaign_id") or "", "rule_version": args.get("rule_version") or "",
        "account_ids": args.get("account_ids") or "", "planned_actions": args.get("planned_actions") or "",
        "evidence_refs": args.get("evidence_refs") or "",
        "confidence_or_reason": args.get("confidence_or_reason") or "",
        "blockers": args.get("blockers") or ""}, actor=f"{who.get('label', '')} ({who.get('id', '')})")


def _runs_list(args):
    from . import agentloop
    try:
        limit = int(args.get("limit") or 20)
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.")
    limit = max(1, min(50, limit))
    keep = ("id", "goal", "account", "account_name", "platform_label", "state", "stage", "stage_title",
            "job_id", "reason", "gate", "created_at", "updated_at", "ended_at")
    out = []
    for r in agentloop.list_runs(limit=limit):
        row = {k: r.get(k) for k in keep}
        row["steps"] = len(r.get("steps") or [])
        out.append(row)
    return {"runs": out}


def _run_get(args):
    from . import agentloop
    run = agentloop.get_run(args["run_id"])
    if not run:
        raise LookupError(args["run_id"])
    return run


def _run_start(args):
    from . import agentloop
    extra = [x.strip() for x in re.split(r"[\r\n,]+", args.get("more") or "") if x.strip()]
    if not any((args.get("url"), args.get("job_id"), args.get("goal"), args.get("campaign_key"), extra)):
        raise ValueError("Give a video link, a video id, a goal or a campaign so the run knows what to do.")
    urls = [x for x in extra if re.match(r"^https?://", x, re.I)]
    job_ids = [x for x in extra if not re.match(r"^https?://", x, re.I)]
    run = agentloop.create_run(account=args["account"], url=args.get("url") or "", job_id=args.get("job_id") or "",
                               campaign_key=args.get("campaign_key") or "", creator_id=args.get("creator_id") or "",
                               goal=args.get("goal") or "", urls=urls, job_ids=job_ids)
    return {"run": run}


def _run_stop(args):
    from . import agentloop
    return {"run": agentloop.stop_run(args["run_id"])}


def _run_pause(args):
    from . import agentloop
    return {"run": agentloop.pause_run(args["run_id"])}


def _run_resume(args):
    from . import agentloop
    return {"run": agentloop.resume_run(args["run_id"])}


def _yes(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


TOOLS = {
    "system_status": {"scope": "read", "write": False, "args": {}, "run": _system_status,
                      "summary": "Is PeakCut healthy, and what is it doing: disk, ffmpeg, the AI key, the queue, "
                                 "posts waiting. Use this first."},
    "jobs_list": {"scope": "read", "write": False, "args": {}, "run": _jobs_list,
                  "summary": "Every video PeakCut has, newest first, with its state and how many clips each has."},
    "job_get": {"scope": "read", "write": False, "args": {"job_id": "the id from jobs_list"}, "required": ["job_id"],
                "run": _job_get, "summary": "One video in full: its clips, their words, and any error it hit."},
    "job_start": {"scope": "jobs:write", "write": True,
                  "args": {"url": "a YouTube, Twitch or Kick link", "style": "optional style name",
                           "details": "optional free text for the AI"},
                  "required": ["url"], "run": _job_start,
                  "summary": "Give PeakCut a video link to make clips from. PeakCut needs a working AI key."},
    "job_cancel": {"scope": "jobs:write", "write": True, "args": {"job_id": "the id from jobs_list"},
                   "required": ["job_id"], "run": _job_cancel,
                   "summary": "Stop a video that is still being worked on. Finished clips are kept."},
    "job_retry": {"scope": "jobs:write", "write": True, "args": {"job_id": "the id from jobs_list"},
                  "required": ["job_id"], "run": _job_retry,
                  "summary": "Start a video again after it stopped or failed."},
    "runs_list": {"scope": "read", "write": False, "args": {"limit": "how many runs, 1 to 50 (20)"},
                  "run": _runs_list,
                  "summary": "PeakCut's in-app agent runs, newest first, with their state, stage, account and "
                             "whether they wait for the owner."},
    "run_get": {"scope": "read", "write": False, "args": {"run_id": "the id from runs_list"},
                "required": ["run_id"], "run": _run_get,
                "summary": "One in-app agent run in full, with every saved step and its reason."},
    "run_start": {"scope": "runs:write", "write": True,
                  "args": {"account": "the connected social account id", "url": "a YouTube, Twitch or Kick link (optional)",
                           "job_id": "a video id already in PeakCut (optional)",
                           "campaign_key": "a campaign key (optional)", "creator_id": "a streamer id (optional)",
                           "goal": "plain words for the run (optional)",
                           "more": "optional extra videos, one link or video id per line (up to 2 more)"},
                  "required": ["account"], "run": _run_start,
                  "summary": "Start one in-app agent run. Every video waits for the owner's start approval, and "
                             "clips go out only after the owner's approval or saved policy allows them."},
    "run_stop": {"scope": "runs:write", "write": True, "args": {"run_id": "the id from runs_list"},
                 "required": ["run_id"], "run": _run_stop,
                 "summary": "Stop an in-app agent run. A waiting or paused run stops at once; a running one stops "
                            "between stages."},
    "run_pause": {"scope": "runs:write", "write": True, "args": {"run_id": "the id from runs_list"},
                  "required": ["run_id"], "run": _run_pause,
                  "summary": "Pause an in-app agent run. A waiting run pauses at once; a running one pauses after "
                             "its current step. Resume it later from the same saved place."},
    "run_resume": {"scope": "runs:write", "write": True, "args": {"run_id": "the id from runs_list"},
                   "required": ["run_id"], "run": _run_resume,
                   "summary": "Continue a paused in-app agent run from the place where it stopped."},
    "campaigns_list": {"scope": "read", "write": False, "args": {}, "run": _campaigns,
                       "summary": "The clipping campaigns PeakCut reads from Content Rewards' public page, as the "
                                  "page itself lists them."},
    "live_streams": {"scope": "read", "write": False, "args": {"lang": "en", "kind": "gaming"},
                     "run": _live_streams,
                     "summary": "Streamers who are live right now on Twitch, which PeakCut can record and clip."},
    "earnings_summary": {"scope": "read", "write": False, "args": {}, "run": _earnings,
                         "summary": "What has been earned so far: estimated, confirmed, paid and received."},
    "campaigns_evaluate": {"scope": "read", "write": False,
                           "args": {"campaign_id": "one campaign's id (optional)",
                                    "limit": "how many to score, 1 to 25 (10)",
                                    "deep": "true to open each campaign's own page for its rules and files"},
                           "run": _campaigns_evaluate,
                           "summary": "Score campaigns for how much they can pay, whether you can enter, how much "
                                      "work they need and how sure the numbers are. Each record says its source, "
                                      "whether that source proved it, and when it was last checked."},
    "campaigns_strategy": {"scope": "read", "write": False,
                           "args": {"top": "how many to pick, 1 to 10 (5)",
                                    "deep": "true to check each pick's own page before ranking",
                                    "platform": "only campaigns PeakCut can post to this platform (optional)",
                                    "min_score": "lowest score to include, 0 to 100 (optional)",
                                    "max_effort": "low, medium or high: most work to accept (optional)",
                                    "no_application": "true to leave out campaigns that need an application",
                                    "source": "only one source: content-rewards, whop-live, whop or mine"},
                           "run": _campaigns_strategy,
                           "summary": "A short plan: the best campaigns to work on now, why each one, what to do "
                                      "next, warnings about budget and competition, and what is still unknown. "
                                      "Optional filters keep only campaigns this account can act on. "
                                      "It joins and publishes nothing."},
    "campaigns_changes": {"scope": "read", "write": False,
                          "args": {"limit": "how many recent changes, 1 to 100 (20)"},
                          "run": _campaigns_changes,
                          "summary": "What changed in the saved campaign records: score, pay, budget, platform, "
                                     "rules-read or verification changes since the last check."},
    "sources_discover": {"scope": "read", "write": False,
                         "args": {"campaign_key": "one campaign's saved key (optional)",
                                  "limit": "how many candidates, 1 to 50 (20)"},
                         "run": _sources_discover,
                         "summary": "Candidate source videos and channels for saved campaigns, found in public briefs, "
                                    "existing videos and saved streamers, ranked with plain reasons. Every candidate "
                                    "says what rights you must confirm and whether the source is already in your "
                                    "videos. It opens nothing, starts nothing and publishes nothing."},
    "sources_rights": {"scope": "read", "write": False,
                       "args": {"campaign_key": "only this campaign's confirmations (optional)"},
                       "run": _sources_rights,
                       "summary": "The owner's saved reuse-rights confirmations with their written reference. "
                                  "Read only; an agent cannot confirm rights."},
    "videos_evaluate": {"scope": "read", "write": False,
                        "args": {"job_id": "one video's id (optional)",
                                 "limit": "how many videos, 1 to 25 (10)"},
                        "run": _videos_evaluate,
                        "summary": "What each video and each of its clips is: its source, streamer and campaign, "
                                   "its speech, why each clip was chosen, what its checks found, and how ready and "
                                   "how certain the record is. Nothing is made or sent to an AI."},
    "clips_strategy": {"scope": "read", "write": False,
                       "args": {"job_id": "only this video (optional)", "top": "how many ready clips, 1 to 10 (5)"},
                       "run": _clips_strategy,
                       "summary": "Which clips can be posted now, which need a look first, which failed and which "
                                  "are still being made. It posts, deletes and changes nothing."},
    "production_plan": {"scope": "read", "write": False,
                        "args": {"creator_id": "a streamer's id (optional)", "campaign_key": "a campaign's key (optional)",
                                 "job_id": "a video's id (optional)", "url": "a link to check (optional)"},
                        "run": _production_plan,
                        "summary": "What a video would become: how many clips, how long, which look and hashtags, "
                                   "where each rule came from, and what stops a start. It starts nothing."},
    "production_review": {"scope": "read", "write": False,
                          "args": {"job_id": "the video (optional: the newest)"},
                          "run": _production_review,
                          "summary": "For each clip: pass, needs a look or fail, with the reasons and the one thing "
                                     "to do. It checks the campaign's length and hashtags. It posts nothing."},
    "branding_profile": {"scope": "read", "write": False,
                          "args": {"scope": "default, campaign, creator or account (default)",
                                   "key": "the campaign key, streamer id or account id (optional)",
                                   "campaign_key": "a campaign to base text ideas on (optional)",
                                   "creator_id": "a streamer to base text ideas on (optional)"},
                          "run": _branding_profile,
                          "summary": "Saved branding profiles, plain text ideas for names, handles, bios, look and "
                                     "hashtags, and a checklist. It creates no account, reserves no handle and "
                                     "changes nothing."},
    "branding_check": {"scope": "read", "write": False,
                        "args": {"job_id": "the video (optional: the newest)"},
                        "run": _branding_check,
                        "summary": "Compare a video's clips with the saved branding profile for its campaign or "
                                   "streamer: style, brand hashtags and caption colours, with what to do about "
                                   "each difference. It changes nothing."},
    "approvals_request": {"scope": "jobs:write", "write": True,
                          "args": {"job_id": "the video", "clip_id": "the clip",
                                   "accounts": "optional comma list of accounts", "note": "optional note for the owner"},
                          "required": ["job_id", "clip_id"], "run": _approvals_request,
                          "summary": "Ask the owner to approve this clip as it is now. The request keeps a copy of "
                                     "the exact text and times; changing the clip later needs a new approval."},
    "approvals_list": {"scope": "read", "write": False,
                       "args": {"state": "waiting, approved, rejected, expired, or empty for all",
                                "limit": "how many, 1 to 200 (50)"},
                       "run": _approvals_list,
                       "summary": "The approval requests for this account, newest first, with whether each clip "
                                  "still matches what was approved."},
    "approvals_check": {"scope": "read", "write": False,
                        "args": {"job_id": "the video", "clip_id": "the clip",
                                 "account": "optional: the account it would be posted to"},
                        "required": ["job_id", "clip_id"], "run": _approvals_check,
                        "summary": "May this clip be posted now, and if not, why not. Publishing must ask this "
                                   "first."},
    "posts_schedule": {"scope": "jobs:write", "write": True,
                       "args": {"job_id": "the video", "clip_id": "the clip",
                                "accounts": "comma list of accounts to post to",
                                "now": "true to post as soon as possible, even while posting is paused",
                                "at": "optional Unix time to post at (a number)"},
                       "required": ["job_id", "clip_id", "accounts"], "run": _posts_schedule,
                       "summary": "Put an approved clip in the post queue. It is refused unless the owner approved "
                                  "this clip, as it is now, for every account named. The queue asks again before "
                                  "it uploads anything."},
    "posts_queue": {"scope": "read", "write": False,
                    "args": {"limit": "how many posts, 1 to 200 (50)"}, "run": _posts_queue,
                    "summary": "This account's posts: waiting ones by when they go out, the rest newest first, with "
                               "their state, any error, link and the views the platform reported."},
    "analytics_summary": {"scope": "read", "write": False,
                          "args": {"days": "how many days of daily counts, 1 to 90 (14)"}, "run": _analytics_summary,
                          "summary": "How posting did: what went out, the views the platforms reported, the best "
                                     "posts, and the four money numbers kept apart. Nothing is guessed."},
    "publish_intel": {"scope": "read", "write": False,
                      "args": {"days": "how many days of post history to compare, 1 to 365 (90)"},
                      "run": _publish_intel,
                      "summary": "Account and queue health, why each waiting post is blocked, and which local "
                                 "posting times averaged the most reported views. It changes and sends nothing."},
    "learning_summary": {"scope": "read", "write": False,
                         "args": {"days": "how many days of post history to compare, 1 to 365 (90)"},
                         "run": _learning_summary,
                         "summary": "What past posts show by platform, streamer, campaign and posting time, "
                                    "using only platform-reported views with sample sizes and enough-data flags. "
                                    "It changes nothing."},
    "revenue_summary": {"scope": "read", "write": False, "args": {}, "run": _revenue_summary,
                        "summary": "Revenue kept apart as estimated, confirmed and paid, with a row per campaign, "
                                   "warnings and the evidence behind confirmed and paid records."},
    "operations_status": {"scope": "read", "write": False, "args": {}, "run": _operations_status,
                          "summary": "What needs the owner now: waiting runs and approvals, blocked queued posts, "
                                     "failed posts, revenue alerts, learning state and a plain daily report."},
    "operations_plan": {"scope": "read", "write": False,
                        "args": {"account": "one connected account id (optional)",
                                 "limit": "how many saved campaigns per account, 1 to 10 (5)"},
                        "run": _operations_plan,
                        "summary": "Safe next campaign steps per connected account from saved campaigns and source "
                                   "candidates, with policy state and required owner gates. It starts and publishes "
                                   "nothing."},
    "production_start": {"scope": "jobs:write", "write": True,
                         "args": {"url": "a YouTube, Twitch or Kick link", "creator_id": "the streamer (optional)",
                                  "campaign_key": "the campaign's key (optional)", "style": "optional style name"},
                         "required": ["url"], "run": _production_start,
                         "summary": "Start a video for a streamer and campaign, so its clips follow that campaign's "
                                    "rules. PeakCut needs a working AI key."},
    "autonomy_status": {"scope": "read", "write": False, "args": {}, "run": _autonomy_status,
                         "summary": "Bounded autonomy mode, owner limits, real account statuses and recent runs. "
                                    "Read only: it cannot start/approve runs, change allowlists or bypass gates."},
    "autonomy_runs": {"scope": "read", "write": False, "args": {"limit": "how many runs, 1 to 50 (10)"},
                       "run": _autonomy_runs,
                       "summary": "Bounded-autonomy runs with stage, state, outcome and blocker reason. Read only."},
    "learning_history": {"scope": "read", "write": False, "args": {"limit": "how many rows, 1 to 100 (20)"},
                          "run": _learning_history,
                          "summary": "Versioned learning changes with evidence, sample size, old/new value and owner "
                                     "approval status. Read only; it cannot change learning or safety settings."},
    "autonomy_report": {"scope": "read", "write": False, "args": {}, "run": _autonomy_report,
                         "summary": "Today's safe daily report summary and sheet names. Unknown numbers stay blank. "
                                    "Read only; it exports no secrets or tokens."},
    "warmup_plan": {"scope": "read", "write": False,
                    "args": {"account": "one connected account id (optional)"},
                    "run": _warmup_plan,
                    "summary": "Suggested calm warm-up posting limits per connected account from account age, posted "
                               "history and owner caps. Read only; it automates no engagement and posts nothing."},
    "readiness_check": {"scope": "read", "write": False,
                        "args": {"account": "one connected account id (optional)",
                                 "campaign_key": "a campaign key for its branding profile (optional)"},
                        "run": _readiness_check,
                        "summary": "Read-only checklist of branding profile completeness, OAuth health, scopes, "
                                   "posting limits and warnings. Official platform warnings stay not_verified; it "
                                   "makes no network calls and changes nothing."},
    "deployment_verify": {"scope": "read", "write": False, "args": {}, "run": _deployment_verify,
                          "summary": "Safe read-only deployment checklist: config, database, data folder, video "
                                     "tools, publish mode and saved account state. No secret value is shown."},
    "accounts_list": {"scope": "read", "write": False, "args": {}, "run": _accounts_list,
                      "summary": "Connected owner accounts with platform, connection status, campaign eligibility "
                                 "and blocker. Read only; PeakCut creates no accounts."},
    "list_connected_accounts": {"scope": "read", "write": False,
                                 "args": {"platform": "youtube, instagram, tiktok or empty for all (optional)",
                                          "status": "connected, needs_reconnect, connection_expired or paused (optional)",
                                          "campaign": "only accounts allowed this campaign key (optional)",
                                          "search": "part of the name or handle (optional)",
                                          "include_paused": "true to include paused accounts (optional)"},
                                 "run": _list_connected_accounts,
                                 "summary": "Safe connected account list with status, limits, scopes and capability "
                                            "names. Never includes tokens. Read only."},
    "get_account_health": {"scope": "read", "write": False,
                            "args": {"account_id": "the connected account id"},
                            "required": ["account_id"], "run": _get_account_health,
                            "summary": "Health of one account: connection, token, scopes, limits, approval and "
                                       "missing permissions. Read only."},
    "select_accounts": {"scope": "read", "write": False,
                         "args": {"platform": "only this platform (optional)",
                                  "campaign": "only accounts allowed this campaign key (optional)",
                                  "include_paused": "true to include paused accounts (optional)",
                                  "limit": "how many ids to return, 1 to 500 (100)"},
                         "run": _select_accounts,
                         "summary": "Pick accounts that match the criteria, with the reason each skipped one was "
                                    "left out. Changes nothing."},
    "create_publish_plan": {"scope": "jobs:write", "write": True,
                            "args": {"job_id": "the video", "clip_id": "the clip",
                                     "accounts": "comma list of target account ids",
                                     "visibility": "private, unlisted or public (optional)",
                                     "scheduled_at": "Unix time to post at (optional)",
                                     "requires_approval": "true (default) or false"},
                            "required": ["job_id", "clip_id", "accounts"], "run": _create_publish_plan,
                            "summary": "Make a validated publish plan for one clip and many accounts. Each target "
                                       "is checked now; ineligible targets are listed as skipped with a reason. "
                                       "Nothing is queued and nothing is sent until execute_publish_plan, and only "
                                       "after the owner approves."},
    "validate_publish_plan": {"scope": "read", "write": False,
                              "args": {"plan_id": "the publish plan id"},
                              "required": ["plan_id"], "run": _validate_publish_plan,
                              "summary": "Check a publish plan again against current accounts, safety mode and "
                                         "media. Read only."},
    "request_publish_approval": {"scope": "jobs:write", "write": True,
                                 "args": {"plan_id": "the publish plan id", "note": "optional note for the owner"},
                                 "required": ["plan_id"], "run": _request_publish_approval,
                                 "summary": "Ask the owner to approve the plan's clip for its eligible accounts. "
                                            "Only the owner can approve."},
    "execute_publish_plan": {"scope": "jobs:write", "write": True,
                             "args": {"plan_id": "the publish plan id"},
                             "required": ["plan_id"], "run": _execute_publish_plan,
                             "summary": "Queue one independent post per target that has an owner approval. A "
                                        "failure on one account never cancels the others."},
    "pause_account": {"scope": "jobs:write", "write": True,
                      "args": {"account_id": "the connected account id"},
                      "required": ["account_id"], "run": _pause_account,
                      "summary": "Pause one account so it gets no new posts. Queued posts are held safely."},
    "resume_account": {"scope": "jobs:write", "write": True,
                       "args": {"account_id": "the connected account id"},
                       "required": ["account_id"], "run": _resume_account,
                       "summary": "Resume one paused account."},
    "retry_publish_job": {"scope": "jobs:write", "write": True,
                          "args": {"job_id": "the queue post id to retry", "plan_id": "the publish plan id (optional)",
                                   "account_id": "the account to retry in that plan (optional)"},
                          "run": _retry_publish_job,
                          "summary": "Retry one failed publish job. Unknown upload outcomes are never retried."},
    "get_publish_status": {"scope": "read", "write": False,
                           "args": {"plan_id": "the publish plan id"},
                           "required": ["plan_id"], "run": _get_publish_status,
                           "summary": "Per-target publish status for a plan: scheduled, running, successful, "
                                      "failed, retrying and skipped counts, with partial-success state."},
    "stop_all_publishing": {"scope": "jobs:write", "write": True,
                            "args": {"scope": "all (optional)"},
                            "run": _stop_all_publishing,
                            "summary": "Emergency stop: hold every waiting post and refuse new queue entries "
                                       "until the owner resumes publishing in Connected accounts."},

    "campaign_rules_get": {"scope": "read", "write": False,
                           "args": {"campaign_key": "a campaign's saved key"},
                           "required": ["campaign_key"], "run": _campaign_rules_get,
                           "summary": "The complete saved campaign rules, version and hash, with each field's "
                                      "status, source and open required problems. Read only; unknown rules stay unknown."},
    "supervisor_preflight": {"scope": "read", "write": False, "args": {}, "run": _supervisor_preflight,
                             "summary": "Hermes preflight before a supervised run: runtime, publish mode, accounts, "
                                        "approvals, runs, queue and campaign freshness, with blockers and warnings. "
                                        "Read only; it changes nothing and cannot start or publish."},
    "supervisor_decisions": {"scope": "read", "write": False,
                             "args": {"run_id": "only decisions for this run (optional)",
                                      "limit": "how many decisions, 1 to 200 (50)"},
                             "run": _supervisor_decisions,
                             "summary": "Saved Hermes planner decisions, newest first, with evidence, rule version, "
                                        "accounts, planned actions, blockers and actor. Read only."},
    "supervisor_decision_record": {"scope": "supervisor:write", "write": True,
                                  "args": {"run_id": "the durable run id (optional before a run starts)",
                                           "decision": "proceed, skip, needs_owner, pause or stop",
                                           "campaign_id": "the campaign key or id (optional)",
                                           "rule_version": "the campaign rule version checked (optional)",
                                           "account_ids": "comma list or JSON list of account ids (optional)",
                                           "planned_actions": "comma list or JSON list of planned tools (optional)",
                                           "evidence_refs": "comma list or JSON list of evidence sources (optional)",
                                           "confidence_or_reason": "short reason for the decision (optional)",
                                           "blockers": "comma list or JSON list of blockers (optional)"},
                                  "required": ["decision"], "run": _supervisor_decision_record,
                                  "lists": ["account_ids", "planned_actions", "evidence_refs", "blockers"],
                                  "summary": "Save one machine-readable Hermes decision as an audit record. It "
                                             "approves nothing, changes no policy or gate and does not run tools."},
}


def catalogue() -> list:
    """What this PeakCut offers an agent, in a shape a program can read."""
    return [{"name": name, "summary": t["summary"], "arguments": t["args"], "required": t.get("required", []),
             "permission": t["scope"], "changes_something": t["write"]} for name, t in TOOLS.items()]


# ---------------------------------------------------------------- making a call
def call(name: str, args, key: str = "") -> dict:
    """Run one tool for the token that is making the request."""
    who = current()
    name = (name or "").strip()
    spec = TOOLS.get(name)
    if not spec:
        raise Refused(f"There is no tool called '{name}'. Ask {PATH}tools for the list.", 404)
    if spec["scope"] not in who["scopes"]:
        raise Refused(f"This token may not use {name}. It needs the permission {spec['scope']}.", 403)
    args = _clean(name, args, spec)
    from . import auth
    try:
        auth.throttle("agent:" + who["id"], 240, 60)      # a runaway agent cannot flood the queue
    except auth.AuthError:
        raise Refused("That agent is calling too fast. Wait a moment.", 429)
    key = (key or "").strip()[:80]
    if not key:
        return _run(who, name, args, spec)
    with _lock:
        with db.engine.connect() as c:
            had = c.execute(sa.select(db.agent_calls).where(db.agent_calls.c.token_id == who["id"],
                                                            db.agent_calls.c.idem_key == key)).first()
        if had:
            return _replay(had)
        return _run(who, name, args, spec, key)


def _clean(name: str, args, spec) -> dict:
    """Only the arguments the tool names, as text, with the ones it needs actually there."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise Refused('Arguments must be an object, like {"job_id": "..."}.')
    known = spec["args"]
    extra = [k for k in args if k not in known]
    if extra:
        raise Refused(f"{name} does not take '{extra[0]}'. It takes: {', '.join(known) or 'nothing'}.")
    out = {}
    for k, v in args.items():
        if isinstance(v, (list, tuple)) and k in spec.get("lists", []):
            if any(isinstance(x, (dict, list, tuple)) or x is None for x in v):
                raise Refused(f"'{k}' must be a list of plain words.")
            out[k] = json.dumps([str(x).strip() for x in v], ensure_ascii=False)[:4000]
            continue
        if isinstance(v, bool) or not isinstance(v, (str, int, float)):
            raise Refused(f"'{k}' must be text.")
        out[k] = str(v).strip()[:1200 if k == "more" else 500]
    for k in spec.get("required", []):
        if not out.get(k):
            raise Refused(f"'{k}' is needed for {name}.")
    return out


def _run(who, name, args, spec, key: str = "") -> dict:
    started, status, error, result = time.time(), 500, "", None
    try:
        with ctx.as_user(who["user_id"]):
            result = spec["run"](args)
        error = ""
    except Refused as e:
        error, status = str(e), e.status
    except LookupError:                            # "no campaign with that id" and the like
        error, status = "Nothing with that id was found.", 404
    except HTTPException as e:                      # PeakCut's own answer, in words the owner already knows
        error, status = str(e.detail), e.status_code
    except ValueError as e:                         # a tool's own refusal: something asked for is not possible
        error, status = str(e)[:300] or "That is not possible.", 400
    except Exception as e:  # noqa: BLE001 - an agent must get a message, not a broken connection
        error, status = str(e)[:300] or e.__class__.__name__, 500
    _write_down(who, name, args, key, not error, error, result, int((time.time() - started) * 1000))
    if error:
        opslog.write("agent_call_refused", tool=name, agent=who["id"], status=status, error=error)
    with ctx.as_user(who["user_id"]):
        ctx.bump()                     # the owner's dashboard sees the call log and any new approval
    if error:
        raise Refused(error, status)
    return {"tool": name, "result": result, "replayed": False}


def _write_down(who, name, args, key, ok, error, result, ms):
    """The record of the call. A database that is busy must never hide the answer from the agent."""
    try:
        text = "" if result is None else json.dumps(result, default=str)[:_KEEP_RESULT]
    except (TypeError, ValueError):
        text = json.dumps(str(result))[:_KEEP_RESULT]
    try:
        with db.engine.begin() as c:
            c.execute(sa.insert(db.agent_calls).values(token_id=who["id"], user_id=who["user_id"], t=time.time(),
                                                       tool=name, args=json.dumps(args, default=str)[:1000],
                                                       idem_key=key or None, ok=ok, error=error[:400], ms=ms,
                                                       result=text))
    except Exception:  # noqa: BLE001
        import traceback
        traceback.print_exc()


def _replay(row) -> dict:
    """The same key was used before: answer from the record instead of doing the work again."""
    had = row._mapping
    if not had["ok"]:
        raise Refused(had["error"] or "That call is already recorded as failed.", 409)
    return {"tool": had["tool"], "result": json.loads(had["result"] or "null"), "replayed": True}


def runs(limit: int = 50, user: str = None) -> list:
    """What agents asked for, newest first: the owner can always see it."""
    user = user or current()["user_id"]
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.agent_calls).where(db.agent_calls.c.user_id == user)
                         .order_by(db.agent_calls.c.t.desc()).limit(max(1, min(int(limit or 50), 200)))).all()
    return [{"t": r._mapping["t"], "tool": r._mapping["tool"], "args": r._mapping["args"],
             "ok": r._mapping["ok"], "error": r._mapping["error"], "ms": r._mapping["ms"]} for r in rows]
