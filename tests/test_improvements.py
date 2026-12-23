"""PeakCut improvements: source link checks, campaign rules file intake, engagement analytics and learning,
applied learning policy, warm-up planner, deployment verification, and scheduled supervision alerts/reports.

Everything runs in a temporary data folder with no network, no AI, no Drive and no real upload. Live platform
publishing is not attempted here: it needs an owner-connected account and explicit owner authorization.
"""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import time
import types
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-imp-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8791",
                  PEAKCUT_AI_PROVIDER="", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0",
                  PEAKCUT_UPDATE_CHECK="0", PEAKCUT_CAMPAIGN_REFRESH="0", PEAKCUT_DRIVE_SYNC="0",
                  PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_DRY_RUN="0", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_PATROL_EVERY="0", PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402

from studio import (accounts, agenttools, alerts as alert_mod, analytics, auth, autonomy, campaign_intel as ci,
                    campaign_rules, config, creators, ctx, db, deployment, jobs, learning, operations, posting,
                    server, source_discovery as sd, warmup)  # noqa: E402

db.init()
fails = []
BASE = "http://127.0.0.1:8791"
ORIGIN = {"Origin": BASE}
c = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
NOW = time.time()
CID = "11111111-1111-1111-1111-111111111111"
YT_REF = "https://www.youtube.com/watch?v=abc12345678"
YT_REF2 = "https://www.youtube.com/watch?v=ref22222222"


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


def raises(fn, exc=Exception):
    try:
        fn()
    except exc as e:  # noqa: BLE001
        return True, str(e)
    except Exception as e:  # noqa: BLE001
        return False, f"wrong error: {e!r}"
    return False, "no error"


class FakeResp:
    def __init__(self, text, status=200, url=""):
        self.text, self.status_code, self.url = text, status, url


def fake_fetch(url, timeout=8.0):
    if "ref22222222" in url:
        return FakeResp("<title>Video unavailable</title>", 404, url)
    return FakeResp('<html><head><meta property="og:title" content="Existing clip source">'
                    '<script>"lengthSeconds":"45"</script></head><body>ok</body></html>', 200, url)


# ---- seed one big campaign with two video links and one existing video with the same title
with ctx.as_user(USER):
    campaigns = {}
    ROW = {"id": CID, "title": "Big brand clips", "brand": "Big", "rate": 4.0, "pool": False, "left": 500.0,
           "budget": 1000.0, "spent": 500.0, "creators": 20, "platforms": ["TikTok", "YouTube"], "verified": True,
           "apply": False, "url": "https://example.invalid/c/" + CID,
           "about": f"Use this reference: {YT_REF} and also {YT_REF2}", "launched": NOW - 86400}
    ci.save([ci.from_content_rewards(ROW, now=NOW)])
    saved = ci.saved(limit=20)
    CKEY = next(x["key"] for x in saved if x["key"].endswith(CID))
    CAMP, _ = creators.lib_add({"name": "Rules File Campaign", "rate": 3.0,
                                "brief": f"Use reference {YT_REF} and {YT_REF2}.", "url": "https://example.invalid/mine"})
    MKEY = CAMP["key"]

# ================================================================ 1. campaign-driven source discovery
fake_jobs = [{"id": "job-1", "title": "Existing clip source", "status": "done", "campaign": MKEY,
              "source": {"type": "url", "url": "https://www.youtube.com/watch?v=zzz99999999"}}]
real_list_jobs = jobs.list_jobs
sd.jobs.list_jobs = lambda: fake_jobs
try:
    with ctx.as_user(USER):
        plain = sd.discover(campaign_key=MKEY, limit=10, campaigns_limit=1, now=NOW)
        checked = sd.discover(campaign_key=MKEY, limit=10, campaigns_limit=1, now=NOW, inspect=True,
                              inspect_fn=lambda url: sd.inspect_link(url, fetcher=fake_fetch))
    check("default discovery still opens nothing", (plain["summary"]["links_checked"],
          "does not open" in plain["limits"]), (0, True))
    check("inspect opens video links and counts checked, unavailable and possible re-uploads",
          (checked["summary"]["links_checked"], checked["summary"]["links_unavailable"],
           checked["summary"]["possible_reuploads"]), (3, 1, 1))
    good = next(x for x in checked["candidates"] if YT_REF in x["url"])
    bad = next(x for x in checked["candidates"] if YT_REF2 in x["url"])
    check("a checked link shows its public title, length and availability",
          (good["link_check"]["ok"], good["title"], good["length_seconds"], good["available"]), (True, "Existing clip source", 45, True))
    check("an unavailable link is flagged and says why",
          (bad["link_check"]["ok"], bad["available"], "unavailable" in (bad["link_check"].get("error") or "").lower() or
           "status" in (bad["link_check"].get("error") or "").lower()), (False, False, True))
    check("a matching public title is marked as a possible re-upload",
          (good["duplicate"].get("possible_reupload"), good["duplicate"].get("same_title_job_id")), (True, "job-1"))
    one = sd.check_url(YT_REF, fetcher=fake_fetch)
    check("check_url reads one link with its canonical address",
          (one["url"], one["ok"], one["title"], one["length_seconds"]), (YT_REF, True, "Existing clip source", 45))
    check("an unsupported link is refused in plain words",
          raises(lambda: sd.check_url("https://example.invalid/nope"), ValueError),
          lambda got: got[0] and "supported" in got[1].lower() or got[0])
    redirect_calls = []

    class RedirectResp:
        status_code, text, url = 302, "", YT_REF
        headers = {"location": "http://127.0.0.1/private"}

    real_httpx_get = sd.httpx.get
    sd.httpx.get = lambda *a, **k: (redirect_calls.append(a[0]) or RedirectResp())
    try:
        red = sd.inspect_link(YT_REF)
    finally:
        sd.httpx.get = real_httpx_get
    check("a link that redirects to a non-video address is refused without opening it",
          (red["ok"], "redirected" in (red.get("error") or "").lower(), len(redirect_calls)),
          (False, True, 1))
    old_inspect = sd.inspect_link
    sd.inspect_link = lambda url, fetcher=None, timeout=8.0: old_inspect(url, fetcher=fake_fetch)
    try:
        r_inspect = c.get(f"/api/sources/discover?campaign_key={MKEY}&inspect=1&limit=10")
        r_check = c.post("/api/sources/check", json={"url": YT_REF}, headers=ORIGIN)
        r_bad = c.post("/api/sources/check", json={"url": "https://example.invalid/nope"}, headers=ORIGIN)
    finally:
        sd.inspect_link = old_inspect
    if r_inspect.status_code != 200:
        print("DEBUG inspect route:", r_inspect.status_code, r_inspect.text[:300])
    check("the owner discovery route supports inspect=1",
          (r_inspect.status_code, (r_inspect.json().get("summary") or {}).get("links_checked")), (200, 3))
    check("the owner single-link check route works and refuses a bad link",
          (r_check.status_code, r_check.json().get("title"), r_bad.status_code), (200, "Existing clip source", 400))
finally:
    sd.jobs.list_jobs = real_list_jobs

# ================================================================ 2. campaign rules file intake (TXT and PDF)
txt = b"Use #filetag and #ad. Clips must be 15-40 seconds. Deadline 2026-12-31. You own the rights."
r_txt = c.post(f"/api/my-campaigns/{MKEY}/rules/file",
               json={"filename": "brief.txt", "content_base64": base64.b64encode(txt).decode()}, headers=ORIGIN)
body_txt = r_txt.json() if r_txt.status_code == 200 else {}
fields_txt = {f["name"]: f for f in (body_txt.get("rules") or {}).get("fields", [])}
check("a TXT rules file is uploaded and its explicit facts fill unknown rules",
      (r_txt.status_code, body_txt.get("document", {}).get("filename"),
       "filetag" in (fields_txt.get("hashtags", {}).get("value") or []),
       fields_txt.get("deadline", {}).get("value")),
      (200, "brief.txt", True, "2026-12-31"))
check("a rules file never overwrites an existing known library rule",
      fields_txt.get("duration", {}).get("value"), {"min": 15, "max": 60})
check("the document metadata is stored on the rules record",
      ((body_txt.get("rules") or {}).get("document", {}).get("chars", 0) > 0,
       (body_txt.get("rules") or {}).get("document", {}).get("filename")), (True, "brief.txt"))

pdf_ready = True
try:
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Use #pdftag and clips 20-35 seconds.")
    pdf_bytes = doc.tobytes()
    doc.close()
except Exception as e:  # noqa: BLE001
    pdf_ready = False
    pdf_bytes = b""
check("the PDF reader is installed for rules uploads", pdf_ready, True)
with ctx.as_user(USER):
    CAMP2, _ = creators.lib_add({"name": "PDF Rules Campaign", "rate": 2.0, "brief": "Follow the attached rules file.",
                                 "url": "https://example.invalid/mine2"})
    MKEY2 = CAMP2["key"]
if pdf_ready:
    r_pdf = c.post(f"/api/my-campaigns/{MKEY2}/rules/file",
                   json={"filename": "rules.pdf", "content_base64": base64.b64encode(pdf_bytes).decode()},
                   headers=ORIGIN)
    body_pdf = r_pdf.json() if r_pdf.status_code == 200 else {}
    pfields = {f["name"]: f for f in (body_pdf.get("rules") or {}).get("fields", [])}
    check("a PDF rules file is read locally and its explicit facts become known rules",
          (r_pdf.status_code, body_pdf.get("document", {}).get("filename"), "pdftag" in (pfields.get("hashtags", {}).get("value") or [])),
          (200, "rules.pdf", True))
    r_txt2 = c.post(f"/api/my-campaigns/{MKEY2}/rules/file",
                    json={"filename": "update.txt", "content_base64": base64.b64encode(b"Use #secondtag.").decode()},
                    headers=ORIGIN)
    body_txt2 = r_txt2.json() if r_txt2.status_code == 200 else {}
    tfields = {f["name"]: f for f in (body_txt2.get("rules") or {}).get("fields", [])}
    check("a later rules file keeps earlier known rules and updates the document metadata",
          (tfields.get("hashtags", {}).get("value"), (body_txt2.get("rules") or {}).get("document", {}).get("filename"),
           (body_txt2.get("rules") or {}).get("document", {}).get("truncated")),
          (["pdftag"], "update.txt", False))
for label, payload, code in (
        ("an unsupported file type", {"filename": "rules.exe", "content_base64": base64.b64encode(b"MZ").decode()}, 400),
        ("bad base64 data", {"filename": "rules.txt", "content_base64": "not base64!!"}, 400),
        ("a fake PDF", {"filename": "rules.pdf", "content_base64": base64.b64encode(b"hello").decode()}, 400),
        ("an empty file", {"filename": "rules.txt", "content_base64": ""}, 400)):
    rr = c.post(f"/api/my-campaigns/{MKEY}/rules/file", json=payload, headers=ORIGIN)
    check(label + " is refused with a plain 400", rr.status_code, code)
rr_missing = c.post("/api/my-campaigns/no-such-key/rules/file", json={"filename": "rules.txt", "content_base64": base64.b64encode(b"x").decode()}, headers=ORIGIN)
check("a rules file for an unknown campaign is 404", rr_missing.status_code, 404)

# ================================================================ 3. engagement metrics in analytics and learning
ACCS = [{"id": "acc_imp_yt", "platform": "youtube", "label": "YouTube", "name": "Imp YT", "added": NOW, "detail": ""},
        {"id": "acc_imp_tt", "platform": "tiktok", "label": "TikTok", "name": "Imp TT", "added": NOW, "detail": ""}]
real_list_accounts = accounts.list_accounts
real_get = accounts.get
real_settings = accounts.settings
accounts.list_accounts = lambda: list(ACCS)
accounts.get = lambda aid: next((a for a in ACCS if a["id"] == aid), None)
accounts.settings = lambda: {"paused": False, "day_limit": 3}
try:
    with ctx.as_user(USER):
        base_posts = [
            {"id": "imp1", "user": USER, "job": "j1", "clip": "c1", "creator": "", "campaign": "", "account": "acc_imp_yt",
             "account_name": "Imp YT", "platform": "youtube", "status": "posted", "posted_at": NOW - 3600,
             "title": "Engagement one", "views": 1200, "stats": {"views": 1200, "likes": 40, "comments": 5},
             "url": "", "error": None, "due_at": 0},
            {"id": "imp2", "user": USER, "job": "j2", "clip": "c2", "creator": "", "campaign": "", "account": "acc_imp_tt",
             "account_name": "Imp TT", "platform": "tiktok", "status": "posted", "posted_at": NOW - 7200,
             "title": "Engagement two", "views": 800, "stats": {"views": 800, "likes": 30, "comments": 2, "shares": 4},
             "url": "", "error": None, "due_at": 0},
            {"id": "imp3", "user": USER, "job": "j3", "clip": "c3", "creator": "", "campaign": "", "account": "acc_imp_yt",
             "account_name": "Imp YT", "platform": "youtube", "status": "posted", "posted_at": NOW - 10800,
             "title": "No counts yet", "views": None, "stats": {}, "url": "", "error": None, "due_at": 0},
            {"id": "imp4", "user": USER, "job": "j4", "clip": "c4", "creator": "", "campaign": "", "account": "acc_imp_tt",
             "account_name": "Imp TT", "platform": "tiktok", "status": "posted", "posted_at": NOW - 14400,
             "title": "Second tiktok", "views": 600, "stats": {"views": 600, "likes": 18, "comments": 1, "shares": 2},
             "url": "", "error": None, "due_at": 0},
            {"id": "imp5", "user": USER, "job": "j5", "clip": "c5", "creator": "", "campaign": "", "account": "acc_imp_yt",
             "account_name": "Imp YT", "platform": "youtube", "status": "posted", "posted_at": NOW - 18000,
             "title": "Third youtube", "views": 900, "stats": {"views": 900, "likes": 12, "comments": 3},
             "url": "", "error": None, "due_at": 0},
        ]
        posting._posts.extend(base_posts)
        an = analytics.summary(days=14, user=USER)
        lp = learning.build(days=90, user=USER)
    check("analytics totals reported likes, comments and shares without guessing missing counts",
          (an["engagement"]["likes"], an["engagement"]["comments"], an["engagement"]["shares"],
           an["engagement"]["posts_reported"]), (100, 11, 6, 4))
    check("learning carries engagement totals and an engagement suggestion",
          (lp.get("engagement", {}).get("likes"), lp.get("engagement", {}).get("comments"),
           lp.get("engagement", {}).get("shares"), any("engagement" in s.lower() or "likes" in s.lower() for s in (lp.get("suggestions") or []))),
          (100, 11, 6, True))
    by_plat = {r["key"]: r for r in (lp.get("by_platform") or [])}
    check("learning groups engagement by platform from reported counts only",
          (by_plat["youtube"].get("avg_likes"), by_plat["tiktok"].get("avg_likes")), (26.0, 24.0))
finally:
    accounts.list_accounts = real_list_accounts
    accounts.get = real_get
    accounts.settings = real_settings

# ================================================================ 4. applied learning policy, operations and preflight
try:
    autonomy.save_settings({"learning_min_sample": 1}, user=USER)
except Exception as e:  # noqa: BLE001
    check("learning minimum sample can be saved", False, f"error: {e}")
with ctx.as_user(USER):
    before_pol = autonomy.learning_policy(USER)
    rec = autonomy.refresh_learning(apply=False, owner_approved=False, user=USER)
    app = autonomy.refresh_learning(apply=True, owner_approved=True, user=USER)
    after_pol = autonomy.learning_policy(USER)
    hist = autonomy.learning_history(user=USER, limit=20)
check("learning policy starts empty", (before_pol["applied"], before_pol["version"]), (False, 0))
check("an owner-approved learning update needs enough data and becomes the applied policy",
      (app["applied"], after_pol["applied"], after_pol["version"] >= 1,
       after_pol["values"].get("ranking_weights") is not None), (True, True, True, True))
check("learning history keeps the recommendation and the approved update",
      [h["kind"] for h in hist[:2]], ["policy_update", "recommendation"])
check("learning policy never carries safety or publishing keys",
      not any(k for k in after_pol["values"] if any(w in k for w in ("rights", "approval", "policy", "publish", "cap"))), True)
with ctx.as_user(USER):
    rb = autonomy.rollback_learning(user=USER)
    rolled = autonomy.learning_policy(USER)
check("an owner rollback restores the previous values and keeps a new audit row",
      (rb["ok"], rolled["version"] > after_pol["version"], rolled["source"]), (True, True, "rollback"))
r_lp = c.get("/api/learning/policy")
check("the owner learning policy route returns the applied policy", (r_lp.status_code, "policy" in r_lp.json()), (200, True))
with ctx.as_user(USER):
    readiness = autonomy.check_publish_readiness("missing-campaign", "acc_imp_yt", "missing-job", "missing-clip", user=USER)
check("publish readiness reports the learning policy version without changing the gate",
      ("learning_policy_version" in readiness["checks"], readiness["ok"]), (True, False))
with ctx.as_user(USER):
    ACCS_SAVE = list(ACCS)
with ctx.as_user(USER):
    pass
# operations plan with a saved campaign and connected account
accounts.list_accounts = lambda: [{"id": "acc_imp_yt", "platform": "youtube", "label": "YouTube", "name": "Imp YT"}]
try:
    with ctx.as_user(USER):
        opl = operations.plan(account="acc_imp_yt", user=USER)
    check("the operations plan shows the applied learning policy state",
          (len(opl["accounts"]), "learning_policy" in opl["accounts"][0],
           opl["accounts"][0]["learning_policy"]["version"] >= 1), (1, True, True))
finally:
    accounts.list_accounts = real_list_accounts

# ================================================================ 5. warm-up planner
with ctx.as_user(USER):
    accounts._put({"id": "warm_new", "platform": "tiktok", "name": "@new_account", "added": NOW - 2 * 86400})
    accounts._put({"id": "warm_old", "platform": "youtube", "name": "Old channel", "added": NOW - 60 * 86400})
    accounts._put({"id": "warm_exp", "platform": "instagram", "name": "Expired", "added": NOW - 10 * 86400,
                   "needs_reauth": True})
FAKE_WARM = [
    {"id": "warm_new", "platform": "tiktok", "label": "TikTok", "name": "@new_account"},
    {"id": "warm_old", "platform": "youtube", "label": "YouTube", "name": "Old channel"},
    {"id": "warm_exp", "platform": "instagram", "label": "Instagram", "name": "Expired"},
]
accounts.list_accounts = lambda: list(FAKE_WARM)
try:
    with ctx.as_user(USER):
        wp = warmup.plan(user=USER)
    by_id = {a["account"]: a for a in wp["accounts"]}
    check("the warm-up planner gives conservative stages and caps by account age",
          (by_id["warm_new"]["stage"], by_id["warm_new"]["suggested_daily_cap"], by_id["warm_new"]["suggested_min_gap_hours"],
           by_id["warm_old"]["stage"], by_id["warm_old"]["suggested_daily_cap"] >= 1),
          ("new", 1, 24, "steady", True))
    check("suggested caps stay within the owner limits",
          all(a["suggested_daily_cap"] <= min(a["owner_day_limit"], a["owner_max_posts_per_day"]) for a in wp["accounts"]), True)
    check("the warm-up plan flags an expired connection and says no engagement is automated",
          (any("reconnect" in b.lower() for b in by_id["warm_exp"]["blockers"]), "does not" in wp["note"] and "automate" in wp["note"]),
          (True, True))
    r_warm = c.get("/api/warmup")
    r_warm1 = c.get("/api/warmup?account=warm_new")
    r_warm_bad = c.get("/api/warmup?account=missing")
    check("the owner warm-up route works and a missing account is 404",
          (r_warm.status_code, r_warm1.status_code, r_warm_bad.status_code), (200, 200, 404))
    wstate = agenttools.TOOLS.get("warmup_plan", {})
    check("warm-up is offered to agents as a read-only tool",
          (wstate.get("scope"), wstate.get("write")), ("read", False))
    hermes_src = Path("hermes/peakcut_mcp.py").read_text(encoding="utf-8")
    check("the Hermes bridge exposes the warm-up planner", "def peakcut_warmup_plan(" in hermes_src, True)
finally:
    accounts.list_accounts = real_list_accounts

# ================================================================ 6. deployment verification
with ctx.as_user(USER):
    dep = deployment.verify(user=USER)
names = {x["name"]: x for x in dep["checks"]}
check("deployment verification covers config, database, folder, tools, safety and accounts",
      all(n in names for n in ("Configuration", "Database", "Data folder", "Video tools", "Publish mode",
                               "Report and alert channels", "Social accounts")), True)
check("live publishing and external PostgreSQL/container checks are listed as skipped, not run",
      (names["Live publish and OAuth callback"]["status"], names["External PostgreSQL"]["status"]), ("skip", "skip"))
check("deployment output never prints the token key value or a saved account token",
      (os.environ["PEAKCUT_TOKEN_KEY"] not in json.dumps(dep, default=str),
       "ya29." not in json.dumps(dep, default=str)), (True, True))
r_dep = c.get("/api/deployment/verify")
check("the owner deployment route works", (r_dep.status_code, isinstance(r_dep.json().get("checks"), list)), (200, True))
dstate = agenttools.TOOLS.get("deployment_verify", {})
check("deployment verification is offered to agents as read-only",
      (dstate.get("scope"), dstate.get("write"), "def peakcut_deployment_verify(" in Path("hermes/peakcut_mcp.py").read_text(encoding="utf-8")),
      ("read", False, True))

# ================================================================ 7. scheduled supervision alerts and report delivery
sent = []


def fake_send(text):
    sent.append(text)
    return []


real_configured = alert_mod.configured
real_send_fn = alert_mod.send
alert_mod.configured = lambda: True
alert_mod.send = fake_send
try:
    st = {"checked_at": NOW, "counts": {"accounts": 1, "accounts_expired": 1, "runs_stale": 0},
          "revenue": {}, "next_actions": [
              {"priority": "high", "kind": "account_expired", "title": "Reconnect 1 expired account(s)",
               "why": "It needs a new sign-in.", "where": "Settings > Connected accounts"},
              {"priority": "medium", "kind": "learning", "title": "Refresh learning", "why": "x", "where": "y"}]}
    first = operations.supervise(st, USER)
    second = operations.supervise(st, USER)
    check("a new high-priority issue is sent once and then deduplicated",
          (first["sent"], first["kinds"], second["sent"], len(sent)), (1, ["account_expired"], 0, 1))
    check("an alert message names the issue and where the owner fixes it",
          ("Reconnect 1 expired account" in sent[0] and "Settings > Connected accounts" in sent[0]), True)
    rep = operations.send_report(user=USER)
    check("the owner can send the operations report to the configured channels",
          (rep["ok"], rep["configured"], "PeakCut operations report" in sent[-1], "Reconnect" in sent[-1]), (True, True, True, True))
    r_rep = c.post("/api/operations/report", headers=ORIGIN)
    check("the owner report route sends to the configured channels", (r_rep.status_code, r_rep.json().get("ok")), (200, True))
    with ctx.as_user(USER):
        pat = operations.patrol(USER)
    with ctx.as_user(USER):
        saved_ops = operations._read_saved()
    check("a patrol includes supervision results and preserves saved alert state",
          (pat.get("ok"), "alerts" in pat, "alerted" in saved_ops), (True, True, True))
finally:
    alert_mod.configured = real_configured
    alert_mod.send = real_send_fn
alert_mod.configured = lambda: False
try:
    unsent = operations.send_report(user=USER)
    r_unsent = c.post("/api/operations/report", headers=ORIGIN)
    check("without Discord or Telegram the report is not sent and says why",
          (unsent["ok"], unsent["configured"], "not sent" in unsent["message"].lower(),
           r_unsent.status_code, r_unsent.json().get("ok")), (False, False, True, 200, False))
finally:
    alert_mod.configured = real_configured

# ---- status and reports include expired connections, stale runs and learning alerts
accounts.list_accounts = lambda: list(FAKE_WARM)
try:
    with ctx.as_user(USER):
        status_now = operations.status(USER)
        report_text = operations.report_text(status_now)
        digest = posting.digest_text()
    with ctx.as_user(USER):
        import sqlalchemy as sa
        stale_id = "stale" + str(int(NOW))
        with db.engine.begin() as conn:
            conn.execute(sa.insert(db.agent_runs).values(
                id=stale_id, user_id=USER, goal="stale run", account="warm_old", state="running", stage="make",
                target="{}", job_id="", reason="", stop_requested=False,
                created_at=NOW - 90000, updated_at=NOW - 8 * 3600, ended_at=None))
        st2 = operations.status(USER)
        txt2 = operations.report_text(st2)
finally:
    accounts.list_accounts = real_list_accounts
check("operations status counts expired connections and stale runs",
      (st2["counts"]["accounts_expired"] >= 1, st2["counts"]["runs_stale"] >= 1), (True, True))
check("the plain report names expired connections and stale runs",
      ("Expired connections" in txt2 and "Stale runs" in txt2), True)
check("the daily digest includes the operations report", "PeakCut operations report" in digest, True)
check("new supervision actions appear in the owner action list",
      any(a["kind"] == "account_expired" for a in st2["next_actions"]) and
      any(a["kind"] == "run_stale" for a in st2["next_actions"]), True)

# ---- UI strings and no agent write bypass for the new tools
page = c.get("/app/agents").text
check("the dashboard shows check-links, warm-up, learning apply/rollback, deployment and send-report controls",
      all(x in page for x in ("agsrcinspect", "agsrccheck", "agWarmup", "aglearnapply", "aglearnrollback",
                              "agdeploy", "agsendreport", "Check links", "Warm-up planner", "Deployment check",
                              "/api/deployment/verify", "/api/warmup", "/api/learning/policy",
                              "/api/sources/check", "/api/operations/report")), True)
check("the campaign page has a rules file upload control", "data-rulefile" in page and "/rules/file" in page, True)
token = c.post("/api/agents/tokens", json={"label": "Imp reader", "scopes": ["read"]}, headers=ORIGIN).json()["token"]
tools = {t["name"]: t for t in c.get("/api/agent/v1/tools", headers={"X-Agent-Token": token}).json()["tools"]}
check("the new read tools are offered and change nothing",
      [(tools.get(n, {}).get("permission"), tools.get(n, {}).get("changes_something"))
       for n in ("warmup_plan", "deployment_verify")], [("read", False), ("read", False)])
check("no agent tool exists for source checks, rules uploads, learning changes or sending reports",
      not any(n in tools for n in ("sources_check", "rules_upload", "learning_apply", "learning_rollback",
                                   "operations_report", "deployment_write")), True)
check("existing sources_discover tool arguments are unchanged for agents",
      sorted(tools.get("sources_discover", {}).get("arguments", [])), ["campaign_key", "limit"])
blocked = [c.post(f"/api/my-campaigns/{MKEY}/rules/file", json={"filename": "x.txt", "content_base64": "eA=="},
                  headers={**ORIGIN, "X-Agent-Token": token}).status_code,
           c.post("/api/sources/check", json={"url": YT_REF}, headers={**ORIGIN, "X-Agent-Token": token}).status_code,
           c.post("/api/operations/report", headers={**ORIGIN, "X-Agent-Token": token}).status_code]
check("an agent token is refused on the new owner-only write routes", blocked, [403, 403, 403])

# ---- summary
print()
shutil.rmtree(DATA, ignore_errors=True)
if fails:
    print(f"{len(fails)} failed: " + "; ".join(fails))
    sys.exit(1)
print("All improvement checks passed.")
