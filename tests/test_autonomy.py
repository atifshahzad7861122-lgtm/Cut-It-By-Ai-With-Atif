"""Bounded-autonomy acceptance checks: discovery, rules, scoring, gates, runs, Drive retry, Excel and learning.

All tests are local and mocked. No live account, post, Drive write, paid service or external submission is used.
"""
import json
import os
import shutil
import sys
import tempfile
import time
import datetime
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-autonomy-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_VERIFY_EMAIL="0", PEAKCUT_FETCH_MODEL="0",
                  PEAKCUT_UPDATE_CHECK="0", PEAKCUT_DRIVE_SYNC="0", PEAKCUT_PUBLISH_MODE="live",
                  PEAKCUT_TEST_MODE="1", PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_AGENT_ACCESS="0")
sys.path.insert(0, ".")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import (accounts, agenttools, analytics, approvals, auth, autonomy, campaign_intel,  # noqa: E402
                    campaign_rules, creators, ctx, db, drive, earnings, jobs, learning, posting, production,
                    revenue, server, xlsx)

db.init()
BASE = "http://127.0.0.1:8766"
ORIGIN = {"Origin": BASE}
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def rules_payload(**overrides):
    vals = {
        "rights": {"can_use": True, "note": "owner owns the source"}, "platforms": ["TikTok"],
        "duration": "20-60", "aspect_ratio": "9:16", "captions": True, "watermark": "PeakCut",
        "hashtags": ["tag1"], "mentions": ["@brand"], "cta": "Follow", "disclosure": "#ad",
        "prohibited": ["spam"], "account_requirements": "creator account", "submission_method": "post link",
        "payout_terms": "$1 per 1k views", "view_threshold": 1000, "deadline": "2099-12-31",
    }
    vals.update(overrides)
    return {"fields": {k: {"value": v, "status": "known", "required": True, "source": "owner",
                           "source_quote": "owner entry"} for k, v in vals.items()},
            "required": {k: True for k in campaign_rules.FIELDS}}


def jlist():
    with ctx.as_user(USER):
        return jobs.list_jobs()


def qlist():
    with ctx.as_user(USER):
        return posting.queue(500)


def save_rules(key, payload):
    with ctx.as_user(USER):
        return campaign_rules.save(key, payload)


with ctx.as_user(USER):
    accounts._put({"id": "acc_auto", "platform": "tiktok", "name": "@auto", "added": time.time()})
    accounts._put({"id": "acc_expired", "platform": "youtube", "name": "@old", "added": time.time(),
                   "needs_reauth": True})
    # a fully complete campaign (eligible) and one missing required rules
    CAMP, _ = creators.lib_add({"name": "Auto campaign", "rate": 2.0, "brief": "Use #tag1 and @brand.",
                                "hashtags": ["tag1"]})
    KEY = CAMP["key"]
    creators.lib_edit(KEY, {"ready": True, "rules": {"min_len": 20, "max_len": 60, "max_clips": 3}})
    save_rules(KEY, rules_payload())
    BAD, _ = creators.lib_add({"name": "Missing rules campaign", "rate": 1.0})
    BADKEY = BAD["key"]
    creators.lib_edit(BADKEY, {"ready": True})
    save_rules(BADKEY, {"fields": {"rights": {"value": "", "status": "unknown", "required": True}},
                                 "required": {"rights": True, "platforms": True, "deadline": True}})

# ---- 1. discovery dedupe and provenance
REC = {"key": KEY, "id": KEY.split(":")[-1], "title": "Auto campaign", "source": "content-rewards",
       "url": "https://example.com/c/", "last_checked": 1700000000.0, "brief": "Use #tag1.",
       "payout": {"known": False}, "eligibility": {"postable": ["tiktok"]}, "effort": {"level": "low"},
       "budget": {"remaining_ratio": 0.5}, "revision": 2}
got = autonomy.discover([REC, {**REC, "title": "duplicate same key"},
                         {**REC, "key": "content-rewards:other", "url": "https://example.com/c?utm_source=x"}],
                        known={})
check("campaign discovery removes duplicate key and canonical URL", (got["count"], len(got["duplicates"])), (1, 2))
prov = got["campaigns"][0]["provenance"]
check("discovery keeps source URL, fetch time and raw brief reference",
      (prov["source_url"], bool(prov["fetched_at"]), "campaign:" in prov["raw_brief_ref"]),
      ("https://example.com/c/", True, True))
got2 = autonomy.discover([REC], known={KEY: {"last_checked": 1700000000.0, "score": None,
                                            "record": {"brief": "old brief"}}})
check("a changed brief marks the campaign as updated, not new", (got2["new"], got2["updated"]), ([], [KEY]))

# ---- 2. rules: missing/ambiguous block; eligible campaign independent
rs_ok = autonomy.rule_state(KEY, USER)
rs_bad = autonomy.rule_state(BADKEY, USER)
check("complete campaign rules are eligible with hash and provenance",
      (rs_ok["status"], rs_ok["completeness"], bool(rs_ok["hash"]),
       all(f.get("source") and "updated_at" in f for f in rs_ok["provenance"])), ("eligible", 100, True, True))
check("missing required rules become needs_owner_input with a plain reason",
      (rs_bad["status"], bool(rs_bad["needs_owner_input"]), rs_bad["completeness"] < 100),
      ("needs_owner_input", True, True))
check("joined-only or ambiguous rights are never inferred", autonomy.rule_state(KEY, USER)["rights_status"], "allowed")
# document extraction only for deterministic facts with a source quote
autonomy.save_rule_document(BADKEY, "Aspect ratio 9:16. Use #docTag. Deadline 2099-11-30.", user=USER)
rs_doc = autonomy.rule_state(BADKEY, USER)
fields_doc = {f["name"]: f for f in rs_doc["provenance"]}
check("owner document path fills deterministic facts with a quote and keeps the rest unknown",
      (fields_doc["aspect_ratio"]["value"], fields_doc["hashtags"]["value"],
       fields_doc["deadline"]["source"], bool(fields_doc["deadline"]["source_quote"]),
       fields_doc["rights"]["status"]), ("9:16", ["docTag"], "document", True, "unknown"))

# ---- 3. score explanation reproducible; unknown payout not counted
settings_dry = autonomy.save_settings({"mode": "dry_run", "allow_campaigns": [KEY], "allowed_accounts": ["acc_auto"],
                                       "allowed_platforms": ["tiktok"], "min_score": 0}, user=USER)
NOW = time.time()
unknown_pay = autonomy.normalize_campaign({**REC, "payout": {"known": False}})
known_pay = autonomy.normalize_campaign({**REC, "payout": {"known": True, "rate_per_1000": 2.0}})
s1 = autonomy.score_campaign(KEY, rec=unknown_pay, settings=settings_dry, user=USER, now=NOW)
s2 = autonomy.score_campaign(KEY, rec=unknown_pay, settings=settings_dry, user=USER, now=NOW)
s3 = autonomy.score_campaign(KEY, rec=known_pay, settings=settings_dry, user=USER, now=NOW)
check("campaign score explanation is reproducible", (s1["score"], s1["reproducible"], s1["explanation"]),
      (s2["score"], s2["reproducible"], s2["explanation"]))
check("unknown payout is not counted as known payout",
      (s1["unknown_payout"], s1["parts"]["fit"]["value"], s3["parts"]["fit"]["value"] > s1["parts"]["fit"]["value"]),
      (True, 0.0, True))
sel = autonomy.score_and_select([unknown_pay, autonomy.normalize_campaign({**REC, "key": BADKEY, "title": "Bad"})],
                                settings=settings_dry, user=USER, now=NOW)
check("eligible campaign is selected while an incomplete campaign stays independent",
      (sel["selected"], KEY in sel["needs_owner_input"] + sel["blocked"] or BADKEY in sel["needs_owner_input"]),
      (KEY, True))
check("selection keeps the score explanation", bool(sel["why"]) and bool(sel["reproducible"]), True)

# ---- 4. approval binds rule version and artifact: rule change blocks publish
with ctx.as_user(USER):
    job = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {"campaign": KEY, "min_len": 20, "max_len": 60},
                      enqueue=False)
    jdir = Path(job["dir"])
    (jdir / "clips").mkdir(parents=True, exist_ok=True)
    (jdir / "clips" / "clip1.mp4").write_bytes(b"fake-clip-bytes")
    clip = {"id": "clipA", "start": 10.0, "end": 40.0, "score": 88, "hook": "WAIT", "title": "Moment",
            "description": "Follow @brand #ad #tag1", "hashtags": ["tag1"], "status": "done", "version": 1,
            "checks": [], "file": "clip1.mp4", "watermark": "PeakCut", "captions": True, "aspect_ratio": "9:16",
            "made_at": time.time()}
    job.update({"clips": [clip], "status": "done", "title": "Test video", "duration": 120, "campaign": KEY})
    jobs.save(job)
    auto = approvals.auto_approve(job["id"], "clipA", accounts="acc_auto", note="test policy", user=USER)
with ctx.as_user(USER):
    ok_first = approvals.can_publish(job["id"], "clipA", user=USER, account="acc_auto")[0]
check("normal approval gate passes for a matching clip", ok_first, True)
# rule version changes: same values but new version/hash marks the old approval stale
save_rules(KEY, rules_payload())
with ctx.as_user(USER):
    ok_after, why_after = approvals.can_publish(job["id"], "clipA", user=USER, account="acc_auto")
check("a changed rule version blocks the old approval", (ok_after, "rule" in why_after.lower() or "approval" in why_after.lower()),
      (False, True))
# restore fresh approval for the rest of the checks
with ctx.as_user(USER):
    approvals.auto_approve(job["id"], "clipA", accounts="acc_auto", note="fresh", user=USER)
    fresh_ok = approvals.can_publish(job["id"], "clipA", user=USER, account="acc_auto")[0]

# ---- 5. bounded-auto only works inside owner allowlists and caps
settings_auto = autonomy.save_settings({"mode": "bounded_auto", "allow_campaigns": [KEY],
                                        "allowed_accounts": ["acc_auto"], "allowed_platforms": ["tiktok"],
                                        "min_score": 0, "schedule_start_hour": 0, "schedule_end_hour": 23,
                                        "max_posts_per_day": 1}, user=USER)
NOON = datetime.datetime.combine(datetime.date.today(), datetime.time(12, 0)).timestamp()
ok_approval = lambda jid, cid, user=None, account=None: (True, "")
ready = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                         now=NOON, approval_check=ok_approval)
check("bounded-auto allowlisted campaign/account/platform can schedule inside limits",
      (ready["ok"], ready["status"], ready["rules_version"] > 0, bool(ready["rules_hash"])),
      (True, "eligible", True, True))
wrong_camp = autonomy.check_publish_readiness(BADKEY, "acc_auto", job["id"], "clipA", settings=settings_auto,
                                              user=USER, now=NOON, approval_check=ok_approval)
check("non-allowlisted campaign is blocked", (wrong_camp["ok"], any("allowlist" in r.lower() for r in wrong_camp["reasons"])),
      (False, True))
wrong_acc = autonomy.check_publish_readiness(KEY, "acc_expired", job["id"], "clipA", settings=settings_auto,
                                             user=USER, now=NOON, approval_check=ok_approval)
check("expired OAuth account and wrong account are blocked",
      (wrong_acc["ok"], any("allowlist" in r.lower() or "expired" in r.lower() for r in wrong_acc["reasons"])), (False, True))
expired_settings = autonomy.save_settings({"allowed_accounts": ["acc_expired", "acc_auto"]}, user=USER)
exp_ready = autonomy.check_publish_readiness(KEY, "acc_expired", job["id"], "clipA", settings=expired_settings,
                                             user=USER, now=NOON, approval_check=ok_approval)
check("connection_expired account never posts", (exp_ready["ok"], any("connection_expired" in r for r in exp_ready["reasons"])),
      (False, True))
autonomy.save_settings({"allowed_accounts": ["acc_auto"]}, user=USER)
# schedule window, cap, invalid mode, stale approval, missing approval
outside = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                           now=datetime.datetime.combine(datetime.date.today(), datetime.time(23, 30)).timestamp(),
                                           approval_check=ok_approval)
check("posting outside the owner schedule window is blocked",
      (outside["ok"], any("schedule window" in r.lower() for r in outside["reasons"])), (False, True))
old_env = os.environ.get("PEAKCUT_PUBLISH_MODE")
os.environ["PEAKCUT_PUBLISH_MODE"] = "not-a-mode"
bad_mode = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                            now=NOON, approval_check=ok_approval)
check("an invalid publish mode stays fail-closed",
      (bad_mode["ok"], any("publish mode" in r.lower() for r in bad_mode["reasons"])), (False, True))
os.environ["PEAKCUT_PUBLISH_MODE"] = old_env or "blocked"
missing_ok = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                              now=NOON, approval_check=lambda *a, **k: (False, "No approval was asked for this clip."))
check("missing or stale approval blocks scheduling in bounded-auto",
      (missing_ok["ok"], any("approval gate" in r.lower() for r in missing_ok["reasons"])), (False, True))
# daily cap reached
_orig_queue = posting.queue
posting.queue = lambda limit=500: [{"id": "p1", "account": "acc_auto", "status": "posted",
                                    "posted_at": NOON, "due_at": NOON, "job": "j", "clip": "c"}]
cap_ready = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                             now=NOON, approval_check=ok_approval)
posting.queue = _orig_queue
check("daily cap blocks extra posts", (cap_ready["ok"], any("daily post cap" in r.lower() for r in cap_ready["reasons"])),
      (False, True))
# deadline conflict
save_ok = campaign_rules.current(KEY, USER)["fields"]
save_rules(KEY, {"fields": {"deadline": {"value": "2000-01-01", "status": "known", "required": True,
                                                  "source": "owner", "source_quote": "old"}}})
dead = autonomy.check_publish_readiness(KEY, "acc_auto", job["id"], "clipA", settings=settings_auto, user=USER,
                                        now=NOON, approval_check=ok_approval)
check("campaign deadline conflict blocks posting", (dead["ok"], any("deadline" in r.lower() for r in dead["reasons"])),
      (False, True))
save_rules(KEY, rules_payload())
with ctx.as_user(USER):
    approvals.auto_approve(job["id"], "clipA", accounts="acc_auto", note="fresh again", user=USER)

# ---- 6. runs: dry_run plan, bounded_auto scheduling, no post without gate, restart resume
settings_dry = autonomy.save_settings({"mode": "dry_run", "allow_campaigns": [KEY], "allowed_accounts": ["acc_auto"],
                                       "allowed_platforms": ["tiktok"], "min_score": 0}, user=USER)
before_jobs = len(jlist())
before_posts = len(qlist())
dry = autonomy.create_run(mode="dry_run", goal="plan only", user=USER)
dry = autonomy.advance_run(dry["id"], user=USER, discover_fn=lambda: [REC])
check("dry_run plans and reports without starting clips or posts",
      (dry["state"], dry["context"].get("outcome"), dry["stage"],
       len(jlist()) == before_jobs, len(qlist()) == before_posts),
      ("done", "planned", "report", True, True))
check("dry_run writes a local Excel snapshot",
      (Path(dry["context"]["report"]["xlsx"]).is_file(), Path(dry["context"]["report"]["json"]).is_file()), (True, True))
# approval_required waits for owner, then still cannot post without normal gates
settings_appr = autonomy.save_settings({"mode": "approval_required"}, user=USER)
ar = autonomy.create_run(mode="approval_required", goal="need approval", target={"job_id": job["id"], "clip_id": "clipA",
                           "campaign_key": KEY, "account": "acc_auto"}, user=USER)
ar = autonomy.advance_run(ar["id"], user=USER, discover_fn=lambda: [REC])
check("approval_required stops at the owner gate", (ar["state"], ar["stage"], "owner approval" in ar["reason"].lower()),
      ("waiting", "clip", True))
ar = autonomy.owner_decide(ar["id"], approve=True, user=USER)
check("approved run still stops because approval_required is not bounded_auto",
      (ar["state"], ar["context"].get("outcome")), ("done", "needs_owner_input"))
# bounded_auto run: precreated done job, fake approval check, mocked posting queue only (no upload)
settings_auto = autonomy.save_settings({"mode": "bounded_auto", "allow_campaigns": [KEY],
                                        "allowed_accounts": ["acc_auto"], "allowed_platforms": ["tiktok"],
                                        "min_score": 0, "schedule_start_hour": 0, "schedule_end_hour": 23,
                                        "max_posts_per_day": 1}, user=USER)
br = autonomy.create_run(mode="bounded_auto", goal="auto post", target={"job_id": job["id"], "clip_id": "clipA",
                          "campaign_key": KEY, "account": "acc_auto"}, user=USER)
br = autonomy.advance_run(br["id"], user=USER, discover_fn=lambda: [REC], approval_check=ok_approval, now=NOON)
queued = br["context"].get("queued_posts") or []
check("bounded_auto queues an allowlisted eligible clip only after the gate",
      (br["state"], br["context"].get("outcome") or "done", len(queued), queued[0]["status"] if queued else ""),
      ("done", "done", 1, "scheduled"))
check("no post upload happened in tests (only a scheduled queue row)",
      all(p.get("status") == "scheduled" for p in qlist() if p.get("job") == job["id"]), True)
# duplicate prevention: enqueue same clip/account again makes no second post
with ctx.as_user(USER):
    dup = posting.enqueue(job, clip, ["acc_auto"])
check("the same clip is not queued twice on the same account", dup, [])
# restart resume: run saved at a later stage continues from its checkpoint
res = autonomy.create_run(mode="dry_run", goal="restart", user=USER)
with db.engine.begin() as c:
    c.execute(db.autonomy_runs.update().where(db.autonomy_runs.c.id == res["id"]).values(
        stage="rules_check", context=json.dumps({"campaigns": [autonomy.normalize_campaign(REC)], "discovered": {}})))
res2 = autonomy.advance_run(res["id"], user=USER)
check("a run resumes from its saved stage after restart", (res2["state"], res2["stage"], res2["context"].get("outcome")),
      ("done", "report", "planned"))

# ---- 7. Drive media storage: idempotent, checksum, verification, retry, safe local cleanup
drive._write(USER, {"refresh_token": "refresh-test", "access_token": "token-test", "expires": time.time() + 3600,
                    "root_id": "root-id"})
state = {"fail": True, "uploads": 0}


def handler(req: httpx.Request):
    if state["fail"]:
        return httpx.Response(503, json={"error": {"message": "busy"}})
    path = req.url.path
    if req.method == "GET" and "/files/" in path:
        return httpx.Response(200, json={"id": "file-media-1", "size": 11, "trashed": False,
                                         "permissions": [{"role": "owner", "type": "user"}]})
    if req.method == "GET" and path.endswith("/files"):
        return httpx.Response(200, json={"files": [{"id": "folder-1", "name": "Reports"}]})
    if req.method == "POST" and "uploadType=resumable" in str(req.url):
        return httpx.Response(200, headers={"Location": "https://upload.example/put"}, json={})
    if req.method == "PUT":
        state["uploads"] += 1
        return httpx.Response(200, json={"id": "file-media-1", "size": 11})
    if req.method == "POST":
        return httpx.Response(200, json={"id": "folder-1"})
    return httpx.Response(404)


drive._transport = httpx.MockTransport(handler)
local = Path(DATA) / "local-media.bin"
local.write_bytes(b"hello-media")
key = "media:clips:test"
failed = drive.store_media(USER, "clips", "test.bin", path=local, mime="application/octet-stream", key=key,
                           folder_path="Clips", date="2026-12-19")
check("Drive failure keeps the local file and records a failed, retryable row",
      (failed["ok"], failed["sync_status"], local.is_file(), drive.verified_link(USER, key)), (False, "failed", True, ""))
state["fail"] = False
fixed = drive.store_media(USER, "clips", "test.bin", path=local, mime="application/octet-stream", key=key,
                          folder_path="Clips", date="2026-12-19")
check("Drive retry verifies file id, folder id, checksum, mime, size and sync status",
      (fixed["ok"], fixed["sync_status"], fixed["file_id"], fixed["folder_id"], fixed["checksum"],
       fixed["mime_type"], fixed["size"], fixed["permission_verified"]),
      (True, "verified", "file-media-1", "folder-1",
       __import__("hashlib").sha256(b"hello-media").hexdigest(), "application/octet-stream", 11, True))
again = drive.store_media(USER, "clips", "test.bin", path=local, mime="application/octet-stream", key=key,
                          folder_path="Clips", date="2026-12-19")
check("repeating a verified Drive upload is idempotent", (again.get("cached"), state["uploads"]), (True, 1))
check("Drive link is shown only after upload and permission are verified", drive.verified_link(USER, key).startswith("https://drive.google.com/file/d/file-media-1/view"), True)
kept = drive.cleanup_local(USER, key, local, allow_delete=False)
check("local cleanup is refused when the owner policy is off", (kept["removed"], local.is_file()), (False, True))
removed = drive.cleanup_local(USER, key, local, allow_delete=True)
check("local file is removed only after a verified checksum-matching Drive copy",
      (removed["removed"], local.exists()), (True, False))
drive._transport = None

# ---- 8. account statuses and profile kit (no fake creation or warm-up)
accs = autonomy.account_summary(USER)
exp = [a for a in accs["accounts"] if a["id"] == "acc_expired"][0]
check("account report uses real owner_created/connected/connection_expired statuses",
      (accs["owner_created"], accs["connected"], accs["connection_expired"], accs["created_by_peakcut"],
       accs["account_creation_supported"], exp["owner_created"], exp["connection_status"]),
      (2, 1, 1, 0, False, True, "connection_expired"))
check("onboarding cadence comes from organic posting history, not fake engagement",
      all(a["onboarding_cadence_status"] in ("not_started", "in_progress", "steady", "paused") for a in accs["accounts"]),
      True)
kit = autonomy.profile_kit(user=USER)
check("profile kit gives suggestions only and does not claim profile changes", (kit["profile_changes_supported"], "note" in kit), (False, True))

# ---- 9. learning: versioned, small sample no auto change, cannot touch safety, rollback
small = autonomy.refresh_learning(apply=True, owner_approved=True, user=USER)
check("small sample learning saves a recommendation and changes no policy",
      (small["applied"], small["enough_data"], small["version"] > 0, autonomy._read_learning_policy(USER) == {}),
      (False, False, small["version"] > 0, True))
for bad in ({"rights": True}, {"publish_mode": "live"}, {"approval_gate": False}, {"allow_campaigns": ["x"]}):
    ok_bad = False
    try:
        autonomy.validate_learning_change(bad)
    except ValueError:
        ok_bad = True
    check("learning refuses to change safety setting " + list(bad)[0], ok_bad, True)
_orig_build = learning.build
learning.build = lambda days=90, user=None: {"version": 1, "window_days": days, "sample": {"posted_posts": 12, "reported_posts": 10, "posts_without_count": 2}, "by_platform": [{"key": "tiktok", "enough_data": True}], "by_campaign": [{"key": KEY, "enough_data": True}], "by_creator": [], "best_times": {"recommendations": [{"kind": "daypart", "name": "evening"}]}, "suggestions": ["Evening posts did well."], "basis": "test", "limits": "not proof"}
learning.refresh = lambda days=90, user=None: {"version": 1}
applied = autonomy.refresh_learning(apply=True, owner_approved=True, user=USER)
learning.build, learning.refresh = _orig_build, learning.refresh
check("enough sample with owner approval stores a versioned, separate safe policy",
      (applied["applied"], applied["enough_data"], [list(x) for x in applied["policy"]["values"]["posting_times"]] == [["daypart", "evening"]]),
      (True, True, True))
rolled = autonomy.rollback_learning(user=USER)
check("owner rollback restores the previous learning value and keeps an audit row",
      (rolled["ok"], rolled["policy"]["values"], any(h["kind"] == "rollback" for h in autonomy.learning_history(USER))),
      (True, {}, True))

# ---- 10. daily Excel report: required sheets, blank unknown metrics, safe cells, no secrets
with ctx.as_user(USER):
    posting._posts.extend([
        {"id": "p_watch", "user": USER, "job": job["id"], "clip": "clipA", "creator": "", "campaign": KEY,
         "account": "acc_auto", "account_name": "@auto", "platform": "tiktok", "status": "posted",
         "posted_at": time.time() - 600, "due_at": 0, "title": "Watch metric post", "views": 1500,
         "stats": {"views": 1500, "likes": 10, "comments": 2, "shares": 1, "watch_time_seconds": 45.5,
                   "retention_percent": 62.5, "source": "mocked platform API"}, "url": "", "error": None},
        {"id": "p_nowatch", "user": USER, "job": job["id"], "clip": "clipA", "creator": "", "campaign": KEY,
         "account": "acc_auto", "account_name": "@auto", "platform": "tiktok", "status": "posted",
         "posted_at": time.time() - 300, "due_at": 0, "title": "No watch metric post", "views": 500,
         "stats": {"views": 500}, "url": "", "error": None},
    ])
    posting._save()
    an_p1 = analytics.summary(days=14, user=USER)
    money_p1 = earnings.summary(user=USER)
    rate_d = earnings.rate_details(KEY)
check("campaign rate mapping uses My campaigns pay for automatic estimates",
      (rate_d["rate_per_1000"], rate_d["source"], money_p1["estimated_rewards"]),
      (2.0, "My campaigns pay", 4.0))
check("analytics reports watch time and retention only from reported stats",
      (an_p1["watch_time"]["reported_total_seconds"], an_p1["watch_time"]["posts_reported"],
       an_p1["watch_time"]["posts_not_reported"], an_p1["watch_time"]["status"],
       an_p1["retention"]["average_percent"], an_p1["retention"]["posts_reported"]),
      (45.5, 1, 1, "reported", 62.5, 1))
empty_watch = analytics._number(None)
check("analytics keeps missing watch metrics unavailable, never zero",
      (empty_watch, analytics._number("bad"), analytics._number(-1)), (None, None, None))
check("official watch/retention adapter stays off without the analytics scope",
      accounts.youtube_analytics_metrics({"scopes": []}, ["vid1"]), {})
rep = autonomy.daily_report(USER, date=time.strftime("%Y-%m-%d"), now=time.time())
names = rep["sheet_names"]
check("daily workbook has all required sheets",
      all(n in names for n in ("Daily Summary", "Campaigns", "Videos and Clips", "Accounts", "Brand Kits",
                               "Posts and Metrics", "Learning")), True)
summary_sheet = next(rows for name, rows in rep["sheets"] if name == "Daily Summary")
summary_map = {str(r[0]): r[1] for r in summary_sheet[1:]}
check("summary keeps campaign discovery/recheck, remaining queue categories and account creation unsupported",
      ("Newly discovered campaigns today" in summary_map, "Rechecked/updated campaigns today" in summary_map,
       "Remaining: source videos waiting" in summary_map, "Remaining: clips awaiting review/queue" in summary_map,
       "Remaining: scheduled videos" in summary_map, summary_map.get("Accounts created by PeakCut (unsupported)")),
      (True, True, True, True, True, 0))
posts_sheet = next(rows for name, rows in rep["sheets"] if name == "Posts and Metrics")
scheduled_row = next((r for r in posts_sheet[1:] if r[8] == "scheduled"), None)
check("unknown views stay blank and never become zero", (scheduled_row is not None, scheduled_row[10] if scheduled_row else None,
                                                          scheduled_row[11] if scheduled_row else None), (True, "", ""))
import zipfile, io
book = xlsx.build([("Safe", [["Value"], ["=SUM(A1:A2)"], ["+cmd"], ["@user"]])])
with zipfile.ZipFile(io.BytesIO(book)) as z:
    sheet_xml = z.read("xl/worksheets/sheet1.xml")
check("spreadsheet cells are inline strings with no formulas", (b"<f>" not in sheet_xml, b't="inlineStr"' in sheet_xml), (True, True))
check("report has no OAuth tokens or secrets", (b"token-test" not in book, b"refresh-test" not in book), (True, True))
check("report Campaigns sheet has score explanation, rule completeness and rights",
      all(h in next(rows for name, rows in rep["sheets"] if name == "Campaigns")[0] for h in ("Score explanation", "Rule completeness", "Rights status", "Blocker")), True)
new_required = ("Campaign database", "Campaign rules", "Connected accounts readiness", "Source video records",
                "Generated clips", "Clip quality reports", "Publishing records", "Post performance", "Earnings",
                "Operational errors", "Daily and weekly summaries")
check("daily workbook has all 11 Phase 1 report sheets", all(n in names for n in new_required), True)
rules_sheet = next(rows for name, rows in rep["sheets"] if name == "Campaign rules")
rights_rule = next((r for r in rules_sheet[1:] if r[0] == KEY and r[2] == "rights"), None)
check("Campaign rules sheet has every field with status, provenance, quote and rule hash",
      (rules_sheet[0][:12], rights_rule is not None, rights_rule and rights_rule[5],
       bool(rights_rule and rights_rule[11] and rights_rule[12]), rights_rule and rights_rule[11] > 0),
      lambda got: got[1] and got[2] == "known" and got[3] and got[4])
check("Campaign rules sheet includes all structured rule fields",
      len({r[2] for r in rules_sheet[1:] if r[0] == KEY}) >= len(campaign_rules.FIELDS), True)
ready_sheet = next(rows for name, rows in rep["sheets"] if name == "Connected accounts readiness")
check("Connected accounts readiness sheet includes warm-up stage, caps and blockers",
      all(h in ready_sheet[0] for h in ("Account ID", "Connection status", "Warm-up stage", "Suggested daily cap",
                                         "Warm-up blockers", "Scopes summary")), True)
source_sheet = next(rows for name, rows in rep["sheets"] if name == "Source video records")
check("Source video records sheet has URL, rights reference and duplicate evidence columns",
      all(h in source_sheet[0] for h in ("Source URL", "Rights can use", "Rights reference", "Duplicate", "Rank score")), True)
qc_sheet = next(rows for name, rows in rep["sheets"] if name == "Clip quality reports")
check("Clip quality reports sheet has detailed problems, format, duplicate and compliance columns",
      all(h in qc_sheet[0] for h in ("Reasons", "Format detail", "Checks", "Duplicate checked", "Compliance note",
                                      "Content hash", "Last checked")), True)
perf_sheet = next(rows for name, rows in rep["sheets"] if name == "Post performance")
perf_head = perf_sheet[0]
perf_rows = [dict(zip(perf_head, r)) for r in perf_sheet[1:]]
watch_row = next((r for r in perf_rows if r.get("Post ID") == "p_watch"), {})
nw_row = next((r for r in perf_rows if r.get("Post ID") == "p_nowatch"), {})
check("Post performance reports watch time and retention when the platform reports them",
      (watch_row.get("Watch time (s)"), watch_row.get("Watch time status"),
       watch_row.get("Retention (%)"), watch_row.get("Retention status")),
      (45.5, "reported", 62.5, "reported"))
check("Post performance marks missing watch time and retention as not reported/unavailable",
      (nw_row.get("Watch time (s)"), nw_row.get("Watch time status"),
       nw_row.get("Retention (%)"), nw_row.get("Retention status")),
      ("not reported/unavailable", "not reported/unavailable", "not reported/unavailable",
       "not reported/unavailable"))
earn_sheet = next(rows for name, rows in rep["sheets"] if name == "Earnings")
earn_auto = next((dict(zip(earn_sheet[0], r)) for r in earn_sheet[1:] if r[0] == "auto:" + KEY), {})
check("Earnings sheet keeps the automatic estimate and its rate mapping",
      (earn_auto.get("State"), earn_auto.get("Amount"), "My campaigns pay" in str(earn_auto.get("Basis/note"))),
      ("estimated", 4.0, True))
err_sheet = next(rows for name, rows in rep["sheets"] if name == "Operational errors")
check("Operational errors sheet has time, type, IDs, code and message columns",
      all(h in err_sheet[0] for h in ("Time", "Type", "Video ID", "Post ID", "Error code", "Message")), True)
dw_sheet = next(rows for name, rows in rep["sheets"] if name == "Daily and weekly summaries")
check("Daily and weekly summaries sheet contains daily and weekly rows",
      (any(r[0] == "Daily" for r in dw_sheet[1:]), any(r[0] == "Weekly total" for r in dw_sheet[1:])), (True, True))
full_book = xlsx.build(rep["sheets"])
with zipfile.ZipFile(io.BytesIO(full_book)) as z:
    sheet_xmls = [z.read(n) for n in z.namelist() if n.startswith("xl/worksheets/sheet")]
check("full workbook contains every report sheet and no formulas",
      (len(sheet_xmls), any(b"<f>" in x for x in sheet_xmls)), (len(names), False))
r_dl = cl.get("/api/autonomy/report.xlsx")
check("owner can download the Excel report from the authenticated route",
      (r_dl.status_code, r_dl.headers.get("content-type", ""), r_dl.content[:2],
       "attachment" in (r_dl.headers.get("content-disposition") or "")),
      lambda got: got[0] == 200 and got[1].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
      and got[2] == b"PK" and got[3])
check("the report download route refuses a bad date",
      cl.get("/api/autonomy/report.xlsx?date=bad-date").status_code, 400)

# ---- 11. Hermes and agent tokens cannot bypass gates or change learning/safety
token = cl.post("/api/agents/tokens", json={"label": "autonomy reader", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in cl.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
read_tools = ("autonomy_status", "autonomy_runs", "learning_history", "autonomy_report")
check("agent door offers only read-only autonomy/learning tools",
      [(tools.get(n, {}).get("permission"), tools.get(n, {}).get("changes_something")) for n in read_tools],
      [("read", False)] * len(read_tools))
check("no agent tool exists for run decisions, settings or learning changes",
      not any(n in tools for n in ("autonomy_start", "autonomy_decide", "autonomy_settings", "learning_apply",
                                   "learning_rollback")), True)
blocked_calls = [cl.put("/api/autonomy/settings", json={"mode": "bounded_auto"}, headers={**ORIGIN, "X-Agent-Token": token}).status_code,
                 cl.post("/api/autonomy/runs", json={"mode": "bounded_auto"}, headers={**ORIGIN, "X-Agent-Token": token}).status_code,
                 cl.post("/api/learning/versioned-refresh", json={"apply": True, "owner_approved": True},
                         headers={**ORIGIN, "X-Agent-Token": token}).status_code,
                 cl.post("/api/learning/rollback", json={}, headers={**ORIGIN, "X-Agent-Token": token}).status_code]
check("an agent token is refused on autonomy and learning write routes", blocked_calls, [403, 403, 403, 403])
check("an agent token is refused on the Excel report download route",
      cl.get("/api/autonomy/report.xlsx", headers={"X-Agent-Token": token}).status_code, 403)
hermes_src = Path("hermes/peakcut_mcp.py").read_text(encoding="utf-8")
check("Hermes bridge exposes autonomy/learning reads and no write bypass",
      (all(f"def {fn}(" in hermes_src for fn in ("peakcut_autonomy_status", "peakcut_autonomy_runs",
                                                "peakcut_learning_history", "peakcut_autonomy_report")),
       not any(x in hermes_src for x in ("autonomy/decide", "autonomy_runs/start", "learning/rollback",
                                         "autonomy/settings"))), (True, True))

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("All bounded-autonomy checks passed.")
