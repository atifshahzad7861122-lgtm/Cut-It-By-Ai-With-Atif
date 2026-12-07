"""Earnings: actual views, estimates, confirmed amounts and paid money stay four separate numbers, and money states
need evidence. A demo campaign can never contribute, and an unrelated total-views field changes nothing."""
import os
import sys
import tempfile

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-earn-")
os.environ["DATABASE_URL"] = ""
sys.path.insert(0, ".")

from studio import auth, config, creators, ctx, db, earnings, posting, whop  # noqa: E402

db.init()
fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


user = auth.local_user()[0]
REAL = {"id": "custom_real_campaign", "name": "Real Campaign", "brand": "A Network", "creator": "Someone",
        "category": "Gaming & IRL", "cpm": 8.50, "total_budget": 10000, "remaining_pool": 9000,
        "platforms": ["tiktok"], "source_url": "https://www.youtube.com/@someone", "rules": "Clip it.",
        "required_tags": ["x"], "post_footer": "", "min_len": 20, "max_len": 60}

with ctx.as_user(user):
    whop.save_settings({"custom_campaigns": [REAL]})
    cr = creators.create({"name": "Earner", "rate_per_1k": 8.5})
    creators.update(cr["id"], {"campaign_use": REAL["id"], "rate_per_1k": 8.5})

    def posted(pid, views, campaign):
        posting._posts.append({"id": pid, "user": user, "job": "j", "clip": "c", "creator": cr["id"],
                               "campaign": campaign, "account": "a", "status": "posted", "views": views,
                               "due_at": 0, "posted_at": 0})

    posted("p1", 100_000, REAL["id"])
    s = whop.earnings_summary(user=user)
    check("attributed views are counted", s["actual_views"] == 100_000, str(s))
    check("100,000 views at $8.50 CPM estimates $850.00", s["estimated_rewards"] == 850.00, str(s))
    check("nothing is confirmed or paid just because there are views",
          (s["confirmed_rewards"], s["paid_earnings"]) == (0.0, 0.0), str(s))
    check("the four numbers have their own names", all(k in s for k in
          ("actual_views", "estimated_rewards", "confirmed_rewards", "paid_earnings")))

    # an unrelated total-views field must change nothing
    creators.update(cr["id"], {"total_views": 5_000_000})
    s2 = whop.earnings_summary(user=user)
    check("creator.total_views changes none of the four numbers",
          (s2["actual_views"], s2["estimated_rewards"], s2["confirmed_rewards"], s2["paid_earnings"]) ==
          (s["actual_views"], s["estimated_rewards"], s["confirmed_rewards"], s["paid_earnings"]), str(s2))

    # views with no campaign are reported apart, never multiplied by a rate
    posted("p2", 5_000, "")
    s3 = whop.earnings_summary(user=user)
    check("unattributed views are shown separately", s3["unattributed_views"] == 5_000, str(s3))
    check("...and add nothing to the estimate", s3["estimated_rewards"] == 850.00, str(s3))

    # demo campaigns never earn
    posted("p3", 100_000, "whop_adin_ross")
    s4 = whop.earnings_summary(user=user)
    check("a demo campaign's views never become an estimate", s4["estimated_rewards"] == 850.00, str(s4))
    refused = False
    try:
        earnings.add("estimated", "whop_adin_ross", 50)
    except ValueError:
        refused = True
    check("a demo campaign cannot be given a manual earning either", refused)

    # estimates for campaigns with a rate are automatic, so a manual one is refused
    refused = False
    try:
        earnings.add("estimated", REAL["id"], 10)
    except ValueError:
        refused = True
    check("no manual estimate where the rate already does it", refused)

    # evidence rules
    est = earnings.add("estimated", "custom_no_rate", 120.00)
    refused = False
    try:
        earnings.confirm(est["id"], "", "2026-12-01", 120)
    except ValueError:
        refused = True
    check("confirming without a statement reference is refused", refused)
    refused = False
    try:
        earnings.add("confirmed", REAL["id"], 120)
    except ValueError:
        refused = True
    check("a confirmed amount cannot be added without evidence", refused)
    conf = earnings.confirm(est["id"], "WHOP-2026-0001", "2026-12-01", 120, "USD")
    s5 = whop.earnings_summary(user=user)
    check("confirmed money is its own number", s5["confirmed_rewards"] == 120.00, str(s5))
    check("...and is not paid until it is paid", s5["paid_earnings"] == 0.0, str(s5))
    refused = False
    try:
        earnings.pay(conf["id"], "", "2026-12-02", 120)
    except ValueError:
        refused = True
    check("paying without payment evidence is refused", refused)
    earnings.pay(conf["id"], "BANK-99881", "2026-12-02", 120, "USD")
    s6 = whop.earnings_summary(user=user)
    check("paid money is its own number", s6["paid_earnings"] == 120.00, str(s6))
    check("a paid record is no longer counted as merely confirmed", s6["confirmed_rewards"] == 0.0, str(s6))
    check("the summary says what its numbers are based on", bool(s6.get("basis")) and s6.get("currency") == "USD")

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)