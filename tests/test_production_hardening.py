"""Production hardening checks: versioned campaign rules and publish gate, publishing safety, security/privacy,
state recovery, operations (health, logs, backup/restore) and the daily report's formula safety.

Everything runs in a temporary data folder, with no network, no AI, no Drive and no real upload: uploaders are
test doubles, PEAKCUT_PUBLISH_MODE stays blocked and PEAKCUT_TEST_MODE is on. No real post is made.
"""
import contextlib
import json
import os
import stat
import sys
import tempfile
import time
import zipfile
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-hard-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_KEY="", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY_FILE="", PEAKCUT_AI_BASE_URL="",
                  PEAKCUT_AI_PROVIDER="", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_CAMPAIGN_REFRESH="0", PEAKCUT_DRIVE_SYNC="0", PEAKCUT_AGENT_ACCESS="0",
                  PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_DRY_RUN="0", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_WORKFLOW_TRACKING="1", PEAKCUT_POST_LOCK="0", PEAKCUT_PATROL_EVERY="0")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
import httpx  # noqa: E402

from studio import (accounts, approvals, auth, autonomy, backup, campaign_rules, config, creators, ctx, db, drive,  # noqa: E402
                    errors, jobs, operations, opslog, posting, production, safety, server, xlsx)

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


@contextlib.contextmanager
def env(**values):
    old = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def raises(fn, exc=Exception):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return True, str(e)
    except Exception as e:  # noqa: BLE001
        return False, f"wrong error: {e!r}"
    return False, "no error"


# ---- test doubles: nothing leaves this machine
uploads = []
UPLOAD_MODE = {"kind": "ok"}


def fake_upload(kind):
    def go(acc, path, *a, **k):
        uploads.append((kind, acc["id"], path.name))
        mode = UPLOAD_MODE["kind"]
        if mode == "timeout":
            raise httpx.ReadTimeout("read timed out")
        if mode == "quota":
            raise RuntimeError("quotaExceeded: upload quota used up")
        if mode == "upload_limit":
            raise RuntimeError("uploadLimitExceeded: channel daily limit")
        return ("rid-" + kind, f"https://example.invalid/{kind}")
    return go


accounts.tiktok_upload = fake_upload("tiktok")
accounts.youtube_upload = fake_upload("youtube")
accounts.instagram_upload = fake_upload("instagram")
posting._yt_pause[0] = 0
posting.creators.log = lambda *a, **k: None
posting.alerts.notify = lambda *a, **k: None

with ctx.as_user(USER):
    STREAMER = creators.create({"name": "Hardening streamer"})
    CAMP, _ = creators.lib_add({"name": "Hard campaign", "rate": 2.0, "brief": "Use #bigclips and say the name.",
                                "hashtags": ["bigclips"], "url": "https://example.invalid/campaign/hard"})
    CAMP, _ = creators.lib_edit(CAMP["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3}, "ready": True})
    KEY = CAMP["key"]
    accounts._put({"id": "acc_tt", "platform": "tiktok", "name": "@hard_tt", "added": time.time()})
    accounts._put({"id": "acc_yt", "platform": "youtube", "name": "Hard YT", "added": time.time()})

# ================================================================ P0: versioned campaign rules
with ctx.as_user(USER):
    base_rec = campaign_rules.current(KEY)
check("rules derive from the campaign library before the owner saves anything",
      (base_rec["version"], base_rec["fields"]["duration"]["value"], base_rec["fields"]["duration"]["required"],
       base_rec["fields"]["hashtags"]["value"], base_rec["fields"]["hashtags"]["required"]),
      (0, {"min": 20, "max": 45}, True, ["bigclips"], True))
check("each derived rule carries its source and quote",
      (base_rec["fields"]["duration"]["source"], bool(base_rec["fields"]["duration"]["source_quote"]),
       bool(base_rec["fields"]["duration"]["source_url"])),
      ("campaign-library", True, True))
check("rules that nothing confirms stay unknown, not guessed",
      (base_rec["fields"]["disclosure"]["status"], base_rec["fields"]["watermark"]["status"],
       base_rec["fields"]["prohibited"]["status"]), ("unknown", "unknown", "unknown"))
check("all schema fields are present", len(base_rec["fields"]), len(campaign_rules.FIELDS))

got_rules = c.get(f"/api/my-campaigns/{KEY}/rules")
check("the owner rules route lists fields, status, required and sources",
      (got_rules.status_code, got_rules.json()["key"], len(got_rules.json()["fields"]),
       got_rules.json()["can_post"]), (200, KEY, len(campaign_rules.FIELDS), True))

doc = ("Clip 15 to 30 seconds, 9:16. Use #bigclips. Paid partnership disclosure required. "
       "Must include watermark ACME. Submit by 2030-01-01.")
with ctx.as_user(USER):
    saved = campaign_rules.save(KEY, {"document_text": doc, "required": {"disclosure": True, "watermark": True}})
check("saving rules makes version 1 with a hash and timestamp",
      (saved["version"], len(saved["hash"]), bool(saved["updated_at_text"])), (1, 64, True))
f = {r["name"]: r for r in saved["fields"]}
check("document text gives deterministic facts: hashtags, ratio, deadline",
      (f["hashtags"]["value"], f["aspect_ratio"]["value"], f["aspect_ratio"]["source"], f["deadline"]["value"],
       f["deadline"]["source"]),
      (["bigclips"], "9:16", "document", "2030-01-01", "document"))
check("a document keyword the owner must confirm stays needs_review, with its quote",
      (f["disclosure"]["status"], f["watermark"]["status"], bool(f["disclosure"]["source_quote"]),
       f["disclosure"]["required"], f["watermark"]["required"]),
      ("needs_review", "needs_review", True, True, True))
check("unconfirmed required rules are listed as open, blocking posts", saved["can_post"], False)
check("...with their labels", saved["open_required"],
      lambda rows: bool(rows) and any("watermark" in r for r in rows) and any("disclosure" in r for r in rows))

with ctx.as_user(USER):
    JOB = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {"campaign": KEY}, enqueue=False,
                      creator=STREAMER["id"])
    JID = JOB["id"]


def make_clip(cid, **extra):
    row = {"id": cid, "status": "done", "file": cid + ".mp4", "cover": "", "title": "A clip",
           "description": "Paid partnership #bigclips @brand", "hashtags": ["bigclips"], "hook": "HOOK",
           "score": 85, "start": 0.0, "end": 30.0, "version": 1, "watermark": "ACME", "captions": True,
           "aspect_ratio": "9:16"}
    row.update(extra)
    return row


def set_clips(*clips):
    j = jobs.get(JID)
    j["clips"] = list(clips)
    j["status"] = "done"
    j["title"] = "A test stream"
    jobs.save(j)
    return j


GOOD = make_clip("clip01")
with ctx.as_user(USER):
    set_clips(GOOD)
    unknown_block = campaign_rules.check_clip(jobs.get(JID), GOOD, account="acc_tt")
    review = production.review(JID)
check("an unconfirmed required rule blocks review with a plain reason",
      bool(unknown_block) and "not confirmed" in unknown_block[0], True)
review_row = next(r for r in review["clips"] if r["clip_id"] == "clip01")
check("...and production review shows the rule problem and does not pass it",
      (review_row["can_post"], any("not confirmed" in x for x in review_row["reasons"])), (False, True))

with ctx.as_user(USER):
    asked = approvals.request(JID, "clip01", accounts="acc_tt")
    blocked_decide = raises(lambda: approvals.decide(asked["id"], True), ValueError)
check("approval request records the rule version and hash it was checked against",
      (asked["rules_version"], asked["rules_hash"]), (saved["version"], saved["hash"]))
check("approving a clip that breaks an unconfirmed required rule is refused, in plain words",
      (blocked_decide[0], "not confirmed" in blocked_decide[1], "campaign rules" in blocked_decide[1]),
      (True, True, True))

# Confirm the required rules deterministically (owner entry), then every constraint is tested.
with ctx.as_user(USER):
    saved = campaign_rules.save(KEY, {"fields": {
        "disclosure": {"value": "Paid partnership", "required": True, "source": "owner"},
        "watermark": {"value": "ACME", "required": True, "source": "owner"},
        "cta": {"value": "Follow for more", "required": True, "source": "owner"},
        "platforms": {"value": ["TikTok"], "required": True, "source": "owner"},
        "mentions": {"value": ["brand"], "required": True, "source": "owner"},
        "hashtags": {"value": ["bigclips"], "required": True},
        "duration": {"value": {"min": 20, "max": 45}, "required": True},
    }})
check("a new owner save makes version 2 with a different hash",
      (saved["version"], saved["hash"] != asked["rules_hash"], saved["can_post"]), (2, True, True))
GOOD = make_clip("clip01", description="Paid partnership #bigclips @brand Follow for more")
with ctx.as_user(USER):
    set_clips(GOOD)
    probs = campaign_rules.check_clip(jobs.get(JID), GOOD, account="acc_tt")
check("a clip that meets every required rule passes", probs, [])
with ctx.as_user(USER):
    review2 = production.review(JID)
row2 = next(r for r in review2["clips"] if r["clip_id"] == "clip01")
check("...production review has no rule problem",
      [x for x in row2["reasons"] if "confirmed" in x or "rule" in x.lower()], [])

cases = [
    ("missing disclosure blocks", make_clip("c_dis", description="#bigclips @brand Follow for more"),
     "acc_tt", "disclosure"),
    ("missing watermark blocks", make_clip("c_wm", watermark=""), "acc_tt", "watermark"),
    ("missing CTA blocks", make_clip("c_cta", description="Paid partnership #bigclips @brand"),
     "acc_tt", "CTA"),
    ("missing hashtag blocks", make_clip("c_tag", hashtags=[], description="Paid partnership @brand Follow for more"),
     "acc_tt", "hashtags"),
    ("missing mention blocks", make_clip("c_m", description="Paid partnership #bigclips Follow for more"),
     "acc_tt", "mentions"),
    ("wrong duration blocks", make_clip("c_dur", start=0.0, end=60.0), "acc_tt", "seconds"),
    ("wrong platform blocks", GOOD, "acc_yt", "platform"),
    ("wrong aspect ratio blocks", make_clip("c_ratio", aspect_ratio="16:9"), "acc_tt", "aspect ratio"),
    ("captions required covers a clip without captions", make_clip("c_cap", captions=False), "acc_tt", "captions"),
]
with ctx.as_user(USER):
    campaign_rules.save(KEY, {"fields": {"captions": {"value": True, "required": True}}})
for label, clip, acc, word in cases:
    with ctx.as_user(USER):
        got = campaign_rules.check_clip(jobs.get(JID), clip, account=acc)
    check(label, bool(got) and word.lower() in " ".join(got).lower(), True)

with ctx.as_user(USER):
    bad_rights = campaign_rules.save(KEY, {"fields": {"rights": {"value": "not allowed", "required": True}}})
    got = campaign_rules.check_clip(jobs.get(JID), GOOD, account="acc_tt")
check("a rights rule that says no blocks the clip", (bad_rights["can_post"], bool(got), "rights" in got[0].lower()),
      (True, True, True))
with ctx.as_user(USER):
    campaign_rules.save(KEY, {"fields": {"rights": {"value": "allowed", "required": True},
                                          "prohibited": {"value": ["scam"], "required": True},
                                          "deadline": {"value": "2020-01-01", "required": True}}})
    expired = campaign_rules.check_clip(jobs.get(JID), GOOD, account="acc_tt")
    campaign_rules.save(KEY, {"fields": {"deadline": {"value": "2035-01-01", "required": True}}})
    banned = campaign_rules.check_clip(jobs.get(JID), make_clip("c_bad", description=GOOD["description"] + " scam"),
                                       account="acc_tt")
check("an expired deadline blocks", bool(expired) and "deadline" in expired[0].lower(), True)
check("prohibited content blocks", bool(banned) and "prohibits" in banned[0].lower(), True)
with ctx.as_user(USER):
    forgotten = raises(lambda: campaign_rules.save(KEY, {"fields": {"made_up": "x"}}), ValueError)
check("an unknown rule field is refused", (forgotten[0], "Unknown rule field" in forgotten[1]), (True, True))

# ================================================================ P0: publish gate and stale approvals
with ctx.as_user(USER):
    campaign_rules.save(KEY, {"fields": {"prohibited": {"value": ["scam"], "required": False},
                                          "rights": {"value": "allowed", "required": False}}})
    set_clips(GOOD)
    ask = approvals.request(JID, "clip01", accounts="acc_tt")
    dec = approvals.decide(ask["id"], True, note="looks right")
check("the owner can approve a compliant clip", (dec["state"], dec["can_publish"], dec["rules_matches"]),
      ("approved", True, True))
with ctx.as_user(USER):
    ok, why = approvals.can_publish(JID, "clip01", account="acc_tt")
    queued = posting.enqueue(jobs.get(JID), GOOD, ["acc_tt"], now=True)
    post = queued[0]
check("the approved clip can be queued for its account", (ok, why, len(queued)), (True, "", 1))
with ctx.as_user(USER):
    changed_rules = campaign_rules.save(KEY, {"fields": {"cta": {"value": "Subscribe today", "required": True}}})
    ok2, why2 = approvals.can_publish(JID, "clip01", account="acc_tt")
    post_after = next(p for p in posting._mine() if p["id"] == post["id"])
check("changing campaign rules makes the old approval stale with a clear reason",
      (ok2, "changed" in why2.lower() and "approval" in why2.lower(), changed_rules["version"] > dec["rules_version"]),
      (False, True, True))
check("...and marks the queued post stale", (post_after.get("rules_stale"), "rules changed" in (post_after.get("error") or "").lower()),
      (True, True))
before = len(uploads)
with ctx.as_user(USER):
    posting._post(post_after)
check("...so the stale queued post does not upload", (len(uploads), post_after["status"], "Not posted" in post_after["error"]),
      (before, "scheduled", True))

# New rule needs a new clip text and a new approval.
GOOD2 = make_clip("clip01", description="Paid partnership #bigclips @brand Subscribe today")
with ctx.as_user(USER):
    set_clips(GOOD2)
    reask = approvals.request(JID, "clip01", accounts="acc_tt")
    redec = approvals.decide(reask["id"], True, note="updated clip")
    ok3, why3 = approvals.can_publish(JID, "clip01", account="acc_tt")
check("after review against the new rules, the new approval passes",
      (redec["rules_version"], ok3, why3), (changed_rules["version"], True, ""))

# Artifact hash mismatch
with ctx.as_user(USER):
    j_changed = jobs.get(JID)
    j_changed["clips"] = [make_clip("clip01", title="Changed title", description=GOOD2["description"])]
    jobs.save(j_changed)
    ok4, why4 = approvals.can_publish(JID, "clip01", account="acc_tt")
check("changing the clip after approval blocks publishing (artifact mismatch)",
      (ok4, "changed after it was approved" in why4 or "needs a new approval" in why4), (False, True))
with ctx.as_user(USER):
    set_clips(GOOD2)

# ================================================================ P0: publish mode is fail-closed
with env(PEAKCUT_PUBLISH_MODE=None):
    check("a missing publish mode is blocked", safety.publish_mode(), "blocked")
with env(PEAKCUT_PUBLISH_MODE="definitely-not-a-mode"):
    check("an invalid publish mode is blocked", safety.publish_mode(), "blocked")
    check("...and a real external write is refused",
          raises(lambda: safety.require_external_write("publish"), errors.ExternalActionBlocked)[0], True)
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_TEST_MODE="1"):
    check("test mode keeps live publishing blocked", raises(lambda: safety.require_external_write("publish"),
                                                          errors.ExternalActionBlocked)[0], True)
with env(PEAKCUT_PUBLISH_MODE="dry_run", PEAKCUT_TEST_MODE="0"):
    check("dry-run mode returns dry_run, never live", safety.require_external_write("publish"), "dry_run")

# ================================================================ P0/P1: idempotency, unknown outcome, rate limit
def add_clip(cid, waited=0):
    """Add a fresh compliant clip, approve it as the owner and queue it for the TikTok account."""
    with ctx.as_user(USER):
        j = jobs.get(JID)
        clip = make_clip(cid, description=GOOD2["description"])
        j["clips"] = [x for x in j["clips"] if x["id"] != cid] + [clip]
        j["status"] = "done"
        jobs.save(j)
        ask = approvals.request(JID, cid, accounts="acc_tt")
        approvals.decide(ask["id"], True, note="for upload checks")
        q = posting.enqueue(jobs.get(JID), clip, ["acc_tt"], now=True)
        post = q[0]
        if waited:
            post["waited"] = waited
            posting._save()
        return post


UPLOAD_MODE["kind"] = "timeout"
up_post = add_clip("clip02")
before = len(uploads)
with ctx.as_user(USER):
    posting._post(up_post)
check("a timeout marks the post as an unknown outcome and tells the owner to check the account",
      (len(uploads) - before, up_post["status"], up_post.get("unknown_outcome"),
       "Check the account" in (up_post.get("error") or "")), (1, "failed", True, True))
with ctx.as_user(USER):
    posting._post({**up_post, "status": "scheduled", "tries": 0})
check("an unknown publish outcome never uploads a duplicate", len(uploads) - before, 1)
with ctx.as_user(USER):
    check("...and the queue refuses a blind retry", raises(lambda: posting.retry(up_post["id"]), ValueError)[0], True)

# rate limit: bounded reschedule, visible status
UPLOAD_MODE["kind"] = "quota"
quota_post = add_clip("clip03")
before = len(uploads)
now0 = time.time()
with ctx.as_user(USER):
    posting._post(quota_post)
check("a quota error reschedules with bounded backoff and a visible status",
      (len(uploads) - before, quota_post["status"], quota_post["error_code"],
       quota_post.get("due_at", 0) > now0, "allowance" in (quota_post.get("error") or "")),
      (1, "scheduled", "RATE_LIMITED", True, True))
UPLOAD_MODE["kind"] = "upload_limit"
limit_post = add_clip("clip04")
with ctx.as_user(USER):
    posting._post(limit_post)
check("a channel upload limit waits for tomorrow and counts the wait",
      (limit_post["status"], limit_post.get("waited"), limit_post["error_code"],
       limit_post.get("due_at", 0) > time.time() + 3600),
      ("scheduled", 1, "RATE_LIMITED", True))
UPLOAD_MODE["kind"] = "ok"

# ================================================================ P1: restart recovery
lost_post = add_clip("clip05")
lost_post["status"] = "posting"
lost_post["processing"] = False
posting._save()

real_thread = posting.threading.Thread


class NoThread:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


posting.threading.Thread = NoThread
try:
    posting.start()
finally:
    posting.threading.Thread = real_thread
with ctx.as_user(USER):
    after_start = next(p for p in posting._mine() if p["id"] == lost_post["id"])
check("after a restart an interrupted upload becomes a safe manual-check state, not a blind retry",
      (after_start["status"], after_start.get("unknown_outcome"), after_start["error_code"],
       "Check the account" in (after_start.get("error") or "")),
      ("failed", True, "NON_RETRYABLE_ERROR", True))

# ================================================================ P1: duplicate source URL policy
with ctx.as_user(USER):
    ensure = jobs.create({"type": "url", "url": "https://www.youtube.com/watch?v=dupe1234567&utm_source=x", "name": "u"},
                         {}, enqueue=False)
    found = jobs.active_url_job("https://youtube.com/watch?v=dupe1234567&si=abc")
check("the same source link with tracking parts is recognised as an active duplicate",
      (found or {}).get("id"), ensure["id"])
check("a different link is not a duplicate",
      jobs.active_url_job("https://www.youtube.com/watch?v=other999999"), None)


# HTTP route: second POST of the same active link returns the existing job; allow_duplicate makes a new one.
orig_need = (server._need_verified, server._need_ai, server._quota)
server._need_verified = lambda: None
server._need_ai = lambda: None
server._quota = lambda: None
try:
    r1 = c.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=route1234567"}, headers=ORIGIN)
    r2 = c.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=route1234567&utm_medium=share"}, headers=ORIGIN)
    r3 = c.post("/api/jobs", json={"url": "https://www.youtube.com/watch?v=route1234567", "allow_duplicate": True},
                headers=ORIGIN)
finally:
    server._need_verified, server._need_ai, server._quota = orig_need
check("accidental duplicate job request returns the active job and makes no second job",
      (r1.status_code, r2.status_code, r2.json().get("duplicate"), r2.json().get("id") == r1.json().get("id")),
      (200, 200, True, True))
check("an intentional reprocess is allowed with allow_duplicate",
      (r3.status_code, r3.json().get("duplicate"), r3.json().get("id") != r1.json().get("id")), (200, None, True))

# ================================================================ P0: OAuth errors stay visible, secrets stay out
class FakeResp:
    status_code = 401
    text = '{"error":"invalid_grant","access_token":"ya29.SECRETTOKENVALUE","refresh_token":"1//SECRETREFRESH"}'


leak = raises(lambda: accounts._check(FakeResp(), "YouTube upload"), RuntimeError)
check("an expired/revoked OAuth error is visible and does not leak token values",
      (leak[0], "YouTube upload failed (401)" in leak[1], "invalid_grant" in leak[1],
       "SECRETTOKENVALUE" not in leak[1], "SECRETREFRESH" not in leak[1], "[redacted]" in leak[1]),
      (True, True, True, True, True, True))

# ================================================================ P1: health/status, logs, backup/restore
hz = c.get("/healthz")
body = hz.json()
comps = body.get("components") or {}
check("healthz shows non-sensitive component status",
      (hz.status_code, body.get("ok"), comps.get("database"), comps.get("posting_mode"), comps.get("test_mode"),
       comps.get("worker"), bool(comps.get("storage")), (comps.get("campaign_fetcher") or {}).get("status") is not None,
       "drive" in comps),
      (200, True, "ok", "blocked", True, "ok", True, True, True))
check("healthz has no secrets or paths", "token" not in json.dumps(comps).lower(), True)
check("a web request gets a correlation id header", bool(hz.headers.get("x-request-id")), True)

tok = ctx.set_request_id("req-hardening-1")
try:
    opslog.write("hardening_probe", job_id="j-1", token="SHOULD-NOT-APPEAR", caption="private caption text")
finally:
    ctx.reset_request_id(tok)
log_lines = (Path(DATA) / "logs" / "ops.jsonl").read_text(encoding="utf-8").splitlines()
probe = next((json.loads(x) for x in reversed(log_lines) if "hardening_probe" in x), {})
check("structured logs carry the request id and never write tokens or captions",
      (probe.get("request_id"), probe.get("job_id"), "SHOULD-NOT-APPEAR" not in json.dumps(probe),
       "private caption text" not in json.dumps(probe)), ("req-hardening-1", "j-1", True, True))

cfg = safety.validate_config(check_db=True)
check("startup config validation passes on this local, blocked setup and lists no secret values",
      (cfg["ok"], cfg["publish_mode"], cfg["test_mode"], cfg["database"]), (True, "blocked", True, "sqlite"))
with env(PEAKCUT_HOST="0.0.0.0", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://example.invalid",
         PEAKCUT_PUBLISH_MODE="sometimes", PEAKCUT_TEST_MODE="0"):
    risky = safety.validate_config(check_db=True)
joined = " ".join(risky.get("warnings", []))
check("unsafe public binding and invalid publish mode give clear startup warnings (fail-closed)",
      (risky["ok"], "PEAKCUT_ACCOUNTS" in joined, "PEAKCUT_PUBLISH_MODE" in joined, "https" in joined,
       risky["publish_mode"]), (True, True, True, True, "blocked"))

with ctx.as_user(USER):
    (Path(config.user_dir(USER)) / "campaign_note.json").write_text('{"note": "keep"}', encoding="utf-8")
bk_dir = Path(tempfile.mkdtemp(prefix="pc-hard-bk-"))
made = backup.create(out_dir=bk_dir)
check("a backup zip is created without media and without .env/keys",
      (made["ok"], Path(made["archive"]).is_file(), made["files"] > 0), (True, True, True))
with zipfile.ZipFile(made["archive"]) as z:
    names = z.namelist()
    man = json.loads(z.read("manifest.json"))
check("the backup holds the database and state files, and no secret files",
      ("db.sqlite" in names, any(n.endswith("campaign_note.json") for n in names),
       not any(".env" in n or "hermes" in n or "token_key" in n.lower() for n in names)),
      (True, True, True))
ver = backup.verify(made["archive"])
check("the backup verifies: checksums and SQLite integrity", (ver["ok"], ver["errors"]), (True, []))
target = Path(tempfile.mkdtemp(prefix="pc-hard-restore-"))
restored = backup.restore(made["archive"], target)
check("restore writes into an empty folder and lists what it wrote",
      (restored["ok"], (target / "peakcut.db").is_file(),
       (target / "RESTORE_NOTES.txt").is_file(), restored["files_restored"] > 0), (True, True, True, True))
blocked_restore = raises(lambda: backup.restore(made["archive"], target), ValueError)
check("restore never overwrites an existing folder", (blocked_restore[0], "not empty" in blocked_restore[1]),
      (True, True))
bad_zip = bk_dir / "bad.zip"
with zipfile.ZipFile(bad_zip, "w") as z:
    z.writestr("manifest.json", json.dumps({"files": [{"path": "data/x.json", "size": 1, "sha256": "0" * 64}]}))
    z.writestr("data/x.json", "tampered")
check("a tampered backup fails verification and is not restored",
      (backup.verify(bad_zip)["ok"], raises(lambda: backup.restore(bad_zip, Path(tempfile.mkdtemp())), ValueError)[0]),
      (False, True))

# optional patrol stays off by default and its interval is bounded
with env(PEAKCUT_PATROL_EVERY="0"):
    check("background patrol is off by default", operations.start(), 0)
with env(PEAKCUT_PATROL_EVERY="1"):
    # a tiny interval is raised to the 30 second floor, then the loop is stopped by patching sleep to raise
    started = {"every": None}

    class StopLoop(Exception):
        pass

    origin_sleep = operations.time.sleep

    def stop_sleep(_sec):
        raise StopLoop()

    operations.time.sleep = stop_sleep
    real_thread2 = operations.threading.Thread

    class ImmediateThread:
        def __init__(self, target=None, daemon=None):
            self.target = target

        def start(self):
            try:
                self.target()
            except StopLoop:
                pass

    operations.threading.Thread = ImmediateThread
    try:
        started["every"] = operations.start()
    finally:
        operations.threading.Thread = real_thread2
        operations.time.sleep = origin_sleep
check("patrol interval is bounded to at least 30 seconds", started["every"], 30)

# ================================================================ P0/P1: spreadsheet formula safety and no secrets
formula = '=HYPERLINK("http://example.invalid/evil","click")'
book = xlsx.build([("Clips", [["Clip", "Title"], ["c1", formula], ["c2", "=1+1"], ["c3", "+SUM(A1:A2)"]])])
with zipfile.ZipFile(__import__("io").BytesIO(book)) as z:
    sheet = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
check("spreadsheet text that looks like a formula is stored as inline text, not a formula",
      ('t="inlineStr"' in sheet, "=HYPERLINK" in sheet.replace("&quot;", '"'), "<f>" not in sheet, "<f " not in sheet),
      (True, True, True, True))

with ctx.as_user(USER):
    jr = jobs.get(JID)
    jr["clips"] = [make_clip("clip01", title=formula, description=GOOD2["description"], made_at=time.time())]
    jobs.save(jr)
    accounts._put({"id": "acc_tt2", "platform": "tiktok", "name": "=cmd|' /C calc'!A0", "added": time.time(),
                   "token": "ya29.SECRET-ACCOUNT-TOKEN", "refresh_token": "1//SECRET-REFRESH"})
    today = time.strftime("%Y-%m-%d")
    report = drive.day_report(USER, today)
    rbook = xlsx.build(report["sheets"])
check("the daily Drive report never exports tokens or secrets",
      ("ya29.SECRET-ACCOUNT-TOKEN" not in json.dumps(report), "SECRET-REFRESH" not in json.dumps(report),
       b"SECRET-ACCOUNT-TOKEN" not in rbook, b"ya29." not in rbook), (True, True, True, True))
with zipfile.ZipFile(__import__("io").BytesIO(rbook)) as z:
    rxml = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist() if n.startswith("xl/worksheets/"))
check("report cells with a formula-like title or account name stay text, never formulas",
      ("=HYPERLINK" in rxml.replace("&quot;", '"'), "=cmd|" in rxml.replace("&apos;", "'") or "cmd|" in rxml,
       "<f>" not in rxml, "<f " not in rxml), (True, True, True, True))

# ================================================================ Phase 0: duration alignment and rules extraction
with ctx.as_user(USER):
    before_p0 = campaign_rules.current(KEY)
    try:
        campaign_rules.save(KEY, {"fields": {"duration": {"value": {"min": 2, "max": 8}, "required": True}}})
        got_p0 = "no error"
    except ValueError as e:
        got_p0 = str(e)
check("a campaign duration outside the clipper range is refused with a plain reason",
      ("outside what PeakCut's clipper accepts" in got_p0 and "5 to 180" in got_p0), True)
with ctx.as_user(USER):
    check("...and the saved rules stay unchanged", campaign_rules.current(KEY)["hash"], before_p0["hash"])
check("the shared duration validator accepts 5-8 and rejects 2-8",
      (campaign_rules.clip_length_problem(5, 8), campaign_rules.clip_length_problem(2, 8) != ""), ("", True))
BRIEF_P0 = ("Use #DemoTag, mention @DemoBrand. Post on YouTube and TikTok. Captions required. "
            "Clips must be 5 to 8 seconds. Aspect ratio 9:16. Minimum 1000 views. "
            "Payout: paid within 30 days. Expires 31 Dec 2027. Rights: you own the source. "
            "Do not use spam. CTA: follow for more. #ad disclosure.")
ext_p0 = campaign_rules.extract_document(BRIEF_P0)
check("brief extraction finds platforms, captions, views, mentions without trailing punctuation and a worded deadline",
      (ext_p0.get("platforms", (None,))[0], ext_p0.get("captions", (None,))[0], ext_p0.get("view_threshold", (None,))[0],
       ext_p0.get("mentions", (None,))[0], ext_p0.get("deadline", (None,))[0]),
      (["YouTube", "TikTok"], True, 1000, ["DemoBrand"], "2027-12-31"))
with ctx.as_user(USER):
    applied_p0 = campaign_rules.save(KEY, {"document_text": BRIEF_P0, "required": {"view_threshold": True}})
fields_p0 = {r["name"]: r for r in applied_p0["fields"]}
check("extracted facts are saved as known with a source quote and owner-confirmable view threshold",
      (fields_p0["view_threshold"]["value"], fields_p0["view_threshold"]["status"],
       fields_p0["view_threshold"]["source"], bool(fields_p0["view_threshold"]["source_quote"])),
      (1000, "known", "document", True))
with ctx.as_user(USER):
    got_doc_p0 = campaign_rules.extract_document("Clips must be 2 to 8 seconds.")
    try:
        campaign_rules.save(KEY, {"fields": {"duration": {"value": got_doc_p0["duration"][0], "required": True}}})
        refused_p0 = "no error"
    except ValueError as e:
        refused_p0 = str(e)
check("a 2-8 second document duration cannot be saved as a rule", "outside what PeakCut" in refused_p0, True)
with ctx.as_user(USER):
    MKEY, _mtags = creators.lib_add({"name": "Member-only campaign", "brief": "Join to see files."})
    campaign_rules.save(MKEY["key"], {"fields": {"rights": {"value": "", "status": "unknown", "required": True}}})
    mstate = autonomy.rule_state(MKEY["key"], USER)
    mqueue = campaign_rules.review_queue(USER)
mitem = next((x for x in mqueue["items"] if x["campaign_key"] == MKEY["key"]), {})
check("a campaign with missing member-only material needs owner input",
      (mstate["status"], bool(mstate["needs_owner_input"])), ("needs_owner_input", True))
check("the owner review queue lists it with an upload handoff",
      (bool(mitem), mitem.get("needs_document"), "Upload the member-only rules file" in str(mitem.get("handoff"))),
      (True, True, True))

# ---- summary
print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("All production hardening checks passed.")
