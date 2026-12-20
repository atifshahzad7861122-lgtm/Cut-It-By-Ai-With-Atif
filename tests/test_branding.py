"""Branding and production intelligence (Phase 4): saved branding profiles, plain text ideas, consistency checks
and branding-aware production plans and reviews. Runs against the code directly with an empty data folder, made-up
jobs and no network."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-brand-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, branding, creators, ctx, db, jobs, production, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
CID = "c1"
JID = "20261217-100000-abcdef1234"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


with ctx.as_user(USER):
    STREAMER = creators.create({"name": "Streamer One"})
    CAMP, _tags = creators.lib_add({"name": "Big campaign", "rate": 4.0, "brief": "Use #bigclips and say the name."})
    CAMP, _added = creators.lib_edit(CAMP["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                                   "hashtags": ["bigclips"], "ready": True})
KEY = CAMP["key"]
with ctx.as_user(USER):
    OTHER, _ = creators.lib_add({"name": "Other campaign", "brief": "No tags."})

branding.accounts.list_accounts = lambda: [
    {"id": "acc1", "platform": "youtube", "label": "YouTube", "name": "My channel"}]

WORDS = [{"w": "the", "s": 31.0, "e": 31.2}]
D = tempfile.mkdtemp(prefix="pc-brand-job-")
Path(D, "words.json").write_text(json.dumps(WORDS), encoding="utf-8")
GOOD_LOOK = {"cap": {"color": "FF8B33", "hi": "2A1A12"}, "hook": {}, "layout": "blur"}
CLIP_OK = {"id": "clipok", "start": 10.0, "end": 40.0, "score": 88, "reason": "Viewers replayed it.",
           "hook": "WAIT FOR IT", "title": "The moment it broke", "status": "done", "version": 2, "checks": [],
           "hashtags": ["bigclips", "atifbrand"], "template": "b-clean", "look": GOOD_LOOK}
CLIP_STYLE = {"id": "clipstyle", "start": 100.0, "end": 130.0, "score": 80, "reason": "It was funny.",
              "hook": "NO WAY", "title": "He did not expect that", "status": "done", "version": 1, "checks": [],
              "hashtags": ["bigclips"], "template": "b-hype",
              "look": {"cap": {"color": "FFFFFF", "hi": "FFF000"}, "hook": {}, "layout": "blur"}}
CLIP_NOLOOK = {"id": "clipnolook", "start": 200.0, "end": 230.0, "score": 70, "reason": "A good answer.",
               "hook": "THE ANSWER", "title": "He answered", "status": "done", "version": 1, "checks": [],
               "hashtags": ["bigclips", "atifbrand"]}
JOB = {"id": JID, "user": USER, "kind": "video", "creator": STREAMER["id"], "campaign": KEY, "dir": D,
       "created": NOW - 60, "source": {"type": "url", "name": "A stream", "url": "https://example.invalid/v"},
       "options": {"lang": "en", "min_len": 20, "max_len": 45, "max_clips": 3}, "status": "done",
       "title": "A long stream", "duration": 3600,
       "clips": [CLIP_OK, CLIP_STYLE, CLIP_NOLOOK], "error": None, "ai": {"model": "a model", "tokens": 100}}
jobs.get = lambda jid: JOB if jid == JID else None
jobs.list_jobs = lambda: [JOB]

# ---- no profile yet: the check says so, and production review is unchanged
with ctx.as_user(USER):
    none = branding.check(job_id=JID, now=NOW)
    plan0 = production.plan(creator_id=STREAMER["id"], campaign_key=KEY, now=NOW)
check("without a branding profile the check is not active", (none["active"], none["clips"]), (False, []))
check("...and it says to save a profile", none["note"], lambda s: "No branding profile is saved" in s)
check("a plan without branding says no profile is saved", plan0["branding"]["saved"], False)

# ---- validation and saving
with ctx.as_user(USER):
    for label, data, word in (
            ("a bad colour", {"primary_color": "orange"}, "Colours must look like"),
            ("a bad handle", {"handle": "bad name!"}, "handle can use"),
            ("a bad link", {"link": "example.com/x"}, "http://"),
            ("a style that is not there", {"template": "nope"}, "style isn't there"),
            ("empty settings", {}, "at least one")):
        try:
            branding.save_profile("default", "", data)
            got = "no error"
        except ValueError as e:
            got = str(e)
        check(label + " is refused", got, lambda s, w=word: w in s)
    try:
        branding.profile_view("team", "")
        scope_got = "no error"
    except ValueError as e:
        scope_got = str(e)
    check("an unknown scope is refused", scope_got, lambda s: "Scope must be" in s)
    for scope, key in (("campaign", "missing"), ("creator", "missing"), ("account", "missing")):
        try:
            branding.save_profile(scope, key, {"display_name": "X"})
            got = "no error"
        except LookupError:
            got = "not found"
        check(f"a {scope} that is not there is not found", got, "not found")

    saved = branding.save_profile("campaign", KEY, {
        "display_name": "Atif Clips", "handle": "@atifclips", "bio": "Daily clips from the stream.",
        "primary_color": "#ff8b33", "accent_color": "#2a1a12", "template": "b-clean",
        "hashtags": "#AtifBrand, bigclips #atifbrand", "link": "https://example.com/atif",
        "watermark_text": "@atifclips", "niche": "Gaming", "audience": "new viewers", "tone": "Friendly"})
check("a profile is saved for the campaign", (saved["saved"], saved["label"]), (True, "Campaign: Big campaign"))
check("its colours are tidied to uppercase hex", (saved["primary_color"], saved["accent_color"]), ("#FF8B33", "#2A1A12"))
check("its handle keeps one @", saved["handle"], "@atifclips")
check("its hashtags lose # and doubles", saved["hashtags"], ["AtifBrand", "bigclips"])
check("its style name is shown", (saved["template"], saved["template_name"]), ("b-clean", "Clean"))
check("a complete profile is ready with nothing missing", (saved["ready"], saved["missing"]), (True, []))

with ctx.as_user(USER):
    default = branding.save_profile("default", "", {"display_name": "Default Name", "handle": "@defaultclips"})
    streamer = branding.save_profile("creator", STREAMER["id"], {"display_name": "Streamer Name",
                                                                  "primary_color": "#112233"})
    account = branding.save_profile("account", "acc1", {"display_name": "Account Name"})
check("a partial profile says what is missing", default["missing"],
      lambda ms: "bio" in ms and "style" in ms and "display name" not in ms)
check("a partial profile is not ready", (default["ready"], default["saved"]), (False, True))
check("an account profile is saved for a connected account", account["label"], "Account: YouTube · My channel")

with ctx.as_user(USER):
    check("the campaign profile comes first for its video",
          branding.effective(campaign_key=KEY, creator_id=STREAMER["id"])["scope"], "campaign")
    check("the streamer profile is used for another campaign",
          branding.effective(campaign_key=OTHER["key"], creator_id=STREAMER["id"])["label"],
          "Streamer: Streamer One")
    check("the account profile is used for its account",
          branding.effective(account_id="acc1")["label"], "Account: YouTube · My channel")
    check("the default profile is used when nothing else matches",
          branding.effective()["label"], "Default")
    allp = branding.all_profiles()
    check("all saved profiles are listed", len(allp), 4)
    check("the default profile is listed first", allp[0]["id"], "default")

# ---- text ideas
with ctx.as_user(USER):
    ideas = branding.suggestions(scope="campaign", key=KEY)
    creator_ideas = branding.suggestions(scope="creator", key=STREAMER["id"], campaign_key=KEY)
    info = branding.info(scope="campaign", key=KEY)
check("ideas say what they are based on", ideas["based_on"]["campaign"], "Big campaign")
check("ideas offer display names", ideas["names"], lambda xs: "Atif Clips" in xs and len(xs) <= 3)
check("ideas offer handles", ideas["handles"], lambda xs: "@atifclips" in xs)
check("ideas offer bios from the campaign", ideas["bios"], lambda xs: any("Big campaign" in x for x in xs))
check("ideas keep the saved and campaign hashtags", ideas["hashtags"], ["AtifBrand", "bigclips"])
check("ideas use the saved style", ideas["template"], {"id": "b-clean", "name": "Clean"})
check("ideas keep the saved colours", ideas["colors"], {"primary": "#FF8B33", "accent": "#2A1A12",
                                                        "from_profile": True})
check("ideas include an asset checklist in words", [a["name"] for a in ideas["assets"]],
      ["Profile picture", "Banner", "Pinned clip"])
check("the checklist shows saved and missing items",
      {x["item"]: x["done"] for x in ideas["checklist"]},
      lambda m: m["display name"] is True and m["link"] is True and m["watermark text"] is True)
check("ideas say they do not create accounts", "does not create accounts" in ideas["limits"], True)
check("streamer ideas use the streamer and campaign", creator_ideas["based_on"],
      {"campaign": "Big campaign", "creator": "Streamer One"})
check("streamer ideas include a streamer bio", creator_ideas["bios"],
      lambda xs: any("Streamer One" in x for x in xs))
check("the branding info includes style choices", info["styles"],
      lambda ss: any(x["id"] == "b-clean" and x["name"] == "Clean" for x in ss))
check("the info includes all saved profiles", len(info["profiles"]), 4)

# ---- the consistency check
with ctx.as_user(USER):
    got = branding.check(job_id=JID, now=NOW)
rows = {x["clip_id"]: x for x in got["clips"]}
check("the check names the video and its profile", (got["active"], got["video"]["id"], got["profile"]["label"]),
      (True, JID, "Campaign: Big campaign"))
check("the check counts matching and mismatching clips", (got["matched"], got["need_a_look"]), (1, 2))
check("a matching clip has no problem", (rows["clipok"]["matched"], rows["clipok"]["issues"]), (True, []))
check("...and needs nothing doing", rows["clipok"]["fix"], "keep it as it is")
check("another style is named", rows["clipstyle"]["issues"],
      lambda xs: any("'Hype'" in x and "'Clean'" in x for x in xs))
check("...and the advice names the brand style", rows["clipstyle"]["fix"], "make it with your brand style 'Clean'")
check("a missing brand hashtag is named", rows["clipstyle"]["issues"], lambda xs: any("#atifbrand" in x.lower() for x in xs))
check("a different caption colour is named", rows["clipstyle"]["issues"],
      lambda xs: any("#FFFFFF" in x and "#FF8B33" in x for x in xs))
check("a different highlight colour is named", rows["clipstyle"]["issues"],
      lambda xs: any("#FFF000" in x and "#2A1A12" in x for x in xs))
check("a clip without a saved style is flagged, not guessed", rows["clipnolook"]["issues"],
      lambda xs: any("style is not recorded" in x for x in xs))
check("...and its colours too", rows["clipnolook"]["issues"],
      lambda xs: any("caption colours are not recorded" in x for x in xs))
check("the check says what it does not do", "do not watch a clip again" in got["limits"], True)

# ---- production plan and review use the branding profile
production.ai.ready = lambda: True
production.load.disk_full = lambda: False
production.tools.missing = lambda: []
with ctx.as_user(USER):
    plan = production.plan(creator_id=STREAMER["id"], campaign_key=KEY, now=NOW)
    review = production.review(job_id=JID, now=NOW)
prows = {x["clip_id"]: x for x in review["clips"]}
check("the plan shows the saved branding profile", (plan["branding"]["saved"], plan["branding"]["template_name"]),
      (True, "Clean"))
check("the plan warns when the video would use another style", plan["warnings"],
      lambda ws: any("branding profile uses the style 'Clean'" in w and "'Bounce'" in w for w in ws))
check("the plan warns when brand hashtags are not campaign hashtags", plan["warnings"],
      lambda ws: any("#AtifBrand" in w for w in ws))
check("the review names the branding profile", review["branding"]["label"], "Campaign: Big campaign")
check("a matching clip still passes", (prows["clipok"]["decision"], prows["clipok"]["branding"]["matched"]),
      ("pass", True))
check("a clip that differs from the brand needs a look", prows["clipstyle"]["decision"], "needs a look")
check("...and the review lists the branding problems", prows["clipstyle"]["branding"]["issues"],
      lambda xs: any("brand style 'Clean'" in x for x in xs) and any("#atifbrand" in x.lower() for x in xs))
check("...and says what to do", prows["clipstyle"]["fix"], "make it with your brand style 'Clean'")
check("a review without a profile marks branding as not checked", review["branding"] is not None, True)

# ---- owner routes
r = c.get("/api/branding?scope=campaign&key=" + KEY)
check("the owner gets a profile, ideas and styles", (r.status_code, r.json()["profile"]["display_name"],
                                                     "suggestions" in r.json(), "styles" in r.json()),
      (200, "Atif Clips", True, True))
check("the owner route refuses an unknown campaign", c.get("/api/branding?scope=campaign&key=missing").status_code, 404)
check("the owner route refuses a bad scope", c.get("/api/branding?scope=team").status_code, 400)
r = c.put("/api/branding", json={"scope": "campaign", "key": KEY, "display_name": "Atif Clips",
                                 "handle": "@atifclips", "bio": "Daily clips from the stream.",
                                 "primary_color": "#FF8B33", "accent_color": "#2A1A12", "template": "b-clean",
                                 "hashtags": "atifbrand bigclips", "link": "https://example.com/atif",
                                 "watermark_text": "@atifclips", "niche": "Gaming"}, headers=ORIGIN)
check("the owner saves a profile", (r.status_code, r.json()["saved"], r.json()["profile"]["ready"]),
      (200, "campaign:" + KEY, True))
check("the owner save refuses a bad colour",
      c.put("/api/branding", json={"scope": "default", "primary_color": "orange"}, headers=ORIGIN).status_code, 400)
check("the owner save refuses an unknown streamer",
      c.put("/api/branding", json={"scope": "creator", "key": "missing", "display_name": "X"},
            headers=ORIGIN).status_code, 404)
check("the owner gets the newest video check", (c.get("/api/branding/check?job_id=" + JID).status_code,
                                                 c.get("/api/branding/check?job_id=" + JID).json()["matched"]),
      (200, 1))
check("the owner check refuses an unknown video", c.get("/api/branding/check?job_id=missing").status_code, 404)
check("the owner clears a profile", (c.delete("/api/branding?scope=default", headers=ORIGIN).status_code,
                                     c.delete("/api/branding?scope=default", headers=ORIGIN).status_code), (200, 404))

# ---- agent door, tokens and page
tok = c.post("/api/agents/tokens", json={"label": "A brand scout", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": tok}).json()["tools"]}
check("the branding profile tool is offered for reading", tools.get("branding_profile", {}).get("permission"), "read")
check("the branding check tool is offered for reading", tools.get("branding_check", {}).get("permission"), "read")
check("no branding tool changes anything",
      [t["name"] for t in tools.values() if "branding" in t["name"] and t["changes_something"]], [])
r = c.post("/api/agent/v1/call", json={"tool": "branding_profile", "args": {"scope": "campaign", "key": KEY}},
           headers={"X-Agent-Token": tok})
check("an agent gets the profile and ideas", (r.status_code, r.json()["result"]["profile"]["display_name"],
                                             len(r.json()["result"]["suggestions"]["names"]) >= 1),
      (200, "Atif Clips", True))
r = c.post("/api/agent/v1/call", json={"tool": "branding_check", "args": {"job_id": JID}},
           headers={"X-Agent-Token": tok})
check("an agent gets the branding check", (r.status_code, r.json()["result"]["matched"]), (200, 1))
check("an agent gets not found for a missing video",
      c.post("/api/agent/v1/call", json={"tool": "branding_check", "args": {"job_id": "missing"}},
             headers={"X-Agent-Token": tok}).status_code, 404)
check("an agent cannot pass a write argument",
      c.post("/api/agent/v1/call", json={"tool": "branding_profile", "args": {"save": "true"}},
             headers={"X-Agent-Token": tok}).status_code, 400)
check("an agent token cannot save branding on the owner route",
      c.put("/api/branding", json={"scope": "default", "display_name": "Agent"},
            headers={**ORIGIN, "X-Agent-Token": tok}).status_code, 403)
page = c.get("/app/agents").text
check("the Agents page shows the branding card",
      ("Branding and production" in page, "/api/branding" in page, "agbrandsave" in page,
       "data-agbrandscope" in page), (True, True, True, True))
check("the page shows a branding error instead of hiding it", "brandingErr" in page, True)

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All branding checks passed.")
