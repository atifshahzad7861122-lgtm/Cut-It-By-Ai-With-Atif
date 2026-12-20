"""How the posts did: what went out, what the platforms reported, and what it may have earned.

Views are only the counts the platforms reported for a post. A post with no reported count is left out of the
view totals and counted as "not reported": PeakCut does not guess a number from how old a post is or from its
streamer. Money is the same four separate numbers as `earnings.summary`: views feed an estimate only for real
campaigns that have a rate; confirmed and paid come from evidence the owner recorded.
"""
import time

from . import approvals, ctx, earnings, posting

PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}


def _views(value):
    """The count a platform reported, or None when it reported none."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _day(t) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _add(bucket: dict, key: str, p: dict) -> None:
    """Count one post into a group: posted ones with the views their platform reported, failed ones, waiting ones."""
    r = bucket.setdefault(key, {"posted": 0, "views": 0, "not_reported": 0, "failed": 0, "waiting": 0})
    state = p.get("status")
    if state == "posted":
        r["posted"] += 1
        v = _views(p.get("views"))
        if v is None:
            r["not_reported"] += 1
        else:
            r["views"] += v
    elif state == "failed":
        r["failed"] += 1
    elif state in posting.OPEN:
        r["waiting"] += 1


def summary(days: int = 14, user: str = None) -> dict:
    """The posting record: counts, reported views by platform, streamer and campaign, the best posts, and money."""
    try:
        days = int(days or 14)
    except (TypeError, ValueError):
        raise ValueError("Give the number of days as a whole number, from 1 to 90.") from None
    days = max(1, min(days, 90))
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        posts = posting._mine()
        money = earnings.summary(uid)
        creator_names = {c["id"]: c["name"] for c in posting.creators.all_creators()}
        waiting_posts = [p for p in posts if p.get("status") in posting.OPEN]
        waiting_approval = sum(1 for p in waiting_posts
                               if not approvals.can_publish(p.get("job"), p.get("clip"), user=uid,
                                                            account=p.get("account"))[0])
    posted = [p for p in posts if p.get("status") == "posted"]

    platforms, creators_seen, campaigns = {}, {}, {}
    for p in posts:
        _add(platforms, p.get("platform") or "other", p)
        if p.get("creator"):
            _add(creators_seen, p["creator"], p)
        if p.get("campaign"):
            _add(campaigns, p["campaign"], p)
    by_platform = [{"platform": k, "name": PLATFORM_NAMES.get(k, k), **v} for k, v in sorted(platforms.items())]
    by_creator = [{"id": k, "name": creator_names.get(k, ""), **v} for k, v in sorted(creators_seen.items())]
    by_campaign = [{"campaign": k, "posted": v["posted"], "views": v["views"], "not_reported": v["not_reported"]}
                   for k, v in sorted(campaigns.items())]

    reported = [_views(p.get("views")) for p in posted]
    known = [v for v in reported if v is not None]

    day_list = [_day(time.time() - 86400 * i) for i in range(days - 1, -1, -1)]
    daily = {d: {"day": d, "posted": 0, "views": 0} for d in day_list}
    for p in posted:
        d = _day(p.get("posted_at") or 0)
        if d in daily:
            daily[d]["posted"] += 1
            daily[d]["views"] += _views(p.get("views")) or 0

    reported_posts = sorted(((v, p) for p in posted if (v := _views(p.get("views"))) is not None),
                            key=lambda x: -x[0])[:5]
    top = [{"job_id": p.get("job"), "clip_id": p.get("clip"), "title": p.get("title") or "",
            "platform": p.get("platform"), "account": p.get("account_name") or "",
            "views": v, "url": p.get("url") or "",
            "posted_at": p.get("posted_at"), "campaign": p.get("campaign") or ""} for v, p in reported_posts]

    return {"window_days": days,
            "posts": {"posted": len(posted), "waiting": len(waiting_posts), "waiting_approval": waiting_approval,
                      "failed": sum(1 for p in posts if p.get("status") == "failed"),
                      "cancelled": sum(1 for p in posts if p.get("status") == "cancelled")},
            "views": {"reported_total": sum(known), "posts_reported": len(known),
                      "posts_not_reported": len(reported) - len(known)},
            "by_platform": by_platform, "by_creator": by_creator, "by_campaign": by_campaign,
            "daily": [daily[d] for d in day_list], "top": top, "earnings": money,
            "basis": "views are only the counts the platforms reported; a post with no reported count is not "
                     "estimated; waiting_approval counts waiting posts the owner has not approved (or whose clip "
                     "changed); money is estimated, confirmed and paid kept apart, and an estimate needs a real "
                     "campaign with its own rate."}
