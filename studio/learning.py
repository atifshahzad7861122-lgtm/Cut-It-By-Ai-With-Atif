"""Performance learning: compare past posts using only the view counts the platforms reported.

The saved profile is a small JSON file per user. It lists average reported views by platform, streamer, campaign
and local posting time. A group is marked `enough_data` only when at least `MIN_GROUP_POSTS` posted videos in
it have a reported view count. A missing count is never turned into zero. The text suggestions describe what
the saved data shows; they do not claim that a style or time caused the result.
"""
import json
import threading
import time
from pathlib import Path

from . import config, ctx, posting

MIN_GROUP_POSTS = 2
MIN_TIME_POSTS = 3
MAX_GROUPS = 12
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}
_lock = threading.RLock()


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _file() -> Path:
    return config.user_dir(ctx.uid()) / "learning.json"


def _read() -> dict:
    f = _file()
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(profile: dict) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f"{f.name}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(profile, indent=1), encoding="utf-8")
    tmp.replace(f)
    ctx.bump()


def _views(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _group(posts: list, key_fn) -> list:
    buckets = {}
    for p in posts:
        key = key_fn(p)
        if not key:
            continue
        row = buckets.setdefault(key, {"posts": 0, "views": [], "likes": [], "comments": [], "shares": []})
        row["posts"] += 1
        v = _views(p.get("views"))
        if v is not None:
            row["views"].append(v)
        stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
        for name in ("likes", "comments", "shares"):
            n = _views(stats.get(name))
            if n is not None:
                row[name].append(n)
    out = []
    for key, row in buckets.items():
        vals = row["views"]
        likes, comments, shares = row["likes"], row["comments"], row["shares"]
        out.append({"key": key, "posts": row["posts"], "reported_posts": len(vals),
                    "reported_views": sum(vals),
                    "avg_views": round(sum(vals) / len(vals), 1) if vals else None,
                    "reported_likes": len(likes), "avg_likes": round(sum(likes) / len(likes), 1) if likes else None,
                    "reported_comments": len(comments),
                    "avg_comments": round(sum(comments) / len(comments), 1) if comments else None,
                    "reported_shares": len(shares),
                    "avg_shares": round(sum(shares) / len(shares), 1) if shares else None,
                    "enough_data": len(vals) >= MIN_GROUP_POSTS})
    out.sort(key=lambda r: (-(r["enough_data"]), -(r["avg_views"] or 0), str(r["key"]).lower()))
    return out[:MAX_GROUPS]


def _best_line(rows: list, label: str) -> str:
    ready = [r for r in rows if r["enough_data"]]
    if not ready:
        return f"Not enough reported posts for {label} yet (need {MIN_GROUP_POSTS} with a view count)."
    top = ready[0]
    return (f"Your {label} posts in the best group average {top['avg_views']:,.1f} reported views "
            f"({top['reported_posts']} posts with a count).")


def build(days: int = 90, user: str = None) -> dict:
    """Build a learning profile without saving it."""
    from . import creators, publish_intel
    try:
        days = max(1, min(365, int(days or 90)))
    except (TypeError, ValueError):
        raise ValueError("days must be a whole number from 1 to 365.") from None
    uid = user or ctx.uid()
    now = time.time()
    since = now - days * 86400
    with ctx.as_user(uid):
        posts = posting._mine()
        names = {c["id"]: c["name"] for c in creators.all_creators()}
    posted = [p for p in posts if p.get("status") == "posted"]
    recent = [p for p in posted if (p.get("posted_at") or 0) >= since]
    reported = [p for p in recent if _views(p.get("views")) is not None]
    by_platform = _group(recent, lambda p: (p.get("platform") or "").lower())
    by_creator = _group(recent, lambda p: p.get("creator") or "")
    for row in by_creator:
        row["name"] = names.get(row["key"], row["key"])
    by_campaign = _group(recent, lambda p: p.get("campaign") or "")
    times = publish_intel.best_times(days=days, min_sample=MIN_TIME_POSTS, user=uid)

    platform_rows = [r for r in by_platform if r["enough_data"]]
    if platform_rows:
        top_platform = platform_rows[0]
        label = PLATFORM_NAMES.get(top_platform["key"], top_platform["key"].capitalize())
        platform_note = (f"Your posts on {label} average {top_platform['avg_views']:,.1f} reported views across "
                         f"{top_platform['reported_posts']} posts with a count.")
    else:
        platform_note = f"Not enough reported posts by platform yet (need {MIN_GROUP_POSTS} in one platform)."
    suggestions = [
        platform_note,
        _best_line(by_campaign, "campaign"),
        _best_line(by_creator, "streamer"),
    ]
    if times.get("recommendations"):
        top = times["recommendations"][0]
        label = "time window" if top["kind"] == "daypart" else "weekday"
        suggestions.append(f"Your posts in the best {label} ({top['name']}) average {top['avg_views']:,.1f} "
                           f"reported views ({top['reported_posts']} posts with a count).")
    else:
        suggestions.append(f"Not enough reported posts to suggest a posting time yet (need "
                           f"{times['minimum_posts']} in one group).")
    likes_total = sum(_views((p.get("stats") or {}).get("likes")) or 0 for p in recent
                      if isinstance(p.get("stats"), dict))
    comments_total = sum(_views((p.get("stats") or {}).get("comments")) or 0 for p in recent
                         if isinstance(p.get("stats"), dict))
    shares_total = sum(_views((p.get("stats") or {}).get("shares")) or 0 for p in recent
                       if isinstance(p.get("stats"), dict))
    if any(isinstance(p.get("stats"), dict) and
           any(_views(p["stats"].get(k)) is not None for k in ("likes", "comments", "shares")) for p in recent):
        suggestions.append(f"Reported engagement in this window: {likes_total:,} likes, {comments_total:,} comments "
                           f"and {shares_total:,} shares. Platforms that did not report these counts are left out, "
                           "not counted as zero.")
    profile = {"version": 1, "generated_at": now, "generated_at_text": _iso(now), "window_days": days,
               "engagement": {"likes": likes_total, "comments": comments_total, "shares": shares_total,
                              "reported_posts": sum(1 for p in recent if isinstance(p.get("stats"), dict) and
                                                    any(_views(p["stats"].get(k)) is not None
                                                        for k in ("likes", "comments", "shares")))},
               "sample": {"posted_posts": len(recent), "reported_posts": len(reported),
                          "posts_without_count": len(recent) - len(reported)},
               "by_platform": by_platform, "by_creator": by_creator, "by_campaign": by_campaign,
               "best_times": times, "suggestions": suggestions, "saved": False,
               "basis": "Only posted clips with a view count reported by their platform are averaged. Groups "
                        "with fewer than "
                        f"{MIN_GROUP_POSTS} reported posts are marked as not having enough data. Missing counts are "
                        "not treated as zero.",
               "limits": "These are comparisons from your own past posts, not proof that a platform, style, "
                         "campaign or time caused the result. Nothing is changed automatically."}
    return profile


def refresh(days: int = 90, user: str = None) -> dict:
    """Rebuild and save the learning profile from current saved posts."""
    uid = user or ctx.uid()
    profile = build(days=days, user=uid)
    now = time.time()
    profile.update({"generated_at": now, "generated_at_text": _iso(now), "saved": True})
    with _lock:
        with ctx.as_user(uid):
            _write(profile)
    return profile


def summary(days: int = 90, user: str = None) -> dict:
    """The saved profile when it matches the window, else a fresh unsaved one. Never writes."""
    uid = user or ctx.uid()
    try:
        asked = max(1, min(365, int(days or 90)))
    except (TypeError, ValueError):
        raise ValueError("days must be a whole number from 1 to 365.") from None
    with ctx.as_user(uid):
        saved = _read()
    if saved and int(saved.get("window_days") or 0) == asked:
        return {**saved, "saved": True}
    return build(days=asked, user=uid)
