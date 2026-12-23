"""Publishing and analytics (Phase 7): nothing is uploaded until the owner approved that clip, as it is now, for
that account. The post queue asks again before every upload, and the agent tools refuse to queue an unapproved
clip. Analytics count only what the platforms reported and never guess. Runs against the code with an empty data
folder, a made-up video, fake accounts and fake uploaders: no network, nothing really posted."""
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-pub-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1")     # this machine's drive keeps 15 GB free by default
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import accounts, analytics, approvals, auth, ctx, db, jobs, posting, server  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


uploads = []


def fake_upload(kind):
    def go(acc, path, *a, **k):
        uploads.append((kind, acc["id"], path.name))
        return ("rid-" + kind, f"https://example.invalid/{kind}")
    return go


accounts.tiktok_upload = fake_upload("tiktok")
accounts.youtube_upload = fake_upload("youtube")
accounts.instagram_upload = fake_upload("instagram")
posting._yt_pause[0] = 0
posting.creators.log = lambda *a, **k: None
posting.alerts.notify = lambda *a, **k: None

with ctx.as_user(USER):
    JOB = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {}, enqueue=False)
    JID = JOB["id"]
    (Path(JOB["dir"]) / "clips").mkdir(parents=True, exist_ok=True)
    JOB["clips"] = [{"id": f"clip0{i}", "status": "done", "file": f"clip0{i}.mp4", "cover": "", "title": f"Clip {i}",
                     "description": "desc", "hashtags": ["tag"], "hook": "HOOK", "score": 80, "start": 0, "end": 10,
                     "version": 1} for i in range(1, 8)]
    JOB["status"] = "done"
    jobs.save(JOB)
    for aid, plat, name in (("acc_tt", "tiktok", "@tt"), ("acc_yt", "youtube", "YT"), ("acc_ig", "instagram", "@ig")):
        accounts._put({"id": aid, "platform": plat, "name": name, "added": time.time()})


def queue_clip(clip_id, account_ids, **kw):
    clip = next(x for x in JOB["clips"] if x["id"] == clip_id)
    with ctx.as_user(USER):
        return posting.enqueue(JOB, clip, account_ids, **kw)


def post_it(p):
    with ctx.as_user(USER):
        posting._post(p)


# ---- nothing is uploaded without the owner's approval
made = queue_clip("clip01", ["acc_tt", "acc_yt", "acc_ig"], now=True)
check("the queue takes the clip", len(made), 3)
for p in made:
    post_it(p)
check("nothing was uploaded without an approval", uploads, [])
check("...the posts stay in the queue", [p["status"] for p in made], ["scheduled", "scheduled", "scheduled"])
check("...and each says why", [("approval" in (p["error"] or "")) for p in made], [True, True, True])
check("...and no try was used", [p["tries"] for p in made], [0, 0, 0])

# ---- a waiting request is not a yes
with ctx.as_user(USER):
    asked = approvals.request(JID, "clip01", accounts="acc_tt")
post_it(made[0])
check("a waiting request does not let it upload", uploads, [])
check("...and the post says it is waiting", "waiting" in (made[0]["error"] or ""), True)

# ---- the owner approves: now the upload happens, for that account only
with ctx.as_user(USER):
    approvals.decide(asked["id"], True)
post_it(made[0])
check("after the owner approves, the clip uploads", [u[0] for u in uploads], ["tiktok"])
check("...and the post is posted", (made[0]["status"], made[0]["remote_id"]), ("posted", "rid-tiktok"))
check("...with the platform's link", made[0]["url"], "https://example.invalid/tiktok")
before = len(uploads)
post_it(made[1])
check("the approval for one account does not cover another", len(uploads), before)
check("...and says so", "other accounts" in (made[1]["error"] or ""), True)
with ctx.as_user(USER):
    ok, why = approvals.can_publish(JID, "clip01", account="acc_yt")
check("checking for another account says no", (ok, "other accounts" in why), (False, True))
before = len(uploads)
post_it(made[2])
check("a post with no approval is still not uploaded after more tries", len(uploads), before)

# ---- an approval that names two accounts lets it go to both
with ctx.as_user(USER):
    ask2 = approvals.request(JID, "clip02", accounts="acc_yt, acc_ig")
    approvals.decide(ask2["id"], True)
q2 = queue_clip("clip02", ["acc_yt", "acc_ig"], now=True)
for p in q2:
    post_it(p)
yt_post = next(p for p in q2 if p["platform"] == "youtube")
ig_post = next(p for p in q2 if p["platform"] == "instagram")
check("an approved clip goes to each approved account", sorted(u[0] for u in uploads), ["instagram", "tiktok", "youtube"])
check("YouTube stays posting until YouTube finishes processing", (yt_post["status"], bool(yt_post.get("processing"))),
      ("posting", True))
check("Instagram is posted at once", ig_post["status"], "posted")

# ---- a clip that changed after approval loses it
with ctx.as_user(USER):
    ask3 = approvals.request(JID, "clip03", accounts="acc_tt")
    approvals.decide(ask3["id"], True)
    j2 = jobs.get(JID)
    next(x for x in j2["clips"] if x["id"] == "clip03")["title"] = "Changed after approval"
    jobs.save(j2)
q3 = queue_clip("clip03", ["acc_tt"], now=True)
before = len(uploads)
post_it(q3[0])
check("a clip that changed after approval does not upload", len(uploads), before)
check("...and says it needs a new approval", "changed after it was approved" in (q3[0]["error"] or ""), True)
with ctx.as_user(USER):
    posting.post_now(q3[0]["id"])
post_it(q3[0])
check("'Post now' does not skip the approval check", len(uploads), before)

# ---- a post whose clip was removed still fails the plain way, not as "waiting for approval"
q6 = queue_clip("clip06", ["acc_tt"], now=True)
with ctx.as_user(USER):
    j3 = jobs.get(JID)
    j3["clips"] = [x for x in j3["clips"] if x["id"] != "clip06"]
    jobs.save(j3)
before = len(uploads)
post_it(q6[0])
check("a post whose clip is gone fails with the plain reason",
      (len(uploads), q6[0]["status"], "no longer exists" in (q6[0]["error"] or ""), "Not posted" in (q6[0]["error"] or "")),
      (before, "failed", True, False))         # a removed clip fails at once, as it did before this phase

# ---- the agent tools: ask, owner approves, queue, upload
rtok = c.post("/api/agents/tokens", json={"label": "A reader", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
wtok = c.post("/api/agents/tokens", json={"label": "A publisher", "scopes": ["read", "jobs:write"]},
              headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": rtok}).json()["tools"]}
check("scheduling a post needs the write permission", tools.get("posts_schedule", {}).get("permission"), "jobs:write")
check("...and it changes something", tools["posts_schedule"]["changes_something"], True)
check("reading the queue needs only read", tools.get("posts_queue", {}).get("permission"), "read")
check("analytics needs only read", tools.get("analytics_summary", {}).get("permission"), "read")
check("checking an approval can name an account", "account" in tools.get("approvals_check", {}).get("arguments", {}), True)


def agent(tool, args=None, token=None):
    return c.post("/api/agent/v1/call", json={"tool": tool, "args": args or {}}, headers={"X-Agent-Token": token or rtok})


check("a read token may not schedule a post",
      agent("posts_schedule", {"job_id": JID, "clip_id": "clip04", "accounts": "acc_tt"}).status_code, 403)
no = agent("posts_schedule", {"job_id": JID, "clip_id": "clip04", "accounts": "acc_tt"}, wtok)
check("an unapproved clip is refused at schedule time", (no.status_code, "Not scheduled" in no.json()["detail"]),
      (400, True))
with ctx.as_user(USER):
    ask4 = approvals.request(JID, "clip04", accounts="acc_tt")
    approvals.decide(ask4["id"], True)
queued = agent("posts_schedule", {"job_id": JID, "clip_id": "clip04", "accounts": "acc_tt", "now": "true"}, wtok)
check("an approved clip is queued by the agent", (queued.status_code, queued.json()["result"]["queued"][0]["account"]),
      (200, "acc_tt"))
check("...as soon as it can go", queued.json()["result"]["queued"][0]["due_at"] <= time.time() + 5, True)
check("...and says whether posting is paused", "paused" in queued.json()["result"], True)
dup = agent("posts_schedule", {"job_id": JID, "clip_id": "clip04", "accounts": "acc_tt"}, wtok)
check("the same clip is not queued twice", (dup.status_code, "Nothing was queued" in dup.json()["detail"]), (400, True))
wrong = agent("posts_schedule", {"job_id": JID, "clip_id": "clip04", "accounts": "acc_yt"}, wtok)
check("an account the approval does not name is refused",
      (wrong.status_code, "other accounts" in wrong.json()["detail"]), (400, True))
check("a clip that is not there is not found",
      agent("posts_schedule", {"job_id": JID, "clip_id": "nope", "accounts": "acc_tt"}, wtok).status_code, 404)
check("the accounts to post to are needed",
      agent("posts_schedule", {"job_id": JID, "clip_id": "clip04"}, wtok).status_code, 400)

with ctx.as_user(USER):
    q4 = [p for p in posting._mine() if p["job"] == JID and p["clip"] == "clip04"]
before = len(uploads)
post_it(q4[0])
check("the post the agent queued uploads once, after approval", len(uploads) - before, 1)

seen = agent("posts_queue", {"limit": 50}).json()["result"]
check("the agent can read the post queue", seen["posts"], lambda rows: any(r["status"] == "posted" for r in rows))
check("...with the platform's link", seen["posts"],
      lambda rows: any(r.get("url") == "https://example.invalid/tiktok" for r in rows))
check("...and says whether posting is paused", "paused" in seen, True)

chk = agent("approvals_check", {"job_id": JID, "clip_id": "clip04", "account": "acc_yt"}).json()["result"]
check("the check tool says an approval does not cover another account",
      (chk["can_publish"], "other accounts" in chk["reason"]), (False, True))
chk2 = agent("approvals_check", {"job_id": JID, "clip_id": "clip04", "account": "acc_tt"}).json()["result"]
check("...and says yes for the account it covers", chk2["can_publish"], True)

# ---- analytics: only what the platforms reported
q5 = queue_clip("clip05", ["acc_tt"], now=True)     # waiting, never approved
with ctx.as_user(USER):
    rows = posting._mine()
    tt = next(p for p in rows if p["clip"] == "clip01" and p["platform"] == "tiktok")
    tt["views"] = 1200
    posting._save()
    an = analytics.summary(days=7)
check("analytics counts the posted posts", an["posts"]["posted"], 3)
check("...and the waiting ones", an["posts"]["waiting"], 5)          # 2 for clip01, 1 posting, 1 changed, 1 never asked
check("...and how many wait for the owner's approval", an["posts"]["waiting_approval"], 4)
check("views count only what was reported", an["views"],
      {"reported_total": 1200, "posts_reported": 1, "posts_not_reported": 2})
tiktok = next(r for r in an["by_platform"] if r["platform"] == "tiktok")
check("by platform: posted, reported views and the ones with none", (tiktok["posted"], tiktok["views"], tiktok["not_reported"]),
      (2, 1200, 1))
youtube = next(r for r in an["by_platform"] if r["platform"] == "youtube")
check("by platform: posts still waiting or processing are not counted as posted",
      (youtube["posted"], youtube["waiting"]), (0, 2))
check("the best post is the one with the most reported views", (an["top"][0]["views"], an["top"][0]["title"]), (1200, "Clip 1"))
check("today's counts include the posts that went out", (an["daily"][-1]["posted"], an["daily"][-1]["views"]), (3, 1200))
check("the four money numbers are kept apart",
      set(an["earnings"]) >= {"actual_views", "attributed_views", "estimated_rewards", "confirmed_rewards", "paid_earnings"},
      True)
check("...and actual views are the same reported total", an["earnings"]["actual_views"], 1200)
check("the basis says views are reported, not guessed", "reported" in an["basis"], True)

via = agent("analytics_summary", {"days": 7}).json()["result"]
check("the agent gets the same analytics", via["views"], an["views"])
check("a number of days that is not a number is refused", agent("analytics_summary", {"days": "many"}).status_code, 400)
check("the calls are written down", c.get("/api/agent/v1/runs", headers={"X-Agent-Token": wtok}).json()["runs"],
      lambda runs: any(r["tool"] == "posts_schedule" for r in runs))

# ---- a new request for one account never cancels another account's approval
with ctx.as_user(USER):
    ask7 = approvals.request(JID, "clip07", accounts="acc_ig")
    approvals.decide(ask7["id"], True)
    approvals.request(JID, "clip07", accounts="acc_tt")
q7 = queue_clip("clip07", ["acc_ig", "acc_tt"], now=True)
before = len(uploads)
post_it(q7[0])
check("an approval still uploads to its account after a request for another account",
      [u[0] for u in uploads[before:]], ["instagram"])
post_it(q7[1])
check("...while the other account waits for the owner", len(uploads) - before, 1)

print()
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All publishing checks passed.")
