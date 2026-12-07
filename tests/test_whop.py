"""The Whop directory: 23 example campaigns, clearly labelled as demo data, never verified, and impossible to
mistake for live contracts (starting one needs an explicit switch)."""
import os
import sys
import tempfile

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-whop-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_WHOP_DEMO", None)
sys.path.insert(0, ".")

from studio import auth, campaigns, creators, ctx, db, whop  # noqa: E402

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    if not ok:
        fails.append(name)


# ---- all 23 are still there, and every one is honest about what it is
check("all 23 example campaigns are kept", len(whop.DEMO_CAMPAIGNS), 23)
bad = [c["id"] for c in whop.DEMO_CAMPAIGNS
       if not (c.get("demo") is True and c.get("source") == "static-demo" and c.get("verified") is False)]
check("every example is demo, static-demo and not verified", bad, [])
check("the old name is gone", not hasattr(whop, "DEFAULT_CAMPAIGNS"))

camps = whop.list_campaigns()
check("the directory lists them", len([c for c in camps if c.get("demo")]), 23)
adin = whop.get_campaign("whop_adin_ross")
check("a campaign is still found by id", adin is not None)
check("...with its example rate kept for display", adin["cpm"], 8.50)
check("...and the demo labels intact", (adin["demo"], adin["source"], adin["verified"]), (True, "static-demo", False))

# ---- filtering and search still work
fitness = whop.list_campaigns(category="Fitness & Gym")
check("category filtering still works", any(c["id"] == "whop_sam_sulek" for c in fitness), True)
check("...and excludes other categories", all(c["category"] == "Fitness & Gym" for c in fitness), True)
check("search still works", any(c["id"] == "whop_ishowspeed" for c in whop.list_campaigns(query="Speed")), True)

# ---- starting a demo campaign needs an explicit decision
user = auth.local_user()[0]
with ctx.as_user(user):
    refused = False
    try:
        whop.start_clipping_campaign("whop_adin_ross", user=user)
    except ValueError as e:
        refused = "demo" in str(e).lower()
    check("a demo campaign cannot be started by accident", refused)
    check("...and no workspace was made", creators.all_creators(), [])

    os.environ["PEAKCUT_WHOP_DEMO"] = "1"
    try:
        res = whop.start_clipping_campaign("whop_adin_ross", user=user)
        check("with the explicit demo switch it can be tried", bool(res.get("creator_id")))
        cr = creators.get(res["creator_id"])
        check("the workspace copies the example's rate", float(cr["rate_per_1k"]), 8.50)
        check("the campaign it came from is marked demo", res["campaign"]["demo"], True)
    finally:
        os.environ.pop("PEAKCUT_WHOP_DEMO", None)

# ---- the source itself never claims a campaign is verified
source = open("studio/whop.py", encoding="utf-8").read()
check('no `"verified": True` is left in the source', '"verified": True' in source, False)

# ---- the owner's own campaigns are not demo data
whop.save_settings({"custom_campaigns": [{"id": "mine_1", "name": "Mine", "cpm": 4.0, "creator": "X",
                                          "category": "Gaming & IRL", "platforms": ["tiktok"]}]})
mine = whop.get_campaign("mine_1")
check("an owner's campaign is real, not demo", (mine.get("demo"), mine.get("source")), (False, "custom"))

# ---- a Whop API failure must not empty the directory, and must not mark anything verified
whop.save_settings({"api_key": "test-key"})
real = whop._fetch_live_campaigns
whop._fetch_live_campaigns = lambda key: (_ for _ in ()).throw(OSError("network down"))
try:
    still = whop.list_campaigns()
    check("a failed live fetch still shows the demo directory", len([c for c in still if c.get("demo")]), 23)
finally:
    whop._fetch_live_campaigns = real
    whop.save_settings({"api_key": ""})

# ---- the API key is never sent back to the page
check("the page is told whether a key is set, not the key", whop.public_settings().get("api_key"), None)
check("...and the flag is there", "has_api_key" in whop.public_settings())

# ---- Content Rewards discovery is untouched
check("Content Rewards parsing still exists", callable(campaigns.parse) and callable(campaigns.parse_detail))

print("ALL PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)