"""Warm-up planner: a calm first-weeks posting plan for each connected account.

It only reads saved account ages, posted history, the queue and owner limits. It never creates accounts, buys
followers, or automates likes, follows, comments or messages. It never changes settings, policies or posts
anything. Suggested limits stay at or below the owner's own caps.
"""
import time

from . import accounts, ctx, posting

NOTE = ("PeakCut does not create accounts, buy followers, or automate likes, follows, comments or messages. "
        "The owner posts and replies; these limits are suggestions below the owner's own caps.")
LIMITS = ("Reads local saved accounts, post history and owner limits. It changes nothing, sends nothing and "
          "posts nothing.")

STAGES = (
    (0, 7, "new", 1, 24, "Week 1: at most one post a day, at a regular time. Reply to comments yourself."),
    (7, 30, "warming", 2, 12, "Weeks 2 to 4: up to two posts a day, at least 12 hours apart. Keep replies personal."),
    (30, None, "steady", 3, 4, "After the first month: follow the owner limits and check which posts do best."),
)


def _stage(age_days):
    if age_days is None:
        return "new", 1, 24, "Account age is unknown, so use the most careful plan: one post a day at most."
    for lo, hi, name, cap, gap, tip in STAGES:
        if age_days >= lo and (hi is None or age_days < hi):
            return name, cap, gap, tip
    return "new", 1, 24, STAGES[0][5]


def plan(account: str = "", user: str = None) -> dict:
    """Per connected account: account age, stage, suggested daily cap and gap, blockers and next steps."""
    uid = user or ctx.uid()
    account = str(account or "").strip()
    now = time.time()
    from . import autonomy
    with ctx.as_user(uid):
        accs = accounts.list_accounts()
        try:
            raw_all = accounts._all()
        except Exception:  # noqa: BLE001 - saved raw copy is extra detail
            raw_all = []
        try:
            posts = posting._mine()
        except Exception:  # noqa: BLE001 - an empty queue still gives a plan
            posts = []
        st = accounts.settings() if hasattr(accounts, "settings") else {}
    if account:
        accs = [a for a in accs if a.get("id") == account]
        if not accs:
            raise LookupError(account)
    raw_by_id = {a.get("id"): a for a in raw_all if isinstance(a, dict)}
    paused = bool(st.get("paused"))
    day_limit = int(st.get("day_limit") or 3)
    try:
        aut = autonomy.get_settings(uid)
    except Exception:  # noqa: BLE001 - owner autonomy limits are optional here
        aut = {}
    cadence = aut.get("onboarding_cadence") if isinstance(aut.get("onboarding_cadence"), dict) else {}
    owner_gap = int(cadence.get("min_gap_hours") or 0)
    owner_cap = int(aut.get("max_posts_per_day") or day_limit or 3)
    rows = []
    for a in accs:
        aid = a.get("id") or ""
        name = a.get("name") or aid
        platform = str(a.get("platform") or "").lower()
        raw = raw_by_id.get(aid, {})
        added = 0.0
        for key in ("added", "created_at", "connected_at"):
            try:
                added = float(raw.get(key) or 0)
            except (TypeError, ValueError):
                added = 0.0
            if added:
                break
        age_days = max(0, int((now - added) // 86400)) if added else None
        stage, base_cap, base_gap, tip = _stage(age_days)
        mine = [p for p in posts if p.get("account") == aid]
        posted = [p for p in mine if p.get("status") == "posted"]
        last_7 = sum(1 for p in posted if float(p.get("posted_at") or 0) >= now - 7 * 86400)
        last_30 = sum(1 for p in posted if float(p.get("posted_at") or 0) >= now - 30 * 86400)
        waiting = sum(1 for p in mine if p.get("status") in posting.OPEN)
        cap = max(1, min(base_cap, day_limit, owner_cap))
        gap = max(base_gap, owner_gap)
        expired = bool(raw.get("needs_reauth") or raw.get("expired") or
                       str(raw.get("status") or "").lower() in ("expired", "connection_expired", "reauth"))
        blockers = []
        if expired:
            blockers.append("Connection expired. The owner must reconnect with OAuth.")
        if paused:
            blockers.append("Posting is paused by the owner.")
        steps = [
            tip,
            f"Post at most {cap} time(s) a day, at least {gap} hours apart.",
            "Write replies and comments yourself; PeakCut does not automate engagement.",
            "Check reported views in Monitor before raising the limit.",
        ]
        rows.append({
            "account": aid, "name": name, "platform": platform,
            "platform_name": accounts.PLATFORM_NAMES.get(platform, platform) if hasattr(accounts, "PLATFORM_NAMES") else platform,
            "age_days": age_days, "added_at": added, "stage": stage,
            "suggested_daily_cap": cap, "suggested_min_gap_hours": gap,
            "owner_day_limit": day_limit, "owner_max_posts_per_day": owner_cap,
            "posted_7d": last_7, "posted_30d": last_30, "waiting": waiting,
            "connection_expired": expired, "paused": paused,
            "blockers": blockers, "steps": steps,
        })
    return {"checked_at": now, "accounts": rows,
            "summary": {"accounts": len(rows), "new": sum(1 for r in rows if r["stage"] == "new"),
                        "warming": sum(1 for r in rows if r["stage"] == "warming"),
                        "steady": sum(1 for r in rows if r["stage"] == "steady"),
                        "paused": paused, "expired": sum(1 for r in rows if r["connection_expired"]),
                        "note": NOTE if not rows else ""},
            "note": NOTE, "limits": LIMITS}
