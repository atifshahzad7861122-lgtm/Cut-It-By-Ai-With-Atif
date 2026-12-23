"""In-app agent loop: stages, saved checkpoints, the policy per account, the self-check and the approval gate.
Runs against the code with an empty data folder, made-up videos and a fake connected account: no network, nothing
is uploaded, and no AI is called. The loop is advanced directly instead of by the server's background thread.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-loop-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import accounts, agentloop, agenttools, approvals, auth, creators, ctx, db, jobs, posting, production, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
ACC = "acc_loop"
agentloop.RETRY_DELAY = 0       # tests do not wait between tries


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def last_step(run, stage):
    rows = [s for s in run.get("steps", []) if s["stage"] == stage]
    return rows[-1] if rows else None


def post_for(jid, cid):
    with ctx.as_user(USER):
        return [p for p in posting.queue(200) if p.get("job") == jid and p.get("clip") == cid]


# nothing outside this machine is contacted
production.ai.ready = lambda: True
production.load.disk_full = lambda: False
production.tools.missing = lambda: []
posting.creators.log = lambda *a, **k: None
posting.alerts.notify = lambda *a, **k: None

with ctx.as_user(USER):
    STREAMER = creators.create({"name": "A streamer"})
    CAMP, _tags = creators.lib_add({"name": "Big campaign", "rate": 2.5, "brief": "Use #bigclips.",
                                    "hashtags": ["bigclips"]})
    CAMP, _added = creators.lib_edit(CAMP["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                                   "ready": True})
    KEY = CAMP["key"]
    accounts._put({"id": ACC, "platform": "tiktok", "name": "@loop", "added": time.time()})
WORDS = [{"w": "the", "s": 31.0, "e": 31.2}, {"w": "answer", "s": 31.3, "e": 31.6}]


def clean_clip(cid, score=88, **extra):
    row = {"id": cid, "start": 10.0, "end": 40.0, "score": score, "hook": "WAIT FOR IT",
           "title": "The moment it broke", "description": "Watch this #bigclips", "hashtags": ["bigclips"],
           "status": "done", "version": 1, "checks": []}
    row.update(extra)
    return row


def make_job(clips):
    with ctx.as_user(USER):
        job = jobs.create({"type": "file", "path": "", "name": "v.mp4"},
                          {"campaign": KEY, "min_len": 20, "max_len": 45}, enqueue=False, creator=STREAMER["id"])
        Path(job["dir"], "words.json").write_text(json.dumps(WORDS), encoding="utf-8")
        job.update({"clips": clips, "status": "done", "title": "A test stream", "duration": 3600,
                    "campaign": KEY, "creator": STREAMER["id"], "error": None})
        jobs.save(job)
        return job


# ---- the page has the Automation part, and the API answers owner-only
page = c.get("/app/agents")
for name, piece in (("automation tab", '["loop", "Automation"'), ("policy save button", "loopPolSave"),
                    ("run start button", "loopRun"), ("run stop button", "loopStop"),
                    ("run pause button", "loopPause"), ("run resume button", "loopResume"),
                    ("approve start button", "loopStartOk"), ("withdraw button", "agwithdraw"),
                    ("run steps view", "ag-steps"), ("hide finished runs button", "loopToggleOld"),
                    ("clear finished runs button", "loopClear"), ("more videos field", "loop_more"),
                    ("all accounts policy option", "all_accounts")):
    check(f"the Agents page has the {name}", piece in page.text, True)
check("the page no longer offers a switch to skip the start gate", "ask_before_start" in page.text, False)
html_page = page.text
check("the Agents page explains what runs:write allows",
      "Start, pause, resume and stop in-app runs. It cannot approve a start or a clip." in html_page, True)
check("the clear finished runs button is wired to the clear route",
      ('data-act="loopClear"' in html_page, "Clear finished runs" in html_page,
       '"/api/agent-loop/runs/finished"' in html_page), (True, True, True))
check("the hide finished runs button toggles finished runs on and off",
      ('data-act="loopToggleOld"' in html_page, "loopHide = !agState().loopHide" in html_page,
       "Hide finished runs" in html_page, "Show finished runs" in html_page, "finishedRun(r)" in html_page),
      (True, True, True, True, True))

loop = c.get("/api/agent-loop").json()
check("the loop route lists the connected social account", [a["id"] for a in loop["accounts"]], [ACC])
pol = next(p for p in loop["policies"] if p["account"] == ACC)
check("the default policy is off, needs a score of 80 and has no start switch",
      (pol["enabled"], "ask_before_start" in pol, pol["min_score"], pol["daily_cap"], pol["saved"]),
      (False, False, 80, 2, False))
check("a score nobody can meet is refused with a plain message",
      (c.put(f"/api/agent-loop/policy/{ACC}", json={"min_score": 250}, headers=ORIGIN).status_code,
       "whole number from 0 to 100" in c.put(f"/api/agent-loop/policy/{ACC}", json={"min_score": 250},
                                             headers=ORIGIN).text), (400, True))
check("a policy for an account that is not connected is refused",
      c.put("/api/agent-loop/policy/acc_nope", json={"enabled": True}, headers=ORIGIN).status_code, 400)
saved = c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": False, "min_score": 75,
                                                     "allow_campaigns": KEY, "daily_cap": 2}, headers=ORIGIN)
check("the owner saves a policy for the account",
      (saved.status_code, saved.json()["policy"]["min_score"], saved.json()["policy"]["allow_campaigns"],
       saved.json()["policy"]["version"]), (200, 75, [KEY], 1))
check("saving again makes the next version",
      c.put(f"/api/agent-loop/policy/{ACC}", json={"min_score": 75}, headers=ORIGIN).json()["policy"]["version"], 2)
with ctx.as_user(USER):
    accounts._put({"id": "acc_loop2", "platform": "youtube", "name": "@loop2", "added": time.time()})
saved_all = c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": False, "min_score": 72, "daily_cap": 2,
                                                       "allow_campaigns": KEY, "all_accounts": True}, headers=ORIGIN)
pol2 = next(p for p in c.get("/api/agent-loop").json()["policies"] if p["account"] == "acc_loop2")
check("a policy can be saved to all connected accounts at once",
      (saved_all.status_code, pol2["min_score"], pol2["enabled"], pol2["allow_campaigns"], pol2["saved"]),
      (200, 72, False, [KEY], True))

tok = c.post("/api/agents/tokens", json={"label": "Outside program", "scopes": ["read", "jobs:write"]},
             headers=ORIGIN).json()["token"]
check("an agent token cannot read the loop settings", c.get("/api/agent-loop", headers={"X-Agent-Token": tok}).status_code, 403)
check("an agent token cannot save a policy",
      c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": True},
            headers={**ORIGIN, "X-Agent-Token": tok}).status_code, 403)
check("an agent token cannot start a run",
      c.post("/api/agent-loop/runs", json={"account": ACC}, headers={**ORIGIN, "X-Agent-Token": tok}).status_code, 403)
tools = c.get("/api/agent/v1/tools", headers={"X-Agent-Token": tok}).json()["tools"]
check("run control tools need runs:write, and no tool approves a start or changes a policy",
      (sorted(t["name"] for t in tools if t["permission"] == "runs:write"),
       [t["name"] for t in tools if "approve" in t["name"] or "policy" in t["name"] or "delete" in t["name"]]),
      (["run_pause", "run_resume", "run_start", "run_stop"], []))
check("a token without runs:write cannot start a run through the door",
      c.post("/api/agent/v1/call", json={"tool": "run_start", "args": {"account": ACC, "goal": "x"}},
             headers={"X-Agent-Token": tok}).status_code, 403)
check("an agent token cannot reach the owner's pause or resume routes",
      (c.post("/api/agent-loop/runs/nope/pause", headers={**ORIGIN, "X-Agent-Token": tok}).status_code,
       c.post("/api/agent-loop/runs/nope/resume", headers={**ORIGIN, "X-Agent-Token": tok}).status_code), (403, 403))

# ---- a run with the policy off: start gate, self-check, owner approval, schedule, review
JOB1 = make_job([clean_clip("clipb1", 88)])
r = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB1["id"], "campaign_key": KEY,
                                         "goal": "My first run"}, headers=ORIGIN)
check("the owner starts a run", (r.status_code, r.json()["run"]["state"], r.json()["run"]["stage"]),
      (200, "running", "check"))
RID = r.json()["run"]["id"]
check("one active run per owner: a second start is refused",
      c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB1["id"], "campaign_key": KEY},
             headers=ORIGIN).status_code, 400)
run = agentloop.advance(RID)
check("the run checks, chooses, and waits at the start gate",
      (run["state"], run["stage"], "approve the start" in run["reason"]), ("waiting", "make", True))
check("the check stage saved a completed checkpoint", last_step(run, "check")["state"], "completed")
check("the choose stage saved the video it picked", last_step(run, "choose")["result"]["job_id"], JOB1["id"])
listed = next(x for x in c.get("/api/agent-loop").json()["runs"] if x["id"] == RID)
check("the page is told the run waits for a start approval", listed["gate"], "start")
check("calling advance again while waiting changes nothing", agentloop.advance(RID)["state"], "waiting")
approved_start = c.post(f"/api/agent-loop/runs/{RID}/approve-start", headers=ORIGIN)
check("the owner approves the start", (approved_start.status_code, approved_start.json()["run"]["state"]),
      (200, "running"))
run = agentloop.advance(RID)
check("after the clips pass, the run waits for the owner's approval",
      (run["state"], run["stage"], "approval" in run["reason"]), ("waiting", "schedule", True))
selfcheck = last_step(run, "selfcheck")["result"]
check("the self-check passed the clean clip", [x["clip_id"] for x in selfcheck["passed"]], ["clipb1"])
check("the approve stage asked the owner with the normal approval request",
      last_step(run, "approve")["result"]["approved"], [])
apps = c.get("/api/approvals").json()["approvals"]
ask = next(a for a in apps if a["job_id"] == JOB1["id"] and a["clip_id"] == "clipb1")
check("the request waits, not auto, and says the built-in agent asked",
      (ask["state"], ask["auto"], ask["asked_by"], ask["can_publish"]), ("waiting", False, "In-app agent", False))
check("nothing was queued while the approval is waiting", post_for(JOB1["id"], "clipb1"), [])
check("withdrawing a normal waiting request is refused (use Reject instead)",
      c.post(f"/api/approvals/{ask['id']}/withdraw", json={}, headers=ORIGIN).status_code, 409)
c.post(f"/api/approvals/{ask['id']}/approve", json={"note": "Looks good"}, headers=ORIGIN)
run = agentloop.advance(RID)
check("after the owner approves, the run queues the post and finishes",
      (run["state"], run["stage"]), ("done", "review"))
sched = last_step(run, "schedule")["result"]
check("the schedule checkpoint names the queued clip", [x["clip_id"] for x in sched["queued"]], ["clipb1"])
check("the post is in the queue for the chosen account",
      post_for(JOB1["id"], "clipb1"), lambda rows: len(rows) == 1 and rows[0]["status"] == "scheduled")
check("the review stage saved a small result",
      last_step(run, "review")["state"], "completed")
toks = c.get("/api/agents/tokens").json()["tokens"]
check("the built-in agent shows in the token list so the owner can turn it off",
      any(t["label"] == "In-app agent" and not t["revoked"] for t in toks), True)
calls = c.get("/api/agents/runs").json()["runs"]
tool_names = {x["tool"] for x in calls}
check("the loop's tool calls are written down in the agent call log",
      {"production_plan", "job_get", "production_review", "approvals_request", "posts_schedule",
       "analytics_summary"} <= tool_names, True)
check("no token is in the call log", tok in c.get("/api/agents/runs").text, False)

# ---- policy on: auto-approve runs only after the owner approves the start
JOB2 = make_job([clean_clip("clipb2", 90)])
pol = c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": True, "min_score": 80,
                                                  "daily_cap": 1, "allow_campaigns": KEY}, headers=ORIGIN).json()["policy"]
check("the owner turns auto-approve on for the account",
      (pol["enabled"], "ask_before_start" in pol, pol["daily_cap"], pol["allow_campaigns"]), (True, False, 1, [KEY]))
r2 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB2["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
RID2 = r2["id"]
run2 = agentloop.advance(RID2)
check("auto-approve does not fire before the owner approves the start",
      (run2["state"], run2["stage"]), ("waiting", "make"))
check("...no approval row and no post exist for the clip yet",
      ([a for a in c.get("/api/approvals").json()["approvals"] if a["job_id"] == JOB2["id"]],
       post_for(JOB2["id"], "clipb2")), ([], []))
check("...and the approve stage has not run", last_step(run2, "approve"), None)
start2 = c.post(f"/api/agent-loop/runs/{RID2}/approve-start", headers=ORIGIN)
check("the owner approves the start", (start2.status_code, start2.json()["run"]["state"]), (200, "running"))
run2 = agentloop.advance(RID2)
check("after the owner approves the start, the policy auto-approves and the run finishes",
      (run2["state"], run2["stage"]), ("done", "review"))
check("every stage saved a completed checkpoint",
      [s["stage"] for s in run2["steps"] if s["state"] == "completed"], list(agentloop.STAGES))
ap2 = last_step(run2, "approve")["result"]
check("the approve checkpoint says the policy approved it", ap2["approved"][0]["how"], "auto")
row2 = next(a for a in c.get("/api/approvals").json()["approvals"]
            if a["job_id"] == JOB2["id"] and a["clip_id"] == "clipb2")
check("the approval is approved, marked auto, asked by the policy, and can post",
      (row2["state"], row2["auto"], row2["asked_by"], row2["can_publish"]), ("approved", True, "Auto policy", True))
check("the post is queued without the owner answering anything",
      post_for(JOB2["id"], "clipb2"), lambda rows: len(rows) == 1 and rows[0]["status"] == "scheduled")
check("no waiting request was made for this clip",
      [a for a in c.get("/api/approvals").json()["approvals"]
       if a["job_id"] == JOB2["id"] and a["state"] == "waiting"], [])

# ---- an old saved "ask off" request is ignored: the start gate always waits for the owner
JOB3A = make_job([clean_clip("clipb3a", 95)])
saved_ask = c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": True, "ask_before_start": False, "min_score": 80,
                                                       "daily_cap": 5, "allow_campaigns": KEY},
                  headers=ORIGIN).json()["policy"]
check("a request to skip the start gate is ignored and not returned",
      ("ask_before_start" in saved_ask, saved_ask["enabled"]), (False, True))
r3a = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB3A["id"], "campaign_key": KEY},
             headers=ORIGIN).json()["run"]
run3a = agentloop.advance(r3a["id"])
check("the run still waits for the owner's start while auto-approve is on",
      (run3a["state"], run3a["stage"], run3a["target"].get("start_approved")), ("waiting", "make", False))
check("no approval row exists before the owner approves the start",
      [a for a in c.get("/api/approvals").json()["approvals"] if a["job_id"] == JOB3A["id"]], [])
stopped3a = c.post(f"/api/agent-loop/runs/{r3a['id']}/stop", headers=ORIGIN)
check("the owner can stop a run at the start gate", (stopped3a.status_code, stopped3a.json()["run"]["state"]),
      (200, "stopped"))

# ---- the daily cap stops a second auto-approval the same day
JOB3 = make_job([clean_clip("clipb3", 95)])
c.put(f"/api/agent-loop/policy/{ACC}", json={"enabled": True, "min_score": 80,
                                             "daily_cap": 1, "allow_campaigns": KEY}, headers=ORIGIN)
r3 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB3["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
run3 = agentloop.advance(r3["id"])
check("the cap is checked only after the owner approves the start",
      (run3["state"], run3["stage"]), ("waiting", "make"))
c.post(f"/api/agent-loop/runs/{r3['id']}/approve-start", headers=ORIGIN)
run3 = agentloop.advance(r3["id"])
check("the daily cap makes the next clip wait for the owner",
      (run3["state"], run3["stage"], "approval" in run3["reason"]), ("waiting", "schedule", True))
ask3 = next(a for a in c.get("/api/approvals").json()["approvals"] if a["job_id"] == JOB3["id"])
check("the capped clip is a normal waiting request, not auto",
      (ask3["state"], ask3["auto"], ask3["asked_by"]), ("waiting", False, "In-app agent"))
check("the approve checkpoint gives the cap as the reason",
      "daily auto-approve limit" in last_step(run3, "approve")["result"]["waiting"][0]["why_waiting"], True)
stopped = c.post(f"/api/agent-loop/runs/{r3['id']}/stop", headers=ORIGIN)
check("the owner stops a waiting run", (stopped.status_code, stopped.json()["run"]["state"]), (200, "stopped"))

# ---- the owner can withdraw an auto-approval before upload
w = c.post(f"/api/approvals/{row2['id']}/withdraw", json={}, headers=ORIGIN)
check("the owner withdraws the auto-approval", (w.status_code, w.json()["state"]), (200, "rejected"))
with ctx.as_user(USER):
    ok, why = approvals.can_publish(JOB2["id"], "clipb2", user=USER, account=ACC)
check("a withdrawn clip may not be posted", (ok, "rejected" in why), (False, True))

# ---- a clip the owner rejected before is never auto-approved again
JOB4 = make_job([clean_clip("clipb4", 96)])
c.put(f"/api/agent-loop/policy/{ACC}", json={"daily_cap": 5}, headers=ORIGIN)
with ctx.as_user(USER):
    old = approvals.request(JOB4["id"], "clipb4", accounts=ACC, asked_by="test", now=time.time())
    approvals.decide(old["id"], False, note="Not this one")
r4 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB4["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
run4 = agentloop.advance(r4["id"])
check("a run with auto-approve still waits for the owner to approve its start",
      (run4["state"], run4["stage"]), ("waiting", "make"))
c.post(f"/api/agent-loop/runs/{r4['id']}/approve-start", headers=ORIGIN)
run4 = agentloop.advance(r4["id"])
check("a clip rejected before waits for the owner, even with auto-approve on",
      (run4["state"], run4["stage"]), ("waiting", "schedule"))
check("it was not auto-approved",
      [a for a in c.get("/api/approvals").json()["approvals"]
       if a["job_id"] == JOB4["id"] and a["asked_by"] == "Auto policy"], [])
check("the reason names the owner's earlier rejection",
      "rejected this clip before" in last_step(run4, "approve")["result"]["waiting"][0]["why_waiting"], True)
c.post(f"/api/agent-loop/runs/{r4['id']}/stop", headers=ORIGIN)

# ---- the self-check sends an unchecked clip to the owner and keeps it out of auto-approve
unchecked = clean_clip("clipc5", 92, title="Unchecked clip", hook="HMM", file="")
unchecked.pop("checks")
JOB5 = make_job([clean_clip("clipb5", 88), unchecked])
r5 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB5["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
run5 = agentloop.advance(r5["id"])
check("the unchecked-clip run also waits for the owner's start", (run5["state"], run5["stage"]), ("waiting", "make"))
c.post(f"/api/agent-loop/runs/{r5['id']}/approve-start", headers=ORIGIN)
run5 = agentloop.advance(r5["id"])
check("a clean clip and an unchecked clip finish the run", run5["state"], "done")
sc5 = last_step(run5, "selfcheck")["result"]
check("only the checked clip passed the self-check", [x["clip_id"] for x in sc5["passed"]], ["clipb5"])
check("the unchecked clip needs a look, with the check named as the reason",
      [(x["clip_id"], x["decision"]) for x in sc5["needs_look"]], [("clipc5", "needs a look")])
check("...and the reason is that its sound and picture were not checked",
      any("not checked" in r for x in sc5["needs_look"] for r in x["reasons"]), True)
apps5 = c.get("/api/approvals").json()["approvals"]
check("the unchecked clip has no approval row at all",
      [a for a in apps5 if a["job_id"] == JOB5["id"] and a["clip_id"] == "clipc5"], [])
check("only the checked clip is queued",
      [p["clip"] for p in post_for(JOB5["id"], "clipb5")], ["clipb5"])
check("the approve checkpoint lists the unchecked clip as skipped",
      [x["clip_id"] for x in last_step(run5, "approve")["result"]["skipped"]], ["clipc5"])

# ---- the self-check handles a missing clip file without crashing, and the clip needs a look
missing = clean_clip("clipm6", 92, title="Missing file clip", hook="LOST", file="missing-file.mp4")
missing.pop("checks")
JOB6 = make_job([clean_clip("clipb6", 88), missing])
r6 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB6["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
agentloop.advance(r6["id"])
c.post(f"/api/agent-loop/runs/{r6['id']}/approve-start", headers=ORIGIN)
run6 = agentloop.advance(r6["id"])
check("self-check handles a missing clip file without crashing the run",
      (run6["state"], run6["stage"]), ("done", "review"))
sc6 = last_step(run6, "selfcheck")["result"]
miss_row = next((x for x in sc6["checked_now"] if x["clip_id"] == "clipm6"), {})
check("the missing file is written down as not checked",
      (miss_row.get("checked_now"), "missing" in (miss_row.get("note") or "")), (False, True))
check("the missing-file clip needs a look and has no approval row",
      ([x["clip_id"] for x in sc6["needs_look"]],
       [a for a in c.get("/api/approvals").json()["approvals"]
        if a["job_id"] == JOB6["id"] and a["clip_id"] == "clipm6"]), (["clipm6"], []))
check("the clean clip in the same run still passes and is queued",
      ([x["clip_id"] for x in sc6["passed"]], [p["clip"] for p in post_for(JOB6["id"], "clipb6")]),
      (["clipb6"], ["clipb6"]))

# ---- the self-check handles an unreadable clip file without crashing, and the clip needs a look
bad = clean_clip("clipu7", 92, title="Unreadable file clip", hook="BAD", file="broken.mp4")
bad.pop("checks")
JOB7 = make_job([bad])
Path(JOB7["dir"], "clips").mkdir(parents=True, exist_ok=True)
Path(JOB7["dir"], "clips", "broken.mp4").write_bytes(b"not a video")
r7 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB7["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
agentloop.advance(r7["id"])
c.post(f"/api/agent-loop/runs/{r7['id']}/approve-start", headers=ORIGIN)
real_measure = agentloop.clipcheck.measure

def unreadable(*a, **k):
    raise RuntimeError("read failed")

agentloop.clipcheck.measure = unreadable
try:
    run7 = agentloop.advance(r7["id"])
finally:
    agentloop.clipcheck.measure = real_measure
check("self-check handles an unreadable clip file without crashing the run",
      (run7["state"], run7["stage"]), ("done", "review"))
sc7 = last_step(run7, "selfcheck")["result"]
bad_row = next((x for x in sc7["checked_now"] if x["clip_id"] == "clipu7"), {})
check("the unreadable file is written down as not checked",
      (bad_row.get("checked_now"), "could not be read" in (bad_row.get("note") or "")), (False, True))
check("the plain note has no raw error, and the raw error is kept as detail",
      ("read failed" in (bad_row.get("note") or ""), bad_row.get("detail")), (False, "read failed"))
check("the unreadable clip needs a look and has no approval row",
      ([x["clip_id"] for x in sc7["needs_look"]],
       [a for a in c.get("/api/approvals").json()["approvals"] if a["job_id"] == JOB7["id"]]),
      (["clipu7"], []))
check("with no passed clip, the run finishes without queueing a post",
      (last_step(run7, "schedule")["result"]["queued"], "No post was queued" in run7["reason"]), ([], True))

# ---- a temporary failure is tried again, and the run carries on
JOB8 = make_job([clean_clip("clipb8", 88)])
real_check = agentloop._STAGE_FUNCS["check"]
tries8 = {"n": 0}


def flaky_check(run, user):
    tries8["n"] += 1
    if tries8["n"] == 1:
        raise RuntimeError("network busy")
    return real_check(run, user)


agentloop._STAGE_FUNCS["check"] = flaky_check
try:
    r8 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB8["id"], "campaign_key": KEY},
                headers=ORIGIN).json()["run"]
    run8 = agentloop.advance(r8["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = real_check
check("a temporary failure keeps the run going for another try",
      (run8["state"], "Trying again soon" in run8["reason"], tries8["n"]), ("running", True, 1))
check("the failed try is saved as a failed checkpoint",
      [s["state"] for s in run8["steps"] if s["stage"] == "check"], ["failed"])
fail8 = next(s for s in run8["steps"] if s["stage"] == "check")
check("the raw error stays out of the visible reason and note, and is kept in detail",
      ("network busy" in run8["reason"], "network busy" in (fail8["note"] or ""), (fail8["result"] or {}).get("detail")),
      (False, False, "network busy"))
run8 = agentloop.advance(r8["id"])
check("the next try succeeds and the run reaches the start gate",
      (run8["state"], run8["stage"], [s["state"] for s in run8["steps"] if s["stage"] == "check"]),
      ("waiting", "make", ["failed", "completed"]))
c.post(f"/api/agent-loop/runs/{r8['id']}/stop", headers=ORIGIN)

# ---- a failure that will not go away stops the run after the set number of tries
JOB9 = make_job([clean_clip("clipb9", 88)])
saved_check = agentloop._STAGE_FUNCS["check"]


def always_fail(run, user):
    raise RuntimeError("service down")


agentloop._STAGE_FUNCS["check"] = always_fail
try:
    r9 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB9["id"], "campaign_key": KEY},
                headers=ORIGIN).json()["run"]
    run9 = agentloop.advance(r9["id"])
    run9 = agentloop.advance(r9["id"])
    run9 = agentloop.advance(r9["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = saved_check
last9 = [s for s in run9["steps"] if s["stage"] == "check"][-1]
check("a run stops after the set number of tries",
      (run9["state"], len([s for s in run9["steps"] if s["stage"] == "check"]), "service down" not in run9["reason"]),
      ("failed", agentloop.MAX_TRIES, True))
check("the last failed step keeps the raw error only in its detail",
      ((last9["result"] or {}).get("detail"), "service down" in (last9["note"] or "")), ("service down", False))

# ---- a permanent failure is not tried again
JOB12 = make_job([clean_clip("clipb12", 88)])
base_check = agentloop._STAGE_FUNCS["check"]
calls12 = {"n": 0}


def permanent_fail(run, user):
    calls12["n"] += 1
    raise agentloop._Fail("The video for this run was not found.")


agentloop._STAGE_FUNCS["check"] = permanent_fail
try:
    r12 = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOB12["id"], "campaign_key": KEY},
                 headers=ORIGIN).json()["run"]
    run12 = agentloop.advance(r12["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = base_check
check("a permanent failure stops at once without a retry",
      (run12["state"], calls12["n"], len([s for s in run12["steps"] if s["stage"] == "check"])),
      ("failed", 1, 1))

# ---- one run can work through more than one video, and each video waits for the owner's start
JOB10 = make_job([clean_clip("clipb10", 88)])
JOB11 = make_job([clean_clip("clipb11", 88)])
rb = c.post("/api/agent-loop/runs", json={"account": ACC, "job_ids": [JOB10["id"], JOB11["id"]],
                                         "campaign_key": KEY}, headers=ORIGIN)
check("the owner starts a run with two videos", rb.status_code, 200)
ridb = rb.json()["run"]["id"]
runb = agentloop.advance(ridb)
check("the first video waits for the owner's start", (runb["state"], runb["stage"], runb["job_id"]),
      ("waiting", "make", JOB10["id"]))
c.post(f"/api/agent-loop/runs/{ridb}/approve-start", headers=ORIGIN)
runb = agentloop.advance(ridb)
check("the same run moves to the second video and waits for its start",
      (runb["id"], runb["state"], runb["stage"], runb["job_id"], runb["target"]["start_approved"]),
      (ridb, "waiting", "make", JOB11["id"], False))
check("the second video was not started before the owner approved it",
      post_for(JOB11["id"], "clipb11"), [])
c.post(f"/api/agent-loop/runs/{ridb}/approve-start", headers=ORIGIN)
runb = agentloop.advance(ridb)
check("after the owner approves the second start, the run finishes both videos",
      (runb["state"], runb["stage"], runb["target"].get("batch")), ("done", "review", []))
check("both videos queued their posts",
      (len(post_for(JOB10["id"], "clipb10")), len(post_for(JOB11["id"], "clipb11"))), (1, 1))
check("the one run keeps steps marked for both videos",
      (runb["id"], len([s for s in runb["steps"] if s["stage"] == "choose"]),
       sorted({s["video"] for s in runb["steps"] if s["stage"] == "choose"}),
       len([s for s in runb["steps"] if s["stage"] == "make" and s["state"] == "completed"])),
      (ridb, 2, [1, 2], 2))
check("the run list shows one run for the two videos",
      [r["id"] for r in c.get("/api/agent-loop").json()["runs"] if r["job_id"] in (JOB10["id"], JOB11["id"])],
      [ridb])
check("a run with mixed links and ids is refused with a plain message",
      (c.post("/api/agent-loop/runs", json={"account": ACC, "urls": ["https://youtu.be/x"],
                                             "job_ids": [JOB10["id"]]}, headers=ORIGIN).status_code,
       "not both" in c.post("/api/agent-loop/runs", json={"account": ACC, "urls": ["https://youtu.be/x"],
                                                           "job_ids": [JOB10["id"]]}, headers=ORIGIN).text), (400, True))
check("a run with more than three videos is refused",
      c.post("/api/agent-loop/runs", json={"account": ACC,
                                            "job_ids": [JOB8["id"], JOB9["id"], JOB10["id"], JOB11["id"]]},
             headers=ORIGIN).status_code, 400)

# ---- stopping a finished run is refused, and a missing run is not found
check("a finished run cannot be stopped", c.post(f"/api/agent-loop/runs/{r5['id']}/stop", headers=ORIGIN).status_code, 409)
check("a run that does not exist is not found", c.post("/api/agent-loop/runs/nosuchrun/stop", headers=ORIGIN).status_code, 404)
check("approving the start of a run that is not at the gate is refused",
      c.post(f"/api/agent-loop/runs/{r5['id']}/approve-start", headers=ORIGIN).status_code, 409)
check("the saved steps keep what each stage decided, stage by stage",
      [s["stage"] for s in run5["steps"]], list(agentloop.STAGES))

# ---- finished runs can be cleared, and only a set number are kept
JOBH = make_job([clean_clip("clipbh", 88)])
rh = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBH["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
agentloop.advance(rh["id"])
c.post(f"/api/agent-loop/runs/{rh['id']}/stop", headers=ORIGIN)
cleared = c.delete("/api/agent-loop/runs/finished", headers=ORIGIN)
check("the owner clears finished runs and their steps",
      (cleared.status_code, cleared.json()["removed"] >= 1, c.get("/api/agent-loop").json()["runs"]),
      (200, True, []))
ract = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBH["id"], "campaign_key": KEY},
              headers=ORIGIN).json()["run"]
agentloop.advance(ract["id"])
cleared2 = c.delete("/api/agent-loop/runs/finished", headers=ORIGIN)
check("clearing finished runs keeps the active run",
      (cleared2.json()["removed"], [x["id"] for x in c.get("/api/agent-loop").json()["runs"]]), (0, [ract["id"]]))
c.post(f"/api/agent-loop/runs/{ract['id']}/stop", headers=ORIGIN)
rnew = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBH["id"], "campaign_key": KEY},
              headers=ORIGIN).json()["run"]
agentloop.advance(rnew["id"])
c.post(f"/api/agent-loop/runs/{rnew['id']}/stop", headers=ORIGIN)
removed = agentloop.prune_runs(USER, keep=1)
check("only the newest run is kept when the limit is set",
      (removed, len(c.get("/api/agent-loop").json()["runs"])), (1, 1))

# ---- Phase 1: pause and resume, owner routes and agent run control
JOBP = make_job([clean_clip("clipbp", 88)])
rp = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBP["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
runp = agentloop.advance(rp["id"])
check("a run reaches the start gate before pause tests", (runp["state"], runp["stage"]), ("waiting", "make"))
paused = c.post(f"/api/agent-loop/runs/{rp['id']}/pause", headers=ORIGIN)
check("the owner can pause a waiting run", (paused.status_code, paused.json()["run"]["state"], paused.json()["run"]["gate"]),
      (200, "paused", None))
check("a paused run remembers where it was", paused.json()["run"]["target"].get("paused_from"), "waiting")
check("a paused run is still active: a second run is refused",
      c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBP["id"], "campaign_key": KEY},
             headers=ORIGIN).status_code, 400)
cleared_p = c.delete("/api/agent-loop/runs/finished", headers=ORIGIN).json()["removed"]
check("clearing finished runs keeps a paused run",
      (cleared_p >= 1, agentloop.get_run(rp["id"], USER)["state"]), (True, "paused"))
import sqlalchemy as sa  # noqa: E402
with db.engine.begin() as conn:
    conn.execute(sa.update(db.agent_runs).where(db.agent_runs.c.id == rp["id"]).values(created_at=1.0))
agentloop.prune_runs(USER, keep=1)
check("pruning old runs keeps a paused run", agentloop.get_run(rp["id"], USER) is not None, True)
resumed = c.post(f"/api/agent-loop/runs/{rp['id']}/resume", headers=ORIGIN)
check("the owner can resume a paused run",
      (resumed.status_code, resumed.json()["run"]["state"], resumed.json()["run"]["stage"], resumed.json()["run"]["gate"]),
      (200, "waiting", "make", "start"))
check("resuming a run that is not paused is refused",
      c.post(f"/api/agent-loop/runs/{rp['id']}/resume", headers=ORIGIN).status_code, 409)
check("pausing a missing run is not found", c.post("/api/agent-loop/runs/nosuchrun/pause", headers=ORIGIN).status_code, 404)
check("resuming a missing run is not found", c.post("/api/agent-loop/runs/nosuchrun/resume", headers=ORIGIN).status_code, 404)
c.post(f"/api/agent-loop/runs/{rp['id']}/pause", headers=ORIGIN)
stoppedp = c.post(f"/api/agent-loop/runs/{rp['id']}/stop", headers=ORIGIN)
check("a paused run can be stopped", (stoppedp.status_code, stoppedp.json()["run"]["state"]), (200, "stopped"))
check("a finished run cannot be paused", c.post(f"/api/agent-loop/runs/{rp['id']}/pause", headers=ORIGIN).status_code, 409)

# a running run that is idle pauses at once; resume puts it back to running
JOBQ = make_job([clean_clip("clipbq", 88)])
rq = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBQ["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
paused_running = c.post(f"/api/agent-loop/runs/{rq['id']}/pause", headers=ORIGIN)
check("a running run that is idle can be paused at once",
      (paused_running.status_code, paused_running.json()["run"]["state"],
       paused_running.json()["run"]["target"].get("paused_from")), (200, "paused", "running"))
check("advancing a paused run does nothing", agentloop.advance(rq["id"])["state"], "paused")
resumed_running = c.post(f"/api/agent-loop/runs/{rq['id']}/resume", headers=ORIGIN)
check("resuming puts a running run back to running",
      (resumed_running.json()["run"]["state"], resumed_running.json()["run"]["stage"]), ("running", "check"))
runq = agentloop.advance(rq["id"])
check("the resumed run reaches the start gate", (runq["state"], runq["stage"]), ("waiting", "make"))
c.post(f"/api/agent-loop/runs/{rq['id']}/stop", headers=ORIGIN)

# a pause asked during a step takes effect after that step, without losing its checkpoint
JOBR = make_job([clean_clip("clipbr", 88)])
rr = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBR["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
real_check2 = agentloop._STAGE_FUNCS["check"]


def pause_during_check(run, user):
    agentloop.pause_run(run["id"])
    return real_check2(run, user)


agentloop._STAGE_FUNCS["check"] = pause_during_check
try:
    runr = agentloop.advance(rr["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = real_check2
check("a pause asked during a step takes effect after that step",
      (runr["state"], runr["stage"], last_step(runr, "check")["state"], runr["target"].get("paused_from")),
      ("paused", "check", "completed", "running"))
resumed_r = c.post(f"/api/agent-loop/runs/{rr['id']}/resume", headers=ORIGIN).json()["run"]
check("the run resumes from the saved step", (resumed_r["state"], resumed_r["stage"]), ("running", "check"))
runr = agentloop.advance(rr["id"])
check("after resume it carries on to the start gate", (runr["state"], runr["stage"]), ("waiting", "make"))
c.post(f"/api/agent-loop/runs/{rr['id']}/stop", headers=ORIGIN)

# phase 1 review edge cases: pause during a step that ends waiting, stop wins over pause, long `more` list
JOBW = make_job([clean_clip("clipbw", 88)])
rw = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBW["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
real_check3 = agentloop._STAGE_FUNCS["check"]


def pause_while_waiting(run, user):
    agentloop.pause_run(run["id"])
    raise agentloop._Waiting("Waiting for your answer.")


agentloop._STAGE_FUNCS["check"] = pause_while_waiting
try:
    runw = agentloop.advance(rw["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = real_check3
check("a pause during a step that ends waiting keeps the waiting place",
      (runw["state"], last_step(runw, "check")["state"], runw["target"].get("paused_from"),
       runw["target"].get("paused_reason")),
      ("paused", "awaiting_human", "waiting", "Waiting for your answer."))
runw2 = c.post(f"/api/agent-loop/runs/{rw['id']}/resume", headers=ORIGIN).json()["run"]
check("resuming that run puts it back to waiting with its reason",
      (runw2["state"], runw2["reason"]), ("waiting", "Waiting for your answer."))
c.post(f"/api/agent-loop/runs/{rw['id']}/stop", headers=ORIGIN)

JOBX = make_job([clean_clip("clipbx", 88)])
rx = c.post("/api/agent-loop/runs", json={"account": ACC, "job_id": JOBX["id"], "campaign_key": KEY},
            headers=ORIGIN).json()["run"]
seen = {"err": None}


def stop_then_pause(run, user):
    agentloop.stop_run(run["id"])
    try:
        agentloop.pause_run(run["id"])
    except ValueError as e:
        seen["err"] = str(e)
    return real_check3(run, user)


agentloop._STAGE_FUNCS["check"] = stop_then_pause
try:
    runx = agentloop.advance(rx["id"])
finally:
    agentloop._STAGE_FUNCS["check"] = real_check3
check("a stop requested during a step wins over a pause, and a pause is refused",
      (runx["state"], seen["err"] or "", runx["target"].get("pause_requested")),
      ("stopped", "That run is already stopping.", None))

long_more = ("https://youtu.be/" + "a" * 600)[:500] + "\n" + ("https://youtu.be/" + "b" * 600)[:500]
cleaned = agenttools._clean("run_start", {"account": ACC, "more": long_more}, agenttools.TOOLS["run_start"])
check("a run_start list of two long videos is not cut short", len(cleaned["more"]), len(long_more))

# Hermes / agent token with runs:write controls runs through the door; owner-only gates stay closed
rtok = c.post("/api/agents/tokens", json={"label": "Run controller", "scopes": ["read", "runs:write"]},
              headers=ORIGIN).json()["token"]


def door(tool, args=None, key=""):
    body = {"tool": tool, "args": args or {}}
    if key:
        body["idempotency_key"] = key
    return c.post("/api/agent/v1/call", json=body, headers={"X-Agent-Token": rtok})


JOBT = make_job([clean_clip("clipbt", 88)])
one = door("run_start", {"account": ACC, "job_id": JOBT["id"], "campaign_key": KEY, "goal": "Hermes run"},
           key="run-start-1")
check("an agent with runs:write starts a run through the door",
      (one.status_code, one.json()["result"]["run"]["state"], one.json()["replayed"]), (200, "running", False))
ridt = one.json()["result"]["run"]["id"]
two = door("run_start", {"account": ACC, "job_id": JOBT["id"], "campaign_key": KEY, "goal": "Hermes run"},
           key="run-start-1")
check("the same idempotency key does not start a second run",
      (two.status_code, two.json()["replayed"], two.json()["result"]["run"]["id"]), (200, True, ridt))
check("the agent can list runs", [r["id"] for r in door("runs_list").json()["result"]["runs"] if r["id"] == ridt], [ridt])
check("the agent can read one run with its steps", door("run_get", {"run_id": ridt}).json()["result"]["id"], ridt)
check("the agent can pause a run", door("run_pause", {"run_id": ridt}).json()["result"]["run"]["state"], "paused")
check("the agent can resume a run", door("run_resume", {"run_id": ridt}).json()["result"]["run"]["state"], "running")
runt = agentloop.advance(ridt)
check("the agent-started run still waits for the owner's start",
      (runt["state"], runt["stage"], runt["target"].get("start_approved")), ("waiting", "make", False))
check("the agent cannot approve the start through the door", door("approve_start", {"run_id": ridt}).status_code, 404)
check("the agent cannot reach the owner's approve-start route",
      c.post(f"/api/agent-loop/runs/{ridt}/approve-start", headers={"X-Agent-Token": rtok}).status_code, 403)
check("the agent can stop a run", door("run_stop", {"run_id": ridt}).json()["result"]["run"]["state"], "stopped")

# the operational log keeps the run history and never writes a token
logp = Path(os.environ["PEAKCUT_DATA"], "logs", "ops.jsonl")
lines = [json.loads(x) for x in logp.read_text(encoding="utf-8").splitlines() if x.strip()]
events = {x["event"] for x in lines}
check("the operational log records run lifecycle events",
      {"run_created", "run_paused", "run_resumed", "run_finished"} <= events, True)
check("the operational log has no agent token", rtok in logp.read_text(encoding="utf-8"), False)

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All in-app agent loop checks passed.")
