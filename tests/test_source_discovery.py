"""Source discovery (Phase 3): candidate source videos and channels for saved campaigns, with a rights guard and a
duplicate check. Runs against the code directly with an empty data folder: campaign sources are seeded records and
the owner's videos/streamers are stand-ins. No network, no job starts, no publishing."""
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-src-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8766",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import auth, campaign_intel as ci, config, ctx, db, server, source_discovery as sd  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8766"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
CID = "11111111-1111-1111-1111-111111111111"
CID2 = "22222222-2222-2222-2222-222222222222"
YT1 = "https://www.youtube.com/watch?v=abc12345678"
YT2 = "https://youtu.be/abc12345678"
TW_CLIP = "https://clips.twitch.tv/FunnyClip123"
KICK_VID = "https://kick.com/video/kick-video-42"
YT_CHAN = "https://www.youtube.com/@CreatorOne"
TW_CHAN = "https://www.twitch.tv/StreamerOne"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


BRIEF = (f"Use this reference: {YT1} and a shorter copy {YT2}. "
         f"More: {TW_CLIP} , {KICK_VID}; channel {YT_CHAN}. Not a video site: https://discord.gg/example "
         "and a local address http://127.0.0.1/private")
ROW = {"id": CID, "title": "Big brand clips", "brand": "Big", "rate": 4.0, "pool": False, "left": 500.0,
       "budget": 1000.0, "spent": 500.0, "creators": 20, "platforms": ["TikTok", "YouTube"], "verified": True,
       "apply": False, "url": "https://example.invalid/c/" + CID, "about": BRIEF, "launched": NOW - 86400}
ROW2 = {**ROW, "id": CID2, "title": "Second campaign", "about": f"Same reference {YT1} and nothing else."}

with ctx.as_user(USER):
    ci.save([ci.from_content_rewards(ROW, now=NOW), ci.from_content_rewards(ROW2, now=NOW)])
    saved = ci.saved(limit=20)
KEY1 = next(x["key"] for x in saved if x["key"].endswith(CID))
KEY2 = next(x["key"] for x in saved if x["key"].endswith(CID2))

JOBS = [
    {"id": "job-1", "title": "Already added clip", "status": "done", "campaign": "mine001",
     "source": {"type": "url", "url": "https://youtu.be/abc12345678?t=5"}},
    {"id": "job-2", "title": "A video made for the campaign", "status": "done", "campaign": "mine001",
     "source": {"type": "url", "url": "https://www.youtube.com/watch?v=zzz99999999"}},
]
STREAMERS = [
    {"id": "c1", "name": "Streamer One", "campaign_keys": ["mine001"], "campaign_use": "mine001",
     "channels": {"twitch": TW_CHAN, "youtube": "https://www.youtube.com/@StreamerTwo"}},
    {"id": "c2", "name": "Not on campaign", "campaign_keys": ["other"], "campaign_use": "other",
     "channels": {"twitch": "https://www.twitch.tv/OtherStreamer"}},
]
MY_CAMPAIGNS = [{"key": "mine001", "id": CID, "name": "Big brand clips (mine)", "url": ROW["url"],
                 "brief": BRIEF, "ready": True}]
sd.jobs.list_jobs = lambda: JOBS
sd.creators.lib_all = lambda: MY_CAMPAIGNS
sd.creators.all_creators = lambda: STREAMERS

# ---- link classification and the safety guard
info, why = sd.classify(YT1)
check("a YouTube video link is recognised", (info["platform"], info["kind"], info["canonical_url"]),
      ("youtube", "video", YT1))
check("a short YouTube link has the same canonical address", sd.classify(YT2)[0]["canonical_url"], YT1)
check("a Twitch clip is a video", (sd.classify(TW_CLIP)[0]["platform"], sd.classify(TW_CLIP)[0]["kind"]),
      ("twitch", "video"))
check("a Kick video is a video", (sd.classify(KICK_VID)[0]["platform"], sd.classify(KICK_VID)[0]["kind"]),
      ("kick", "video"))
check("a YouTube channel is a channel", sd.classify(YT_CHAN)[0]["kind"], "channel")
check("a Twitch channel is a channel", sd.classify(TW_CHAN)[0]["kind"], "channel")
check("a non-video host is ignored", sd.classify("https://discord.gg/example"),
      lambda got: got[0] is None and "not a YouTube" in got[1])
check("a local address is refused", sd.classify("http://127.0.0.1/private"),
      lambda got: got[0] is None and "not a YouTube" in got[1])
check("a link with a user name is refused", sd.classify("https://user:pass@youtube.com/watch?v=abc12345678")[0], None)

# ---- discovery for one campaign
with ctx.as_user(USER):
    out = sd.discover(campaign_key=KEY1, now=NOW)
    cands = out["candidates"]
    by_url = {x["canonical_url"]: x for x in cands}
    check("the chosen campaign is reported", [x["key"] for x in out["campaigns"]], [KEY1])
    check("the brief video is a candidate once", (YT1 in by_url, sum(1 for x in cands if x["canonical_url"] == YT1)), (True, 1))
    check("the short link was merged into the same candidate", YT2 not in by_url, True)
    check("the brief clip, video and channel are candidates",
          all(u in by_url for u in (TW_CLIP, KICK_VID, YT_CHAN)), True)
    check("the source text around a link is kept", by_url[YT1]["source_text"], lambda s: "reference" in s)
    check("all candidates need rights confirmation",
          all(x["rights"]["state"] == "needs_confirmation" and x["rights"]["can_use"] is False
              and any(k in x["rights"]["plain"].lower() for k in ("confirm", "not permission", "not checked"))
              for x in cands), True)
    check("a brief link says it is not permission", "not permission" in by_url[KICK_VID]["rights"]["plain"], True)
    check("a source already in the videos is marked duplicate",
          (by_url[YT1]["duplicate"]["is_duplicate"], by_url[YT1]["duplicate"]["job_id"]), (True, "job-1"))
    check("the duplicate advice says to reuse the existing video", "reuse that video" in by_url[YT1]["recommendation"], True)
    check("a link shared by another campaign says so", by_url[YT1]["duplicate"]["in_campaigns"], ["Second campaign"])
    check("a new source is not marked duplicate", by_url[TW_CLIP]["duplicate"]["is_duplicate"], False)
    check("a source from another campaign is in the ignored list",
          any(x["url"] == "https://discord.gg/example" for x in out["ignored"]), True)
    check("a local address is never listed as a candidate", any("127.0.0.1" in x["url"] for x in cands), False)
    check("a streamer on the campaign adds a channel candidate",
          any(x["origin"] == "creator" and x["canonical_url"] == TW_CHAN for x in cands), True)
    check("a streamer on another campaign is not added",
          any(x["canonical_url"] == "https://www.twitch.tv/OtherStreamer" for x in cands), False)
    check("a video made for the campaign is listed as a job source",
          any(x["origin"] == "job" and x["canonical_url"] == "https://www.youtube.com/watch?v=zzz99999999" for x in cands), True)
    check("summary counts add up",
          (out["summary"]["campaigns_checked"], out["summary"]["candidates"],
           out["summary"]["new"] + out["summary"]["duplicates"]),
          (1, len(cands), len(cands)))
    check("summary says every candidate needs rights confirmation",
          out["summary"]["needs_rights_confirmation"], len(cands))
    check("the answer says what discovery does not do",
          ("does not open" in out["limits"], "Confirm reuse rights" in out["limits"]), (True, True))
    check("no candidates were touched when the limit is one",
          len(sd.discover(campaign_key=KEY1, limit=1, now=NOW)["candidates"]), 1)

# ---- campaign lookup, empty state and all-campaign mode
with ctx.as_user(USER):
    try:
        sd.discover(campaign_key="missing-key", now=NOW)
        check("an unknown campaign key is refused", False, True)
    except LookupError:
        check("an unknown campaign key is refused", True)
    try:
        sd.discover(limit="bad", now=NOW)
        check("a bad limit is refused", False, True)
    except ValueError as e:
        check("a bad limit is refused", "whole number" in str(e), True)
    all_out = sd.discover(now=NOW)
    check("with no key the saved campaigns are checked", all_out["summary"]["campaigns_checked"], 2)
    check("all-campaign mode lists candidates from both", all_out["summary"]["candidates"] >= len(cands), True)
    empty_row = {**ROW, "id": "33333333-3333-3333-3333-333333333333", "title": "No links", "about": "Just a brief with no links."}
    ci.save([ci.from_content_rewards(empty_row, now=NOW)])
    ekey = next(x["key"] for x in ci.saved(limit=20) if x["key"].endswith(empty_row["id"]))
    empty = sd.discover(campaign_key=ekey, now=NOW)
    check("a campaign with no links has no candidates", (empty["candidates"], empty["summary"]["candidates"]), ([], 0))

# ---- agent door, owner route and page
r = c.post("/api/agents/tokens", json={"label": "A scout", "scopes": ["read"]}, headers=ORIGIN)
token = r.json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
check("the source discovery tool is offered", tools.get("sources_discover", {}).get("permission"), "read")
check("the source discovery tool changes nothing",
      (tools.get("sources_discover", {}).get("changes_something"),
       sorted(tools.get("sources_discover", {}).get("arguments", []))), (False, ["campaign_key", "limit"]))
r = c.post("/api/agent/v1/call", json={"tool": "sources_discover", "args": {"campaign_key": KEY1, "limit": 5}},
           headers={"X-Agent-Token": token})
check("an agent gets candidates", (r.status_code, r.json()["result"]["summary"]["candidates"]), (200, 5))
check("an agent cannot pass another argument",
      c.post("/api/agent/v1/call", json={"tool": "sources_discover", "args": {"start": "true"}},
             headers={"X-Agent-Token": token}).status_code, 400)
check("an unknown campaign is not found on the agent door",
      c.post("/api/agent/v1/call", json={"tool": "sources_discover", "args": {"campaign_key": "missing-key"}},
             headers={"X-Agent-Token": token}).status_code, 404)
owner = c.get("/api/sources/discover?campaign_key=" + KEY1)
check("the owner route returns candidates", (owner.status_code, owner.json()["summary"]["candidates"] >= 1), (200, True))
check("the owner route refuses an unknown campaign", c.get("/api/sources/discover?campaign_key=missing-key").status_code, 404)
check("the owner route refuses a bad limit", c.get("/api/sources/discover?limit=abc").status_code, 422)
page_text = c.get("/app/agents").text
check("the Agents page shows source discovery",
      ("Source discovery" in page_text, "/api/sources/discover" in page_text), (True, True))
check("the page shows a source error instead of the empty message",
      ("srcErr" in page_text, "src.problem" in page_text), (True, True))
check("the Agents page has an owner form to confirm reuse rights with a required reference",
      ("/api/sources/rights" in page_text, "agsrcrights" in page_text, "agsrc-ref" in page_text,
       "Where permission came from (required)" in page_text, "Confirm rights" in page_text,
       "Add where the permission came from first." in page_text, "g.sourceRights" in page_text), (True,) * 7)

# ---- ranking and owner rights confirmation
with ctx.as_user(USER):
    ranked = sd.discover(campaign_key=KEY1, now=NOW)
    ranks = [x.get("ranking") for x in ranked["candidates"]]
    check("each candidate is ranked with parts and plain reasons",
          all(isinstance(r, dict) and "score" in r and r["parts"] and r["why"] for r in ranks), True)
    check("candidates are listed best rank first", [r["score"] for r in ranks],
          lambda xs: xs == sorted(xs, reverse=True))
    by_url_r = {x["canonical_url"]: x for x in ranked["candidates"]}
    check("a duplicate source ranks lower than a new brief source",
          by_url_r[YT1]["ranking"]["score"] < by_url_r[KICK_VID]["ranking"]["score"], True)
    try:
        sd.confirm_rights(KEY1, YT1, reference="", now=NOW)
        empty_ref = "no error"
    except ValueError as e:
        empty_ref = str(e)
    check("a rights confirmation needs a written reference", "where the permission came from" in empty_ref, True)
    try:
        sd.confirm_rights("missing-key", YT1, reference="Owner message 2026-12-20", now=NOW)
        missing_camp = "no error"
    except LookupError:
        missing_camp = "not found"
    check("a rights confirmation for an unknown campaign is refused", missing_camp, "not found")
    rec = sd.confirm_rights(KEY1, YT1, reference="Owner message 2026-12-20", note="Synthetic confirmation", now=NOW)
    after = sd.discover(campaign_key=KEY1, now=NOW)
    a_url = {x["canonical_url"]: x for x in after["candidates"]}[YT1]
    check("the confirmed source keeps the owner's reference",
          (a_url["rights"]["state"], a_url["rights"]["can_use"], a_url["rights"]["evidence"]["reference"]),
          ("confirmed", True, "Owner message 2026-12-20"))
    check("the summary counts confirmed rights", after["summary"]["rights_confirmed"], 1)
    listed = sd.rights_records(campaign_key=KEY1)
    check("the saved rights record keeps who confirmed it and when",
          (listed["count"], listed["records"][0]["confirmed_by"], listed["records"][0]["confirmed_at"]),
          (1, USER, NOW))
    check("confirming rights stores a file with a reference",
          (config.user_dir(USER) / "source_rights.json").is_file()
          and "Owner message" in (config.user_dir(USER) / "source_rights.json").read_text(encoding="utf-8"), True)
r = c.post("/api/sources/rights", json={"campaign_key": KEY1, "url": TW_CLIP,
                                         "reference": "Written approval 2026-12-21"}, headers=ORIGIN)
check("the owner route saves a rights confirmation",
      (r.status_code, r.json()["rights"]["url"], r.json()["rights"]["reference"]),
      (200, TW_CLIP, "Written approval 2026-12-21"))
check("the owner route lists confirmations", c.get("/api/sources/rights").json()["count"] >= 2, True)
check("the owner route refuses a missing reference",
      c.post("/api/sources/rights", json={"campaign_key": KEY1, "url": YT1, "reference": ""},
             headers=ORIGIN).status_code, 400)
check("the owner route refuses an unknown campaign",
      c.post("/api/sources/rights", json={"campaign_key": "missing", "url": YT1, "reference": "x"},
             headers=ORIGIN).status_code, 404)
tok2 = c.post("/api/agents/tokens", json={"label": "A rights reader", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
tools2 = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": tok2}).json()["tools"]}
check("the rights list tool is read only",
      (tools2.get("sources_rights", {}).get("permission"), tools2.get("sources_rights", {}).get("changes_something")),
      ("read", False))
got2 = c.post("/api/agent/v1/call", json={"tool": "sources_rights", "args": {}}, headers={"X-Agent-Token": tok2})
check("an agent can read saved rights records", (got2.status_code, got2.json()["result"]["count"] >= 2), (200, True))

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All source discovery checks passed.")
