"""Production multi-platform accounts: safety modes, adapters, publish plans, emergency stop, agent tools.

Every platform answer is a local stand-in. No real OAuth grant, upload, post or network call is made.
"""
import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATA = tempfile.mkdtemp(prefix="pc-prod-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="1", PEAKCUT_PUBLIC_URL="https://clips.example.com",
                  PEAKCUT_VERIFY_EMAIL="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_DRIVE_SYNC="0", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_AGENT_ACCESS="0",
                  GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="",
                  PEAKCUT_IG_APP_ID="", PEAKCUT_IG_APP_SECRET="",
                  PEAKCUT_TIKTOK_CLIENT_KEY="", PEAKCUT_TIKTOK_CLIENT_SECRET="",
                  PEAKCUT_TWITCH_CLIENT_ID="", PEAKCUT_TWITCH_CLIENT_SECRET="",
                  PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
from studio import (accounts, adapters, agenttools, approvals, auth, ctx, db, jobs, migrations,  # noqa: E402
                    posting, publish_plans, safety, server)
from tools import provider_smoke  # noqa: E402

db.init()
BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def raises(fn, exc=Exception, text=""):
    try:
        fn()
        return "no error"
    except exc as e:
        return str(e) if text in str(e) else "wrong: " + str(e)


@contextlib.contextmanager
def env(**kw):
    old = {k: os.environ.get(k) for k in kw}
    for k, v in kw.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


owner, _ = auth._create("prod-owner@example.com", "Prod Owner", password_hash="x")
with db.engine.begin() as c:
    c.execute(db.users.update().where(db.users.c.id == owner.id).values(is_admin=False))
owner_cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
owner_cl.cookies.set(auth.COOKIE, auth.start_session(owner.id))
anon = TestClient(server.app, base_url=BASE, follow_redirects=False)

YT_SCOPES = accounts.YT_SCOPES.split()
IG_SCOPES = accounts.IG_SCOPES.split(",")
TT_SCOPES = accounts.TT_SCOPES.split(",")


def add_account(aid, platform, **extra):
    scopes = {"youtube": YT_SCOPES, "instagram": IG_SCOPES, "tiktok": TT_SCOPES}[platform]
    acc = {"id": aid, "platform": platform, "provider": accounts.PROVIDER_NAMES[platform],
           "provider_account_id": aid.split("_", 1)[-1], "name": "Test " + aid, "display_name": "Test " + aid,
           "handle": "", "added": time.time(), "access_token": "tok-" + aid, "refresh_token": "ref-" + aid,
           "token": "tok-" + aid, "scopes": scopes, "scope": " ".join(scopes), "connection_status": "connected",
           "last_validated": time.time(), "expires": time.time() + 3600, "user_id": aid.split("_", 1)[-1]}
    if platform == "youtube":
        acc["provider"] = "google"
    acc.update(extra)
    with ctx.as_user(owner.id):
        accounts._put(acc)
    return acc


def make_clip(name):
    """A small finished clip owned by the test owner, for scenarios that need a clean job."""
    with ctx.as_user(owner.id):
        job = jobs.create({"type": "file", "path": "", "name": name + ".mp4"}, {}, enqueue=False)
        jd = Path(job["dir"])
        (jd / "clips").mkdir(parents=True, exist_ok=True)
        (jd / "clips" / (name + ".mp4")).write_bytes(b"fake video " + name.encode())
        clip = {"id": name + "c", "status": "done", "file": name + ".mp4", "cover": name + ".jpg",
                "title": "Clip " + name, "description": "desc", "hashtags": ["tag"], "hook": "H", "start": 0,
                "end": 20, "score": 90, "made_at": time.time()}
        job["clips"], job["status"] = [clip], "done"
        jobs.save(job)
    return job, clip


def approve_clip(job, clip, accounts_text):
    """Owner approval for one clip and the listed account ids."""
    with ctx.as_user(owner.id):
        asked = approvals.request(job["id"], clip["id"], accounts=accounts_text, note="test approval")
        approvals.decide(asked["id"], True, note="test approval")


add_account("yt_a", "youtube", approved_for_live=True)
add_account("ig_a", "instagram", approved_for_live=True)
add_account("tt_b", "tiktok", approved_for_live=True)
add_account("yt_paused", "youtube", paused=True)
add_account("tt_unapproved", "tiktok", approved_for_live=False)
add_account("ig_broken", "instagram", needs_reconnect=True, connection_status="needs_reconnect")

# ---- 1. safety modes and account approval
check("safety modes include private_only and approved_accounts_only",
      ("private_only" in safety.MODES, "approved_accounts_only" in safety.MODES), (True, True))
with env(PEAKCUT_PUBLISH_MODE="private_only", PEAKCUT_TEST_MODE="0"):
    check("private_only is a known mode", safety.publish_mode(), "private_only")
    check("private_only lets the guard pass to the account policy", safety.require_external_write("publish"), "live")
    yt_pol = safety.policy_for_account({"platform": "youtube", "paused": False})
    tt_pol = safety.policy_for_account({"platform": "tiktok"})
    ig_no = safety.policy_for_account({"platform": "instagram", "approved_for_live": False})
    ig_yes = safety.policy_for_account({"platform": "instagram", "approved_for_live": True})
    check("private_only forces YouTube and TikTok uploads private", (yt_pol, tt_pol),
          ((True, "", "private"), (True, "", "private")))
    check("private_only refuses an unapproved Instagram account and allows an approved one",
          (ig_no[0], "approved test" in ig_no[1], ig_yes[0]), (False, True, True))
with env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="0"):
    no = safety.policy_for_account({"platform": "youtube", "approved_for_live": False})
    yes = safety.policy_for_account({"platform": "youtube", "approved_for_live": True})
    check("approved_accounts_only refuses unapproved accounts and allows approved ones",
          (no[0], "approved for live" in no[1], yes[0]), (False, True, True))
with env(PEAKCUT_PUBLISH_MODE="banana", PEAKCUT_TEST_MODE="0"):
    check("an unknown mode still means blocked", (safety.publish_mode(), raises(lambda: safety.require_external_write("publish")) != "no error"), ("blocked", True))
with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="0"):
    check("blocked mode still refuses uploads", raises(lambda: safety.require_external_write("publish"), Exception, "blocked") != "no error", True)

# account approval flag, bulk actions and reconnect preservation
with ctx.as_user(owner.id):
    accounts.bulk_update(["tt_unapproved"], "approve_live")
    check("bulk approve_live marks the account", accounts.get("tt_unapproved").get("approved_for_live"), True)
    accounts.bulk_update(["tt_unapproved"], "unapprove_live")
    check("bulk unapprove_live clears the mark", accounts.get("tt_unapproved").get("approved_for_live"), False)
    old = accounts.get("yt_a")
    reconnect = {k: v for k, v in old.items() if k not in ("approved_for_live", "limits", "campaigns", "paused")}
    accounts._put(reconnect)
    check("reconnect keeps the approved-for-live mark", accounts.get("yt_a").get("approved_for_live"), True)
r = owner_cl.put("/api/accounts/yt_a/approved", json={"approved": False}, headers=ORIGIN)
check("the approved route updates one account", (r.status_code, r.json().get("approved_for_live")), (200, False))
owner_cl.put("/api/accounts/yt_a/approved", json={"approved": True}, headers=ORIGIN)
check("the approved route refuses a missing account",
      owner_cl.put("/api/accounts/nope/approved", json={"approved": True}, headers=ORIGIN).status_code, 404)

# ---- 2. adapters, capabilities and Twitch scaffold
caps = adapters.capabilities_public()
check("capability registry marks only implemented actions",
      (caps["youtube"]["upload_video"], caps["instagram"]["publish_reels"], caps["instagram"]["publish_stories"],
       caps["tiktok"]["publish_photos"], caps["tiktok"]["public_posting_requires_approval"],
       caps["twitch"]["channel_metadata"], caps["twitch"]["arbitrary_video_upload"], adapters.supports_publish("twitch")),
      (True, True, False, False, True, True, False, False))
r = owner_cl.get("/api/platform-capabilities")
check("capability registry is readable from the dashboard route",
      (r.status_code, "twitch" in r.json().get("platforms", {})), (200, True))
err = adapters.normalize_error(RuntimeError("failed (429): rate limit Bearer secret-token-123"))
check("errors normalize to one safe shape with retryable flag and redaction",
      (err["code"], err["retryable"], "secret-token-123" not in err["message"], err["message"] != ""),
      ("RATE_LIMITED", True, True, True))
with env(PEAKCUT_TWITCH_CLIENT_ID="tw-client-123", PEAKCUT_TWITCH_CLIENT_SECRET="tw-secret"):
    url = adapters.twitch_authorization_url("state-1")
    check("Twitch scaffold builds the official OAuth address",
          ("id.twitch.tv/oauth2/authorize" in url, "client_id=tw-client-123" in url, "state=state-1" in url), (True, True, True))


class R:
    def __init__(self, code, data=None):
        self.status_code, self._d = code, data
        self.text = json.dumps(data or {})

    def json(self):
        return self._d


_http_post, _http_get = adapters.httpx.post, adapters.httpx.get


def fake_post(url, data=None, **kw):
    if url == adapters.TWITCH_TOKEN:
        code = (data or {}).get("code") or "refresh"
        grant = (data or {}).get("grant_type")
        tokens = {"code-1": "tw-access", "tw-code-1": "tw-access-1", "tw-code-2": "tw-access-2",
                  "tw-code-3": "tw-access-3", "tw-code-list": "tw-access-list"}
        token = tokens.get(code, "tw-access-refreshed" if grant == "refresh_token" else "tw-access")
        scope = ["user:read:email"] if code == "tw-code-list" else "user:read:email"
        return R(200, {"access_token": token, "refresh_token": "tw-refresh-" + token,
                       "expires_in": 3600, "scope": scope})
    if url == "https://id.twitch.tv/oauth2/revoke":
        return R(200, {})
    if url == accounts.TT + "/oauth/token/":
        return R(400, {"error": {"code": "invalid_grant", "message": "token expired"},
                       "error_description": "token expired"})
    if url == accounts.TT + "/post/publish/creator_info/query/":
        return R(200, {"data": {"creator_username": "ttuser", "creator_nickname": "TT User",
                                "privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}})
    return R(404, {})


def fake_get(url, params=None, headers=None, **kw):
    if url == adapters.TWITCH_HELIX + "/users":
        token = (headers or {}).get("Authorization", "")
        if token == "Bearer tw-access-1":
            return R(200, {"data": [{"id": "111", "login": "chan1", "display_name": "Channel One"}]})
        if token == "Bearer tw-access-2":
            return R(200, {"data": [{"id": "222", "login": "chan2", "display_name": "Channel Two"}]})
        if token == "Bearer tw-access-3":
            return R(200, {"data": [{"id": "333", "login": "chan3", "display_name": "Channel Three"}]})
        if token == "Bearer tw-access-list":
            return R(200, {"data": [{"id": "444", "login": "chan4", "display_name": "Channel Four"}]})
        return R(200, {"data": [{"id": "12345", "login": "chan", "display_name": "Channel Name"}]})
    if url == "https://graph.instagram.com/me":
        tok = (headers or {}).get("Authorization", "")
        kind = "BUSINESS" if "biz" in tok else "PERSONAL"
        return R(200, {"user_id": "17840", "username": "igtest", "account_type": kind})
    return R(404, {})


adapters.httpx.post, adapters.httpx.get = fake_post, fake_get
with env(PEAKCUT_TWITCH_CLIENT_ID="tw-client-123", PEAKCUT_TWITCH_CLIENT_SECRET="tw-secret"):
    tw = adapters.adapter_for("twitch")
    grant = tw.exchange_authorization_code("code-1")
    check("Twitch scaffold exchanges the code and discovers the channel through Helix",
          (grant["accounts"][0]["id"], grant["accounts"][0]["handle"], grant["accounts"][0]["display_name"]),
          ("tw_12345", "@chan", "Channel Name"))
    check("Twitch scaffold refuses arbitrary video upload",
          raises(lambda: tw.upload_media({"platform": "twitch"}, "x.mp4", "t", "c"), ValueError, "does not accept") != "no error", True)
    check("Twitch scaffold refuses media upload validation",
          adapters.adapter_for("twitch").validate_media({"platform": "twitch"}, "x.mp4")[0], False)
ig = adapters.adapter_for("instagram")
check("Instagram discovery filters non-professional accounts",
      raises(lambda: ig.discover_accounts({"token": "personal-tok"}), ValueError, "Business or Creator") != "no error", True)
found = ig.discover_accounts({"token": "biz-tok"})
check("Instagram discovery returns a professional account", (found[0]["platform"], found[0]["name"]), ("instagram", "@igtest"))
orig_creator = accounts._tiktok_creator
accounts._tiktok_creator = lambda acc: {"creator_username": "ttuser", "creator_nickname": "TT User"}
tt = adapters.adapter_for("tiktok")
found_tt = tt.discover_accounts({"id": "tt_1", "provider_account_id": "oid1", "open_id": "oid1"})
accounts._tiktok_creator = orig_creator
check("TikTok discovery reads the creator identity without inventing a slot",
      (len(found_tt), found_tt[0]["provider_account_id"], found_tt[0]["handle"]), (1, "oid1", "@ttuser"))
with ctx.as_user(owner.id):
    health = adapters.adapter_for("youtube").get_account_health({**accounts.get("yt_a"), "scopes": [], "scope": ""})
check("account health reports scopes and reconnect state", (health["connection_status"], bool(health["missing_scopes"])), ("connected", True))

# ---- 3. emergency stop and resume
with ctx.as_user(owner.id):
    job1 = jobs.create({"type": "file", "path": "", "name": "plan1.mp4"}, {}, enqueue=False)
    jd1 = Path(job1["dir"])
    (jd1 / "clips").mkdir(parents=True, exist_ok=True)
    (jd1 / "clips" / "c1.mp4").write_bytes(b"fake video bytes")
    clip1 = {"id": "c1", "status": "done", "file": "c1.mp4", "cover": "c1.jpg", "title": "Plan clip one",
             "description": "desc", "hashtags": ["tag"], "hook": "H", "start": 0, "end": 20, "score": 90,
             "made_at": time.time()}
    job1["clips"], job1["status"] = [clip1], "done"
    jobs.save(job1)
stop_job, stop_clip = make_clip("stopcase")
with ctx.as_user(owner.id):
    stop_post = posting.enqueue(stop_job, stop_clip, ["yt_a"], visibility="private")[0]
approve_clip(stop_job, stop_clip, "yt_a")
check("visibility is stored on the queued post", stop_post.get("visibility"), "private")
with ctx.as_user(owner.id):
    stopped = posting.stop_all(user=owner.id)
    held = next(p for p in posting._posts if p["id"] == stop_post["id"])
    check("emergency stop holds waiting posts with a clear reason",
          (stopped["stopped"], stopped["held"] >= 1, held["status"], held["error_code"]),
          (True, True, "held", "EMERGENCY_STOP"))
    check("emergency stop refuses new queue entries",
          raises(lambda: posting.enqueue(stop_job, stop_clip, ["ig_a"]), ValueError, "emergency stop") != "no error", True)
    scheduled_probe = {**stop_post, "status": "scheduled", "error_code": "", "error": None}
    posting._post(scheduled_probe)
    check("publishing a post while stopped holds it", (scheduled_probe["status"], scheduled_probe["error_code"]),
          ("held", "EMERGENCY_STOP"))
    back = posting.resume_all(user=owner.id)
    after = next(p for p in posting._posts if p["id"] == stop_post["id"])
    check("resume puts held posts back in the queue", (back["stopped"], after["status"], after["error_code"]),
          (False, "scheduled", ""))
r = owner_cl.post("/api/publishing/stop", json={}, headers=ORIGIN)
r2 = owner_cl.get("/api/publishing/stop")
r3 = owner_cl.post("/api/publishing/resume", json={}, headers=ORIGIN)
check("emergency stop routes work for the signed-in owner",
      (r.status_code, r2.json().get("stopped"), r3.status_code, r3.json().get("stopped")), (200, True, 200, False))
# clear the control post so later plan duplicate checks start clean
with ctx.as_user(owner.id):
    posting.cancel(stop_post["id"])

# ---- 4. publish plans: validation, approval, independent jobs and partial success
with env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    with ctx.as_user(owner.id):
        plan = publish_plans.create_plan(job1["id"], "c1", ["yt_a", "ig_a", "yt_paused", "tt_unapproved", "ig_broken", "missing"],
                                         visibility="private")
    skipped = {s["account_id"]: s for s in plan["skipped"]}
    check("publish plan keeps eligible targets and lists skipped ones with reasons",
          (plan["state"], sorted(t["account_id"] for t in plan["targets"]), skipped["yt_paused"]["reason_code"],
           skipped["tt_unapproved"]["reason_code"], skipped["ig_broken"]["reason_code"], skipped["missing"]["reason_code"]),
          ("ready", ["ig_a", "yt_a"], "ACCOUNT_PAUSED", "PERMISSION_ERROR", "ACCOUNT_CONNECTION_EXPIRED", "ACCOUNT_NOT_FOUND"))
    with ctx.as_user(owner.id):
        check("a plan cannot execute before the owner approves it",
              raises(lambda: publish_plans.execute_plan(plan["id"]), ValueError, "approval") != "no error", True)
        asked = publish_plans.request_approval(plan["id"], note="test plan")
    check("requesting plan approval creates a waiting approval",
          (asked["state"], asked["approval"]["state"], asked["approval"]["accounts"]),
          ("awaiting_approval", "waiting", ["ig_a", "yt_a"]))
    with ctx.as_user(owner.id):
        approvals.decide(asked["approval"]["id"], True, note="ok")
    with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
        ran = publish_plans.execute_plan(plan["id"])
    check("executing an approved plan queues one independent post per target",
          (len(ran["queued"]), sorted(j["account_id"] for j in ran["jobs"]), ran["counts"]["scheduled"]),
          (2, ["ig_a", "yt_a"], 2))
    check("each queued plan post keeps the plan visibility",
          sorted(p.get("visibility") for p in posting._posts if p.get("id") in {j["post_id"] for j in ran["jobs"]}),
          ["private", "private"])
    # make one succeed and the other fail; the plan must report partial success
    with ctx.as_user(owner.id):
        by_acc = {j["account_id"]: j["post_id"] for j in ran["jobs"]}
        for p in posting._posts:
            if p["id"] == by_acc["yt_a"]:
                p.update(status="posted", posted_at=time.time(), remote_id="yt-remote-1", url="https://youtu.be/x")
            if p["id"] == by_acc["ig_a"]:
                p.update(status="failed", error_code="NETWORK_ERROR", error="network broke")
    with ctx.as_user(owner.id):
        st = publish_plans.status(plan["id"])
    check("plan status shows partial success and honest counts",
          (st["state"], st["partial_success"], st["counts"]["successful"], st["counts"]["failed"],
           st["counts"]["paused"], st["counts"]["blocked"]), ("partial", True, 1, 1, 1, 1))
    with ctx.as_user(owner.id):
        retried = publish_plans.retry_job(plan["id"], account_id="ig_a")
    check("retrying one failed job puts only that job back in the queue",
          (next(j["state"] for j in retried["jobs"] if j["account_id"] == "ig_a"),
           next(p["status"] for p in posting._posts if p["id"] == by_acc["ig_a"])), ("scheduled", "scheduled"))
    with ctx.as_user(owner.id):
        dup = publish_plans.create_plan(job1["id"], "c1", ["yt_a"])
    check("a duplicate target is skipped with a reason", dup["state"], "blocked")
    check("duplicate skip carries the DUPLICATE code",
          dup["skipped"][0]["reason_code"] if dup["skipped"] else "", "DUPLICATE")
    r = owner_cl.post("/api/publish-plans", json={"job_id": job1["id"], "clip_id": "c1", "accounts": ["yt_paused", "ig_broken"]}, headers=ORIGIN)
    r2 = owner_cl.get(f"/api/publish-plans/{r.json()['id']}") if r.status_code == 200 else None
    check("publish plan routes work for the owner", (r.status_code, r2.status_code if r2 else 0), (200, 200))
    r3 = owner_cl.get("/api/publish-plans?limit=5")
    check("publish plan list returns the owner's plans", (r3.status_code, len(r3.json().get("plans", [])) >= 2), (200, True))

# ---- 5. agent tools: validated plan control, account tools, no token access, scope check
with ctx.as_user(owner.id):
    job2 = jobs.create({"type": "file", "path": "", "name": "plan2.mp4"}, {}, enqueue=False)
    jd2 = Path(job2["dir"])
    (jd2 / "clips").mkdir(parents=True, exist_ok=True)
    (jd2 / "clips" / "c2.mp4").write_bytes(b"fake video bytes two")
    clip2 = {**clip1, "id": "c2", "file": "c2.mp4", "title": "Plan clip two"}
    job2["clips"], job2["status"] = [clip2], "done"
    jobs.save(job2)
agenttools.call_builtin(owner.id, "list_connected_accounts", {"platform": "youtube"})
listed = agenttools.call_builtin(owner.id, "list_connected_accounts", {"platform": "youtube"})["result"]
blob = json.dumps(listed)
check("agent account list filters and never includes tokens or encrypted values",
      (listed["count"] >= 1, all(a["platform"] == "youtube" for a in listed["accounts"]),
       "tok-" not in blob and "ref-" not in blob and "fernet" not in blob), (True, True, True))
health_tool = agenttools.call_builtin(owner.id, "get_account_health", {"account_id": "yt_a"})["result"]
check("agent account health is read-only safe metadata",
      (health_tool["account_id"], health_tool["connection_status"], health_tool["paused"]), ("yt_a", "connected", False))
selected = agenttools.call_builtin(owner.id, "select_accounts", {"platform": "youtube"})["result"]
check("agent selection skips paused accounts and explains why",
      ("yt_a" in selected["ids"], "yt_paused" not in selected["ids"],
       any(s["id"] == "yt_paused" and s["reason"] == "ACCOUNT_PAUSED" for s in selected["skipped"])), (True, True, True))
with env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    created = agenttools.call_builtin(owner.id, "create_publish_plan",
                                      {"job_id": job2["id"], "clip_id": "c2", "accounts": "yt_a,tt_unapproved",
                                       "visibility": "private"})["result"]
    check("agent can create a validated plan and sees skipped accounts",
          (created["state"], [t["account_id"] for t in created["targets"]],
           created["skipped"][0]["reason_code"] if created["skipped"] else ""), ("ready", ["yt_a"], "PERMISSION_ERROR"))
    checked = agenttools.call_builtin(owner.id, "validate_publish_plan", {"plan_id": created["id"]})["result"]
    check("agent can validate a plan read-only", checked["id"], created["id"])
    status_tool = agenttools.call_builtin(owner.id, "get_publish_status", {"plan_id": created["id"]})["result"]
    check("agent can read per-target plan status", (status_tool["id"], status_tool["counts"]["eligible"]), (created["id"], 1))
paused_tool = agenttools.call_builtin(owner.id, "pause_account", {"account_id": "tt_b"})["result"]
resumed_tool = agenttools.call_builtin(owner.id, "resume_account", {"account_id": "tt_b"})["result"]
check("agent can pause and resume one account", (paused_tool["paused"], resumed_tool["paused"]), (True, False))
stop_tool = agenttools.call_builtin(owner.id, "stop_all_publishing", {})["result"]
check("agent emergency stop holds posts and reports state", (stop_tool["stopped"], "held" in stop_tool), (True, True))
with ctx.as_user(owner.id):
    posting.resume_all(user=owner.id)
read_only = agenttools.create_token("read only", ["read"], user=owner.id)
tok_ctx = agenttools._who.set(agenttools.identify(read_only["token"]))
try:
    with ctx.as_user(owner.id):
        refused = raises(lambda: agenttools.call("pause_account", {"account_id": "tt_b"}), agenttools.Refused, "permission")
finally:
    agenttools._who.reset(tok_ctx)
check("a read-only agent token cannot run a write tool", refused != "no error", True)

# ---- 6. migration recorded and tables exist
migs = {m["id"]: m for m in migrations.status(db.engine)}
import sqlalchemy as sa  # noqa: E402
with db.engine.connect() as c:
    tables = set(sa.inspect(c).get_table_names())
check("migration 0007 is applied and both plan tables exist",
      (migs.get("0007_publish_plans", {}).get("applied"), "publish_plans" in tables, "publish_jobs" in tables),
      (True, True, True))
check("migration 0008 adds the publish-job idempotency key",
      (migs.get("0008_publish_job_idempotency", {}).get("applied"),
       "idempotency_key" in {col["name"] for col in sa.inspect(db.engine).get_columns("publish_jobs")}), (True, True))

# ---- 7. safety hardening across every publishing entry point
block_job, block_clip = make_clip("blockone")
with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="0"):
    check("blocked mode refuses posting.enqueue",
          raises(lambda: posting.enqueue(block_job, block_clip, ["yt_a"]), ValueError, "blocked") != "no error", True)
    check("blocked mode refuses posting.retry",
          raises(lambda: posting.retry("post-does-not-exist"), ValueError, "blocked") != "no error", True)
    probe = {"id": "probe-block", "user": owner.id, "job": block_job["id"], "clip": block_clip["id"],
             "account": "yt_a", "account_name": "Test yt_a", "creator": "creator1", "title": "Clip blockone",
             "status": "scheduled", "tries": 0, "due_at": time.time(), "error_code": "", "error": None}
    with ctx.as_user(owner.id):
        posting._post(probe)
        plan_blocked = publish_plans.create_plan(block_job["id"], block_clip["id"], ["yt_a"])
    check("blocked mode holds a due scheduled post with PUBLISH_BLOCKED",
          (probe.get("status"), probe.get("error_code")), ("held", "PUBLISH_BLOCKED"))
    check("blocked mode skips plan targets with PUBLISH_BLOCKED",
          (plan_blocked["state"], plan_blocked["skipped"][0]["reason_code"] if plan_blocked["skipped"] else ""),
          ("blocked", "PUBLISH_BLOCKED"))
    with ctx.as_user(owner.id):
        check("blocked plan cannot execute", raises(lambda: publish_plans.execute_plan(plan_blocked["id"]),
                                                   ValueError) != "no error", True)
        agent_blocked = agenttools.call_builtin(owner.id, "create_publish_plan",
                                                {"job_id": block_job["id"], "clip_id": block_clip["id"], "accounts": "yt_a"})["result"]
    check("agent plan creation also sees PUBLISH_BLOCKED",
          (agent_blocked["state"], agent_blocked["skipped"][0]["reason_code"] if agent_blocked["skipped"] else ""),
          ("blocked", "PUBLISH_BLOCKED"))
    r = owner_cl.post("/api/posts", json={"job": block_job["id"], "clip": block_clip["id"], "accounts": ["yt_a"]},
                      headers=ORIGIN)
    check("the HTTP posts route refuses a blocked enqueue with a safe message",
          (r.status_code, "blocked" in r.text.lower(), "tok-" not in r.text), (400, True, True))

# emergency stop after queueing, then resume only valid and authorized posts
keep_job, keep_clip = make_clip("keepheld")
with ctx.as_user(owner.id):
    with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
        keep_post = posting.enqueue(keep_job, keep_clip, ["yt_a"], visibility="private")[0]
    approve_clip(keep_job, keep_clip, "yt_a")
    posting.stop_all(user=owner.id)
    accounts.set_paused("yt_a", True)
    back = posting.resume_all(user=owner.id)
    kept = next(p for p in posting._posts if p["id"] == keep_post["id"])
    check("resume keeps a held post when its account is paused, with a clear reason",
          (kept["status"], kept["error_code"], back.get("kept_held", 0) >= 1, "Not resumed" in str(kept.get("error"))),
          ("held", "ACCOUNT_PAUSED", True, True))
    accounts.set_paused("yt_a", False)
    back2 = posting.resume_all(user=owner.id)
    freed = next(p for p in posting._posts if p["id"] == keep_post["id"])
    check("resume releases a held post once it is valid and authorized again",
          (freed["status"], freed["error_code"], back2.get("resumed", 0) >= 1), ("scheduled", "", True))
    posting.cancel(keep_post["id"])

# live approval audit event and redaction in ops log
before_log = Path(DATA, "logs", "ops.jsonl").read_text(encoding="utf-8") if Path(DATA, "logs", "ops.jsonl").exists() else ""
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_TEST_MODE="0"):
    with ctx.as_user(owner.id):
        accounts.set_approved("tt_b", True)
after_log = Path(DATA, "logs", "ops.jsonl").read_text(encoding="utf-8")
check("approving an account writes a live-mode audit event without secrets",
      (after_log != before_log, "account_live_approval_changed" in after_log, "tok-tt_b" not in after_log,
       "ref-tt_b" not in after_log), (True, True, True, True))

# ---- 8. publish plan reliability: zero eligible, duplicate submit, duplicate retry, stop before queue
def make_plan(job, clip, accounts_text, visibility="private"):
    with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
        return publish_plans.create_plan(job["id"], clip["id"], [a.strip() for a in accounts_text.split(",")],
                                         visibility=visibility)


zero_job, zero_clip = make_clip("zeroone")
zero_plan = make_plan(zero_job, zero_clip, "yt_paused")
check("a plan with zero eligible targets is blocked, not executed",
      (zero_plan["state"], zero_plan["targets"], zero_plan["skipped"][0]["reason_code"]),
      ("blocked", [], "ACCOUNT_PAUSED"))
with ctx.as_user(owner.id):
    check("zero eligible plan cannot execute", raises(lambda: publish_plans.execute_plan(zero_plan["id"]), ValueError) != "no error", True)
    check("duplicate retry of a scheduled job is refused",
          raises(lambda: publish_plans.retry_job(plan["id"], account_id="ig_a"), ValueError) != "no error", True)

# duplicate plan submission: key blocks a second job even after the first post failed
first_job, first_clip = make_clip("dupkey")
dup_plan_a = make_plan(first_job, first_clip, "yt_a")
approve_clip(first_job, first_clip, "yt_a")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    ran_a = publish_plans.execute_plan(dup_plan_a["id"])
    first_pid = ran_a["jobs"][0]["post_id"]
    for p in posting._posts:
        if p["id"] == first_pid:
            p.update(status="failed", error_code="NETWORK_ERROR", error="failed before duplicate check")
    dup_plan_b = publish_plans.create_plan(first_job["id"], first_clip["id"], ["yt_a"])
approve_clip(first_job, first_clip, "yt_a")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    ran_b = publish_plans.execute_plan(dup_plan_b["id"])
    check("a duplicate plan submission is prevented by the publish-job idempotency key",
      (len(ran_a["queued"]), ran_b["state"], len(ran_b["queued"]), ran_b["jobs"],
       ran_b["skipped"][0]["reason_code"] if ran_b.get("skipped") else ""),
      (1, "blocked", 0, [], "DUPLICATE_JOB"))
with db.engine.connect() as c:
    dup_keys = [r[0] for r in c.execute(sa.select(db.publish_jobs.c.idempotency_key).where(
        db.publish_jobs.c.post_id == first_pid)).all()]
check("plan publish jobs store one stable idempotency key", (len(dup_keys), len(dup_keys[0]) if dup_keys else 0,
                                                           bool(dup_keys and dup_keys[0])), (1, 64, True))

# emergency stop before queueing: plan targets skipped with EMERGENCY_STOP
pre_job, pre_clip = make_clip("prestop")
with ctx.as_user(owner.id):
    posting.stop_all(user=owner.id)
pre_plan = make_plan(pre_job, pre_clip, "yt_a")
with ctx.as_user(owner.id):
    posting.resume_all(user=owner.id)
check("a plan made while emergency stop is on skips target with EMERGENCY_STOP",
      (pre_plan["state"], pre_plan["skipped"][0]["reason_code"] if pre_plan["skipped"] else ""),
      ("blocked", "EMERGENCY_STOP"))

# pause after scheduling before execution
pause_job, pause_clip = make_clip("pauseexec")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    pause_post = posting.enqueue(pause_job, pause_clip, ["yt_a"], visibility="private")[0]
approve_clip(pause_job, pause_clip, "yt_a")
with ctx.as_user(owner.id):
    posting.stop_all(user=owner.id)
    posting.resume_all(user=owner.id)
    accounts.set_paused("yt_a", True)
    with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
        posting._post(next(p for p in posting._posts if p["id"] == pause_post["id"]))
    paused_p = next(p for p in posting._posts if p["id"] == pause_post["id"])
    check("an account paused after scheduling holds the post at execution time",
          (paused_p["status"], paused_p["error_code"]), ("scheduled", "ACCOUNT_PAUSED"))
    accounts.set_paused("yt_a", False)
    posting.cancel(pause_post["id"])

# unsupported media and unsupported platform targets
bad_job, bad_clip = make_clip("badmedia")
with ctx.as_user(owner.id):
    badf = Path(bad_job["dir"]) / "clips" / str(bad_clip["file"])
    txtf = badf.with_suffix(".txt")
    badf.rename(txtf)
    bad_clip["file"] = txtf.name
    jobs.save(bad_job)
bad_plan = make_plan(bad_job, bad_clip, "yt_a")
check("unsupported media is rejected before queueing",
      (bad_plan["state"], bad_plan["skipped"][0]["reason_code"] if bad_plan["skipped"] else ""),
      ("blocked", "MEDIA_INVALID"))

# rate-limit response keeps the post scheduled for a retry
rate_job, rate_clip = make_clip("ratelimit")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    rate_post = posting.enqueue(rate_job, rate_clip, ["ig_a"], visibility="private")[0]
approve_clip(rate_job, rate_clip, "ig_a")
orig_ig_upload = accounts.instagram_upload
accounts.instagram_upload = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("failed (429): rate limit"))
try:
    with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
        posting._post(next(p for p in posting._posts if p["id"] == rate_post["id"]))
    rate_p = next(p for p in posting._posts if p["id"] == rate_post["id"])
    check("a platform rate limit schedules a retry instead of failing the post",
          (rate_p["status"], rate_p["error_code"], rate_p.get("tries")), ("scheduled", "RATE_LIMITED", 1))
finally:
    accounts.instagram_upload = orig_ig_upload
with ctx.as_user(owner.id):
    posting.cancel(rate_post["id"])

# token expiry during execution marks only that account for reconnect
exp_job, exp_clip = make_clip("tokexpire")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    exp_post = posting.enqueue(exp_job, exp_clip, ["tt_b"], visibility="private")[0]
approve_clip(exp_job, exp_clip, "tt_b")
with ctx.as_user(owner.id):
    accounts._put({**accounts.get("tt_b"), "access_token": "tok-tt_b", "refresh_token": "ref-tt_b",
                   "expires": time.time() - 60, "needs_reconnect": False, "connection_status": "connected"})
    with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
        posting._post(next(p for p in posting._posts if p["id"] == exp_post["id"]))
    exp_p = next(p for p in posting._posts if p["id"] == exp_post["id"])
    exp_acc = accounts.get("tt_b")
    check("an expired token during execution fails safely and marks that account needing reconnect",
          (exp_p["status"], exp_p["error_code"], exp_acc["connection_status"], exp_acc["needs_reconnect"]),
          ("failed", "AUTH_ERROR", "needs_reconnect", True))
    # restore the test account for later scenarios
    accounts._put({**accounts.get("tt_b"), "access_token": "tok-tt_b",
                   "refresh_token": "ref-tt_b", "expires": time.time() + 3600, "needs_reconnect": False,
                   "connection_status": "connected", "last_error": ""})

# ---- 9. Twitch identity persistence end to end through a connect link
with env(PEAKCUT_TWITCH_CLIENT_ID="tw-client-123", PEAKCUT_TWITCH_CLIENT_SECRET="tw-secret-value"):
    r = owner_cl.post("/api/connect-links", json={"label": "Twitch team", "platforms": ["twitch"],
                                                   "expires_hours": 2, "max_connections": 5}, headers=ORIGIN)
    tw_link = r.json()["link"]
    tw_path = "/connect/" + r.json()["url"].split("/connect/", 1)[1]
    tw_token = tw_path.split("/connect/", 1)[1]
    page_tw = anon.get(tw_path)
    check("the public link page offers Twitch without app or account secrets",
          (page_tw.status_code, "Connect Twitch" in page_tw.text, "tw-secret-value" not in page_tw.text,
           "tw-access" not in page_tw.text), (200, True, True, True))

    def tw_start():
        rr = anon.get(tw_path + "/start/twitch")
        loc = urlparse(rr.headers.get("location", ""))
        st = parse_qs(loc.query).get("state", [""])[0]
        return rr, loc, st

    rr, loc, st1 = tw_start()
    check("link Twitch start uses Twitch's own OAuth page",
          (rr.status_code, loc.netloc, loc.path, parse_qs(loc.query).get("client_id"),
           parse_qs(loc.query).get("redirect_uri"), bool(st1)),
          (303, "id.twitch.tv", "/oauth2/authorize", ["tw-client-123"], [BASE + "/oauth/twitch/callback"], True))
    back = anon.get("/oauth/twitch/callback", params={"code": "tw-code-1", "state": st1})
    check("Twitch callback saves the channel and returns to the link page",
          (back.status_code, urlparse(back.headers["location"]).path,
           parse_qs(urlparse(back.headers["location"]).query).get("connected")), (303, tw_path, ["twitch"]))
    tw_saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
    check("the Twitch channel is saved as its own account with a clean safe shape",
          (tw_saved.get("tw_111", {}).get("name"), tw_saved.get("tw_111", {}).get("platform"),
           tw_saved.get("tw_111", {}).get("connection_status"), tw_saved.get("tw_111", {}).get("handle")),
          ("Channel One", "twitch", "connected", "@chan1"))
    with ctx.as_user(owner.id):
        raw_accounts = (accounts._dir() / "accounts.json").read_text(encoding="utf-8")
    check("Twitch tokens are encrypted at rest and never stored in plain text",
          ("tw-access-1" not in raw_accounts, "tw-refresh-tw-access-1" not in raw_accounts,
           "fernet:" in raw_accounts, "tw_111" in raw_accounts), (True, True, True, True))
    accounts_api = owner_cl.get("/api/accounts").text
    check("the accounts API never returns Twitch tokens or encrypted values",
          any(x in accounts_api for x in ("tw-access-1", "tw-refresh-", "fernet:", "refresh_token", "access_token")), False)
    link_list = owner_cl.get("/api/connect-links").json()["links"]
    tw_row = next(l for l in link_list if l["id"] == tw_link["id"])
    check("the link counts the Twitch connection", tw_row["connections"], 1)

    # reconnect the same channel: token updated, settings kept, slot not increased
    with ctx.as_user(owner.id):
        accounts.set_limits("tw_111", daily_cap=3, min_gap_min=45)
        accounts.set_campaign_eligibility("tw_111", ["camp-tw"])
        accounts.set_paused("tw_111", True)
        accounts.set_approved("tw_111", True)
    rr, loc, st2 = tw_start()
    anon.get("/oauth/twitch/callback", params={"code": "tw-code-1", "state": st2})
    with ctx.as_user(owner.id):
        raw_tw = next(a for a in accounts._all() if a["id"] == "tw_111")
    safe_tw = next(a for a in owner_cl.get("/api/accounts").json() if a["id"] == "tw_111")
    check("reconnecting Twitch keeps settings and does not add another slot",
          (raw_tw.get("access_token") == "tw-access-1",
           safe_tw["limits"]["daily_cap"], safe_tw["campaign_eligibility"]["allowlist"], safe_tw["paused"],
           safe_tw["approved_for_live"],
           next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == tw_link["id"])["connections"]),
          (True, 3, ["camp-tw"], True, True, 1))
    with ctx.as_user(owner.id):
        accounts.set_paused("tw_111", False)

    # invalid state, reused state, and a different channel through a capped link
    count_before = len(owner_cl.get("/api/accounts").json())
    bad = anon.get("/oauth/twitch/callback", params={"code": "tw-code-2", "state": "x" * 43})
    check("Twitch callback refuses an unknown state",
          (bad.status_code, "connect_error" in bad.headers.get("location", ""),
           len(owner_cl.get("/api/accounts").json())), (303, True, count_before))
    reused = anon.get("/oauth/twitch/callback", params={"code": "tw-code-2", "state": st2})
    check("Twitch callback refuses a reused state and saves nothing",
          (reused.status_code, "connect_error" in reused.headers.get("location", ""),
           len(owner_cl.get("/api/accounts").json())), (303, True, count_before))

    rcap = owner_cl.post("/api/connect-links", json={"label": "Twitch one", "platforms": ["twitch"],
                                                      "max_connections": 1}, headers=ORIGIN)
    cap_path = "/connect/" + rcap.json()["url"].split("/connect/", 1)[1]
    rs = anon.get(cap_path + "/start/twitch")
    st_cap = parse_qs(urlparse(rs.headers["location"]).query)["state"][0]
    anon.get("/oauth/twitch/callback", params={"code": "tw-code-2", "state": st_cap})
    saved2 = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
    check("a second Twitch channel becomes its own connection",
          (saved2.get("tw_222", {}).get("name"), saved2.get("tw_222", {}).get("platform")), ("Channel Two", "twitch"))
    cap_id = rcap.json()["link"]["id"]
    full = anon.get(cap_path + "/start/twitch")
    check("a full Twitch link refuses another connection with a clear limit error",
          (full.status_code, "limit" in urlparse(full.headers.get("location", "")).query.lower()), (303, True))

    # expired and revoked links
    rexp = owner_cl.post("/api/connect-links", json={"label": "Twitch short", "platforms": ["twitch"],
                                                      "expires_hours": 1, "max_connections": 5}, headers=ORIGIN)
    exp_id = rexp.json()["link"]["id"]
    exp_path = "/connect/" + rexp.json()["url"].split("/connect/", 1)[1]
    link_file = Path(DATA, "connect_links.json")
    data_links = json.loads(link_file.read_text(encoding="utf-8"))
    for row in data_links.get("links", []):
        if row.get("id") == exp_id:
            row["expires_at"] = time.time() - 10
    link_file.write_text(json.dumps(data_links), encoding="utf-8")
    rx = anon.get(exp_path + "/start/twitch")
    check("an expired Twitch link refuses to start OAuth",
          (rx.status_code, "expired" in urlparse(rx.headers.get("location", "")).query.lower()), (303, True))
    rrev = owner_cl.post("/api/connect-links", json={"label": "Twitch revoked", "platforms": ["twitch"],
                                                      "max_connections": 5}, headers=ORIGIN)
    rev_path = "/connect/" + rrev.json()["url"].split("/connect/", 1)[1]
    rrs = anon.get(rev_path + "/start/twitch")
    st_rev = parse_qs(urlparse(rrs.headers["location"]).query)["state"][0]
    owner_cl.delete(f"/api/connect-links/{rrev.json()['link']['id']}", headers=ORIGIN)
    before_rev = len(owner_cl.get("/api/accounts").json())
    cb_rev = anon.get("/oauth/twitch/callback", params={"code": "tw-code-3", "state": st_rev})
    check("a revoked Twitch link refuses the callback and saves no account",
          (cb_rev.status_code, "connect_error" in cb_rev.headers.get("location", ""),
           len(owner_cl.get("/api/accounts").json())), (303, True, before_rev))

# direct (non-link) Twitch connect, session/owner isolation and adapter wiring
other, _ = auth._create("prod-other@example.com", "Prod Other", password_hash="x")
with db.engine.begin() as c:
    c.execute(db.users.update().where(db.users.c.id == other.id).values(is_admin=False))
other_cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
other_cl.cookies.set(auth.COOKIE, auth.start_session(other.id))
with env(PEAKCUT_TWITCH_CLIENT_ID="tw-client-123", PEAKCUT_TWITCH_CLIENT_SECRET="tw-secret-value"):
    st_direct = owner_cl.get("/oauth/twitch/start")
    dst = parse_qs(urlparse(st_direct.headers["location"]).query).get("state", [""])[0]
    check("direct Twitch connect starts on Twitch's OAuth page",
          (st_direct.status_code, "id.twitch.tv" in st_direct.headers.get("location", ""), bool(dst)), (303, True, True))
    stolen = other_cl.get("/oauth/twitch/callback", params={"code": "tw-code-3", "state": dst})
    check("another signed-in user cannot complete the owner's Twitch OAuth state",
          (stolen.status_code, "connect_error" in stolen.headers.get("location", ""),
           "tw_333" not in {a["id"] for a in other_cl.get("/api/accounts").json()}), (303, True, True))
    # the attempted cross-user callback burns that single-use state, so the owner starts a fresh sign-in
    st_owner = owner_cl.get("/oauth/twitch/start")
    dst2 = parse_qs(urlparse(st_owner.headers["location"]).query).get("state", [""])[0]
    back_direct = owner_cl.get("/oauth/twitch/callback", params={"code": "tw-code-3", "state": dst2})
    oid = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
    check("the owner's direct Twitch callback saves a third channel",
          (back_direct.status_code, "connected=twitch" in back_direct.headers.get("location", ""),
           oid.get("tw_333", {}).get("name")), (303, True, "Channel Three"))
    check("accounts stay inside the owner's workspace",
          ("tw_111" in oid, any(a["id"] == "tw_111" for a in other_cl.get("/api/accounts").json())), (True, False))

    # adapter refresh persists new tokens; Twitch never accepts uploads
    with ctx.as_user(owner.id):
        tw_acc = next(a for a in accounts._all() if a["id"] == "tw_111")
        tw_acc["expires"] = time.time() - 60
        accounts._put(tw_acc)
        tw_acc = next(a for a in accounts._all() if a["id"] == "tw_111")
        refreshed = adapters.adapter_for("twitch").refresh_credential(tw_acc)
        raw_after = next(a for a in accounts._all() if a["id"] == "tw_111")
    check("Twitch refresh persists the rotated token through the saved account",
          (refreshed.get("access_token") == "tw-access-refreshed", raw_after.get("access_token") == "tw-access-refreshed",
           raw_after.get("connection_status")), (True, True, "connected"))
    tw_job, tw_clip = make_clip("twitchonly")
    with ctx.as_user(owner.id):
        accounts.set_approved("tw_222", True)
    tw_plan = make_plan(tw_job, tw_clip, "tw_222")
    check("Twitch accounts are skipped for publishing with UNSUPPORTED_PLATFORM",
          (tw_plan["state"], tw_plan["skipped"][0]["reason_code"] if tw_plan["skipped"] else ""),
          ("blocked", "UNSUPPORTED_PLATFORM"))
    with ctx.as_user(owner.id):
        disc = accounts.disconnect("tw_111", revoke=True)
        check("disconnecting Twitch revokes and removes only that account",
              (disc.get("provider_revoked"), "tw_111" not in {a["id"] for a in accounts._all()},
               "tw_222" in {a["id"] for a in accounts._all()}), (True, True, True))

# ---- 9b. beta review fixes: per-user stop, resume timing, plan target fields, duplicates, Twitch filter and scope
# per-user emergency stop: two owners do not stop or resume each other
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    posting.stop_all(user=owner.id)
check("the emergency stop is separate for each owner",
      (posting.stop_status(owner.id)["stopped"], posting.stop_status(other.id)["stopped"]), (True, False))
with ctx.as_user(other.id):
    posting.stop_all(user=other.id)
    posting.resume_all(user=other.id)
check("one owner resuming does not clear another owner's stop",
      (posting.stop_status(owner.id)["stopped"], posting.stop_status(other.id)["stopped"]), (True, False))
with ctx.as_user(owner.id):
    posting.resume_all(user=owner.id)
check("each owner can turn their own stop off", (posting.stop_status(owner.id)["stopped"],
                                                 posting.stop_status(other.id)["stopped"]), (False, False))
r_ostop = other_cl.post("/api/publishing/stop", json={}, headers=ORIGIN)
check("the stop route only stops the signed-in owner",
      (r_ostop.status_code, posting.stop_status(other.id)["stopped"], posting.stop_status(owner.id)["stopped"]),
      (200, True, False))
with ctx.as_user(other.id):
    posting.resume_all(user=other.id)

# resume keeps a future planned time instead of sending the post at once
resume_job, resume_clip = make_clip("resumefuture")
resume_at = time.time() + 7200
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    resume_post = posting.enqueue(resume_job, resume_clip, ["yt_a"], at=resume_at, visibility="private")[0]
approve_clip(resume_job, resume_clip, "yt_a")
with ctx.as_user(owner.id):
    posting.stop_all(user=owner.id)
    held_status = next(p for p in posting._posts if p["id"] == resume_post["id"])["status"]
    posting.resume_all(user=owner.id)
    freed_resume = next(p for p in posting._posts if p["id"] == resume_post["id"])
check("resume keeps a held post's future planned time",
      (held_status, freed_resume["status"], abs(freed_resume["due_at"] - resume_at) < 1),
      ("held", "scheduled", True))
with ctx.as_user(owner.id):
    posting.cancel(resume_post["id"])

# skipped plan targets keep their planned time and visibility for a later check
skip_job, skip_clip = make_clip("skipmeta")
skip_at = time.time() + 3600
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    skip_plan = publish_plans.create_plan(skip_job["id"], skip_clip["id"],
                                          [{"account_id": "yt_paused", "scheduled_at": skip_at,
                                            "visibility": "unlisted"}])
skip_row = skip_plan["skipped"][0] if skip_plan["skipped"] else {}
check("a skipped plan target keeps its planned time and visibility",
      (skip_row.get("reason_code"), skip_row.get("scheduled_at"), skip_row.get("visibility")),
      ("ACCOUNT_PAUSED", skip_at, "unlisted"))
with ctx.as_user(owner.id):
    accounts.set_paused("yt_paused", False)
    accounts.set_approved("yt_paused", True)
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    checked_skip = publish_plans.validate_plan(skip_plan["id"])
skip_target = next((t for t in checked_skip["targets"] if t["account_id"] == "yt_paused"), {})
check("a skipped target that becomes eligible keeps its planned time and visibility",
      (checked_skip["state"], skip_target.get("scheduled_at"), skip_target.get("visibility")),
      ("ready", skip_at, "unlisted"))
with ctx.as_user(owner.id):
    accounts.set_paused("yt_paused", True)
    accounts.set_approved("yt_paused", False)

# unknown upload outcome blocks a new queue entry and a new plan target
unk_job, unk_clip = make_clip("unknowndup")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    unk_post = posting.enqueue(unk_job, unk_clip, ["tt_b"], visibility="private")[0]
with ctx.as_user(owner.id):
    for p in posting._posts:
        if p["id"] == unk_post["id"]:
            p.update(status="failed", error_code="NETWORK_ERROR", error="timeout before result", unknown_outcome=True)
    posting._save()
    again = posting.enqueue(unk_job, unk_clip, ["tt_b"])
check("a new queue entry is refused for a clip with an unknown upload outcome", again, [])
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="approved_accounts_only", PEAKCUT_TEST_MODE="1"):
    unk_plan = publish_plans.create_plan(unk_job["id"], unk_clip["id"], ["tt_b"], visibility="private")
check("a new plan target is skipped for a clip with an unknown upload outcome",
      (unk_plan["state"], unk_plan["skipped"][0]["reason_code"] if unk_plan["skipped"] else ""),
      ("blocked", "DUPLICATE"))

# Twitch cannot upload: it is not queued and not shown in schedule account choices
twf_job, twf_clip = make_clip("twitchfilter")
with ctx.as_user(owner.id), env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1"):
    twf_made = posting.enqueue(twf_job, twf_clip, ["tw_222"], visibility="private")
    sched = posting.schedule(time.time() - 60, time.time() + 86400)
sched_ids = {a["id"] for a in sched["accounts"]}
check("a Twitch account is not queued for video posting", twf_made, [])
check("schedule account choices leave out platforms that cannot upload",
      ("tw_222" not in sched_ids, "yt_a" in sched_ids), (True, True))

# Twitch token scope returned as a JSON list is stored as clean scope names
with env(PEAKCUT_TWITCH_CLIENT_ID="tw-client-123", PEAKCUT_TWITCH_CLIENT_SECRET="tw-secret"), ctx.as_user(owner.id):
    list_acc = accounts._twitch_finish("tw-code-list")
    list_grant = adapters.twitch_exchange("tw-code-list")
    list_chan = adapters.twitch_channel("tw-access-list")
check("a Twitch list scope is saved as clean scope names",
      (list_acc.get("scope"), list_acc.get("scopes")), ("user:read:email", ["user:read:email"]))
check("the Twitch adapter normalizes a list scope response",
      (list_grant.get("scope"), list_grant.get("scopes")), ("user:read:email", ["user:read:email"]))
check("the Twitch channel identity includes the login name", list_chan.get("login"), "chan4")
with ctx.as_user(owner.id):
    accounts.disconnect("tw_444", revoke=True)

# ---- 10. opt-in provider smoke tool gates and output
smoke_job, smoke_clip = make_clip("smokeclip")
smoke_clip_path = str(Path(smoke_job["dir"]) / "clips" / str(smoke_clip["file"]))
with env(ENABLE_LIVE_PROVIDER_SMOKE_TESTS=None):
    check("provider smoke tool is off unless explicitly enabled",
          raises(lambda: provider_smoke.run_upload(owner.id, "youtube", "yt_a", smoke_clip_path, "t"),
                 provider_smoke.SmokeRefused, "off") != "no error", True)
with env(ENABLE_LIVE_PROVIDER_SMOKE_TESTS="true", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="0"):
    check("provider smoke tool refuses blocked publish mode",
          raises(lambda: provider_smoke.run_upload(owner.id, "youtube", "yt_a", smoke_clip_path, "t"),
                 provider_smoke.SmokeRefused, "blocked") != "no error", True)
with env(ENABLE_LIVE_PROVIDER_SMOKE_TESTS="true", PEAKCUT_PUBLISH_MODE="private_only", PEAKCUT_TEST_MODE="1"):
    check("provider smoke tool refuses while test mode is on",
          raises(lambda: provider_smoke.run_upload(owner.id, "youtube", "yt_a", smoke_clip_path, "t"),
                 provider_smoke.SmokeRefused, "TEST_MODE") != "no error", True)
with env(ENABLE_LIVE_PROVIDER_SMOKE_TESTS="true", PEAKCUT_PUBLISH_MODE="private_only", PEAKCUT_TEST_MODE="0"):
    check("provider smoke tool refuses any visibility other than private",
          raises(lambda: provider_smoke.run_upload(owner.id, "youtube", "yt_a", smoke_clip_path, "t", visibility="public"),
                 provider_smoke.SmokeRefused, "private") != "no error", True)
    preview = provider_smoke.run_upload(owner.id, "youtube", "yt_a", smoke_clip_path, "Smoke title")
    blob_smoke = json.dumps(preview)
    check("provider smoke preview states platform, account, visibility and content without executing",
          (preview["platform"], preview["account_id"], preview["visibility"], preview["content"]["exists"],
           preview["content"]["title"], preview["will_execute"], "tok-" not in blob_smoke,
           "yt_a" in preview["account_id"]), ("youtube", "yt_a", "private", True, "Smoke title", False, True, True))
    tw_preview = provider_smoke.run_twitch_identity(owner.id, "tw_222")
    check("Twitch smoke identity preview is read-only with no upload",
          (tw_preview["platform"], tw_preview["will_execute"], "upload_media" not in json.dumps(tw_preview)),
          ("twitch", False, True))
    tw_live = provider_smoke.run_twitch_identity(owner.id, "tw_222", execute=True)
    check("Twitch smoke identity check reads the saved channel without uploading",
          (tw_live["result"]["channel_id"], tw_live["result"]["identity_matches_saved"]), ("222", True))
    check("Twitch provider smoke still refuses uploads",
          raises(lambda: provider_smoke.run_upload(owner.id, "twitch", "tw_222", smoke_clip_path, "t"),
                 provider_smoke.SmokeRefused, "does not accept") != "no error", True)

# ---- 11. secret redaction helper and logs/API scan
sample = ("Bearer abcDEF123 token=supersecret fernet:v1:kid:body123 pk_abcdefghijklmnopqrstuv "
          "ya29.abcdef123 EAAabcdefghijklmno x-agent-token: agentsecret")
red = __import__("studio.errors", fromlist=["redact_secrets"]).redact_secrets(sample)
check("redaction removes bearer, key/value, Fernet, agent, Google and Meta token shapes",
      [x for x in ("abcDEF123", "supersecret", "fernet:v1", "pk_abcdefghijklmnopqrstuv", "ya29.abcdef123",
                   "EAAabcdefghijklmno", "agentsecret") if x in red], [])
ops_path = Path(DATA, "logs", "ops.jsonl")
ops_text = ops_path.read_text(encoding="utf-8") if ops_path.exists() else ""
check("the operational log holds no Twitch tokens, client secret or raw link token",
      (any(x in ops_text for x in ("tw-access-", "tw-refresh-", "tw-secret-value", tw_token)),
       "connect_link" in ops_text or "account_live_approval_changed" in ops_text), (False, True))

adapters.httpx.post, adapters.httpx.get = _http_post, _http_get
print("ALL PASSED" if not fails else f"{len(fails)} failed")
db.engine.dispose()
shutil.rmtree(DATA, ignore_errors=True)
sys.exit(1 if fails else 0)
