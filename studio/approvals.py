"""Approvals before publishing: an agent asks, the owner decides, and a changed clip loses its approval.

A request is a snapshot of exactly what would be posted: the clip's title, description, hashtags, heading and
times, and the accounts it would go to. The snapshot is hashed. An approval counts only while the clip still
matches that hash, so changing the text or moving the clip after approval needs a new decision.

An agent can ask and read the answer. Only the owner can approve or reject: those routes sit on the dashboard's
own address, which an agent token cannot reach. Nothing here posts anything. Publishing must ask `can_publish`
first, and a waiting request is never a yes: after KEEP_DAYS it is expired.
"""
import hashlib
import json
import secrets
import time

import sqlalchemy as sa

from . import campaign_rules, ctx, db, events, jobs, workflow

KEEP_DAYS = 14
STATES = ("waiting", "approved", "rejected", "expired")
AUTO = "Auto policy"                      # asked_by for an approval the owner's saved policy gave


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _snapshot(job: dict, clip: dict) -> dict:
    """Exactly what would be posted, as text and times. Nothing else is approved."""
    return {"job": str(job.get("id") or ""), "clip": str(clip.get("id") or ""),
            "title": str(clip.get("title") or "")[:100],
            "description": str(clip.get("description") or "")[:2000],
            "hashtags": [str(t)[:40] for t in (clip.get("hashtags") or [])][:12],
            "heading": str(clip.get("hook") or "")[:100],
            "start": round(float(clip.get("start") or 0), 2), "end": round(float(clip.get("end") or 0), 2)}


def _hash(snap: dict) -> str:
    return hashlib.sha256(json.dumps(snap, sort_keys=True).encode("utf-8")).hexdigest()


def _accounts(text) -> list:
    return [a for a in str(text or "").split(",") if a]


def _covers(accounts: list, account: str = None) -> bool:
    """An approval with no accounts covers any account; one that names accounts covers only those."""
    return not account or not accounts or account in accounts


def _overlaps(a: list, b: list) -> bool:
    """Do two asks share any account? A list with no accounts means every account."""
    return not a or not b or bool(set(a) & set(b))


def _artifact_fields(job: dict, clip: dict) -> tuple:
    rec = workflow.record_clip_artifact(job, clip)
    return (rec.get("artifact_id", ""), rec.get("artifact_hash", ""),
            int(rec.get("artifact_version") or clip.get("version") or 0))


def _rules_binding(job: dict) -> tuple:
    """(version, hash) of the campaign rules this clip is checked against now. Empty when there is no campaign."""
    key = str((job or {}).get("campaign") or "")
    if not key:
        return 0, ""
    try:
        b = campaign_rules.binding(key, user=(job or {}).get("user") or None)
        return int(b["rules_version"]), str(b["rules_hash"])
    except Exception:  # noqa: BLE001 - a missing rules file never invents a rule
        return 0, ""


def _rules_problem(row, job: dict) -> str:
    """Why this approval was made under old campaign rules, or '' when the rules are still the same."""
    key = str((job or {}).get("campaign") or "")
    if not key:
        return ""
    version, digest = _rules_binding(job)
    if int(row.get("rules_version") or 0) != version or str(row.get("rules_hash") or "") != digest:
        return "Campaign rules changed after this was approved, so it needs a new approval."
    return ""


def _brand_kit_problem(job: dict, clip: dict) -> str:
    """Why the brand kit used by this clip is stale, rejected or changed, or '' when it still matches."""
    bk = (clip or {}).get("brand_kit") or {}
    if not isinstance(bk, dict) or not bk.get("id"):
        return ""
    try:
        from . import brand_kits
        uid = (job or {}).get("user") or ctx.uid()
        with ctx.as_user(uid):
            kit = brand_kits.get(str(bk.get("id")))
    except Exception:  # noqa: BLE001 - a missing kit never passes as approved
        return "The brand kit used for this clip is no longer available, so the clip needs a new review."
    if kit.get("status") not in ("approved", "ready_to_apply", "manual_setup_required"):
        return "The brand kit used for this clip is no longer approved, so the clip needs a new approval."
    if str(kit.get("kit_hash") or "") != str(bk.get("hash") or ""):
        return "The brand kit changed after this clip was approved, so it needs a new approval."
    camp = kit.get("campaign") or {}
    if int(camp.get("rules_version") or 0) != int(bk.get("rules_version") or 0) or \
            str(camp.get("rules_hash") or "") != str(bk.get("rules_hash") or ""):
        return "The campaign rules for this brand kit changed, so the clip needs a new approval."
    try:
        brand_kits._check_rules_current(kit, (job or {}).get("user") or ctx.uid())
    except ValueError as e:
        return str(e)
    return ""


def _clip(job_id: str, clip_id: str):
    job = jobs.get(job_id)
    if not job:
        raise LookupError(job_id)
    clip = next((c for c in job.get("clips") or [] if c.get("id") == clip_id), None)
    if not clip:
        raise LookupError(clip_id)
    return job, clip


def _state(row, now: float) -> str:
    """A waiting request nobody answered for KEEP_DAYS is expired: silence is not a yes."""
    state = str(row["state"] or "waiting")
    if state == "waiting" and now - float(row["created_at"] or 0) > KEEP_DAYS * 86400:
        return "expired"
    return state


def _artifact_problem(row, job: dict, clip: dict) -> str:
    """Why the stored approval media hash/version no longer matches the clip file now, or '' when it matches."""
    cur_hash, _, cur_ver, _ = workflow.clip_media_state(job, clip)
    stored_hash = str(row.get("artifact_hash") or "")
    stored_ver = int(row.get("artifact_version") or 0)
    if stored_ver and cur_ver != stored_ver:
        return "The clip version changed after it was approved, so it needs a new approval."
    if stored_hash == cur_hash:
        return ""
    if not stored_hash:
        return "The old approval did not store the clip file hash, so this clip needs a new approval."
    if not cur_hash:
        return "The clip file is missing after it was approved, so it needs a new approval."
    return "The clip file changed after it was approved, so it needs a new approval."


def _row(row, now: float = None) -> dict:
    """One request as a person or an agent reads it, with whether the clip still matches what was approved."""
    now = time.time() if now is None else now
    state = _state(row, now)
    snapshot_ok, artifact_problem, rules_problem, kit_problem = False, "", "", ""
    try:
        job, clip = _clip(row["job_id"], row["clip_id"])
        snapshot_ok = _hash(_snapshot(job, clip)) == row["text_hash"]
        if state == "approved":
            artifact_problem = _artifact_problem(row, job, clip)
            rules_problem = _rules_problem(row, job)
            kit_problem = _brand_kit_problem(job, clip)
    except LookupError:
        snapshot_ok = False
    still = snapshot_ok and not artifact_problem and not rules_problem and not kit_problem
    expires_at = row.get("expires_at")
    if expires_at is None and state == "waiting":
        expires_at = row["created_at"] + KEEP_DAYS * 86400
    return {"id": row["id"], "job_id": row["job_id"], "clip_id": row["clip_id"], "title": row["title"],
            "accounts": _accounts(row["accounts"]), "state": state,
            "asked_by": row["asked_by"], "note": row["note"],
            "created_at": row["created_at"], "created_at_text": _iso(row["created_at"]),
            "decided_at": row["decided_at"], "still_matches": still,
            "artifact_matches": not artifact_problem, "artifact_reason": artifact_problem,
            "rules_version": int(row.get("rules_version") or 0), "rules_hash": row.get("rules_hash") or "",
            "rules_matches": not rules_problem, "rules_reason": rules_problem,
            "brand_kit_matches": not kit_problem, "brand_kit_reason": kit_problem,
            "can_publish": state == "approved" and still,
            "auto": str(row["asked_by"] or "").startswith(AUTO),
            "artifact_id": row.get("artifact_id") or "",
            "artifact_hash": row.get("artifact_hash") or "",
            "artifact_version": row.get("artifact_version") or 0,
            "expires_at": expires_at,
            "what": json.loads(row["snapshot"] or "{}")}


def request(job_id: str, clip_id: str, accounts: str = "", note: str = "", asked_by: str = "",
            now: float = None) -> dict:
    """Ask the owner to approve this clip as it is now. Asking twice about the same unchanged clip is one request."""
    now = time.time() if now is None else now
    job, clip = _clip(job_id, clip_id)
    if clip.get("status") != "done":
        raise ValueError("That clip is not made yet, so there is nothing to approve.")
    snap = _snapshot(job, clip)
    h = _hash(snap)
    accts = ",".join(sorted({a.strip()[:60] for a in str(accounts or "").split(",") if a.strip()}))[:400]
    title = str(clip.get("title") or clip.get("hook") or "")[:200]
    art_id, art_hash, art_ver = _artifact_fields(job, clip)
    rules_ver, rules_hash = _rules_binding(job)
    expires = now + KEEP_DAYS * 86400
    expired_old = []
    with db.engine.begin() as c:
        waiting = c.execute(sa.select(db.approvals).where(
            db.approvals.c.user_id == ctx.uid(), db.approvals.c.job_id == str(job_id),
            db.approvals.c.clip_id == str(clip_id), db.approvals.c.state == "waiting")).all()
        rows = [r._mapping for r in waiting]
        for old in rows:
            if old["text_hash"] == h and old["accounts"] == accts:
                return {**_row(old, now), "already": True}
        for old in rows:
            # A changed clip makes every old ask out of date. The same accounts asked again replace the old ask.
            # An ask about other accounts (same clip) is left alone.
            if old["text_hash"] != h or _overlaps(_accounts(old["accounts"]), _accounts(accts)):
                c.execute(sa.update(db.approvals).where(db.approvals.c.id == old["id"])
                          .values(state="expired", decided_at=now))
                expired_old.append(old["id"])
        aid = secrets.token_hex(8)
        c.execute(sa.insert(db.approvals).values(
            id=aid, user_id=ctx.uid(), job_id=str(job_id), clip_id=str(clip_id), accounts=accts, title=title,
            snapshot=json.dumps(snap), text_hash=h, state="waiting", asked_by=str(asked_by or "")[:80],
            note=str(note or "")[:400], created_at=now, artifact_id=art_id, artifact_hash=art_hash,
            artifact_version=art_ver, rules_version=rules_ver, rules_hash=rules_hash, expires_at=expires))
    ctx.bump()
    run_id = workflow.run_id_for(job)
    for old_id in expired_old:
        events.emit("approval_expired", user_id=ctx.uid(), run_id=run_id, artifact_id=art_id,
                    detail=f"Approval request {old_id} replaced or expired")
    events.emit("approval_requested", user_id=ctx.uid(), run_id=run_id, artifact_id=art_id,
                detail=f"Approval requested for clip {clip_id}")
    workflow.advance_job(job, "APPROVAL_PENDING", artifact_id=art_id, message="Waiting for the owner's approval")
    return {**_row({"id": aid, "job_id": str(job_id), "clip_id": str(clip_id), "title": title, "accounts": accts,
                    "state": "waiting", "asked_by": str(asked_by or "")[:80], "note": str(note or "")[:400],
                    "created_at": now, "decided_at": None, "snapshot": json.dumps(snap), "text_hash": h,
                    "artifact_id": art_id, "artifact_hash": art_hash, "artifact_version": art_ver,
                    "rules_version": rules_ver, "rules_hash": rules_hash, "expires_at": expires}, now),
            "already": False}


def list_for(state: str = "", limit: int = 50, user: str = None) -> list:
    """This account's requests, newest first, with the ones whose clip changed marked."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.approvals).where(db.approvals.c.user_id == user)
                         .order_by(db.approvals.c.created_at.desc())
                         .limit(max(1, min(int(limit or 50), 200)))).all()
    now = time.time()
    out = [_row(r._mapping, now) for r in rows]
    return [a for a in out if not state or a["state"] == state]


def decide(aid: str, approve: bool, note: str = "", now: float = None) -> dict:
    """The owner's answer. Only a waiting request can be answered, and only once."""
    now = time.time() if now is None else now
    with db.engine.begin() as c:
        got = c.execute(sa.select(db.approvals).where(db.approvals.c.id == aid,
                                                      db.approvals.c.user_id == ctx.uid())).first()
        if not got:
            raise LookupError(aid)
        row = got._mapping
        state = _state(row, now)
        if state != "waiting":
            raise ValueError(f"That request is already {state}.")
        if approve:
            job, clip = _clip(row["job_id"], row["clip_id"])
            rp = _rules_problem(row, job)
            if rp:
                raise ValueError(rp)
            kp = _brand_kit_problem(job, clip)
            if kp:
                raise ValueError(kp)
            problems = campaign_rules.check_clip(job, clip, campaign_key=job.get("campaign"))
            if problems:
                raise ValueError("This clip does not meet the campaign rules: " + problems[0])
        new = "approved" if approve else "rejected"
        c.execute(sa.update(db.approvals).where(db.approvals.c.id == aid)
                  .values(state=new, decided_at=now, decided_by=ctx.uid(),
                          note=(str(note or "")[:400] or row["note"])))
        row = {**dict(row), "state": new, "decided_at": now}
    ctx.bump()
    job = jobs.get(row["job_id"])
    run_id = workflow.run_id_for(job) if job else workflow.run_id_for({"id": row["job_id"]})
    events.emit("approval_decided", user_id=ctx.uid(), run_id=run_id,
                artifact_id=row.get("artifact_id") or "", error_code="" if approve else "APPROVAL_REQUIRED",
                detail=f"Approval {aid} {'approved' if approve else 'rejected'}")
    if job:
        workflow.advance_job(job, "APPROVAL_PENDING", artifact_id=row.get("artifact_id") or "")
        workflow.advance_job(job, "APPROVED" if approve else "REJECTED", artifact_id=row.get("artifact_id") or "",
                             message=f"Approval {new}")
    return _row(row, now)


def state(job_id: str, clip_id: str, user: str = None, account: str = None) -> dict:
    """The newest request for this clip that covers this account (any account when none is given), or None.
    It says whether the clip still matches it."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.approvals).where(
            db.approvals.c.user_id == user, db.approvals.c.job_id == str(job_id),
            db.approvals.c.clip_id == str(clip_id)).order_by(db.approvals.c.created_at.desc())).all()
    for row in rows:
        if _covers(_accounts(row._mapping["accounts"]), account):
            return _row(row._mapping)
    return None


def auto_approve(job_id: str, clip_id: str, accounts: str = "", note: str = "", user: str = None,
                 now: float = None) -> dict:
    """Approve a clip under the owner's saved policy. It keeps the same snapshot and hash as a normal approval.
    Only the in-app loop calls this, after checking the owner's policy; no agent token can reach this function."""
    now = time.time() if now is None else now
    user = user or ctx.uid()
    job, clip = _clip(job_id, clip_id)
    if clip.get("status") != "done":
        raise ValueError("That clip is not made yet, so there is nothing to approve.")
    snap = _snapshot(job, clip)
    h = _hash(snap)
    accts = ",".join(sorted({a.strip()[:60] for a in str(accounts or "").split(",") if a.strip()}))[:400]
    title = str(clip.get("title") or clip.get("hook") or "")[:200]
    art_id, art_hash, art_ver = _artifact_fields(job, clip)
    problems = campaign_rules.check_clip(job, clip, campaign_key=job.get("campaign"))
    if problems:
        raise ValueError("This clip does not meet the campaign rules: " + problems[0])
    kp = _brand_kit_problem(job, clip)
    if kp:
        raise ValueError(kp)
    rules_ver, rules_hash = _rules_binding(job)
    expired_old = []
    with db.engine.begin() as c:
        rows = [r._mapping for r in c.execute(sa.select(db.approvals).where(
            db.approvals.c.user_id == user, db.approvals.c.job_id == str(job_id),
            db.approvals.c.clip_id == str(clip_id))).all()]
        for old in rows:
            if old["state"] == "approved" and old["text_hash"] == h and old["accounts"] == accts:
                return {**_row(old, now), "already": True}
        for old in rows:                    # an old ask or auto-approval for a changed clip or the same accounts is out of date
            if old["state"] in ("waiting", "approved") and (old["text_hash"] != h
                                                             or _overlaps(_accounts(old["accounts"]), _accounts(accts))):
                c.execute(sa.update(db.approvals).where(db.approvals.c.id == old["id"])
                          .values(state="expired", decided_at=now))
                expired_old.append(old["id"])
        aid = secrets.token_hex(8)
        c.execute(sa.insert(db.approvals).values(
            id=aid, user_id=user, job_id=str(job_id), clip_id=str(clip_id), accounts=accts, title=title,
            snapshot=json.dumps(snap), text_hash=h, state="approved", asked_by=AUTO,
            note=str(note or "")[:400], created_at=now, decided_at=now, decided_by=user,
            artifact_id=art_id, artifact_hash=art_hash, artifact_version=art_ver,
            rules_version=rules_ver, rules_hash=rules_hash, expires_at=None))
    ctx.bump(user)
    run_id = workflow.run_id_for(job)
    for old_id in expired_old:
        events.emit("approval_expired", user_id=user, run_id=run_id, artifact_id=art_id,
                    detail=f"Approval {old_id} replaced or expired")
    events.emit("approval_decided", user_id=user, run_id=run_id, artifact_id=art_id,
                detail=f"Approval {aid} auto-approved by policy")
    workflow.advance_job(job, "APPROVAL_PENDING", artifact_id=art_id)
    workflow.advance_job(job, "APPROVED", artifact_id=art_id, message="Auto-approved by policy")
    return {**_row({"id": aid, "job_id": str(job_id), "clip_id": str(clip_id), "title": title, "accounts": accts,
                    "state": "approved", "asked_by": AUTO, "note": str(note or "")[:400], "created_at": now,
                    "decided_at": now, "snapshot": json.dumps(snap), "text_hash": h,
                    "artifact_id": art_id, "artifact_hash": art_hash, "artifact_version": art_ver,
                    "rules_version": rules_ver, "rules_hash": rules_hash,
                    "expires_at": None}, now), "already": False}


def invalidate(job_id: str, clip_id: str, user: str = None, now: float = None, reason: str = "") -> int:
    """Make every waiting or approved request for this clip out of date, for example when it is being made again.
    Returns how many requests were changed. The clip must get a new owner decision before it can be posted."""
    now = time.time() if now is None else now
    user = user or ctx.uid()
    note = str(reason or "The clip changed and needs a new approval.")[:400]
    with db.engine.begin() as c:
        rows = [r._mapping for r in c.execute(sa.select(db.approvals).where(
            db.approvals.c.user_id == user, db.approvals.c.job_id == str(job_id),
            db.approvals.c.clip_id == str(clip_id),
            db.approvals.c.state.in_(("waiting", "approved")))).all()]
        for row in rows:
            c.execute(sa.update(db.approvals).where(db.approvals.c.id == row["id"])
                      .values(state="expired", decided_at=now, note=note))
    ctx.bump(user)
    return len(rows)


def withdraw(aid: str, note: str = "", user: str = None, now: float = None) -> dict:
    """The owner takes back an auto-approved clip before it goes out. Only an auto approval can be withdrawn."""
    now = time.time() if now is None else now
    user = user or ctx.uid()
    with db.engine.begin() as c:
        got = c.execute(sa.select(db.approvals).where(db.approvals.c.id == aid,
                                                      db.approvals.c.user_id == user)).first()
        if not got:
            raise LookupError(aid)
        row = got._mapping
        if not str(row["asked_by"] or "").startswith(AUTO):
            raise ValueError("Only an auto-approved clip can be withdrawn. Answer a waiting request with Approve or Reject.")
        state = _state(row, now)
        if state != "approved":
            raise ValueError(f"That approval is {state}, so there is nothing to withdraw.")
        text = str(note or "")[:400] or "Withdrawn by you"
        c.execute(sa.update(db.approvals).where(db.approvals.c.id == aid)
                  .values(state="rejected", decided_at=now, decided_by=user, note=text))
        row = {**dict(row), "state": "rejected", "decided_at": now, "note": text}
    ctx.bump(user)
    events.emit("approval_decided", user_id=user, run_id=workflow.run_id_for({"id": row["job_id"]}),
                artifact_id=row.get("artifact_id") or "", detail=f"Auto approval {aid} withdrawn")
    job = jobs.get(row["job_id"])
    if job:
        workflow.advance_job(job, "MANUAL_REVIEW", artifact_id=row.get("artifact_id") or "",
                             message="Auto approval withdrawn")
    return _row(row, now)


def auto_today(user: str, account: str, now: float = None) -> int:
    """How many clips the policy already auto-approved today for this account (one day in UTC)."""
    now = time.time() if now is None else now
    start = now - (now % 86400)
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.approvals).where(
            db.approvals.c.user_id == user, db.approvals.c.state == "approved",
            db.approvals.c.asked_by == AUTO, db.approvals.c.created_at >= start)).all()
    return sum(1 for r in rows if account in _accounts(r._mapping["accounts"]))


def by_id(aid: str, user: str = None) -> dict:
    user = user or ctx.uid()
    with db.engine.connect() as c:
        got = c.execute(sa.select(db.approvals).where(db.approvals.c.id == aid,
                                                      db.approvals.c.user_id == user)).first()
    return _row(got._mapping) if got else None


def can_publish(job_id: str, clip_id: str, user: str = None, account: str = None) -> tuple:
    """(may this clip be posted now, and why not). Publishing must ask this first, and nothing is uploaded
    without it. When an account is given, only a request that covers it counts, so asking about one account
    never cancels another account's approval."""
    a = state(job_id, clip_id, user, account)
    if not a:
        other = state(job_id, clip_id, user)
        if other and other["accounts"]:
            return False, "The approval was for other accounts: " + ", ".join(other["accounts"]) + "."
        return False, "No approval was asked for this clip."
    if a["state"] != "approved":
        return False, f"The approval is {a['state']}."
    if a.get("artifact_reason"):
        return False, a["artifact_reason"]
    if a.get("rules_reason"):
        return False, a["rules_reason"]
    if a.get("brand_kit_reason"):
        return False, a["brand_kit_reason"]
    if not a["still_matches"]:
        return False, "The clip changed after it was approved, so it needs a new approval."
    job = jobs.get(job_id)
    if job:
        clip = next((c for c in job.get("clips") or [] if c.get("id") == clip_id), None)
        if clip:
            problems = campaign_rules.check_clip(job, clip, account=account, campaign_key=job.get("campaign"))
            if problems:
                return False, problems[0]
    return True, ""
