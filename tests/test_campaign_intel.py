"""Campaign intelligence (Phase 3): every campaign gets a record that says where it came from, whether that source
proved it, and when it was last checked. One score puts pay, entry, work and certainty together, and two agent
tools answer: what is worth it, and what to do next. Runs against the code directly, with an empty data folder
and no network: the campaign sources are stand-ins here."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-camp-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, campaign_intel as ci, ctx, db, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
CID = "11111111-1111-1111-1111-111111111111"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


ROW = {"id": CID, "title": "Big brand clips", "brand": "Big", "rate": 4.0, "pool": False, "left": 0.0,
       "creators": 100, "platforms": ["TikTok", "YouTube"], "verified": True, "apply": False,
       "url": "https://example.invalid/c/" + CID, "about": "Cut the stream and add the tags.",
       "category": "Gaming", "launched": NOW - 86400}
LOW = {**ROW, "id": "22222222-2222-2222-2222-222222222222", "title": "Small brand clips", "rate": 0.5, "verified": False}
DETAIL = {"id": CID, "title": "Big brand clips", "brief": "Use this tag, keep it over 30 seconds.",
          "payouts": [{"platform": "TikTok", "rate": 4.0, "min": 2.0, "max": 6.0}],
          "rules": 2, "requirements": 1, "files": 0, "approval": False}


def rec(**over):
    return ci.from_content_rewards({**ROW, **over}, now=NOW)


# ---- a record says where it came from, who proved it, and when it was checked
r = rec()
check("a campaign record names its source", (r["source"], r["source_name"]), ("content-rewards", "Content Rewards"))
check("a source that proves the brand says so", (r["verification"], r["verified"]), ("verified", True))
check("an unproven campaign says listed", rec(verified=False)["verification"], "listed")
check("the last-checked date is on the record", r["last_checked"], NOW)
check("...written as a UTC time", r["last_checked_text"], lambda t: t.endswith("Z") and len(t) == 20)
check("it says what was read", "30 minutes", lambda s: "30 minutes" in r["check"])
check("the source link is kept", r["url"], ROW["url"])

# ---- the score: four parts that add up, and a band
check("the four parts add up to the score", round(sum(r["score_parts"].values()), 1), r["score"])
check("every part is within its own size", [(k, v <= top) for k, v in r["score_parts"].items()
                                           for top in [r["score_scale"][k]]], lambda x: all(ok for _k, ok in x))
check("the score is 0 to 100", 0 <= r["score"] <= 100, True)
check("the band follows the score", (r["band"], r["score"] >= 50), ("excellent", True))
check("a high-paying campaign beats a low-paying one", rec(rate=4.0)["score"] > rec(rate=0.5)["score"], True)

# ---- pay, entry, work and uncertainty each move the score
check("pay earns up to 40 points", rec(rate=5.0)["score_parts"]["payout"], 40.0)
check("an application costs entry points", rec(apply=True)["score_parts"]["eligibility"],
      rec()["score_parts"]["eligibility"] - 10.0)
check("a platform PeakCut cannot post to costs the entry points",
      rec(platforms=["Snapchat"])["score_parts"]["eligibility"], 0.0)
check("unknown pay gets no points and is named",
      (rec(rate=None)["score_parts"]["payout"], "the pay per 1,000 views is not known" in rec(rate=None)["unknowns"]),
      (0.0, True))
pool = rec(pool=True, rate=None, left=12000.0, creators=400)
check("a prize pool is turned into an expected share", (pool["payout"]["expected_share"], pool["payout"]["known"]), (30.0, True))
check("a pool with no share known is uncertain, not free money",
      (rec(pool=True, rate=None, left=None)["payout"]["expected_share"], rec(pool=True, rate=None, left=None)["score_parts"]["payout"]),
      (None, 16.0))
check("unread rules get half the work points", (r["score_parts"]["effort"], r["effort"]["level"]), (10.0, "medium"))
check("...and the record says the work is a guess", "not read" in r["effort"]["why"], True)
deep = ci.from_content_rewards(ROW, DETAIL, now=NOW)
check("its own page makes the record surer", deep["certainty"]["confidence"] > r["certainty"]["confidence"], True)
check("its own page makes the work knowable", (deep["eligibility"]["counts_known"], deep["effort"]["why"]),
      (True, "2 rules, 1 requirements, 0 reference files"))
check("its own page shows in the check and the parts",
      (deep["check"], deep["score_parts"]["certainty"], deep["score"]), ("its own page, read just now", 15.0, deep["score"]))
tagged = ci.from_content_rewards({**ROW, "budget": 10000, "spent": 9000, "left": 1000, "creators": 600,
                                   "launched": NOW - 120 * 86400},
                                  {**DETAIL, "brief": "Use #BigTag and tag @BigBrand in the clip."}, now=NOW)
check("the public brief is kept with its tags and names",
      (tagged["brief"], tagged["brief_info"]["hashtags"], tagged["brief_info"]["mentions"]),
      ("Use #BigTag and tag @BigBrand in the clip.", ["BigTag"], ["BigBrand"]))
check("budget health is worked out from public numbers",
      (tagged["budget"]["remaining_ratio"], tagged["budget"]["left_per_creator"], tagged["competition"]["level"]),
      (0.1, 1.67, "crowded"))
check("listing age is a whole number of days", (tagged["age_days"], isinstance(tagged["age_days"], int)), (120, True))
check("warnings name low budget, crowding and an old listing",
      any("budget is nearly used up" in w for w in tagged["warnings"])
      and any("600 creators" in w for w in tagged["warnings"])
      and any("120 days ago" in w for w in tagged["warnings"]), True)
check("warnings do not change the score formula",
      (tagged["score"], tagged["score_parts"]["payout"]), (deep["score"], deep["score_parts"]["payout"]))
check("a record with everything right scores 100", ci.from_content_rewards(
    {**ROW, "rate": 1000.0, "platforms": ["TikTok", "YouTube", "Instagram"]},
    {"rules": 0, "requirements": 0, "files": 0, "brief": "short"}, now=NOW)["score"], 100.0)

# ---- demo data is kept, but never scored and never picked
demo = ci.from_whop({"id": "demo1", "name": "Example campaign", "demo": True, "source": "static-demo",
                     "verified": False, "cpm": 10.0, "platforms": ["tiktok"]})
check("demo data is marked demo", (demo["verification"], demo["verified"]), ("demo", False))
check("demo data has no score", (demo["score"], demo["band"]), (None, ""))
check("demo data says why", "not a live contract", lambda s: s in demo["excluded"])
live = ci.from_whop({"id": "whop_live_1", "name": "Live campaign", "source": "whop-api", "verified": True,
                     "cpm": 2.0, "platforms": ["tiktok"]})
check("a live Whop campaign is scored", (live["source"], live["verification"], live["score"] is not None),
      ("whop-live", "verified", True))
mine = ci.from_mine({"key": "k1", "name": "My campaign", "rate": 3.0, "brief": "hi"}, now=NOW)
check("a hand-typed campaign is not called verified",
      (mine["verification"], mine["payout"]["known"]), ("entered-by-hand", True))
check("a hand-typed pay is named as typed by hand", mine["unknowns"],
      lambda us: any("typed in by hand" in u for u in us))

# ---- the records are written down, and the first check is kept
with ctx.as_user(USER):
    check("two records are saved", ci.save([r, ci.from_mine({"key": "k1", "name": "My campaign", "rate": 3.0}, now=NOW)]), 2)
    kept = {x["key"]: x for x in ci.saved()}
    check("the saved records say their source, proof and date",
          (kept[r["key"]]["source"], kept[r["key"]]["verification"], kept[r["key"]]["last_checked"]),
          ("content-rewards", "verified", NOW))
    check("the saved record keeps the whole answer",
          kept[r["key"]]["record"]["score_parts"], r["score_parts"])
    first = kept[r["key"]]["first_seen"]
    ci.save([rec()])
    check("checking again keeps the first-seen date", ci.saved()[0]["first_seen"], first)
    check("a record better than the first is listed first", ci.saved()[0]["key"], lambda k: k.startswith("content-rewards:"))

# ---- v2: a changed record keeps a plain change log and the change feed lists it
CHG = {**ROW, "id": "44444444-4444-4444-4444-444444444444", "title": "Changing campaign", "rate": 1.0,
       "budget": 1000, "spent": 200, "left": 800, "creators": 10}
with ctx.as_user(USER):
    ci.save([ci.from_content_rewards(CHG, now=NOW)])
    ci.save([ci.from_content_rewards({**CHG, "rate": 2.0, "left": 700}, now=NOW + 60)])
    changed = next(x for x in ci.saved(limit=200) if x["key"].endswith(CHG["id"]))
    check("a changed campaign keeps its plain changes",
          (bool(changed["changes"]), any("pay per 1,000 views" in x for x in changed["changes"]),
           any("budget left" in x for x in changed["changes"])), (True, True, True))
    check("the change log keeps one timed entry", (len(changed["record"]["change_log"]), changed["revision"]), (1, 2))
    ci.save([ci.from_content_rewards({**CHG, "rate": 2.0, "left": 700}, now=NOW + 120)])
    same = next(x for x in ci.saved(limit=200) if x["key"].endswith(CHG["id"]))
    check("saving the same numbers again adds no change", (same["changes"], len(same["record"]["change_log"])), ([], 1))
    feed = ci.changes()
    check("the change feed lists the change newest first",
          (feed["count"] >= 1, feed["changes"][0]["title"], feed["changes"][0]["changes"]),
          (True, "Changing campaign", changed["changes"]))
    logtext = Path(os.environ["PEAKCUT_DATA"], "logs", "ops.jsonl").read_text(encoding="utf-8")
    check("the operational log records the campaign change", "campaign_changed" in logtext, True)

# ---- one call: score what is there, best first
listed_calls = []


def fake_listing():
    listed_calls.append(1)
    return [LOW, ROW]


def fake_detail(cid):
    if cid != CID:
        raise LookupError(cid)
    return DETAIL


ci.campaigns.listing, ci.campaigns.detail = fake_listing, fake_detail
ci.whop.list_campaigns = lambda: [{"id": "demo1", "name": "Example", "demo": True, "source": "static-demo", "cpm": 10.0}]
ci.creators.lib_all = lambda: [{"key": "k1", "name": "My campaign", "rate": 3.0, "brief": "hi"}]
with ctx.as_user(USER):
    out = ci.evaluate(limit=10, now=NOW)
    check("every source is scored", out["count"], 4)
    scored = [x["score"] for x in out["campaigns"] if x["score"] is not None]
    check("best score first", scored, sorted(scored, reverse=True))
    check("the demo record is last, without a score", out["campaigns"][-1]["score"], None)
    check("nothing went wrong", out["problem"], "")
    check("the answer says what a score is", "not a promise", lambda s: s in out["note"])
    deep_out = ci.evaluate(limit=10, deep=True, now=NOW)
    check("deep opens the campaign pages", any(x["eligibility"]["counts_known"] for x in deep_out["campaigns"]), True)

    def boom():
        raise OSError("no network")

    ci.campaigns.listing = boom
    down = ci.evaluate(now=NOW)
    check("a page that is down is said, not hidden", "did not answer", lambda s: s in down["problem"])
    down_plan = ci.strategy(top=2, now=NOW)
    check("a plan with a dead source keeps the problem and no Content Rewards pick",
          ("did not answer" in down_plan["problem"],
           [p for p in down_plan["picks"] if p["source"] == "content-rewards"]), (True, []))
    ci.campaigns.listing = fake_listing

    plan = ci.strategy(top=2, now=NOW)
    check("the plan picks two", len(plan["picks"]), 2)
    check("each pick says why and what next",
          all(p["why"] and p["next_step"] and p["score_parts"] for p in plan["picks"]), True)
    check("the demo record is not picked", [p["title"] for p in plan["picks"]], lambda ts: "Example" not in ts)
    check("the plan keeps the rest with a reason", plan["left_out"], lambda rows: any("demo" in x["why"] for x in rows))
    check("the plan says what it is not", "not a forecast", lambda s: s in plan["limits"])
    plan_yt = ci.strategy(top=5, platform="YouTube", now=NOW)
    check("strategy filters by platform",
          (len(plan_yt["picks"]) >= 1, all("YouTube" in p["eligibility"]["postable"] for p in plan_yt["picks"])),
          (True, True))
    check("strategy says which filters it used", plan_yt["filters"]["platform"], "YouTube")
    check("the plan includes recent campaign changes", "recent_changes" in plan_yt, True)
    plan_high = ci.strategy(top=5, min_score="95", now=NOW)
    check("strategy filters by lowest score",
          (plan_high["picks"], any("below the minimum" in x["why"] for x in plan_high["left_out"])), ([], True))
    plan_low = ci.strategy(top=5, max_effort="low", now=NOW)
    check("strategy filters by effort limit",
          (plan_low["picks"], any("more work" in x["why"] for x in plan_low["left_out"])), ([], True))
    check("a filter with no matching campaign picks nothing", ci.strategy(top=5, platform="Snapchat", now=NOW)["picks"], [])
    try:
        ci.strategy(top=5, max_effort="extreme", now=NOW)
        check("a bad effort filter is refused", False, True)
    except ValueError as e:
        check("a bad effort filter is refused", "low, medium or high" in str(e), True)

# ---- the same two answers on the agent door
tools = None
r = c.post("/api/agents/tokens", json={"label": "A planner", "scopes": ["read"]}, headers=ORIGIN)
token = r.json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
check("the evaluate tool is offered", tools.get("campaigns_evaluate", {}).get("permission"), "read")
check("the strategy tool is offered", tools.get("campaigns_strategy", {}).get("permission"), "read")
check("the changes tool is offered", (tools.get("campaigns_changes", {}).get("permission"),
      tools.get("campaigns_changes", {}).get("changes_something")), ("read", False))
check("none of the campaign tools changes anything",
      (tools["campaigns_evaluate"]["changes_something"], tools["campaigns_strategy"]["changes_something"],
       tools["campaigns_changes"]["changes_something"]), (False, False, False))
check("the tools say what they take", sorted(tools["campaigns_evaluate"]["arguments"]), ["campaign_id", "deep", "limit"])
check("the strategy tool takes the V2 filters",
      set(tools["campaigns_strategy"]["arguments"]) >= {"platform", "min_score", "max_effort", "no_application", "source"},
      True)


def agent(tool, args=None):
    return c.post("/api/agent/v1/call", json={"tool": tool, "args": args or {}}, headers={"X-Agent-Token": token})


got = agent("campaigns_strategy", {"top": 2})
check("an agent gets the plan", (got.status_code, len(got.json()["result"]["picks"])), (200, 2))
check("an agent gets the scores", agent("campaigns_evaluate", {"limit": 10}).json()["result"]["count"], 4)
chg = agent("campaigns_changes", {"limit": 5})
check("an agent gets the campaign change feed", (chg.status_code, isinstance(chg.json()["result"]["changes"], list)), (200, True))
check("an agent can filter the plan", agent("campaigns_strategy", {"top": 2, "platform": "YouTube"}).status_code, 200)
check("a bad effort filter is refused by the door", agent("campaigns_strategy", {"max_effort": "extreme"}).status_code, 400)
check("an argument the tool does not take is refused", agent("campaigns_evaluate", {"sort": "best"}).status_code, 400)
check("a campaign that is not there is not found",
      agent("campaigns_evaluate", {"campaign_id": "33333333-3333-3333-3333-333333333333"}).status_code, 404)
check("the calls are written down", c.get("/api/agent/v1/runs", headers={"X-Agent-Token": token}).json()["runs"],
      lambda rows: any(x["tool"] == "campaigns_strategy" for x in rows))
owner_plan = c.get("/api/campaigns/intelligence?top=2")
check("the owner route returns the campaign plan", (owner_plan.status_code, len(owner_plan.json()["picks"])), (200, 2))
check("the owner route refuses a bad filter", c.get("/api/campaigns/intelligence?max_effort=extreme").status_code, 400)
page_text = c.get("/app/agents").text
check("the Agents page shows campaign intelligence",
      ("Campaign intelligence" in page_text, "/api/campaigns/intelligence" in page_text), (True, True))
check("the card shows a source problem instead of the empty message",
      ("intel.problem" in page_text, "g.campIntelErr" in page_text), (True, True))

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All campaign intelligence checks passed.")
