"""Phase 5 and 6: publishing intelligence, performance learning, revenue evidence import and operations.

Runs against the code directly with an empty temporary data folder, fake connected accounts and seeded posts.
No network and no real upload are used.
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-p56-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8766",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0",
                  PEAKCUT_UPDATE_CHECK="0", PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_WORKFLOW_TRACKING="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import (accounts, agentloop, auth, campaign_intel as ci, config, creators, ctx, db, earnings,  # noqa: E402
                    learning, operations, posting, publish_intel, revenue, server, whop)
from studio import jobs  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8766"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = time.time()
REAL = {"id": "custom_real_campaign", "name": "Real Campaign", "brand": "A Network", "creator": "Someone",
        "category": "Gaming & IRL", "cpm": 8.50, "total_budget": 10000, "remaining_pool": 9000,
        "platforms": ["tiktok"], "source_url": "https://www.youtube.com/@someone", "rules": "Clip it.",
        "required_tags": ["x"], "post_footer": "", "min_len": 20, "max_len": 60}
CID = "11111111-1111-1111-1111-111111111111"
YT_REF = "https://www.youtube.com/watch?v=abc12345678"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def at_hour(days_ago, hour):
    lt = time.localtime(time.time() - days_ago * 86400)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hour, 0, 0, 0, 0, -1))


ACCS = [{"id": "acc_yt", "platform": "youtube", "label": "YouTube", "name": "My channel", "added": NOW, "detail": ""},
        {"id": "acc_ig", "platform": "instagram", "label": "Instagram", "name": "My reels", "added": NOW, "detail": ""},
        {"id": "acc_tt", "platform": "tiktok", "label": "TikTok", "name": "My tiktok", "added": NOW, "detail": ""}]
_REAL_GET = accounts.get
accounts.list_accounts = lambda: list(ACCS)
accounts.get = lambda aid: next((a for a in ACCS if a["id"] == aid), None)
accounts.settings = lambda: {"paused": False, "day_limit": 3}

JID = "20261219-100000-abcdef1234"
D = tempfile.mkdtemp(prefix="pc-p56-job-")
Path(D, "clips").mkdir()
clip_file = Path(D, "clips", "clip1.mp4")
clip_file.write_bytes(b"clip-bytes-456")
CLIP_A = {"id": "clipA", "start": 1.0, "end": 9.0, "version": 1, "status": "done", "file": "clip1.mp4",
          "title": "The moment it broke", "description": "desc", "hashtags": ["tag"], "hook": "H", "checks": []}
CLIP_B = {"id": "clipB", "start": 10.0, "end": 20.0, "version": 1, "status": "done", "file": "",
          "title": "Clip B", "description": "desc", "hashtags": ["tag"], "hook": "H", "checks": []}
JOB = {"id": JID, "user": USER, "dir": D, "creator": "", "kind": "video", "status": "done", "title": "Video A",
       "source": {"type": "url", "name": "A", "url": "https://example.invalid/v"},
       "clips": [CLIP_A, CLIP_B], "options": {}, "created": NOW - 100}
jobs.get = lambda jid: JOB if jid == JID else None
jobs.list_jobs = lambda: [JOB]

with ctx.as_user(USER):
    whop.save_settings({"custom_campaigns": [REAL]})
    cr = creators.create({"name": "Earner", "rate_per_1k": 8.5})
    creators.update(cr["id"], {"campaign_use": REAL["id"], "rate_per_1k": 8.5})
    CAMP, _ = creators.lib_add({"name": "Big campaign", "rate": 4.0, "brief": f"Use this reference: {YT_REF}"})
    CAMP, _ = creators.lib_edit(CAMP["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                              "hashtags": ["bigclips"], "ready": True})
    # one approved clip and one clip with no approval
    asked = __import__("studio.approvals", fromlist=["approvals"]).request(JID, "clipA", accounts="acc_yt", now=NOW)
    __import__("studio.approvals", fromlist=["approvals"]).decide(asked["id"], True, note="ok", now=NOW + 1)
    # saved scored campaign for operations plan
    ROW = {"id": CID, "title": "Big brand clips", "brand": "Big", "rate": 4.0, "pool": False, "left": 500.0,
           "budget": 1000.0, "spent": 500.0, "creators": 20, "platforms": ["YouTube", "TikTok"], "verified": True,
           "apply": False, "url": "https://example.invalid/c/" + CID, "about": f"Use this reference: {YT_REF}",
           "launched": NOW - 86400}
    ci.save([ci.from_content_rewards(ROW, now=NOW)])
    agentloop.save_policy("acc_yt", {"enabled": True, "min_score": 70, "daily_cap": 2})

with ctx.as_user(USER):
    def post(pid, account, platform, status, views=None, campaign=REAL["id"], **extra):
        row = {"id": pid, "user": USER, "job": JID, "clip": "clipA" if pid == "p1" else ("clipB" if pid == "p2" else "c"),
               "creator": cr["id"], "campaign": campaign, "account": account, "account_name": account,
               "platform": platform, "status": status, "due_at": NOW + 600, "posted_at": 0, "title": "Post " + pid,
               "views": views, "url": "", "error": None, "tries": 0}
        row.update(extra)
        return row

    POSTS = [
        post("p1", "acc_yt", "youtube", "scheduled", due_at=NOW + 300),
        post("p2", "acc_yt", "youtube", "scheduled", due_at=NOW + 600, clip="clipB"),
        post("p3", "acc_yt", "youtube", "failed", error="timed out after send", error_code="NON_RETRYABLE_ERROR",
             unknown_outcome=True),
        post("p4", "acc_yt", "youtube", "posted", 100_000, posted_at=at_hour(3, 10)),
        post("p5", "acc_yt", "youtube", "posted", 200_000, posted_at=at_hour(4, 10)),
        post("p6", "acc_yt", "youtube", "posted", 300_000, posted_at=at_hour(5, 10)),
        post("p7", "acc_yt", "youtube", "posted", 5_000, campaign="", posted_at=at_hour(6, 15)),
        post("p8", "acc_ig", "instagram", "posted", None, posted_at=at_hour(2, 10)),
    ]
    posting._posts.extend(POSTS)

# ---- Phase 5: account health and queue blockers
with ctx.as_user(USER):
    accounts.list_accounts = lambda: []
    empty = publish_intel.account_health(USER)
    accounts.list_accounts = lambda: list(ACCS)
    h = publish_intel.account_health(USER)
    yt = next(a for a in h["accounts"] if a["id"] == "acc_yt")
    tt = next(a for a in h["accounts"] if a["id"] == "acc_tt")
check("no connected account is reported as a warning", (empty["warnings"], empty["accounts"]),
      (["No social account is connected, so nothing can be queued or posted."], []))
check("account health checks each connected account", len(h["accounts"]), 3)
check("a waiting post with no approval marks its account as needing a look",
      (yt["waiting"], yt["blocked_waiting"], yt["ready"], any("approval" in w for w in yt["warnings"])),
      (2, 1, False, True))
check("an account with no queue is ready, with the TikTok view note",
      (tt["waiting"], tt["ready"], any("TikTok view counts" in w for w in tt["warnings"])), (0, True, True))

with ctx.as_user(USER):
    q = publish_intel.queue_report(USER)
    by_id = {r["id"]: r for r in q["rows"]}
check("the queue report counts ready, waiting approval, failed and unknown",
      q["summary"], lambda s: s["waiting"] == 2 and s["ready"] == 1 and s["waiting_approval"] == 1
      and s["failed"] == 1 and s["unknown_outcome"] == 1)
check("the approved waiting post is ready", (by_id["p1"]["can_publish"], by_id["p1"]["reason"]), (True, ""))
check("the unapproved waiting post says why it is blocked",
      (by_id["p2"]["can_publish"], "No approval" in by_id["p2"]["reason"]), (False, True))
check("an unknown publish outcome is never marked retryable",
      (by_id["p3"]["unknown_outcome"], by_id["p3"]["can_retry"]), (True, False))

# ---- Phase 5: best posting times and learning
with ctx.as_user(USER):
    times = publish_intel.best_times(days=90, min_sample=3, user=USER)
    ig_times = publish_intel.best_times(days=90, platform="instagram", user=USER)
    first = learning.summary(days=90, user=USER)
    refreshed = learning.refresh(days=90, user=USER)
    second = learning.summary(days=90, user=USER)
top_time = times["recommendations"][0] if times["recommendations"] else {}
check("best time uses three reported posts in the same local day part",
      (times["reported_posts"], times["enough_data"], top_time.get("kind"), top_time.get("name"),
       top_time.get("avg_views")), (4, True, "daypart", "06:00-11:59", 200_000.0))
check("a platform with too few reported posts gets no time suggestion",
      (ig_times["reported_posts"], ig_times["recommendations"], "Not enough" in ig_times["note"]),
      (0, [], True))
check("learning before refresh is unsaved and reports the sample",
      (first["saved"], first["sample"]["posts_without_count"], first["sample"]["reported_posts"]), (False, 1, 4))
check("learning averages only reported views, by platform and campaign",
      (next(r for r in refreshed["by_platform"] if r["key"] == "youtube")["avg_views"],
       next(r for r in refreshed["by_platform"] if r["key"] == "instagram")["avg_views"],
       next(r for r in refreshed["by_campaign"] if r["key"] == REAL["id"])["avg_views"]),
      (151_250.0, None, 200_000.0))
check("a missing view count is not treated as zero", refreshed["sample"]["posts_without_count"], 1)
check("learning suggestions show platform, campaign and time findings",
      refreshed["suggestions"], lambda s: any("YouTube" in x for x in s) and any("campaign" in x for x in s)
      and any("time window" in x for x in s) and "not proof" in refreshed["limits"])
check("refresh saves the profile and summary reports it saved",
      (refreshed["saved"], second["saved"], (Path(config.user_dir(USER)) / "learning.json").is_file()),
      (True, True, True))

# ---- Phase 5: preflight
with ctx.as_user(USER):
    pre = publish_intel.preflight(JID, "clipA", "acc_yt", user=USER)
    blocked_pre = publish_intel.preflight(JID, "clipB", "acc_yt", user=USER)
    try:
        publish_intel.preflight(JID, "clipA", "missing_acc", user=USER)
        unknown_acc = "no error"
    except ValueError as e:
        unknown_acc = str(e)
    try:
        publish_intel.preflight("missing_job", "clipA", user=USER)
        missing_job = "no error"
    except LookupError:
        missing_job = "not found"
check("preflight allows the approved clip on its account",
      (pre["can_schedule"], pre["ready_accounts"], pre["accounts"][0]["can_publish"]), (True, ["acc_yt"], True))
check("preflight refuses an unapproved clip with the reason",
      (blocked_pre["can_schedule"], "No approval" in blocked_pre["accounts"][0]["reason"]), (False, True))
check("preflight includes learned suggestions", len(pre["learning"]["suggestions"]) >= 1, True)
check("preflight refuses an unknown account and a missing video",
      (unknown_acc, missing_job), lambda got: "No connected account" in got[0] and got[1] == "not found")

# ---- Phase 6: revenue intelligence and evidence-gated import
with ctx.as_user(USER):
    r0 = revenue.summary(USER)
check("estimated money comes from attributed views times the campaign rate",
      (r0["attributed_views"], r0["unattributed_views"], r0["estimated_rewards"],
       r0["confirmed_rewards"], r0["paid_earnings"]), (600_000, 5_000, 5100.0, 0.0, 0.0))
check("views alone never confirm or pay anything", (r0["confirmed_rewards"], r0["paid_earnings"]), (0.0, 0.0))
check("revenue warnings note unattributed views", any("not linked to a campaign" in w for w in r0["warnings"]), True)
with ctx.as_user(USER):
    imp = revenue.import_statement(rows=[
        {"campaign_id": REAL["id"], "state": "confirmed", "amount": 850, "currency": "USD",
         "reference": "ST-2026-1", "date": "2026-12-01", "note": "statement"},
        {"campaign_id": REAL["id"], "state": "paid", "amount": 300, "currency": "USD",
         "reference": "PAY-2026-1", "date": "2026-12-05", "note": "bank"},
        {"campaign_id": REAL["id"], "state": "confirmed", "amount": 850, "currency": "USD",
         "reference": "ST-2026-1", "date": "2026-12-01"},
        {"campaign_id": REAL["id"], "state": "confirmed", "amount": 50, "reference": "", "date": "2026-12-01"},
        {"campaign_id": REAL["id"], "state": "estimated", "amount": 50, "reference": "X", "date": "2026-12-01"},
    ], user=USER)
    dup = revenue.import_statement(rows=[{"campaign_id": REAL["id"], "state": "confirmed", "amount": 850,
                                          "currency": "USD", "reference": "ST-2026-1", "date": "2026-12-01"}],
                                   user=USER)
    csv_result = revenue.import_statement(csv_text=(
        "campaign_id,state,amount,currency,reference,date,note\n"
        f"{REAL['id']},confirmed,100,USD,ST-2026-2,2026-12-06,csv row\n"), user=USER)
    r1 = revenue.summary(USER)
check("import accepts valid confirmed and paid rows with evidence",
      (imp["imported"], imp["skipped_duplicates"], len(imp["errors"])), (2, 1, 2))
check("import reports the bad rows instead of guessing",
      imp["errors"], lambda e: any("reference and date" in x["error"] for x in e)
      and any("confirmed or paid" in x["error"] for x in e))
check("importing the same evidence again is skipped", (dup["imported"], dup["skipped_duplicates"]), (0, 1))
check("CSV import adds a confirmed row", (csv_result["imported"], csv_result["records"][0]["reference"]),
      (1, "ST-2026-2"))
preview_import = revenue.import_statement(rows=[{"campaign_id": REAL["id"], "state": "confirmed", "amount": 999,
                                                "currency": "USD", "reference": "ST-PREVIEW-1",
                                                "date": "2026-12-08"}], user=USER, preview=True)
preview_after = revenue.summary(USER)
check("statement preview checks rows and totals without saving anything",
      (preview_import["preview"], preview_import["would_import"], preview_import["imported"],
       preview_import["totals"].get("confirmed"), preview_after["confirmed_rewards"]),
      (True, 1, 0, 999.0, 950.0))
row_real = next(x for x in r1["campaigns"] if x["campaign_id"] == REAL["id"])
check("campaign revenue keeps estimated, confirmed and paid apart and keeps the campaign name",
      (row_real["name"], row_real["estimated_rewards"], row_real["confirmed_rewards"], row_real["paid_earnings"],
       r1["estimated_rewards"], r1["confirmed_rewards"], r1["paid_earnings"]),
      ("Real Campaign", 5100.0, 950.0, 300.0, 5100.0, 950.0, 300.0))
check("confirmed rewards carry evidence and are flagged as waiting payment",
      (r1["records"][0]["evidence"]["reference"] if r1["records"] else "",
       any("waiting for payment evidence" in w for w in r1["warnings"])), lambda x: bool(x[0]) and x[1])

# ---- Phase 6: operations status, plan, patrol
from studio import approvals  # noqa: E402
with ctx.as_user(USER):
    approvals.request(JID, "clipB", accounts="acc_yt", now=NOW + 2)
with ctx.as_user(USER):
    st = operations.status(USER)
    pl = operations.plan(account="acc_yt", user=USER)
    patrol = operations.patrol(user=USER)
    st2 = operations.status(USER)
kinds = {a["kind"] for a in st["next_actions"]}
check("operations status finds waiting approvals, blocked queue, failed posts and payment evidence",
      (st["counts"]["approvals_waiting"], st["counts"]["queue_waiting_approval"],
       st["counts"]["queue_failed"], st["counts"]["queue_unknown_outcome"]),
      (1, 1, 1, 1))
check("next actions include the important owner steps",
      kinds >= {"approvals", "queue_blocked", "publish_unknown", "post_failed", "payment_evidence"}, True)
check("the daily report is plain text with money kept apart",
      operations.report_text(st), lambda t: "PeakCut operations report" in t and "estimated" in t
      and "confirmed" in t and "paid" in t)
acct_plan = pl["accounts"][0] if pl["accounts"] else {}
pick = (acct_plan.get("picks") or [{}])[0]
check("operations plan lists a saved campaign that fits the account platform",
      (pl["summary"]["accounts"], acct_plan.get("platform_name"), bool(pick.get("campaign_key"))),
      (1, "YouTube", True))
check("operations plan keeps the rights guard and owner gates in its steps",
      (pick.get("sources") and pick["sources"][0]["can_use"], any("Confirm" in s for s in pick.get("steps") or []),
       any("does not verify rights" in s for s in pick.get("steps") or [])
       or "does not verify" in (pl.get("limits") or "")), (False, True, True))
check("operations plan shows the saved policy without starting anything",
      (acct_plan["policy"]["enabled"], acct_plan["policy"]["min_score"], "does not open a link" in pl["limits"]),
      (True, 70, True))
check("the patrol refreshes learning and saves a local report",
      (patrol["ok"], "PeakCut operations report" in patrol["report"], st2["last_patrol"] > 0,
       (Path(config.user_dir(USER)) / "operations.json").is_file()), (True, True, True, True))

# ---- routes, agent door and page
r = c.get("/api/publishing/intelligence?days=90")
check("the owner publishing intelligence route works",
      (r.status_code, len(r.json().get("accounts") or []), "queue" in r.json()), (200, 3, True))
r30 = c.get("/api/publishing/intelligence?days=30")
check("publishing intelligence uses the asked days for its learning part too",
      (r30.status_code, r30.json()["best_times"]["window_days"]), (200, 30))
r = c.get("/api/learning?days=90")
check("the owner learning route returns the saved profile", (r.status_code, r.json().get("saved")), (200, True))
r = c.post("/api/learning/refresh?days=90", headers=ORIGIN)
check("the owner can refresh learning locally", (r.status_code, r.json().get("saved")), (200, True))
r = c.get("/api/revenue")
check("the owner revenue route returns kept-apart money",
      (r.status_code, r.json().get("confirmed_rewards"), len(r.json().get("campaigns") or []) >= 1), (200, 950.0, True))
r = c.post("/api/revenue/import", json={"csv": f"campaign_id,state,amount,currency,reference,date\n"
                                             f"{REAL['id']},confirmed,25,USD,ST-2026-3,2026-12-07\n"},
           headers=ORIGIN)
check("the owner CSV import route works", (r.status_code, r.json().get("imported")), (200, 1))
bad = c.post("/api/revenue/import", json={"csv": ""}, headers=ORIGIN)
check("an empty statement is refused with a plain 400", bad.status_code, 400)
r = c.get("/api/operations")
check("the owner operations route works", (r.status_code, "next_actions" in r.json()), (200, True))
r = c.get("/api/operations/plan?account=acc_yt")
check("the owner operations plan route works", (r.status_code, len(r.json().get("accounts") or [])), (200, 1))
check("an unknown operations plan account is 404",
      c.get("/api/operations/plan?account=missing").status_code, 404)
r = c.post("/api/operations/patrol", headers=ORIGIN)
check("the owner patrol route saves a report without publishing", (r.status_code, r.json().get("ok")), (200, True))

token = c.post("/api/agents/tokens", json={"label": "Phase 5 6 reader", "scopes": ["read"]},
               headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
new_tools = ("publish_intel", "learning_summary", "revenue_summary", "operations_status", "operations_plan")
check("the new read tools are offered and change nothing",
      [(tools.get(n, {}).get("permission"), tools.get(n, {}).get("changes_something")) for n in new_tools],
      [("read", False)] * len(new_tools))
for name, args in (("publish_intel", {"days": 90}), ("learning_summary", {"days": 90}),
                   ("revenue_summary", {}), ("operations_status", {}),
                   ("operations_plan", {"account": "acc_yt"})):
    rr = c.post("/api/agent/v1/call", json={"tool": name, "args": args}, headers={"X-Agent-Token": token})
    check(f"an agent can call {name} for reading", (rr.status_code, isinstance(rr.json().get("result"), dict)),
          (200, True))
check("an agent token cannot refresh learning, import revenue or run patrol",
      [c.post(url, headers={**ORIGIN, "X-Agent-Token": token}).status_code for url in
       ("/api/learning/refresh", "/api/operations/patrol")] +
      [c.post("/api/revenue/import", json={"rows": []}, headers={**ORIGIN, "X-Agent-Token": token}).status_code],
      [403, 403, 403])

page = c.get("/app/agents").text
check("the Agents page shows the publishing intelligence and operations cards",
      ("Publishing intelligence" in page, "Revenue and operations" in page,
       "/api/publishing/intelligence" in page, "/api/learning" in page, "/api/revenue" in page,
       "/api/operations" in page, 'data-act="aglearn"' in page, 'data-act="agpatrol"' in page),
      (True, True, True, True, True, True, True, True))
check("Hermes bridge exposes the new read tools",
      all(f"def {fn}(" in Path("hermes/peakcut_mcp.py").read_text(encoding="utf-8") for fn in
          ("peakcut_publish_intel", "peakcut_learning", "peakcut_revenue", "peakcut_operations",
           "peakcut_operations_plan")), True)

print()
shutil.rmtree(DATA, ignore_errors=True)
shutil.rmtree(D, ignore_errors=True)
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All Phase 5 and 6 checks passed.")
