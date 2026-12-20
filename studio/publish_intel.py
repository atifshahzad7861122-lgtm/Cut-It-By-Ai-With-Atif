"""Publishing intelligence: is the queue ready, what blocks each post, and when did past posts do best?

This module reads only what PeakCut already saved on this computer. It does not open a link, upload, post or ask
a platform for views. Views are used only when a platform reported them; a post with no reported count is not
guessed. A time-of-day suggestion needs at least `min_sample` posted videos with reported views in one group,
otherwise it says there is not enough data. The comparisons are not proof of cause.
"""
import time

from . import accounts, approvals, posting

_DAYPARTS = (("00:00-05:59", 0, 6), ("06:00-11:59", 6, 12), ("12:00-17:59", 12, 18), ("18:00-23:59", 18, 24))
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _views(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def account_health(user: str = None) -> dict:
    """Each connected account and whether posting can go out now, based on saved queue and approval state."""
    from . import ctx
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        accs = accounts.list_accounts()
        settings = accounts.settings()
        paused = bool(settings.get("paused"))
        day_limit = int(settings.get("day_limit", 3))
        posts = posting._mine()
        rows, warnings = [], []
        if not accs:
            warnings.append("No social account is connected, so nothing can be queued or posted.")
        if paused:
            warnings.append("Posting is paused for all accounts.")
        for a in accs:
            mine = [p for p in posts if p.get("account") == a["id"]]
            queued = sorted((p for p in mine if p.get("status") in posting.OPEN), key=lambda p: p.get("due_at") or 0)
            failed = [p for p in mine if p.get("status") == "failed"]
            posted = [p for p in mine if p.get("status") == "posted"]
            blocked = []
            for p in queued:
                ok, why = approvals.can_publish(p.get("job"), p.get("clip"), user=uid, account=a["id"])
                if not ok:
                    blocked.append({"post_id": p.get("id"), "job_id": p.get("job"), "clip_id": p.get("clip"),
                                    "title": p.get("title") or "", "reason": why})
            next_due = min((p.get("due_at") or 0 for p in queued if p.get("status") == "scheduled"), default=0)
            last_post = max((p.get("posted_at") or 0 for p in posted), default=0)
            notes = []
            if blocked:
                notes.append(f"{len(blocked)} waiting post(s) need approval or a matching clip before upload.")
            if failed:
                notes.append(f"{len(failed)} post(s) failed; open Publishing to read why.")
            if a["platform"] == "tiktok":
                notes.append("TikTok view counts are not collected yet; analytics count them as not reported.")
            rows.append({"id": a["id"], "name": a.get("name") or a["id"], "platform": a["platform"],
                         "platform_name": accounts.PLATFORM_NAMES.get(a["platform"], a["platform"]),
                         "connected": True, "paused": paused, "day_limit": day_limit,
                         "waiting": len(queued), "blocked_waiting": len(blocked), "blocked": blocked,
                         "failed": len(failed), "posted": len(posted),
                         "next_due_at": next_due, "last_post_at": last_post,
                         "ready": not paused and not blocked, "warnings": notes})
    return {"checked_at": time.time(), "paused": paused, "accounts": rows, "warnings": warnings,
            "basis": "Reads this account's connected accounts, saved queue and approval state. Nothing is sent."}


def queue_report(user: str = None, limit: int = 50) -> dict:
    """Waiting and failed posts with their plain reason, so the owner can see what stops each one."""
    from . import ctx
    uid = user or ctx.uid()
    try:
        limit = max(1, min(200, int(limit or 50)))
    except (TypeError, ValueError):
        raise ValueError("limit must be a whole number.") from None
    with ctx.as_user(uid):
        mine = posting._mine()
        waiting = sorted((p for p in mine if p.get("status") in posting.OPEN), key=lambda p: p.get("due_at") or 0)
        failed = sorted((p for p in mine if p.get("status") == "failed"),
                        key=lambda p: -(p.get("posted_at") or p.get("due_at") or 0))
        rows, ready, waiting_approval = [], 0, 0
        for i, p in enumerate(waiting):
            ok, why = approvals.can_publish(p.get("job"), p.get("clip"), user=uid, account=p.get("account"))
            if ok:
                ready += 1
            else:
                waiting_approval += 1
            if i >= limit:
                continue
            rows.append({"id": p.get("id"), "job_id": p.get("job"), "clip_id": p.get("clip"),
                         "title": p.get("title") or "", "creator": p.get("creator") or "",
                         "campaign": p.get("campaign") or "", "account": p.get("account"),
                         "account_name": p.get("account_name") or "", "platform": p.get("platform") or "",
                         "status": p.get("status"), "due_at": p.get("due_at") or 0,
                         "can_publish": ok, "reason": why or "", "views": _views(p.get("views"))})
        for p in failed[:limit]:
            rows.append({"id": p.get("id"), "job_id": p.get("job"), "clip_id": p.get("clip"),
                         "title": p.get("title") or "", "creator": p.get("creator") or "",
                         "campaign": p.get("campaign") or "", "account": p.get("account"),
                         "account_name": p.get("account_name") or "", "platform": p.get("platform") or "",
                         "status": "failed", "due_at": p.get("due_at") or 0,
                         "error": p.get("error") or "", "error_code": p.get("error_code") or "",
                         "unknown_outcome": bool(p.get("unknown_outcome")),
                         "can_retry": not bool(p.get("unknown_outcome")), "views": _views(p.get("views"))})
    return {"checked_at": time.time(), "rows": rows,
            "summary": {"waiting": len(waiting), "ready": ready, "waiting_approval": waiting_approval,
                        "failed": len(failed), "unknown_outcome": sum(1 for p in failed if p.get("unknown_outcome")),
                        "next_due_at": min((p.get("due_at") or 0 for p in waiting), default=0)},
            "basis": "Each waiting post is checked with approvals.can_publish as it is now. A blocked post stays "
                     "in the queue and is checked again later."}


def best_times(days: int = 90, min_sample: int = 3, platform: str = "", user: str = None) -> dict:
    """Which local day parts and weekdays had the highest average reported views, with sample sizes shown."""
    from . import ctx
    try:
        days = max(1, min(365, int(days or 90)))
    except (TypeError, ValueError):
        raise ValueError("days must be a whole number from 1 to 365.") from None
    try:
        min_sample = max(2, min(50, int(min_sample or 3)))
    except (TypeError, ValueError):
        raise ValueError("min_sample must be a whole number.") from None
    platform = str(platform or "").strip().lower()
    uid = user or ctx.uid()
    now = time.time()
    since = now - days * 86400
    with ctx.as_user(uid):
        posts = posting._mine()
    dayparts, weekdays = {}, {}
    sample, reported = 0, 0
    for p in posts:
        if p.get("status") != "posted":
            continue
        at = p.get("posted_at") or 0
        if not at or at < since:
            continue
        if platform and (p.get("platform") or "").lower() != platform:
            continue
        sample += 1
        v = _views(p.get("views"))
        if v is None:
            continue
        reported += 1
        lt = time.localtime(at)
        hour = lt.tm_hour
        part = next(name for name, lo, hi in _DAYPARTS if lo <= hour < hi)
        wd = _WEEKDAYS[lt.tm_wday]
        for bucket, key in ((dayparts, part), (weekdays, wd)):
            row = bucket.setdefault(key, {"posts": 0, "views": 0})
            row["posts"] += 1
            row["views"] += v

    def rows(bucket, order):
        out = []
        for name in order:
            if name not in bucket:
                continue
            r = bucket[name]
            n = r["posts"]
            out.append({"name": name, "reported_posts": n, "reported_views": r["views"],
                        "avg_views": round(r["views"] / n, 1) if n else None,
                        "enough_data": n >= min_sample})
        out.sort(key=lambda r: (-(r["enough_data"]), -(r["avg_views"] or 0), r["name"]))
        return out

    day_rows = rows(dayparts, [x[0] for x in _DAYPARTS])
    week_rows = rows(weekdays, _WEEKDAYS)
    picks = [{"kind": "daypart", **r} for r in day_rows if r["enough_data"]][:2]
    picks += [{"kind": "weekday", **r} for r in week_rows if r["enough_data"]][:1]
    note = ("Not enough reported posts yet to suggest a time." if not picks else
            f"Only groups with at least {min_sample} posted videos that have a reported view count are shown. "
            "These are comparisons from your own posts, not proof that the time caused the views.")
    return {"window_days": days, "platform": platform, "minimum_posts": min_sample,
            "checked_at": now, "sample_posts": sample, "reported_posts": reported,
            "dayparts": day_rows, "weekdays": week_rows, "recommendations": picks[:3],
            "enough_data": bool(picks), "note": note}


def preflight(job_id: str, clip_id: str, accounts_text: str = "", user: str = None) -> dict:
    """Before queueing: may this clip go to each account now, and what still blocks it? Changes nothing."""
    from . import ctx, jobs, learning
    uid = user or ctx.uid()
    job_id, clip_id = str(job_id or ""), str(clip_id or "")
    if not job_id or not clip_id:
        raise ValueError("Give the video id and the clip id.")
    with ctx.as_user(uid):
        job = jobs.get(job_id)
        if not job:
            raise LookupError(job_id)
        clip = next((c for c in (job.get("clips") or []) if isinstance(c, dict) and c.get("id") == clip_id), None)
        if not clip:
            raise LookupError(clip_id)
        if clip.get("status") != "done":
            raise ValueError("That clip is not made yet, so there is nothing to post.")
        health = account_health(uid)
        by_id = {a["id"]: a for a in health["accounts"]}
        wanted = [x.strip() for x in str(accounts_text or "").split(",") if x.strip()]
        if wanted:
            unknown = [x for x in wanted if x not in by_id]
            if unknown:
                raise ValueError("No connected account with that id: " + ", ".join(unknown[:3]))
            ids = wanted
        else:
            ids = [a["id"] for a in health["accounts"]]
        rows = []
        for aid in ids:
            a = by_id[aid]
            ok, why = approvals.can_publish(job_id, clip_id, user=uid, account=aid)
            notes = list(a.get("warnings") or [])
            if why and why not in notes:
                notes.append(why)
            rows.append({"account": aid, "name": a["name"], "platform": a["platform"],
                         "platform_name": a["platform_name"], "connected": True,
                         "can_publish": ok, "reason": why or "", "ready": bool(ok and not a["paused"]),
                         "next_due_at": a["next_due_at"], "warnings": notes})
        learn = learning.summary(user=uid)
    ready_ids = [r["account"] for r in rows if r["ready"]]
    return {"checked_at": time.time(), "job_id": job_id, "clip_id": clip_id,
            "title": str(clip.get("title") or clip.get("hook") or "")[:200],
            "accounts": rows, "ready_accounts": ready_ids, "can_schedule": bool(ready_ids),
            "learning": {"available": bool(learn.get("suggestions")),
                         "suggestions": list(learn.get("suggestions") or [])[:5]},
            "basis": "Each account is checked with approvals.can_publish and its saved queue. Nothing is queued "
                     "or uploaded here."}


def intelligence(days: int = 90, user: str = None) -> dict:
    """One read for the Publishing page: account health, blocked queue items, best times and learned tips."""
    from . import ctx, learning
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        health = account_health(uid)
        queue = queue_report(user=uid, limit=50)
        times = best_times(days=days, user=uid)
        learn = learning.summary(days=days, user=uid)
    warnings = list(health["warnings"])
    for a in health["accounts"]:
        for note in a.get("warnings") or []:
            if note not in warnings:
                warnings.append(note)
    return {"checked_at": time.time(), "accounts": health["accounts"], "account_warnings": warnings,
            "queue": queue, "best_times": times,
            "learning": {"saved": bool(learn.get("saved")), "suggestions": learn.get("suggestions") or [],
                         "sample": learn.get("sample") or {}, "generated_at": learn.get("generated_at")},
            "basis": "Reads local account, queue, approval and post history data. It does not upload or contact a "
                     "platform."}
