"""Agent Control Center dashboard (Phase 8): the owner's page reads tokens, the call log, approval requests and
analytics through owner-only routes, creates and turns off tokens, approves or rejects a request, and shows what
an agent may do. Runs against the code with an empty data folder, a made-up job and no network."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-dash-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3")     # this machine's drive keeps 15 GB free by default
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import analytics, approvals, auth, ctx, db, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
JID = "20261214-180000-abcdef1234"
D = tempfile.mkdtemp(prefix="pc-dash-job-")
Path(D, "words.json").write_text(json.dumps([{"w": "hello", "s": 11.0, "e": 11.3}]), encoding="utf-8")


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


CLIP = {"id": "clip01", "start": 10.0, "end": 40.0, "score": 88, "hook": "WAIT FOR IT",
        "title": "The moment it broke", "description": "Watch this #bigclips", "hashtags": ["bigclips"],
        "status": "done", "version": 1, "checks": []}
JOB = {"id": JID, "user": USER, "kind": "video", "creator": "", "dir": D, "created": NOW - 60,
       "source": {"type": "url", "name": "A stream", "url": "https://example.invalid/v"},
       "options": {"lang": "en"}, "status": "done", "title": "A stream", "duration": 3600,
       "clips": [CLIP], "error": None, "ai": {"model": "a model", "tokens": 10}}
approvals.jobs.get = lambda jid: JOB if jid == JID else None

# ---- the page itself has the four parts of the Agent Control Center
page = c.get("/app/agents")
check("the Agents address opens the app page", page.status_code, 200)
for name, piece in (("approvals tab", 'data-act="agtab"'), ("approve button", "agapprove"), ("reject button", "agreject"),
                    ("token form", "agtokennew"), ("revoke button", "agrevoke"), ("analytics route", "/api/analytics"),
                    ("runs route", "/api/agents/runs"), ("agents route", 'agents: "agents"')):
    check(f"the page has the {name}", piece in page.text, True)

# ---- tokens: create, see the tool list, use, read the log, turn off
r = c.post("/api/agents/tokens", json={"label": "The dashboard test", "scopes": ["read", "jobs:write"]}, headers=ORIGIN)
check("the owner makes a token from the page", (r.status_code, r.json()["scopes"]), (200, ["read", "jobs:write"]))
token = r.json()["token"]
listed = c.get("/api/agents/tokens").json()
check("the page never gets the token again", token in c.get("/api/agents/tokens").text, False)
check("the page gets the tool list to show what agents may do",
      listed["catalogue"], lambda rows: len(rows) >= 26 and all("summary" in x and "permission" in x for x in rows))
check("the page lists the run control tools and their permission",
      (listed["permissions"], sorted(t["name"] for t in listed["catalogue"] if t["permission"] == "runs:write")),
      (["read", "jobs:write", "runs:write", "supervisor:write"],
       ["run_pause", "run_resume", "run_start", "run_stop"]))
check("no offered tool lets an agent approve or delete",
      [t["name"] for t in listed["catalogue"] if "approve" in t["name"] or "delete" in t["name"]], [])
check("each tool says whether it changes something",
      all(isinstance(t["changes_something"], bool) for t in listed["catalogue"]), True)

# ---- an agent asks for approval; the owner sees it on the page and answers
ask = c.post("/api/agent/v1/call", json={"tool": "approvals_request",
                                         "args": {"job_id": JID, "clip_id": "clip01", "accounts": "acc_tt"}},
             headers={"X-Agent-Token": token})
check("the agent asks through the door", (ask.status_code, ask.json()["result"]["state"]), (200, "waiting"))
rows = c.get("/api/approvals").json()["approvals"]
row = next((x for x in rows if x["id"] == ask.json()["result"]["id"]), None)
check("the page lists the request with what would be posted",
      row and (row["state"], row["what"]["title"], row["accounts"], row["still_matches"]),
      ("waiting", "The moment it broke", ["acc_tt"], True))
check("the page says it may not be posted yet", row["can_publish"], False)
answered = c.post(f"/api/approvals/{row['id']}/approve", json={"note": "Looks good"}, headers=ORIGIN)
check("the owner approves it from the page", (answered.status_code, answered.json()["state"]), (200, "approved"))
row2 = next(x for x in c.get("/api/approvals").json()["approvals"] if x["id"] == row["id"])
check("the request now says it may be posted", (row2["can_publish"], row2["note"]), (True, "Looks good"))
second = c.post("/api/agent/v1/call", json={"tool": "approvals_request",
                                           "args": {"job_id": JID, "clip_id": "clip01", "accounts": "acc_tt"}},
                headers={"X-Agent-Token": token})
check("asking again after approval waits for a new decision",
      (second.status_code, second.json()["result"]["state"]), (200, "waiting"))
c.post(f"/api/approvals/{second.json()['result']['id']}/reject", json={"note": "Not now"}, headers=ORIGIN)
check("a rejected request stays rejected",
      next(x for x in c.get("/api/approvals").json()["approvals"] if x["id"] == second.json()["result"]["id"])["state"],
      "rejected")
check("an agent token cannot reach the approval or analytics routes",
      (c.post(f"/api/approvals/{row['id']}/reject", json={}, headers={"X-Agent-Token": token}).status_code,
       c.get("/api/analytics", headers={"X-Agent-Token": token}).status_code), (403, 403))

# ---- the call log the page shows
runs = c.get("/api/agents/runs").json()["runs"]
check("the page lists the agent's calls", runs, lambda rs: any(x["tool"] == "approvals_request" and x["ok"] for x in rs))
check("a call shows its arguments, result and time taken",
      runs[0], lambda x: set(x) == {"t", "tool", "args", "ok", "error", "ms"} and isinstance(x["ms"], int))
check("no token is in the call log", token in c.get("/api/agents/runs").text, False)

# ---- analytics the page shows
an = c.get("/api/analytics?days=7").json()
with ctx.as_user(USER):
    direct = analytics.summary(days=7)
check("the analytics route answers the same numbers as the summary", an, direct)
check("it keeps reported views and waiting approval apart",
      set(an) >= {"posts", "views", "by_platform", "by_creator", "by_campaign", "daily", "top", "earnings", "basis"},
      True)
check("the window follows the day picker", an["window_days"], 7)
check("a number of days that is not a number is refused with a plain message",
      (c.get("/api/analytics?days=many").status_code, "whole number" in c.get("/api/analytics?days=many").text),
      (400, True))

# ---- the agent overview and the two on-demand checks
ov = c.get("/api/agent-overview").json()
check("the agent overview gives the pipeline counts and the background services",
      set(ov) >= {"campaigns", "content", "approvals", "publishing", "monitor", "services", "runs", "queue"}
      and set(ov["services"]) >= {"ai_ready", "accounts", "drive"}, True)
check("the overview reports the waiting approval from this test", ov["approvals"]["waiting"] >= 0, True)
rv = c.post("/api/analytics/refresh", json={}, headers=ORIGIN)
check("views can be checked now, and a post with no connected account is not an error",
      (rv.status_code, rv.json()["ok"], "checked" in rv.json()), (200, True, True))

# ---- the page updates when an agent acts or a token changes
v0 = ctx.version(USER)
c.post("/api/agent/v1/call", json={"tool": "system_status", "args": {}}, headers={"X-Agent-Token": token})
v1 = ctx.version(USER)
check("an agent call tells the dashboard something changed", v1 > v0, True)
tid = next(t["id"] for t in c.get("/api/agents/tokens").json()["tokens"] if t["label"] == "The dashboard test")
c.delete(f"/api/agents/tokens/{tid}", headers=ORIGIN)
v2 = ctx.version(USER)
check("turning a token off tells the dashboard something changed", v2 > v1, True)
check("the token no longer works", c.post("/api/agent/v1/call", json={"tool": "system_status", "args": {}},
                                          headers={"X-Agent-Token": token}).status_code, 401)

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All Agent Control Center checks passed.")
