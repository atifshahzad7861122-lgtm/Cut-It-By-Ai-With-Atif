"""Multi-account OAuth, campaign-aware branding, bounded posting and reporting.

Every provider response is a local stand-in. No real account, OAuth grant, profile, post, Drive write or
paid API is contacted. This suite covers:
- multiple Google identities, choosing several YouTube channels, pending confirmation before saving
- adding a new account without overwriting old ones, cancelling OAuth, insufficient scopes
- per-account token refresh and reconnect status, disconnect/revoke one account only
- per-account campaign eligibility, daily caps/minimum gaps, cross-account duplicate blocking
- brand-kit association, stale kit/rule approval, manual profile fallback
- credential redaction in API, pending storage, reports and UI
"""
import html
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATA = tempfile.mkdtemp(prefix="pc-multi-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="1", PEAKCUT_PUBLIC_URL="https://clips.example.com",
                  PEAKCUT_VERIFY_EMAIL="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_DRIVE_SYNC="0", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_AGENT_ACCESS="0",
                  GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="",
                  PEAKCUT_IG_APP_ID="", PEAKCUT_IG_APP_SECRET="",
                  PEAKCUT_TIKTOK_CLIENT_KEY="", PEAKCUT_TIKTOK_CLIENT_SECRET="",
                  PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
from studio import (accounts, approvals, auth, autonomy, brand_kits, campaign_rules, creators, ctx, db,  # noqa: E402
                    jobs, posting, server, templates, xlsx)

db.init()
BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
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


user, _ = auth._create("owner@example.com", "Owner", password_hash="x")
cl.cookies.set(auth.COOKIE, auth.start_session(user.id))
with ctx.as_user(user.id):
    accounts.save_app("youtube", "g-client-123.apps", "google-secret-value")


# ---- local stand-ins for Google OAuth and the YouTube Data API
class R:
    def __init__(self, code, data=None, text=None):
        self.status_code, self._d = code, data
        self.text = text if text is not None else json.dumps(data or {})

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


calls = []
CODES = {"codeA": ("yt-A", "ref-A", accounts.YT_SCOPES),
         "codeB": ("yt-B", "ref-B", accounts.YT_SCOPES),
         "code_bad": ("yt-bad", "ref-bad", "https://www.googleapis.com/auth/youtube.upload")}
CHANNELS = {
    "Bearer yt-A": [{"id": "UC_A1", "snippet": {"title": "Alpha One", "customUrl": "@alphaone"}},
                    {"id": "UC_A2", "snippet": {"title": "Alpha Two", "customUrl": "@alphatwo"}}],
    "Bearer yt-B": [{"id": "UC_B1", "snippet": {"title": "Beta One", "customUrl": "@betaone"}}],
}


def gpost(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    calls.append(("POST", url, data or json or {}, headers or {}))
    if url == "https://oauth2.googleapis.com/token":
        if data.get("grant_type") == "refresh_token":
            rt = data.get("refresh_token")
            if rt == "ref-A":
                return R(200, {"access_token": "yt-A-refreshed", "expires_in": 3600, "scope": accounts.YT_SCOPES})
            if rt == "ref-B":
                return R(400, {"error": "invalid_grant",
                               "error_description": "Token revoked: refresh_token=super-secret-value"})
            return R(400, {"error": "invalid_grant"})
        access, refresh, scope = CODES.get(data.get("code"), ("", "", ""))
        if not access:
            return R(400, {"error": "invalid_grant"})
        return R(200, {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "scope": scope})
    if url == "https://oauth2.googleapis.com/revoke":
        return R(200, {})
    return R(404, {})


def gget(url, params=None, headers=None, timeout=None):
    calls.append(("GET", url, params or {}, headers or {}))
    if url.endswith("/youtube/v3/channels"):
        return R(200, {"items": CHANNELS.get(headers.get("Authorization", ""), [])})
    return R(404, {})


def gput(url, content=None, headers=None, timeout=None):
    return R(200, {})


accounts.httpx.post, accounts.httpx.get, accounts.httpx.put = gpost, gget, gput


def start_and_callback(code="codeA", query=""):
    loc = urlparse(cl.get("/oauth/youtube/start" + query).headers["location"])
    state = parse_qs(loc.query)["state"][0]
    back = cl.get("/oauth/youtube/callback", params={"code": code, "state": state})
    return loc, back


def pending_id(back):
    return parse_qs(urlparse(back.headers["location"]).query).get("connect_review", [""])[0]


# ---- 1. Google OAuth uses select_account, pending confirmation, multiple channels
loc = urlparse(cl.get("/oauth/youtube/start").headers["location"])
q = parse_qs(loc.query)
check("Google OAuth asks the account chooser with prompt=select_account",
      (loc.netloc, "select_account" in q.get("prompt", [""])[0]), ("accounts.google.com", True))
loc2 = urlparse(cl.get("/oauth/youtube/start?login_hint=someone@example.com").headers["location"])
check("optional login_hint is passed only as a hint and does not replace select_account",
      (parse_qs(loc2.query).get("login_hint"), "select_account" in parse_qs(loc2.query)["prompt"][0]),
      (["someone@example.com"], True))
loc, back = start_and_callback("codeA")
pid = pending_id(back)
check("YouTube callback opens a confirmation screen and saves nothing yet",
      (back.status_code, bool(pid), cl.get("/api/accounts").json()), (303, True, []))
pend = cl.get(f"/api/accounts/connect/{pid}").json()
check("confirmation lists both channels with names and stable IDs",
      (pend["platform"], pend["requires_choice"], [c["name"] for c in pend["candidates"]],
       [c["provider_account_id"] for c in pend["candidates"]],
       pend["candidates"][0]["handle"]),
      ("youtube", True, ["Alpha One", "Alpha Two"], ["UC_A1", "UC_A2"], "@alphaone"))
check("confirmation shows 'Use another account' guidance",
      any("Use another account" in s for s in pend.get("use_another_account_steps", [])), True)
check("pending API and encrypted pending file never expose tokens or secrets",
      any(x in json.dumps(pend) for x in ("ref-A", "yt-A", "google-secret-value", "refresh_token")), False)
raw_pending = (Path(DATA) / "users" / user.id / "accounts" / "pending.json").read_text(encoding="utf-8")
check("pending grant is encrypted at rest (no plaintext tokens)",
      ("ref-A" in raw_pending, "yt-A" in raw_pending, "fernet:" in raw_pending), (False, False, True))
bad_confirm = cl.post("/api/accounts/connect/confirm", json={"pending_id": pid, "account_ids": ["yt_UC_B1"]},
                      headers=ORIGIN)
check("confirming a channel that was not in the sign-in is refused", bad_confirm.status_code, 400)
r = cl.post("/api/accounts/connect/confirm", json={"pending_id": pid, "account_ids": ["yt_UC_A1", "yt_UC_A2"]},
            headers=ORIGIN)
saved = {a["id"]: a for a in cl.get("/api/accounts").json()}
check("selecting two YouTube channels saves two connections linked to the same grant",
      (r.status_code, sorted(saved), saved["yt_UC_A1"]["provider"], saved["yt_UC_A1"]["provider_account_id"],
       saved["yt_UC_A2"]["provider_account_id"], saved["yt_UC_A1"]["handle"]),
      (200, ["yt_UC_A1", "yt_UC_A2"], "google", "UC_A1", "UC_A2", "@alphaone"))
check("account registry lists scopes, OAuth status, last validation and limits",
      (saved["yt_UC_A1"]["connection_status"], sorted(saved["yt_UC_A1"]["scopes"]),
       bool(saved["yt_UC_A1"]["last_validated"]), saved["yt_UC_A1"]["limits"]),
      ("connected", sorted(accounts.YT_SCOPES.split()), True, {"daily_cap": None, "min_gap_min": None}))
with ctx.as_user(user.id):
    raw = accounts.get("yt_UC_A1")
    raw2 = accounts.get("yt_UC_A2")
check("both channels keep the same underlying Google refresh grant",
      (raw["refresh_token"], raw2["refresh_token"]), ("ref-A", "ref-A"))

# ---- 2. adding a new Google identity does not overwrite existing accounts; cancel/fail preserve all
loc_b, back_b = start_and_callback("codeB")
r = cl.post("/api/accounts/connect/confirm",
            json={"pending_id": pending_id(back_b), "account_ids": ["yt_UC_B1"]}, headers=ORIGIN)
saved = {a["id"]: a for a in cl.get("/api/accounts").json()}
check("connecting a second Google identity adds a new account and preserves the old ones",
      (r.status_code, sorted(saved), saved["yt_UC_B1"]["provider_account_id"], len(saved)),
      (200, ["yt_UC_A1", "yt_UC_A2", "yt_UC_B1"], "UC_B1", 3))
with ctx.as_user(user.id):
    check("old accounts keep their tokens, new account has its own grant",
          (accounts.get("yt_UC_A1")["refresh_token"], accounts.get("yt_UC_A2")["refresh_token"],
           accounts.get("yt_UC_B1")["refresh_token"]), ("ref-A", "ref-A", "ref-B"))
count_before = len(cl.get("/api/accounts").json())
r_cancel = cl.get("/oauth/youtube/callback", params={"error": "access_denied"})
check("cancelled OAuth shows a clear error and preserves existing accounts",
      (r_cancel.status_code, "connect_error" in r_cancel.headers["location"], "cancelled" in r_cancel.headers["location"],
       len(cl.get("/api/accounts").json())), (303, True, True, count_before))
_, back_bad = start_and_callback("code_bad")
check("insufficient OAuth scopes are refused before saving and preserve existing accounts",
      (back_bad.status_code, "connect_error" in back_bad.headers["location"],
       "permission" in back_bad.headers["location"].lower(), len(cl.get("/api/accounts").json())),
      (303, True, True, count_before))
loc_c, back_c = start_and_callback("codeB")
pid_c = pending_id(back_c)
r_pcancel = cl.post("/api/accounts/connect/cancel", json={"pending_id": pid_c}, headers=ORIGIN)
check("cancelling the confirmation screen removes nothing and keeps existing accounts",
      (r_pcancel.status_code, r_pcancel.json().get("existing_accounts_preserved"),
       len(cl.get("/api/accounts").json())), (200, True, count_before))

# ---- 3. account-specific token refresh and reconnect status; disconnect/revoke one only
with ctx.as_user(user.id):
    accounts._put({"id": "yt_refresh_ok", "platform": "youtube", "provider": "google", "provider_account_id": "R1",
                   "name": "Refresh OK", "added": time.time(), "refresh_token": "ref-A", "access_token": "old-ok",
                   "scope": accounts.YT_SCOPES, "expires": 0})
    accounts._put({"id": "yt_refresh_bad", "platform": "youtube", "provider": "google", "provider_account_id": "R2",
                   "name": "Refresh Bad", "added": time.time(), "refresh_token": "ref-B", "access_token": "old-bad",
                   "scope": accounts.YT_SCOPES, "expires": 0})
    got_ok = accounts._yt_token(accounts.get("yt_refresh_ok"))
    err_bad = raises(lambda: accounts._yt_token(accounts.get("yt_refresh_bad")), RuntimeError, "Refreshing")
    ok_acc, bad_acc = accounts.get("yt_refresh_ok"), accounts.get("yt_refresh_bad")
    other_acc = accounts.get("yt_UC_B1")
    listed = {a["id"]: a for a in accounts.list_accounts()}
check("refreshing one connection updates only that token",
      (got_ok, ok_acc["access_token"], other_acc["access_token"]),
      ("yt-A-refreshed", "yt-A-refreshed", "yt-B"))
check("refresh failure marks only that connection needs_reconnect with a redacted error",
      (bool(err_bad) and "Refreshing" in err_bad, bad_acc["needs_reconnect"], ok_acc.get("needs_reconnect", False),
       listed["yt_refresh_bad"]["connection_status"], listed["yt_refresh_ok"]["connection_status"],
       "super-secret-value" in listed["yt_refresh_bad"]["last_error"],
       "[redacted]" in listed["yt_refresh_bad"]["last_error"]),
      (True, True, False, "needs_reconnect", "connected", False, True))
with ctx.as_user(user.id):
    accounts._put({"id": "yt_shared_keep", "platform": "youtube", "provider": "google", "provider_account_id": "SK",
                   "name": "Shared Keep", "added": time.time(), "refresh_token": "ref-unshared", "access_token": "keep",
                   "scope": accounts.YT_SCOPES, "expires": time.time() + 3600})
calls.clear()
with ctx.as_user(user.id):
    d1 = accounts.disconnect("yt_UC_A1", revoke=True)
    ids_after_1 = {a["id"] for a in accounts.list_accounts()}
check("disconnecting a channel that shares a Google grant keeps the other channels and sends no token revocation",
      (d1["shared_grant_preserved"], any(c[1].endswith("/revoke") for c in calls),
       "yt_UC_A1" in ids_after_1, {"yt_UC_A2", "yt_shared_keep"} <= ids_after_1),
      (True, False, False, True))
calls.clear()
with ctx.as_user(user.id):
    d2 = accounts.disconnect("yt_shared_keep", revoke=True)
    ids_after_2 = {a["id"] for a in accounts.list_accounts()}
check("disconnecting an unshared account revokes its own grant and keeps every other account",
      (d2["shared_grant_preserved"], d2["provider_revoked"], any(c[1].endswith("/revoke") for c in calls),
       "yt_shared_keep" in ids_after_2, {"yt_UC_A2", "yt_UC_B1", "yt_refresh_ok"} <= ids_after_2),
      (False, True, True, False, True))

# ---- 4. per-account campaign eligibility, caps, gaps and duplicate posts
CAMP = "camp:allowed"
with ctx.as_user(user.id):
    for aid, plat in (("acc_sched_a", "youtube"), ("acc_sched_b", "youtube"), ("acc_sched_c", "youtube"),
                      ("acc_dup_d", "youtube"), ("acc_dup_e", "youtube")):
        accounts._put({"id": aid, "platform": plat, "provider": "google", "provider_account_id": aid,
                       "name": aid, "added": time.time(), "access_token": "fake-" + aid,
                       "refresh_token": "fake-ref-" + aid, "expires": time.time() + 3600})
    accounts.set_limits("acc_sched_a", daily_cap=1, min_gap_min=60)
    accounts.set_campaign_eligibility("acc_sched_b", ["camp:not-this-one"])
    accounts.set_campaign_eligibility("acc_sched_c", [CAMP])
    job = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {"campaign": CAMP}, enqueue=False)
    jdir = Path(job["dir"])
    (jdir / "clips").mkdir(parents=True, exist_ok=True)
    clips = []
    for i in range(3):
        (jdir / "clips" / f"c{i}.mp4").write_bytes(b"fake")
        clips.append({"id": f"c{i}", "status": "done", "file": f"c{i}.mp4", "cover": f"c{i}.jpg",
                      "title": f"Clip {i}", "start": 0, "end": 20, "score": 90, "made_at": time.time()})
    job["clips"], job["status"], job["campaign"] = clips, "done", CAMP
    jobs.save(job)
check("account limits validate ranges",
      "between 1 and 20" in raises(lambda: accounts.set_limits("acc_sched_a", daily_cap=0), ValueError, "between"), True)
with ctx.as_user(user.id):
    elig_now = (accounts.eligible_for_campaign("acc_sched_a", CAMP), accounts.eligible_for_campaign("acc_sched_b", CAMP),
                accounts.eligible_for_campaign("acc_sched_c", CAMP))
check("account campaign eligibility is enforced per account", elig_now, (True, False, True))
with ctx.as_user(user.id):
    made = posting.enqueue(job, clips[0], ["acc_sched_a", "acc_sched_b", "acc_sched_c"])
check("schedule chooses only eligible accounts for the campaign",
      sorted(p["account"] for p in made), ["acc_sched_a", "acc_sched_c"])
a_posts = [p for p in made if p["account"] == "acc_sched_a"]
with ctx.as_user(user.id):
    made2 = posting.enqueue(job, clips[1], ["acc_sched_a"])
check("per-account daily cap pushes the next post to a different day",
      (len(made2), posting._day(made2[0]["due_at"]) != posting._day(a_posts[0]["due_at"])), (1, True))
with ctx.as_user(user.id):
    cap_why = posting._account_cap_block(made2[0], accounts.get("acc_sched_a"))
check("pre-upload cap check blocks a second post on the same day for that account", "daily cap" in cap_why.lower(), True)
with ctx.as_user(user.id):
    eff_limits = posting._effective_limits("acc_sched_a", 0, 5)
check("minimum gap is applied from the account's own limits", eff_limits, (60, 1))

# duplicate across accounts: fresh multi-account queue is allowed, but after one is posted the other is blocked
with ctx.as_user(user.id):
    job2 = jobs.create({"type": "file", "path": "", "name": "dup.mp4"}, {}, enqueue=False)
    jd2 = Path(job2["dir"])
    (jd2 / "clips").mkdir(parents=True, exist_ok=True)
    (jd2 / "clips" / "d0.mp4").write_bytes(b"fake")
    clip2 = {"id": "d0", "status": "done", "file": "d0.mp4", "cover": "d0.jpg", "title": "Dup clip",
             "start": 0, "end": 20, "score": 90, "made_at": time.time()}
    job2["clips"], job2["status"] = [clip2], "done"
    jobs.save(job2)
    made_dup = posting.enqueue(job2, clip2, ["acc_dup_d", "acc_dup_e"], now=True)
    check("fresh queue to two accounts is allowed before anything is posted", len(made_dup), 2)
    e_post = next(p for p in made_dup if p["account"] == "acc_dup_e")
    e_post.update(status="posted", posted_at=time.time())
    posting._save()
    late = posting.enqueue(job2, clip2, ["acc_dup_d"])
    check("the same clip is not queued again after another account posted it", late, [])
    approvals.auto_approve(job2["id"], "d0", accounts="acc_dup_d", note="duplicate test", user=user.id)
    d_post = next(p for p in posting._mine() if p["job"] == job2["id"] and p["account"] == "acc_dup_d")
    posting._post(d_post)
    check("pre-upload duplicate check blocks with a clear reason and no upload",
          (d_post["status"], d_post.get("error_code"), "duplicate" in (d_post.get("error") or "").lower(),
           "acc_dup_e" in (d_post.get("error") or "")), ("failed", "DUPLICATE_BLOCKED", True, True))

# ---- 5. brand kits: association, approved handoff, stale kit/rule approval, manual profile fallback
RULES = {"duration": "20-45", "aspect_ratio": "9:16", "captions": True, "watermark": {"text": "@BigCamp"},
         "hashtags": ["BigCamp", "ad"], "cta": "Follow for more", "mentions": ["BigCamp"], "disclosure": "#ad",
         "prohibited": ["scam"], "rights": "allowed", "platforms": ["YouTube"]}
REQUIRED = {"duration": True, "aspect_ratio": True, "captions": True, "watermark": True, "hashtags": True}
with ctx.as_user(user.id):
    camp, _ = creators.lib_add({"name": "Brand campaign", "brief": "Use #BigCamp and say the name."})
    kit_key = camp["key"]
    creators.lib_edit(kit_key, {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3}, "hashtags": ["BigCamp"],
                               "ready": True})
    campaign_rules.save(kit_key, {"fields": RULES, "required": REQUIRED})
    kit = brand_kits.create(kit_key, account_id="yt_UC_A2", owner_input={"display_name": "Alpha Brand",
                                                                         "bio": "Alpha bio"})
    acc_after_kit = accounts.get("yt_UC_A2")
check("brand kit is associated with the selected account and campaign",
      (kit["account"]["id"], kit["campaign"]["key"], len(acc_after_kit.get("brand_kits") or []),
       acc_after_kit["brand_kits"][0]["id"], acc_after_kit["brand_kits"][0]["status"]),
      ("yt_UC_A2", kit_key, 1, kit["id"], "needs_review"))
with ctx.as_user(user.id):
    approved_kit = brand_kits.approve(kit["id"], note="looks right")
    applied_kit = brand_kits.apply(kit["id"], note="use in clipper")
    kit_job = jobs.create({"type": "file", "path": "", "name": "brand.mp4"}, {"campaign": kit_key}, enqueue=False)
    bk_opts = (kit_job.get("options") or {}).get("brand_kit") or {}
    bjd = Path(kit_job["dir"])
    (bjd / "clips").mkdir(parents=True, exist_ok=True)
    (bjd / "clips" / "b0.mp4").write_bytes(b"fake")
    bclip = {"id": "b0", "status": "done", "file": "b0.mp4", "cover": "b0.jpg", "title": "Brand clip #BigCamp #ad",
             "description": "Follow for more @BigCamp #ad #BigCamp", "hashtags": ["BigCamp", "ad"], "hook": "WAIT",
             "start": 0, "end": 30, "score": 95, "made_at": time.time(), "brand_kit": dict(bk_opts),
             "watermark": True, "watermark_text": "@BigCamp", "captions": True}
    kit_job["clips"], kit_job["status"] = [bclip], "done"
    jobs.save(kit_job)
    a_kit = approvals.auto_approve(kit_job["id"], "b0", accounts="yt_UC_A2", note="kit approval", user=user.id)
    ok_before, why_before = approvals.can_publish(kit_job["id"], "b0", user=user.id, account="yt_UC_A2")
check("approved kit drives the built-in clipper and ends at manual_setup_required, never applied by API",
      (approved_kit["status"], applied_kit["status"], applied_kit["applied"]["profile"]["applied_by_api"],
       bool(applied_kit["clip_settings"].get("template")), bk_opts.get("id"), bk_opts.get("hash") == approved_kit["kit_hash"]),
      ("approved", "manual_setup_required", False, True, kit["id"], True))
check("manual fallback lists supported vs manual profile fields with copy-ready text",
      (applied_kit["applied"]["profile"]["status"], "Display name: Alpha Brand" in applied_kit["profile_text"],
       {x["field"]: (x["status"], x["peakcut_status"]) for x in applied_kit["manual_checklist"]}["bio"],
       {x["field"]: (x["status"], x["peakcut_status"]) for x in applied_kit["manual_checklist"]}["avatar"],
       {x["field"]: (x["status"], x["peakcut_status"]) for x in applied_kit["manual_checklist"]}["display_name"]),
      ("manual_setup_required", True, ("supported", "supported"), ("not_verified", "unsupported"),
       ("unsupported", "unsupported")))
check("clip with the approved brand-kit hash passes approval", (ok_before, why_before), (True, ""))
with ctx.as_user(user.id):
    edited = brand_kits.edit(kit["id"], {"bio": "Changed after approval"})
    ok_after, why_after = approvals.can_publish(kit_job["id"], "b0", user=user.id, account="yt_UC_A2")
check("editing a kit creates a new version and invalidates the old clip approval",
      (edited["version"], edited["status"], ok_after, "brand kit" in why_after.lower()),
      (2, "needs_review", False, True))
with ctx.as_user(user.id):
    brand_kits.approve(kit["id"], note="v2")
    brand_kits.apply(kit["id"], note="v2 clipper")
    kit_job2 = jobs.create({"type": "file", "path": "", "name": "brand2.mp4"}, {"campaign": kit_key}, enqueue=False)
    opts2 = (kit_job2.get("options") or {}).get("brand_kit") or {}
    bjd2 = Path(kit_job2["dir"])
    (bjd2 / "clips").mkdir(parents=True, exist_ok=True)
    (bjd2 / "clips" / "b1.mp4").write_bytes(b"fake")
    bclip2 = {**bclip, "id": "b1", "file": "b1.mp4", "made_at": time.time(), "brand_kit": dict(opts2)}
    kit_job2["clips"], kit_job2["status"] = [bclip2], "done"
    jobs.save(kit_job2)
    a_kit2 = approvals.auto_approve(kit_job2["id"], "b1", accounts="yt_UC_A2", note="kit v2", user=user.id)
    fresh_ok = approvals.can_publish(kit_job2["id"], "b1", user=user.id, account="yt_UC_A2")[0]
    campaign_rules.save(kit_key, {"fields": RULES, "required": REQUIRED})
    ok_rules, why_rules = approvals.can_publish(kit_job2["id"], "b1", user=user.id, account="yt_UC_A2")
check("campaign rule change makes the kit/clip approval stale even with identical values",
      (fresh_ok, ok_rules, "rule" in why_rules.lower()), (True, False, True))

# manual-only TikTok kit has no implemented profile write
with ctx.as_user(user.id):
    accounts._put({"id": "tt_manual", "platform": "tiktok", "provider": "tiktok", "provider_account_id": "tt1",
                   "name": "@manual", "handle": "@manual", "added": time.time(),
                   "access_token": "tt-acc", "refresh_token": "tt-ref", "expires": time.time() + 3600})
    tt_rules = {"fields": {**RULES, "platforms": ["TikTok"]}, "required": REQUIRED}
    ttcamp, _ = creators.lib_add({"name": "TikTok manual campaign", "brief": "Use #BigCamp."})
    tkey = ttcamp["key"]
    creators.lib_edit(tkey, {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3}, "hashtags": ["BigCamp"],
                            "ready": True})
    campaign_rules.save(tkey, tt_rules)
    ttk = brand_kits.create(tkey, account_id="tt_manual", owner_input={"display_name": "Manual TikTok"})
    ttk = brand_kits.get(ttk["id"])
    brand_kits.approve(ttk["id"])
    ttk_applied = brand_kits.apply(ttk["id"])
check("TikTok profile stays manual_setup_required with all profile fields manual",
      (ttk_applied["status"], ttk_applied["manual_checklist"][0]["status"], ttk_applied["applied"]["profile"]["applied_by_api"],
       all(x["status"] != "supported" for x in ttk_applied["manual_checklist"])), ("manual_setup_required", "unsupported", False, True))

# ---- 6. no credentials in API, logs, reports, pending data or UI
api_text = cl.get("/api/accounts").text
for secret in ("yt-A", "ref-A", "yt-B", "ref-B", "yt-A-refreshed", "google-secret-value", "super-secret-value",
               "fake-ref-acc_sched_a"):
    check("account API omits secret value " + secret, secret in api_text, False)
check("account API has no token/ciphertext field names",
      any(x in api_text for x in ("access_token", "refresh_token", "fernet:", "google-secret")), False)
accounts_file = (Path(DATA) / "users" / user.id / "accounts" / "accounts.json").read_text(encoding="utf-8")
check("accounts file stores tokens only encrypted",
      ("ref-A" in accounts_file, "yt-A-refreshed" in accounts_file, "fernet:" in accounts_file), (False, False, True))
report = autonomy.daily_report(user.id, date=time.strftime("%Y-%m-%d"), now=time.time())
book = xlsx.build(report["sheets"]) if report.get("sheets") else b""
report_text = json.dumps([(n, rows) for n, rows in report.get("sheets", [])], default=str) + book.decode("latin-1", "ignore")
secret_hits = [s for s in ("yt-A", "ref-A", "yt-B", "ref-B", "yt-A-refreshed", "super-secret-value", "google-secret-value")
               if s in report_text]
check("Excel/report sheets and workbook expose no OAuth tokens or secrets", secret_hits, [])
check("required report sheets and columns are present",
      all(n in report.get("sheet_names", []) for n in ("Daily Summary", "Campaigns", "Accounts", "Brand Kits",
                                                       "Videos and Clips", "Posts and Metrics", "Learning")),
      True)
account_sheet = next(rows for name, rows in report["sheets"] if name == "Accounts")
kit_sheet = next(rows for name, rows in report["sheets"] if name == "Brand Kits")
check("Accounts sheet has provider, stable ID, OAuth status, scopes, limits, eligibility, kits, last/next post",
      all(h in account_sheet[0] for h in ("Provider", "Provider account ID", "OAuth status", "Scopes summary",
                                          "Daily cap", "Minimum gap (min)", "Campaign eligibility",
                                          "Brand-kit status", "Last post", "Next post")),
      True)
check("Brand Kits sheet has account, campaign, version/hash, approval, supported/manual fields, clipper handoff and Drive links",
      all(h in kit_sheet[0] for h in ("Account ID", "Campaign", "Campaign rules hash", "Kit version", "Kit hash",
                                      "Approval status", "Stale", "Profile fields supported", "Profile fields manual",
                                      "Clipper handoff status", "Drive asset links")),
      True)
ui = Path("web/index.html").read_text(encoding="utf-8")
check("UI has Connect another account, pending confirmation, Use another account and per-account disconnect/revoke",
      all(s in ui for s in ("Connect another account", "Confirm and connect", "Use another account",
                            "data-act=\"accconfirm\"", "data-pchoose", "connect_review",
                            "Disconnect &amp; revoke", "data-act=\"acclimits\"", "data-act=\"accelig\"")), True)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
else:
    print("All multi-account checks passed.")
db.engine.dispose()
shutil.rmtree(DATA, ignore_errors=True)
sys.exit(1 if fails else 0)
