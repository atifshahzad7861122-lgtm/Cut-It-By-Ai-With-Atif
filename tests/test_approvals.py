"""Approvals before publishing (Phase 6): an agent asks, the owner answers, and a clip that changed after approval
loses it. A waiting request is never a yes, and an agent token cannot approve anything. Runs against the code
directly with an empty data folder, a made-up video and no network."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-appr-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import approvals, auth, ctx, db, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = 1_765_000_000.0
JID = "20261214-180000-abcdef1234"
D = tempfile.mkdtemp(prefix="pc-job-")
Path(D, "words.json").write_text(json.dumps([{"w": "hello", "s": 11.0, "e": 11.3}]), encoding="utf-8")


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


CLIP = {"id": "clip01", "start": 10.0, "end": 40.0, "score": 88, "hook": "WAIT FOR IT",
        "title": "The moment it broke", "description": "Watch this #bigclips", "hashtags": ["bigclips"],
        "status": "done", "version": 1, "checks": []}
QUEUED = {**CLIP, "id": "clip02", "status": "queued", "version": 0}
THIRD = {**CLIP, "id": "clip03"}
JOB = {"id": JID, "user": USER, "kind": "video", "creator": "", "dir": D, "created": NOW - 60,
       "source": {"type": "url", "name": "A stream", "url": "https://example.invalid/v"},
       "options": {"lang": "en"}, "status": "done", "title": "A stream", "duration": 3600,
       "clips": [CLIP, QUEUED, THIRD], "error": None, "ai": {"model": "a model", "tokens": 10}}
approvals.jobs.get = lambda jid: JOB if jid == JID else None


def ask(*a, **kw):
    with ctx.as_user(USER):
        return approvals.request(*a, **kw)


def answer(*a, **kw):
    with ctx.as_user(USER):
        return approvals.decide(*a, **kw)


def may(job_id=JID, clip_id="clip01"):
    with ctx.as_user(USER):
        return approvals.can_publish(job_id, clip_id)


def listed(state=""):
    with ctx.as_user(USER):
        return approvals.list_for(state)


# ---- asking: what is approved is exactly what would be posted
a = ask(JID, "clip01", accounts="acc2, acc1", note="First one", asked_by="A tester", now=NOW)
check("a request waits for the owner", (a["state"], a["can_publish"], a["already"]), ("waiting", False, False))
check("it keeps the exact text and times",
      (a["what"]["title"], a["what"]["hashtags"], a["what"]["start"], a["what"]["end"]),
      ("The moment it broke", ["bigclips"], 10.0, 40.0))
check("it says who asked and why", (a["asked_by"], a["note"]), ("A tester", "First one"))
check("the accounts are tidied", a["accounts"], ["acc1", "acc2"])
again = ask(JID, "clip01", accounts="acc2, acc1", now=NOW)
check("asking twice about the same clip is one request", (again["id"] == a["id"], again["already"]), (True, True))
try:
    ask(JID, "clip02", now=NOW)
    not_made = "no error"
except ValueError:
    not_made = "refused"
check("a clip that is not made cannot be approved", not_made, "refused")
for name, args in (("video", ("missing", "clip01")), ("clip", (JID, "missing"))):
    try:
        ask(*args, now=NOW)
        outcome = "no error"
    except LookupError:
        outcome = "not found"
    check(f"a {name} that is not there is not found", outcome, "not found")

# ---- the owner answers, once
ok = answer(a["id"], True, note="Looks good", now=NOW)
check("the owner can approve", (ok["state"], ok["can_publish"]), ("approved", True))
check("it says when it was answered", ok["decided_at"], NOW)
check("the clip may be posted now", may(), (True, ""))
try:
    answer(a["id"], False, now=NOW)
    twice = "no error"
except ValueError:
    twice = "refused"
check("a request is answered only once", twice, "refused")

# ---- a changed clip loses its approval
JOB["clips"][0]["title"] = "A better title"
check("a changed clip may not be posted", may()[0], False)
check("...and the reason says it changed", may()[1], lambda why: "changed" in why)
b = ask(JID, "clip01", now=NOW + 10)
old = [x for x in listed() if x["id"] == a["id"]][0]
check("asking again after a change makes a new request", (b["id"] != a["id"], b["state"]), (True, "waiting"))
check("...and the old approval no longer matches", (old["still_matches"], old["can_publish"]), (False, False))
no = answer(b["id"], False, note="Not this one", now=NOW + 20)
check("the owner can reject", (no["state"], no["can_publish"]), ("rejected", False))
check("a rejected clip may not be posted", may()[0], False)
check("...and the reason says it was rejected", may()[1], lambda why: "rejected" in why)

# ---- silence is not a yes
old_ask = ask(JID, "clip03", now=NOW - 20 * 86400)
check("a request nobody answered expires", [x for x in listed() if x["id"] == old_ask["id"]][0]["state"], "expired")
check("...and cannot be posted", may(clip_id="clip03")[0], False)
check("...and the reason says it expired", may(clip_id="clip03")[1], lambda why: "expired" in why)

# ---- a new request for one account never cancels another account's approval or waiting request
T = time.time() - 10   # the list and routes below read the real clock, so these asks must use it too
one = ask(JID, "clip01", accounts="acc1", now=T)
answer(one["id"], True, now=T + 1)
with ctx.as_user(USER):
    check("an approval for one account lets that account post",
          approvals.can_publish(JID, "clip01", account="acc1"), (True, ""))
two = ask(JID, "clip01", accounts="acc2", now=T + 2)
with ctx.as_user(USER):
    check("a request for another account leaves the approval in place",
          approvals.can_publish(JID, "clip01", account="acc1"), (True, ""))
    check("...and the other account still waits for the owner",
          approvals.can_publish(JID, "clip01", account="acc2")[0], False)
listed_now = {x["id"]: x for x in listed()}
check("...the first approval is still approved", listed_now[one["id"]]["state"], "approved")
check("...and the other request still waits", listed_now[two["id"]]["state"], "waiting")
w1 = ask(JID, "clip01", accounts="acc3", now=T + 3)
ask(JID, "clip01", accounts="acc4", now=T + 4)
check("a new request leaves a waiting request for another account waiting",
      {x["id"]: x for x in listed()}[w1["id"]]["state"], "waiting")
JOB["clips"][0]["title"] = "Another title"
ask(JID, "clip01", accounts="acc3", now=T + 5)
check("...but a changed clip still replaces the old ask for that account",
      {x["id"]: x for x in listed()}[w1["id"]]["state"], "expired")

# ---- the owner's own routes
r = c.get("/api/approvals")
check("the owner sees the requests", r.status_code, 200)
check("...with their states", {x["state"] for x in r.json()["approvals"]},
      lambda s: s <= {"waiting", "approved", "rejected", "expired"})
fresh = ask(JID, "clip01", now=time.time())     # the routes use the real clock, so this one must too
check("the owner approves from the dashboard",
      c.post(f"/api/approvals/{fresh['id']}/approve", json={}, headers=ORIGIN).json()["state"], "approved")
check("answering twice is refused",
      c.post(f"/api/approvals/{fresh['id']}/approve", json={}, headers=ORIGIN).status_code, 409)
check("a request that is not there is not found",
      c.post("/api/approvals/nope/approve", json={}, headers=ORIGIN).status_code, 404)

# ---- an agent asks and reads, but never answers
tok = c.post("/api/agents/tokens", json={"label": "An agent", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
wtok = c.post("/api/agents/tokens", json={"label": "A worker", "scopes": ["read", "jobs:write"]},
              headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": tok}).json()["tools"]}
check("asking for approval needs the write permission", tools.get("approvals_request", {}).get("permission"),
      "jobs:write")
check("reading approvals needs only read", tools.get("approvals_list", {}).get("permission"), "read")
check("checking a clip needs only read", tools.get("approvals_check", {}).get("permission"), "read")
check("an agent token cannot reach the owner's approval routes",
      c.get("/api/approvals", headers={"X-Agent-Token": tok}).status_code, 403)


def agent(tool, args=None, token=None):
    return c.post("/api/agent/v1/call", json={"tool": tool, "args": args or {}}, headers={"X-Agent-Token": token or tok})


check("a read token may not ask for approval",
      agent("approvals_request", {"job_id": JID, "clip_id": "clip01"}).status_code, 403)
asked = agent("approvals_request", {"job_id": JID, "clip_id": "clip01", "note": "From the agent"}, token=wtok)
check("a worker can ask", (asked.status_code, asked.json()["result"]["state"]), (200, "waiting"))
check("...and the request says which token asked", asked.json()["result"]["asked_by"], "A worker")
check("an agent can read the list", agent("approvals_list").json()["result"]["approvals"],
      lambda rows: len(rows) >= 1)
check("an agent can check a clip",
      agent("approvals_check", {"job_id": JID, "clip_id": "clip01"}).json()["result"]["can_publish"], False)
check("the agent's own request is waiting",
      agent("approvals_check", {"job_id": JID, "clip_id": "clip01"}).json()["result"]["reason"],
      lambda why: "waiting" in why)
check("an argument the tool does not take is refused", agent("approvals_list", {"sort": "new"}).status_code, 400)
check("the calls are written down", c.get("/api/agent/v1/runs", headers={"X-Agent-Token": wtok}).json()["runs"],
      lambda rows: any(x["tool"] == "approvals_request" for x in rows))

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All approval checks passed.")
