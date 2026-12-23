"""Clip production and quality control (Phase 5): a plan says what a video will become and what stops a start, and a
review decides clip by clip whether it may be posted, against the campaign's own rules as well as PeakCut's checks.
Runs against the code directly with an empty data folder, made-up jobs and no network."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-prod-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3")     # this machine's drive keeps 15 GB free by default
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import approvals, auth, campaign_rules, creators, ctx, db, jobs, production, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
JID = "20261214-150000-abcdef1234"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


with ctx.as_user(USER):
    STREAMER = creators.create({"name": "A streamer"})
    CAMP, _tags = creators.lib_add({"name": "Big campaign", "rate": 2.5, "brief": "Use #bigclips and say the name.",
                                    "hashtags": ["bigclips"]})
    CAMP, _added = creators.lib_edit(CAMP["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                                        "ready": True})
KEY = CAMP["key"]

# ---- ready to start, or not: the plan says which, and why
blocked = None
with ctx.as_user(USER):
    blocked = production.plan(creator_id=STREAMER["id"], campaign_key=KEY, now=NOW)
with ctx.as_user(USER):
    DRAFT, _ = creators.lib_add({"name": "A campaign not set up yet"})
    draft = production.plan(creator_id=STREAMER["id"], campaign_key=DRAFT["key"], now=NOW)
check("a campaign that is not set up blocks the start", draft["can_start"], False)
check("...and says that is why", draft["blockers"], lambda bs: any("not set up" in b for b in bs))
check("a plan says it cannot start without an AI key", blocked["can_start"], False)
check("...and names that as the reason", blocked["blockers"], lambda bs: any("AI key" in b for b in bs))
check("a blocked plan is marked blocked", blocked["decision"], "blocked")

REAL_READY = production.ai.ready
production.ai.ready = lambda: True
production.load.disk_full = lambda: False
production.tools.missing = lambda: []
with ctx.as_user(USER):
    p = production.plan(creator_id=STREAMER["id"], campaign_key=KEY, now=NOW)
check("with an AI key the plan can start", (p["can_start"], p["decision"]), (True, "can start"))
check("it says the campaign and the streamer", (p["campaign"]["key"], p["creator"]["name"]), (KEY, "A streamer"))
check("its rules come from the campaign", (p["what"]["min_len"], p["what"]["max_len"], p["what"]["max_clips"]), (20, 45, 3))
check("...and it says where they came from", p["source_of_rules"], "the campaign's own rules")
check("it says the hashtags its clips will carry", p["what"]["hashtags"], ["bigclips"])
check("it says what a clip can pay", p["what"]["rate_per_1000"], 2.5)
check("it says what it cannot know", p["unknowns"], lambda us: any("cannot promise" in u for u in us))
def planned(**kw):
    with ctx.as_user(USER):
        return production.plan(now=NOW, **kw)


check("a plan without a campaign says so", planned(creator_id=STREAMER["id"])["warnings"],
      lambda ws: any("No campaign" in w for w in ws))
check("a link that is not a video site is refused before starting",
      planned(creator_id=STREAMER["id"], campaign_key=KEY, url="https://example.invalid/x")["blockers"],
      lambda bs: any("YouTube" in b for b in bs))
check("a good link is not a blocker",
      planned(creator_id=STREAMER["id"], campaign_key=KEY, url="https://www.youtube.com/watch?v=abc")["can_start"],
      True)
for name, kw in (("campaign", {"campaign_key": "nosuchkey"}), ("streamer", {"creator_id": "nobody"})):
    try:
        planned(**kw)
        outcome = "no error"
    except LookupError:
        outcome = "not found"
    check(f"a {name} that is not there is not found", outcome, "not found")

# ---- a review decides each clip, against the campaign's length and hashtags
WORDS = [{"w": "the", "s": 31.0, "e": 31.2}, {"w": "answer", "s": 31.3, "e": 31.6}]
D = tempfile.mkdtemp(prefix="pc-job-")
Path(D, "words.json").write_text(json.dumps(WORDS), encoding="utf-8")
GOOD = {"id": "clip01", "start": 10.0, "end": 40.0, "score": 88, "reason": "Viewers replayed it.",
        "hook": "WAIT FOR IT", "title": "The moment it broke", "status": "done", "version": 2, "checks": [],
        "hashtags": ["bigclips"], "heard": {"a": 10.0, "b": 40.0, "lang": "en", "words": [{"w": "hello", "s": 11.0, "e": 11.3}]}}
LONG = {"id": "clip02", "start": 100.0, "end": 160.0, "score": 80, "reason": "It was funny.",
        "hook": "NO WAY", "title": "He did not expect that", "status": "done", "version": 1, "checks": [],
        "hashtags": ["bigclips"]}
NO_TAGS = {"id": "clip03", "start": 200.0, "end": 230.0, "score": 70, "reason": "A good answer.",
           "hook": "THE ANSWER", "title": "He answered", "status": "done", "version": 1, "checks": [],
           "hashtags": []}
BROKEN = {"id": "clip04", "start": 300.0, "end": 330.0, "score": 60, "reason": "A good part.",
          "hook": "GONE", "title": "The missing moment", "status": "error", "version": 0,
          "error": "The original video is no longer kept."}
NC = {"id": "clip05", "start": 400.0, "end": 430.0, "score": 75, "reason": "A good part.",
      "hook": "CHECK", "title": "Not checked", "status": "done", "version": 1, "hashtags": ["bigclips"]}
JOB = {"id": JID, "user": USER, "kind": "video", "creator": "", "dir": D, "created": NOW - 60,
       "source": {"type": "url", "name": "A stream", "url": "https://example.invalid/v"},
       "options": {"lang": "en", "min_len": 20, "max_len": 45, "max_clips": 3}, "status": "done",
       "title": "A long stream", "duration": 3600, "campaign": KEY,
       "clips": [GOOD, LONG, NO_TAGS, BROKEN, NC], "error": None, "ai": {"model": "a model", "tokens": 100}}
production.jobs.get = lambda jid: JOB if jid == JID else None
production.jobs.list_jobs = lambda: [JOB]
with ctx.as_user(USER):
    r = production.review(job_id=JID, now=NOW)
ROWS = {x["clip_id"]: x for x in r["clips"]}
check("the review names the video and campaign", (r["video"]["id"], r["campaign"]["key"]), (JID, KEY))
check("it uses the campaign's rules", (r["rules"]["min_len"], r["rules"]["max_len"], r["rules"]["hashtags"]), (20, 45, ["bigclips"]))
check("a clean clip passes", (ROWS["clip01"]["decision"], ROWS["clip01"]["can_post"]), ("pass", True))
check("...and needs nothing doing", ROWS["clip01"]["fix"], "post it")
check("a clip that is too long needs a look", (ROWS["clip02"]["decision"], ROWS["clip02"]["can_post"]), ("needs a look", False))
check("...and the reason gives both lengths", ROWS["clip02"]["reasons"],
      lambda rs: any("60 seconds" in x and "20 to 45" in x for x in rs))
check("...and says what to do", ROWS["clip02"]["fix"], lambda s: s.startswith("trim it"))
check("a clip without the campaign's hashtag needs a look", ROWS["clip03"]["decision"], "needs a look")
check("...and names the hashtag", ROWS["clip03"]["reasons"], lambda rs: any("#bigclips" in x for x in rs))
check("a clip that was not made fails", (ROWS["clip04"]["decision"], ROWS["clip04"]["can_post"]), ("fail", False))
check("...and says what to do", ROWS["clip04"]["fix"], "make it again, or delete it")
check("a clip nobody checked needs a look, not a pass", (ROWS["clip05"]["decision"], ROWS["clip05"]["can_post"]),
      ("needs a look", False))
check("...and says what to check", ROWS["clip05"]["fix"], "check its sound and picture before posting")
check("the counts add up", r["counts"], {"pass": 1, "needs a look": 3, "fail": 1})
check("the review says what it is not", "never a pass", lambda s: s in r["limits"])
with ctx.as_user(USER):
    check("a review without a video id uses the newest", production.review(now=NOW)["video"]["id"], JID)
try:
    production.review(job_id="missing", now=NOW)
    no_job = "no error"
except LookupError:
    no_job = "not found"
check("a video that is not there is not found", no_job, "not found")

GONE_ID = "20261214-160000-ffffffffff"
GONE = {**JOB, "id": GONE_ID, "campaign": "gone-key"}
production.jobs.get = lambda jid: GONE if jid == GONE_ID else JOB if jid == JID else None
with ctx.as_user(USER):
    gone = production.review(job_id=GONE_ID, now=NOW)
check("a campaign that has gone is said, not guessed", gone["unknowns"],
      lambda us: any("not in My campaigns" in u for u in us))
check("...and no clip is passed without its rules", [x["decision"] for x in gone["clips"]],
      lambda ds: "pass" not in ds)
check("...and the reason says its rules are not known", gone["clips"][0]["reasons"],
      lambda rs: any("rules are not known" in r for r in rs))
check("...and says what to do", gone["clips"][0]["fix"], "add the campaign to My campaigns again, or review it by hand")

# ---- the plans and decisions are written down, and the first check is kept
with ctx.as_user(USER):
    kept = {x["key"]: x for x in production.saved()}
    check("the plan is written down", kept.get(p["key"], {}).get("kind"), "plan")
    check("...with its decision", kept[p["key"]]["decision"], "can start")
    check("each clip decision is written down",
          (kept["qc:" + JID + ":clip01"]["kind"], kept["qc:" + JID + ":clip01"]["decision"]), ("qc", "pass"))
    first = kept[p["key"]]["first_seen"]
    production.plan(creator_id=STREAMER["id"], campaign_key=KEY, now=NOW + 60)
    check("checking again keeps the first-seen date",
          [x for x in production.saved() if x["key"] == p["key"]][0]["first_seen"], first)

# ---- the tools on the agent door
tok = c.post("/api/agents/tokens", json={"label": "A producer", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
wtok = c.post("/api/agents/tokens", json={"label": "A starter", "scopes": ["read", "jobs:write"]},
              headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": tok}).json()["tools"]}
check("the plan tool is offered", tools.get("production_plan", {}).get("permission"), "read")
check("the review tool is offered", tools.get("production_review", {}).get("permission"), "read")
check("starting a production needs the write permission", tools.get("production_start", {}).get("permission"),
      "jobs:write")
check("only starting changes anything",
      (tools["production_plan"]["changes_something"], tools["production_review"]["changes_something"],
       tools["production_start"]["changes_something"]), (False, False, True))


def agent(tool, args=None, token=None):
    return c.post("/api/agent/v1/call", json={"tool": tool, "args": args or {}}, headers={"X-Agent-Token": token or tok})


got = agent("production_plan", {"creator_id": STREAMER["id"], "campaign_key": KEY})
check("an agent gets the plan", (got.status_code, got.json()["result"]["can_start"]), (200, True))
check("an agent gets the review", agent("production_review", {"job_id": JID}).json()["result"]["counts"]["pass"], 1)
check("a read token may not start a production",
      agent("production_start", {"url": "https://www.youtube.com/watch?v=abc"}).status_code, 403)
production.ai.ready = REAL_READY      # no working key again: a start must be refused by PeakCut itself
check("a campaign that is not there is not found",
      agent("production_start", {"url": "https://www.youtube.com/watch?v=abc", "campaign_key": "nokey"},
            token=wtok).status_code, 404)
check("a link that is not a video site is refused",
      agent("production_start", {"url": "https://example.invalid/x"}, token=wtok).status_code, 400)
check("a video cannot start without a working AI key",
      agent("production_start", {"url": "https://www.youtube.com/watch?v=abc", "campaign_key": KEY},
            token=wtok).status_code, 409)
check("an argument the tool does not take is refused", agent("production_plan", {"sort": "best"}).status_code, 400)
check("the calls are written down", c.get("/api/agent/v1/runs", headers={"X-Agent-Token": tok}).json()["runs"],
      lambda rows: any(x["tool"] == "production_review" for x in rows))

# ---- Phase 0 QC hardening: duplicate file, format, prohibited swaps and safe correction
with ctx.as_user(USER):
    QJOB = jobs.create({"type": "file", "path": "", "name": "qc-source.mp4"},
                       {"campaign": KEY, "min_len": 20, "max_len": 45}, enqueue=False, creator=STREAMER["id"])
    QJID = QJOB["id"]
    QDIR = Path(QJOB["dir"]) / "clips"
    QDIR.mkdir(parents=True, exist_ok=True)
    QCLIP = {"id": "dup01", "start": 0.0, "end": 30.0, "score": 85, "reason": "Viewers replayed it.",
             "hook": "WAIT", "title": "Same bytes", "status": "done", "version": 1, "checks": [],
             "hashtags": ["bigclips"], "file": "dup01.mp4"}
    (QDIR / "dup01.mp4").write_bytes(b"same-clip-bytes-phase0")
    QJOB["clips"] = [QCLIP]
    QJOB["status"] = "done"
    QJOB["title"] = "QC stream"
    jobs.save(QJOB)


DJID = ""
DJOB = None


def qjob_get(jid):
    if jid == JID:
        return JOB
    if jid == QJID:
        return QJOB
    if DJID and jid == DJID:
        return DJOB
    return None


production.jobs.get = qjob_get
with ctx.as_user(USER):
    first_review = production.review(job_id=QJID, now=NOW)
qrow = first_review["clips"][0]
check("a clip's content hash is recorded and checked",
      (qrow["duplicate"]["checked"], bool(qrow["content_hash"]), qrow["duplicate"]["is_duplicate"]),
      (True, True, False))
check("a clip with no format problems passes", qrow["decision"], "pass")
with ctx.as_user(USER):
    DJOB = jobs.create({"type": "file", "path": "", "name": "qc-source2.mp4"},
                       {"campaign": KEY, "min_len": 20, "max_len": 45}, enqueue=False, creator=STREAMER["id"])
    DJID = DJOB["id"]
    DDIR = Path(DJOB["dir"]) / "clips"
    DDIR.mkdir(parents=True, exist_ok=True)
    (DDIR / "copy01.mp4").write_bytes(b"same-clip-bytes-phase0")
    DCLIP = {**QCLIP, "id": "copy01", "file": "copy01.mp4", "title": "Copy clip"}
    DJOB["clips"] = [DCLIP]
    DJOB["status"] = "done"
    DJOB["title"] = "Other QC stream"
    jobs.save(DJOB)
production.jobs.get = qjob_get
with ctx.as_user(USER):
    dup_review = production.review(job_id=DJID, now=NOW)
drow = dup_review["clips"][0]
check("the same clip file in another video is caught as a duplicate",
      (drow["duplicate"]["is_duplicate"], drow["decision"],
       any("same video file" in r for r in drow["reasons"])), (True, "needs a look", True))
with ctx.as_user(USER):
    campaign_rules.save(KEY, {"fields": {"prohibited": {"value": ["scam"], "required": True}}})
    BCLIP = {**QCLIP, "id": "bad01", "file": "bad01.mp4", "title": "Bad shape",
             "description": "Watch this sc4m deal", "content_hash": "",
             "format": {"checked": True, "width": 1920, "height": 1080, "aspect": "16:9", "duration": 30.0,
                        "problems": [{"code": "wrong_aspect", "text": "The clip is 16:9, not 9:16."}], "error": ""}}
    (QDIR / "bad01.mp4").write_bytes(b"bad-shape-clip-bytes")
    QJOB["clips"] = [QCLIP, BCLIP]
    jobs.save(QJOB)
production.jobs.get = qjob_get
with ctx.as_user(USER):
    bad_review = production.review(job_id=QJID, now=NOW)
brow = next(r for r in bad_review["clips"] if r["clip_id"] == "bad01")
check("a seeded wrong-format clip needs a look with the format reason",
      (brow["decision"], any("not 9:16" in r for r in brow["reasons"])), ("needs a look", True))
check("prohibited words are caught through simple character swaps",
      any("prohibits" in r for r in brow["reasons"]), True)
check("the exportable QC detail holds format, checks and compliance status",
      (brow["format"]["checked"], brow["compliance"]["text_checked"], brow["compliance"]["visual_checked"],
       any(c.get("code") == "wrong_aspect" for c in brow["format"]["problems"])), (True, True, False, True))
with ctx.as_user(USER):
    QJOB["clips"] = [QCLIP]
    jobs.save(QJOB)
production.jobs.get = qjob_get
with ctx.as_user(USER):
    asked_c = approvals.request(QJID, "dup01", accounts="acc_tt")
    approved_c = approvals.decide(asked_c["id"], True, now=NOW + 1)
    before_ok = approvals.can_publish(QJID, "dup01", user=USER, account="acc_tt")[0]
    corrected = production.correction(QJID, "dup01", {"title": "Corrected clip"}, note="fix title", now=NOW + 2)
    after_state = approvals.state(QJID, "dup01", user=USER)
    after_ok = approvals.can_publish(QJID, "dup01", user=USER, account="acc_tt")[0]
    queued_clip = jobs.get(QJID)["clips"][0]
check("a clean approved clip can post before correction", (approved_c["state"], before_ok), ("approved", True))
check("a correction expires the old approval and blocks posting",
      (after_state["state"], after_ok, corrected["approvals_invalidated"]), ("expired", False, 1))
check("a correction keeps the previous version details",
      (queued_clip["previous_versions"][0]["version"], queued_clip["status"]), (1, "queued"))

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All production checks passed.")
