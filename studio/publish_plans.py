"""Publish plans: one clip, many target accounts, one independent job per target.

A plan is validated before anything is queued. Ineligible targets are kept in the plan as skipped with a reason,
so the owner can see why. Executing a plan creates one ordinary queue post per approved target through the
existing posting queue, and records a publish job row for each. Plan status reports partial success honestly:
one failed target never hides another target that went out.
"""
import hashlib
import json
import secrets
import time
from pathlib import Path

import sqlalchemy as sa

from . import accounts, adapters, approvals, ctx, db, jobs, posting, safety

OPEN = ("scheduled", "posting")
TERMINAL = ("posted", "failed", "cancelled", "held", "dry_run")


def _clip(job_id: str, clip_id: str):
    job = jobs.get(str(job_id or ""))
    if not job:
        raise LookupError("No video with that id.")
    clip = next((c for c in (job.get("clips") or []) if c.get("id") == str(clip_id or "")), None)
    if not clip:
        raise LookupError("No clip with that id.")
    if clip.get("status") != "done":
        raise ValueError("That clip is not made yet, so there is nothing to put in a publish plan.")
    return job, clip


def _normalize_targets(targets) -> list:
    """Accept a list of account ids, comma text, or objects with an account id and optional fields."""
    if isinstance(targets, str):
        targets = [x.strip() for x in targets.split(",") if x.strip()]
    out = []
    for item in targets or []:
        if isinstance(item, str):
            item = {"account_id": item}
        if not isinstance(item, dict):
            continue
        aid = str(item.get("social_account_id") or item.get("account_id") or item.get("id") or "").strip()[:60]
        if not aid:
            continue
        if any(t["account_id"] == aid for t in out):
            continue
        vis = str(item.get("visibility") or "").strip().lower()
        if vis and vis not in ("private", "unlisted", "public"):
            raise ValueError("Visibility must be private, unlisted or public.")
        try:
            at = float(item.get("scheduled_at") or 0) if item.get("scheduled_at") is not None else 0.0
        except (TypeError, ValueError):
            raise ValueError("scheduled_at must be a Unix time.") from None
        out.append({"account_id": aid, "platform": str(item.get("platform") or "").strip().lower()[:20],
                    "scheduled_at": at, "visibility": vis})
    if not out:
        raise ValueError("Pick at least one account for the publish plan.")
    if len(out) > 500:
        raise ValueError("A publish plan can have at most 500 target accounts.")
    return out


def evaluate_target(job: dict, clip: dict, target: dict) -> dict:
    """Is this one target eligible to be scheduled? Returns a row with eligible, reason code and category."""
    aid = str(target.get("account_id") or "")
    row = {**target, "eligible": False, "reason_code": "", "reason": "", "category": ""}

    def no(code, reason, category):
        row.update(reason_code=code, reason=reason, category=category)
        return row

    acc = accounts.get(aid)
    if not acc:
        return no("ACCOUNT_NOT_FOUND", "That account is not connected.", "unsupported")
    row["platform"] = acc.get("platform") or row.get("platform") or ""
    if accounts._connection_status(acc) != "connected":
        return no("ACCOUNT_CONNECTION_EXPIRED", "This account connection needs reconnecting.", "expired_token")
    if acc.get("paused"):
        return no("ACCOUNT_PAUSED", "This account is paused.", "paused")
    campaign_key = str((job or {}).get("campaign") or "")
    if campaign_key and not accounts.eligible_for_campaign(aid, campaign_key):
        return no("ACCOUNT_NOT_ELIGIBLE", "This account is not eligible for this campaign.", "unsupported")
    if safety.publish_mode() == "blocked" and not safety.test_mode():
        return no("PUBLISH_BLOCKED", "Publishing is blocked. Set PEAKCUT_PUBLISH_MODE to private_only or live first.",
                  "blocked")
    allowed, why, privacy = safety.policy_for_account(acc)
    if not allowed:
        return no("PERMISSION_ERROR", why, "blocked")
    if not adapters.supports_publish(acc.get("platform")):
        return no("UNSUPPORTED_PLATFORM", "This platform does not accept video uploads.", "unsupported")
    ok, why = adapters.adapter_for(acc.get("platform")).validate_media(acc, _clip_path(job, clip))
    if not ok:
        return no("MEDIA_INVALID", why, "unsupported")
    if posting.stop_status(ctx.uid()).get("stopped"):
        return no("EMERGENCY_STOP", "Publishing is stopped by the emergency stop.", "blocked")
    if any(p.get("user") == ctx.uid() and p.get("job") == job.get("id") and p.get("clip") == clip.get("id")
           and p.get("account") == aid
           and (p.get("status") in OPEN + ("posted",) or p.get("unknown_outcome")) for p in posting._posts):
        return no("DUPLICATE", "This clip is already queued or posted, or its last upload outcome is unknown, "
                  "for this account.", "duplicate")
    row.update(eligible=True, category="eligible")
    if privacy:
        row["visibility"] = privacy
    return row


def _clip_path(job: dict, clip: dict) -> Path:
    return Path(str((job or {}).get("dir") or "")) / "clips" / str((clip or {}).get("file") or "")


def idempotency_key(user: str, job_id: str, clip_id: str, account_id: str, platform: str, slot) -> str:
    """Stable key from content, destination, platform and schedule slot (minute precision)."""
    try:
        slot_min = int(float(slot or 0) // 60)
    except (TypeError, ValueError):
        slot_min = 0
    raw = "|".join((str(user or ""), str(job_id or ""), str(clip_id or ""), str(account_id or ""),
                    str(platform or ""), str(slot_min)))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _evaluate(job: dict, clip: dict, targets: list) -> tuple:
    rows = [evaluate_target(job, clip, t) for t in targets]
    eligible = [{k: r[k] for k in ("account_id", "platform", "scheduled_at", "visibility")} for r in rows if r["eligible"]]
    skipped = [{k: r[k] for k in ("account_id", "platform", "scheduled_at", "visibility", "reason_code", "reason",
                                 "category")} for r in rows if not r["eligible"]]
    return eligible, skipped


def _row(m, now: float = None) -> dict:
    now = time.time() if now is None else now

    def _list(v):
        if isinstance(v, list):
            return v
        try:
            got = json.loads(v or "[]")
        except (TypeError, ValueError):
            got = []
        return got if isinstance(got, list) else []

    return {"id": m["id"], "job_id": m["job_id"], "clip_id": m["clip_id"], "title": m["title"],
            "targets": _list(m["targets"]), "skipped": _list(m["skipped"]),
            "requires_approval": bool(m["requires_approval"]), "state": m["state"],
            "approval_id": m["approval_id"] or "", "created_at": float(m["created_at"] or 0),
            "updated_at": float(m["updated_at"] or 0)}


def _load(plan_id: str, user: str = None) -> dict:
    user = user or ctx.uid()
    with db.engine.connect() as c:
        got = c.execute(sa.select(db.publish_plans).where(db.publish_plans.c.id == str(plan_id),
                                                          db.publish_plans.c.user_id == user)).first()
    if not got:
        raise LookupError("No publish plan with that id.")
    return _row(got._mapping)


def _set(plan_id: str, **values) -> None:
    values["updated_at"] = time.time()
    with db.engine.begin() as c:
        c.execute(sa.update(db.publish_plans).where(db.publish_plans.c.id == plan_id).values(**values))


def create_plan(job_id: str, clip_id: str, targets, requires_approval: bool = True,
                visibility: str = "", note: str = "") -> dict:
    """Validate targets and save a plan. Nothing is queued yet."""
    job, clip = _clip(job_id, clip_id)
    wanted = _normalize_targets(targets)
    if visibility:
        vis = str(visibility).strip().lower()
        if vis not in ("private", "unlisted", "public"):
            raise ValueError("Visibility must be private, unlisted or public.")
        for t in wanted:
            if not t.get("visibility"):
                t["visibility"] = vis
    eligible, skipped = _evaluate(job, clip, wanted)
    now, pid = time.time(), "pp_" + secrets.token_hex(10)
    state = "ready" if eligible else "blocked"
    with db.engine.begin() as c:
        c.execute(sa.insert(db.publish_plans).values(
            id=pid, user_id=ctx.uid(), job_id=str(job["id"]), clip_id=str(clip["id"]),
            title=str(clip.get("title") or clip.get("hook") or "Clip")[:200],
            targets=json.dumps(eligible), skipped=json.dumps(skipped),
            requires_approval=bool(requires_approval), state=state, approval_id="", created_at=now, updated_at=now))
    ctx.bump()
    out = _row(_load(pid))
    out.update(note=note, message=("Plan is ready." if eligible else "No target is eligible to be scheduled."))
    return out


def validate_plan(plan_id: str) -> dict:
    """Check the plan again against current account, mode and media state."""
    plan = _load(plan_id)
    job, clip = _clip(plan["job_id"], plan["clip_id"])
    wanted = [{k: t.get(k) for k in ("account_id", "platform", "scheduled_at", "visibility")}
              for t in plan["targets"] + plan["skipped"]]
    eligible, skipped = _evaluate(job, clip, wanted)
    state = "ready" if eligible else "blocked"
    if plan["state"] in ("awaiting_approval", "executing") and eligible:
        state = plan["state"]
    _set(plan_id, targets=json.dumps(eligible), skipped=json.dumps(skipped), state=state)
    return status(plan_id)


def request_approval(plan_id: str, note: str = "", asked_by: str = "") -> dict:
    """Ask the owner to approve the clip for every currently eligible target account."""
    plan = _load(plan_id)
    job, clip = _clip(plan["job_id"], plan["clip_id"])
    wanted = [{k: t.get(k) for k in ("account_id", "platform", "scheduled_at", "visibility")}
              for t in plan["targets"] + plan["skipped"]]
    eligible, skipped = _evaluate(job, clip, wanted)
    if not eligible:
        raise ValueError("No target in this plan is eligible, so there is nothing to approve.")
    asked = approvals.request(job["id"], clip["id"], accounts=",".join(t["account_id"] for t in eligible),
                              note=note or f"Publish plan {plan_id}", asked_by=asked_by or "Publish plan")
    _set(plan_id, targets=json.dumps(eligible), skipped=json.dumps(skipped), approval_id=str(asked.get("id") or ""),
         state="awaiting_approval")
    out = status(plan_id)
    out["approval"] = asked
    return out


def execute_plan(plan_id: str) -> dict:
    """Queue one independent post per eligible target that has an approval covering it."""
    plan = _load(plan_id)
    job, clip = _clip(plan["job_id"], plan["clip_id"])
    wanted = [{k: t.get(k) for k in ("account_id", "platform", "scheduled_at", "visibility")}
              for t in plan["targets"] + plan["skipped"]]
    eligible, skipped = _evaluate(job, clip, wanted)
    if not eligible:
        raise ValueError("No target in this plan is eligible to be scheduled.")
    approved, refused = [], []
    for t in eligible:
        ok, why = approvals.can_publish(job["id"], clip["id"], account=t["account_id"])
        if ok:
            approved.append(t)
        else:
            refused.append({"account_id": t["account_id"], "platform": t.get("platform", ""),
                            "scheduled_at": t.get("scheduled_at") or 0.0, "visibility": t.get("visibility") or "",
                            "reason_code": "APPROVAL_REQUIRED", "reason": why, "category": "blocked"})
    if not approved:
        raise ValueError("No target has an approval yet: " + (refused[0]["reason"] if refused else "ask for approval first."))
    made_rows = []
    now = time.time()
    for t in approved:
        aid = t["account_id"]
        vis = t.get("visibility") or ""
        at = t.get("scheduled_at") or None
        key = idempotency_key(ctx.uid(), job["id"], clip["id"], aid, t.get("platform") or "", t.get("scheduled_at") or 0)
        with db.engine.connect() as c:
            dup = c.execute(sa.select(db.publish_jobs).where(
                db.publish_jobs.c.user_id == ctx.uid(), db.publish_jobs.c.idempotency_key == key)).first()
        if dup:
            refused.append({"account_id": aid, "platform": t.get("platform", ""),
                            "scheduled_at": t.get("scheduled_at") or 0.0, "visibility": t.get("visibility") or "",
                            "reason_code": "DUPLICATE_JOB",
                            "reason": "This clip already has a publish job for this account and time.",
                            "category": "duplicate"})
            continue
        if at and at <= now:
            at = None
        try:
            made = posting.enqueue(job, clip, [aid], at=at, visibility=vis)
        except ValueError as e:
            refused.append({"account_id": aid, "platform": t.get("platform", ""),
                            "scheduled_at": t.get("scheduled_at") or 0.0, "visibility": t.get("visibility") or "",
                            "reason_code": "ENQUEUE_REFUSED",
                            "reason": str(e)[:200], "category": "blocked"})
            continue
        if not made:
            refused.append({"account_id": aid, "platform": t.get("platform", ""),
                            "scheduled_at": t.get("scheduled_at") or 0.0, "visibility": t.get("visibility") or "",
                            "reason_code": "NOT_QUEUED",
                            "reason": "The account is paused, disconnected or already has this clip queued.",
                            "category": "skipped"})
            continue
        p = made[0]
        jid = "pj_" + secrets.token_hex(10)
        key = idempotency_key(ctx.uid(), job["id"], clip["id"], aid, t.get("platform") or p.get("platform") or "",
                              t.get("scheduled_at") or 0)
        with db.engine.begin() as c:
            c.execute(sa.insert(db.publish_jobs).values(
                id=jid, plan_id=plan_id, user_id=ctx.uid(), post_id=str(p.get("id") or ""), account_id=aid,
                platform=str(t.get("platform") or p.get("platform") or ""), scheduled_at=float(p.get("due_at") or now),
                visibility=vis, state="scheduled", last_error_code="", idempotency_key=key, created_at=now,
                updated_at=now))
        made_rows.append({"id": jid, "account_id": aid, "post_id": p.get("id"), "due_at": p.get("due_at"),
                          "idempotency_key": key})
    all_skipped = list(plan["skipped"]) + refused
    # targets that were eligible but refused now appear in skipped; approved ones stay as targets
    remaining = [t for t in eligible if t["account_id"] in {m["account_id"] for m in made_rows}]
    _set(plan_id, targets=json.dumps(remaining), skipped=json.dumps(all_skipped[:500]),
         state="executing" if made_rows else "blocked")
    out = status(plan_id)
    out["queued"] = made_rows
    return out


def _job_rows(plan_id: str) -> list:
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.publish_jobs).where(db.publish_jobs.c.plan_id == plan_id)
                         .order_by(db.publish_jobs.c.created_at.asc())).all()
    return [dict(r._mapping) for r in rows]


def _post_state(post: dict) -> str:
    if not post:
        return "missing"
    status = str(post.get("status") or "")
    if status == "scheduled":
        return "retrying" if int(post.get("tries") or 0) > 0 else "scheduled"
    if status == "posting":
        return "running"
    if status == "posted" or (status == "posting" and post.get("processing")):
        return "successful"
    if status == "failed":
        return "failed"
    return status or "unknown"


def status(plan_id: str) -> dict:
    """The plan with honest per-target counts. Never reports a batch as simply successful when some failed."""
    plan = _load(plan_id)
    skipped = plan["skipped"]
    jobs_rows = _job_rows(plan_id)
    posts = {p.get("id"): p for p in posting._posts}
    counts = {k: 0 for k in ("total", "eligible", "skipped", "paused", "expired_token", "unsupported", "blocked",
                             "duplicate", "scheduled", "running", "successful", "failed", "retrying", "cancelled",
                             "held", "dry_run", "missing")}
    counts["eligible"] = len(plan["targets"])
    counts["skipped"] = len(skipped)
    counts["total"] = counts["eligible"] + counts["skipped"]
    jobs_out = []
    for j in jobs_rows:
        post = posts.get(j.get("post_id"))
        st = _post_state(post)
        counts[st] = counts.get(st, 0) + 1
        err_code = str((post or {}).get("error_code") or j.get("last_error_code") or "")
        err = str((post or {}).get("error") or "")
        with db.engine.begin() as c:
            c.execute(sa.update(db.publish_jobs).where(db.publish_jobs.c.id == j["id"]).values(
                state=st, last_error_code=err_code[:40], updated_at=time.time()))
        jobs_out.append({"id": j["id"], "account_id": j["account_id"], "platform": j["platform"],
                         "post_id": j["post_id"], "state": st, "error_code": err_code, "error": err[:200],
                         "due_at": j.get("scheduled_at"), "visibility": j.get("visibility") or "",
                         "remote_id": str((post or {}).get("remote_id") or ""), "url": str((post or {}).get("url") or "")})
    for s in skipped:
        cat = str(s.get("category") or "")
        if cat in counts:
            counts[cat] += 1
    done = counts["successful"] + counts["failed"]
    if jobs_out and done == len(jobs_out):
        overall = "completed" if counts["successful"] == len(jobs_out) else (
            "failed" if counts["successful"] == 0 else "partial")
    elif counts["running"]:
        overall = "running"
    elif jobs_out:
        overall = "scheduled"
    else:
        overall = "blocked" if plan["state"] == "blocked" else plan["state"]
    if plan["state"] != overall and overall in ("completed", "partial", "failed", "running"):
        _set(plan_id, state=overall)
    return {**_row({**plan, "state": overall}), "counts": counts, "jobs": jobs_out,
            "partial_success": overall == "partial"}


def retry_job(plan_id: str, account_id: str = "", post_id: str = "") -> dict:
    """Retry one failed publish job in the plan."""
    plan = _load(plan_id)
    rows = _job_rows(plan_id)
    row = next((j for j in rows if (post_id and j.get("post_id") == post_id)
                or (account_id and j.get("account_id") == account_id)), None)
    if not row:
        raise LookupError("No publish job for that account in this plan.")
    posting.retry(str(row.get("post_id") or ""))
    with db.engine.begin() as c:
        c.execute(sa.update(db.publish_jobs).where(db.publish_jobs.c.id == row["id"]).values(
            state="scheduled", last_error_code="", updated_at=time.time()))
    _set(plan_id, state="executing")
    return status(plan_id)


def list_plans(limit: int = 50, user: str = None) -> list:
    user = user or ctx.uid()
    limit = max(1, min(int(limit or 50), 200))
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.publish_plans).where(db.publish_plans.c.user_id == user)
                         .order_by(db.publish_plans.c.created_at.desc()).limit(limit)).all()
    out = []
    for r in rows:
        plan = _row(r._mapping)
        out.append({k: plan[k] for k in ("id", "job_id", "clip_id", "title", "state", "requires_approval",
                                         "created_at", "updated_at")} |
                   {"target_count": len(plan["targets"]), "skipped_count": len(plan["skipped"])})
    return out
