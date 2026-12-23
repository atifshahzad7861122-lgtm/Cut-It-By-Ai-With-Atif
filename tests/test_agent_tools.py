"""Agents (Phase 2): a token says which user an agent works for and what it may do. Every call is written down,
and the same idempotency key twice does the work once. Runs against the code directly, with its own empty data
folder and no network."""
import os
import sys
import tempfile

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-agent-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import db, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def call(token, tool, args=None, key=""):
    body = {"tool": tool, "args": args or {}}
    if key:
        body["idempotency_key"] = key
    return c.post("/api/agent/v1/call", json=body, headers={"X-Agent-Token": token})


# ---- no token, no way in
check("the tool list needs a token", c.get("/api/agent/v1/tools").status_code, 401)
check("a made-up token is refused", c.get("/api/agent/v1/tools", headers={"X-Agent-Token": "pk_" + "x" * 40}).status_code, 401)
check("a call without a token is refused", c.post("/api/agent/v1/call", json={"tool": "jobs_list"}).status_code, 401)
check("an agent header outside the agent address is still refused",
      c.get("/api/jobs", headers={"X-Agent-Token": "pk_" + "x" * 40}).status_code, 403)

# ---- the owner makes a token that may only read
r = c.post("/api/agents/tokens", json={"label": "A reader", "scopes": ["read"]}, headers=ORIGIN)
check("a token is made", (r.status_code, r.json()["scopes"]), (200, ["read"]))
read_token = r.json()["token"]
check("the token is long and recognisable", read_token, lambda t: t.startswith("pk_") and len(t) > 30)
check("the token is shown once", c.get("/api/agents/tokens").text.find(read_token), -1)
listed = c.get("/api/agents/tokens").json()
check("it is listed with its last four characters", (len(listed["tokens"]), listed["tokens"][0]["hint"]),
      (1, read_token[-4:]))
check("the permissions are listed", listed["permissions"], ["read", "jobs:write", "runs:write", "supervisor:write"])
check("a permission nobody offers is refused",
      c.post("/api/agents/tokens", json={"scopes": ["delete:everything"]}, headers=ORIGIN).status_code, 400)

# ---- what it may do
tools = c.get("/api/agent/v1/tools", headers={"X-Agent-Token": read_token}).json()
names = [t["name"] for t in tools["tools"]]
check("the tools are listed", tools["version"], 1)
check("the read tools are there", ("system_status" in names, "jobs_list" in names, "job_start" in names), (True, True, True))
check("the run tools are there",
      all(n in names for n in ("runs_list", "run_get", "run_start", "run_stop", "run_pause", "run_resume")), True)
check("run control needs its own permission",
      [t["permission"] for t in tools["tools"] if t["name"] in ("run_start", "run_stop", "run_pause", "run_resume")],
      ["runs:write"] * 4)
check("each tool says its permission and arguments",
      all(("permission" in t and "arguments" in t and "changes_something" in t) for t in tools["tools"]), True)
check("nothing that deletes or lets an agent approve is offered",
      [n for n in names if "delete" in n or "approve" in n], [])
# Phase 7 added posting, but only two post tools: put an approved clip in the queue, and read the queue. There is no
# tool that uploads, publishes or presses "Post now", and the queue asks for the owner's approval before any upload.
check("posting is offered only as queue and schedule, never a direct upload",
      sorted(n for n in names if "post" in n), ["posts_queue", "posts_schedule"])

st = call(read_token, "system_status")
check("a read tool answers", st.status_code, 200)
check("the answer says how PeakCut is", st.json()["result"], lambda x: isinstance(x["disk_full"], bool) and "ai" in x and "jobs" in x)
check("the videos can be listed", call(read_token, "jobs_list").json()["result"], [])

w = call(read_token, "job_start", {"url": "https://www.youtube.com/watch?v=abc"})
check("a read token may not start a video", w.status_code, 403)
check("...and is told which permission it needs", "jobs:write" in w.text, True)
check("a read token may not start a run", call(read_token, "run_start", {"account": "acc_nope", "goal": "x"}).status_code, 403)
check("a read token can list runs", call(read_token, "runs_list").json()["result"]["runs"], [])
check("a missing run is not found", call(read_token, "run_get", {"run_id": "nope"}).status_code, 404)

check("a video id that does not exist is not found", call(read_token, "job_get", {"job_id": "nope"}).status_code, 404)
check("a missing argument is named", call(read_token, "job_get").json()["detail"], lambda d: "job_id" in d)
check("an argument the tool does not take is refused", call(read_token, "jobs_list", {"job_id": "x"}).status_code, 400)
check("a tool that does not exist is refused", call(read_token, "rm -rf").status_code, 404)
check("no tool means no call", call(read_token, "").status_code, 404)

# ---- a token that may also give PeakCut work
r = c.post("/api/agents/tokens", json={"label": "A worker", "scopes": ["read", "jobs:write"]}, headers=ORIGIN)
write_token = r.json()["token"]
started = call(write_token, "job_start", {"url": "https://example.com/x"})
check("a video cannot be started without a working AI key", started.status_code, 409)
check("...and the answer says why", started.json()["detail"], lambda d: "AI" in d)
check("nothing was made", call(write_token, "jobs_list").json()["result"], [])
check("a video that is not there cannot be stopped", call(write_token, "job_cancel", {"job_id": "nope"}).status_code, 404)
check("a jobs:write token still cannot control runs",
      call(write_token, "run_start", {"account": "acc_nope", "goal": "x"}).status_code, 403)
check("...and is told it needs runs:write", "runs:write" in call(write_token, "run_pause", {"run_id": "nope"}).text, True)

# ---- a token that may control in-app runs (Phase 1: runs:write)
r = c.post("/api/agents/tokens", json={"label": "A run controller", "scopes": ["read", "runs:write"]}, headers=ORIGIN)
check("a run controller token is made", (r.status_code, r.json()["scopes"]), (200, ["read", "runs:write"]))
run_token = r.json()["token"]
check("a run controller can list runs", call(run_token, "runs_list").json()["result"]["runs"], [])
check("a run needs a connected account", call(run_token, "run_start", {"account": "acc_nope", "goal": "x"}).status_code, 400)
check("a run needs something to work on", call(run_token, "run_start", {"account": "acc_nope"}).json()["detail"],
      lambda d: "Give a video link" in d)
check("a missing run cannot be paused", call(run_token, "run_pause", {"run_id": "nope"}).status_code, 404)
check("no tool lets an agent approve a start or change a policy",
      [n for n in names if "approve" in n or "policy" in n or "delete" in n], [])
check("an agent token cannot reach the owner's run routes",
      (c.post("/api/agent-loop/runs/nope/pause", headers={"X-Agent-Token": run_token}).status_code,
       c.post("/api/agent-loop/runs/nope/resume", headers={"X-Agent-Token": run_token}).status_code), (403, 403))

# ---- the same key twice means the work happens once
one = call(write_token, "system_status", key="job-check-1")
two = call(write_token, "system_status", key="job-check-1")
check("the first call runs", (one.status_code, one.json()["replayed"]), (200, False))
check("the second call with the same key is answered from the record", (two.status_code, two.json()["replayed"]), (200, True))
check("...with the same answer", two.json()["result"], one.json()["result"])
check("a different key runs again", call(write_token, "system_status", key="job-check-2").json()["replayed"], False)

# ---- the owner can read what an agent did
runs = c.get("/api/agent/v1/runs", headers={"X-Agent-Token": write_token}).json()["runs"]
check("the calls are written down", runs, lambda rs: len(rs) >= 4)
check("a call says which tool and how long", runs[0], lambda r: "tool" in r and isinstance(r["ms"], int) and "ok" in r)
check("a refused call is recorded too, with its reason",
      any((not r["ok"]) and "example.com" not in (r["error"] or "") for r in runs), True)
check("no token is in the record", write_token in c.get("/api/agents/runs").text, False)
check("the owner sees the same calls in the dashboard", len(c.get("/api/agents/runs").json()["runs"]), len(runs))

# ---- turning a token off
tid = [t["id"] for t in c.get("/api/agents/tokens").json()["tokens"] if t["label"] == "A worker"][0]
check("a token is turned off", c.delete(f"/api/agents/tokens/{tid}", headers=ORIGIN).status_code, 200)
check("...and cannot be used again", call(write_token, "jobs_list").status_code, 401)
check("...and is shown as turned off", [t["revoked"] for t in c.get("/api/agents/tokens").json()["tokens"] if t["id"] == tid], [True])
check("turning it off twice is refused", c.delete(f"/api/agents/tokens/{tid}", headers=ORIGIN).status_code, 404)
check("the reader still works", call(read_token, "jobs_list").status_code, 200)

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All agent checks passed.")
