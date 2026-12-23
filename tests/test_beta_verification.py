"""Beta release verification without real providers.

Covers the offline release gates that other test files do not cover in one place:
  1. Migration 0008 on a database that already has rows, and its rollback/re-apply.
  2. One reusable connect link for YouTube, Instagram, TikTok and Twitch: two accounts,
     reconnect without using a slot, replay rejection, capacity and owner isolation.
  3. Backup/restore drill with encrypted accounts, database, and refusal of secrets.
  4. Secret scan of API responses, public pages and the operational log.

All platform answers are local stand-ins. No real OAuth grant, upload, post or network call is made.
"""
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATA = tempfile.mkdtemp(prefix="pc-beta-verify-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="1", PEAKCUT_PUBLIC_URL="https://clips.example.com",
                  PEAKCUT_VERIFY_EMAIL="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_DRIVE_SYNC="0", PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_AGENT_ACCESS="0",
                  GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", GOOGLE_CLIENT_FILE="",
                  PEAKCUT_IG_APP_ID="", PEAKCUT_IG_APP_SECRET="", PEAKCUT_IG_CONFIG_ID="",
                  PEAKCUT_TIKTOK_CLIENT_KEY="", PEAKCUT_TIKTOK_CLIENT_SECRET="",
                  PEAKCUT_TWITCH_CLIENT_ID="", PEAKCUT_TWITCH_CLIENT_SECRET="",
                  PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
sys.path.insert(0, ".")
import sqlalchemy as sa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from studio import accounts, auth, backup, connect_links, ctx, db, migrations, server  # noqa: E402

fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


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


# ================================================================ 1. migration 0008 with existing rows
mig_dir = tempfile.mkdtemp(prefix="pc-beta-mig-")
mig_eng = sa.create_engine("sqlite:///" + Path(mig_dir, "staging.db").as_posix())
with mig_eng.begin() as c:
    c.execute(sa.text("CREATE TABLE schema_migrations (id VARCHAR(80) PRIMARY KEY, applied_at FLOAT NOT NULL)"))
    for mig in migrations.MIGRATIONS[:7]:
        mig["apply"](c)
        c.execute(sa.text("INSERT INTO schema_migrations (id, applied_at) VALUES (:id, :t)"),
                  {"id": mig["id"], "t": time.time()})
with mig_eng.begin() as c:
    # The old 0007 schema had no idempotency_key; m0007 uses today's table definition, so drop it to imitate that DB.
    c.execute(sa.text("ALTER TABLE publish_jobs DROP COLUMN idempotency_key"))
    c.execute(sa.text("INSERT INTO publish_plans (id, user_id, job_id, clip_id, title, targets, skipped, "
                      "requires_approval, state, approval_id, created_at, updated_at) VALUES "
                      "('plan_old', 'u_old', 'job_old', 'clip_old', 'Old plan', '[]', '[]', 1, 'ready', '', 1.0, 1.0)"))
    c.execute(sa.text("INSERT INTO publish_jobs (id, plan_id, user_id, post_id, account_id, platform, "
                      "scheduled_at, visibility, state, last_error_code, created_at, updated_at) VALUES "
                      "('job_old', 'plan_old', 'u_old', 'post_old', 'yt_old', 'youtube', 10.0, 'private', "
                      "'pending', '', 1.0, 1.0)"))
    cols_before = {row[1] for row in c.execute(sa.text("PRAGMA table_info(publish_jobs)"))}
check("migration 0007 schema has no idempotency_key before 0008", "idempotency_key" in cols_before, False)
applied_now = migrations.run(mig_eng)
status_now = {m["id"]: m["applied"] for m in migrations.status(mig_eng)}
with mig_eng.connect() as c:
    cols_after = {row[1] for row in c.execute(sa.text("PRAGMA table_info(publish_jobs)"))}
    old_row = c.execute(sa.text("SELECT id, post_id, state, idempotency_key FROM publish_jobs WHERE id = 'job_old'")).first()
    plan_row = c.execute(sa.text("SELECT id, title FROM publish_plans WHERE id = 'plan_old'")).first()
check("migration 0008 is the only pending migration applied on the staging DB",
      (applied_now, all(status_now.values()), len(status_now)), (["0008_publish_job_idempotency"], True, 8))
check("migration 0008 adds the idempotency_key column", "idempotency_key" in cols_after, True)
check("existing publish jobs and plans stay readable with an empty idempotency key",
      (tuple(old_row) if old_row else None, tuple(plan_row) if plan_row else None),
      (("job_old", "post_old", "pending", ""), ("plan_old", "Old plan")))
with mig_eng.begin() as c:
    key = "a" * 64
    c.execute(sa.text("UPDATE publish_jobs SET idempotency_key = :k WHERE id = 'job_old'"), {"k": key})
with mig_eng.connect() as c:
    stored = c.execute(sa.text("SELECT idempotency_key FROM publish_jobs WHERE id = 'job_old'")).scalar()
check("a job can store a stable 64-character idempotency key after migration", (stored, len(stored or "")), (key, 64))
rolled = migrations.down(mig_eng, "0008_publish_job_idempotency")
with mig_eng.connect() as c:
    cols_down = {row[1] for row in c.execute(sa.text("PRAGMA table_info(publish_jobs)"))}
    still_readable = c.execute(sa.text("SELECT id, post_id FROM publish_jobs WHERE id = 'job_old'")).first()
check("rollback of 0008 removes only the column and keeps existing rows",
      (rolled, "idempotency_key" in cols_down, tuple(still_readable) if still_readable else None),
      (True, False, ("job_old", "post_old")))
reapplied = migrations.run(mig_eng)
check("0008 re-applies cleanly after rollback",
      (reapplied, [m["id"] for m in migrations.MIGRATIONS][-1], [m["id"] for m in migrations.MIGRATIONS] == sorted(m["id"] for m in migrations.MIGRATIONS)),
      (["0008_publish_job_idempotency"], "0008_publish_job_idempotency", True))
mig_eng.dispose()
shutil.rmtree(mig_dir, ignore_errors=True)

# ================================================================ 2. reusable connect link, all four platforms
db.init()
BASE = "https://clips.example.com"
ORIGIN = {"Origin": BASE}
owner, _ = auth._create("beta-owner@example.com", "Beta Owner", password_hash="x")
with db.engine.begin() as c:
    c.execute(db.users.update().where(db.users.c.id == owner.id).values(is_admin=False))
other, _ = auth._create("beta-other@example.com", "Beta Other", password_hash="x")
owner_cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
owner_cl.cookies.set(auth.COOKIE, auth.start_session(owner.id))
other_cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
other_cl.cookies.set(auth.COOKIE, auth.start_session(other.id))
anon = TestClient(server.app, base_url=BASE, follow_redirects=False)
anon2 = TestClient(server.app, base_url=BASE, follow_redirects=False)

APPS = {"youtube": ("g-client-123.apps", "google-secret-value"),
        "instagram": ("1234567890", "instagram-secret-value"),
        "tiktok": ("awtiktokkey123", "tiktok-secret-value"),
        "twitch": ("tw-client-123", "twitch-secret-value")}
with ctx.as_user(owner.id):
    for plat, (cid, secret) in APPS.items():
        accounts.save_app(plat, cid, secret)


class R:
    def __init__(self, code, data=None, text=None):
        self.status_code, self._d = code, data
        self.text = text if text is not None else json.dumps(data or {})

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


GOOGLE_CODES = {"g1": ("yt-1", "ref-1"), "g2": ("yt-2", "ref-2"), "g3": ("yt-1-new", "ref-1-new")}
CHANNELS = {
    "Bearer yt-1": [{"id": "UC_A1", "snippet": {"title": "Alpha One", "customUrl": "@alphaone"}}],
    "Bearer yt-2": [{"id": "UC_B1", "snippet": {"title": "Beta One", "customUrl": "@betaone"}}],
    "Bearer yt-1-new": [{"id": "UC_A1", "snippet": {"title": "Alpha One", "customUrl": "@alphaone"}}],
}
IG_CODES = {"ig1": ("ig-short-1", "17841"), "ig2": ("ig-short-2", "17842"), "ig3": ("ig-short-1b", "17841")}
IG_LONG = {"ig-short-1": ("ig-long-1", "17841", "acctone", "MEDIA_CREATOR"),
           "ig-short-1b": ("ig-long-1b", "17841", "acctone", "MEDIA_CREATOR"),
           "ig-short-2": ("ig-long-2", "17842", "accttwo", "BUSINESS")}
TT_CODES = {"tt1": ("tt-acc-1", "tt-ref-1", "oid1"), "tt2": ("tt-acc-2", "tt-ref-2", "oid2"),
            "tt3": ("tt-acc-1-new", "tt-ref-1-new", "oid1")}
TT_USERS = {"tt-acc-1": ("ttone", "TT One"), "tt-acc-1-new": ("ttone", "TT One"),
            "tt-acc-2": ("tttwo", "TT Two")}
TW_CODES = {"tw1": ("tw-access-1", "111", "chan1", "Channel One"),
            "tw2": ("tw-access-2", "222", "chan2", "Channel Two"),
            "tw3": ("tw-access-1-new", "111", "chan1", "Channel One")}
TW_USERS = {"tw-access-1": ("111", "chan1", "Channel One"),
            "tw-access-1-new": ("111", "chan1", "Channel One"),
            "tw-access-2": ("222", "chan2", "Channel Two")}
calls = []


def fake_post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    data = data or {}
    calls.append(("POST", url))
    if url == "https://oauth2.googleapis.com/token":
        got = GOOGLE_CODES.get(data.get("code"))
        return R(200, {"access_token": got[0], "refresh_token": got[1], "expires_in": 3600,
                       "scope": accounts.YT_SCOPES}) if got else R(400, {"error": "invalid_grant"})
    if url == "https://oauth2.googleapis.com/revoke":
        return R(200, {})
    if url == "https://api.instagram.com/oauth/access_token":
        got = IG_CODES.get(data.get("code"))
        return R(200, {"data": [{"access_token": got[0], "user_id": got[1],
                                 "permissions": "instagram_business_basic,instagram_business_content_publish"}]}) if got else R(400, {"error_message": "bad code"})
    if url == accounts.TT + "/oauth/token/":
        got = TT_CODES.get(data.get("code"))
        if not got:
            return R(400, {"error": {"code": "bad", "message": "bad code"}})
        return R(200, {"access_token": got[0], "refresh_token": got[1], "expires_in": 7200,
                       "open_id": got[2], "scope": "user.info.basic,video.publish", "error": {"code": "ok"}})
    if url == accounts.TT + "/oauth/revoke/":
        return R(200, {})
    if url.endswith("/post/publish/creator_info/query/"):
        tok = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        got = TT_USERS.get(tok)
        return R(200, {"data": {"creator_username": got[0], "creator_nickname": got[1],
                                "privacy_level_options": ["SELF_ONLY"]}, "error": {"code": "ok"}}) if got else R(401, {"error": {"code": "access_token_invalid"}})
    if url == "https://id.twitch.tv/oauth2/token":
        got = TW_CODES.get(data.get("code"))
        return R(200, {"access_token": got[0], "refresh_token": "tw-refresh-" + got[0], "expires_in": 3600,
                       "scope": "user:read:email"}) if got else R(400, {"error": "invalid_grant"})
    if url == "https://id.twitch.tv/oauth2/revoke":
        return R(200, {})
    return R(404, {})


def fake_get(url, params=None, headers=None, timeout=None):
    calls.append(("GET", url))
    if url.endswith("/youtube/v3/channels"):
        return R(200, {"items": CHANNELS.get(headers.get("Authorization", ""), [])})
    if url == "https://graph.instagram.com/access_token":
        got = IG_LONG.get(params.get("access_token"))
        return R(200, {"access_token": got[0], "expires_in": 5183944}) if got else R(400, {"error": {"message": "bad token"}})
    if url == "https://graph.instagram.com/me":
        tok = headers.get("Authorization", "").removeprefix("Bearer ")
        got = next((v for v in IG_LONG.values() if v[0] == tok), None)
        return R(200, {"user_id": got[1], "username": got[2], "account_type": got[3]}) if got else R(401, {"error": {"message": "bad token"}})
    if url == adapters_twitch_users():
        tok = headers.get("Authorization", "").removeprefix("Bearer ")
        got = TW_USERS.get(tok)
        return R(200, {"data": [{"id": got[0], "login": got[1], "display_name": got[2]}]}) if got else R(401, {"error": "invalid token"})
    return R(404, {})


def adapters_twitch_users():
    from studio import adapters
    return adapters.TWITCH_HELIX + "/users"


accounts.httpx.post, accounts.httpx.get = fake_post, fake_get
secret_values = [v for pair in APPS.values() for v in pair] + [
    "yt-1", "yt-1-new", "ref-1", "ref-1-new", "ig-short-1", "ig-long-1b", "ig-long-2",
    "tt-acc-1", "tt-ref-1", "tt-acc-1-new", "tt-acc-2", "tw-access-1", "tw-access-1-new", "tw-access-2",
    "tw-refresh-tw-access-1"]
collected_text = []


def record(resp):
    try:
        collected_text.append(resp.text)
    except Exception:
        pass
    return resp


r = owner_cl.post("/api/connect-links", json={"label": "Beta test link", "platforms": list(APPS),
                                               "expires_hours": 24, "max_connections": 10}, headers=ORIGIN)
check("owner creates one reusable link for all four platforms",
      (r.status_code, sorted(r.json()["link"]["platforms"]), r.json()["link"]["status"]),
      (200, ["instagram", "tiktok", "twitch", "youtube"], "active"))
link = r.json()["link"]
link_token = urlparse(r.json()["url"]).path.rsplit("/", 1)[-1]
link_path = "/connect/" + link_token
link_id = link["id"]


LAST_STATE = {}


def link_start(client, platform):
    rr = record(client.get(f"{link_path}/start/{platform}"))
    loc = urlparse(rr.headers.get("location", ""))
    state = parse_qs(loc.query).get("state", [""])[0]
    if state:
        LAST_STATE[platform] = state
    return rr, loc, state


def yt_connect(client, code, account_ids):
    rr, loc, state = link_start(client, "youtube")
    if rr.status_code != 303 or not state:
        return 0
    back = record(client.get("/oauth/youtube/callback", params={"code": code, "state": state}))
    query = parse_qs(urlparse(back.headers.get("location", "")).query)
    pid = (query.get("review") or [""])[0]
    if not pid:
        return 0
    confirm = record(client.post(link_path + "/confirm", data={"pending_id": pid, "account_ids": account_ids},
                                 headers=ORIGIN))
    return confirm.status_code


def direct_connect(client, platform, code):
    rr, loc, state = link_start(client, platform)
    if rr.status_code != 303 or not state:
        return 0
    back = record(client.get(f"/oauth/{platform}/callback", params={"code": code, "state": state}))
    return back.status_code


# YouTube: account 1 in browser profile 1, account 2 in profile 2, then reconnect account 1
check("YouTube account 1 connects through the shared link", yt_connect(anon, "g1", ["yt_UC_A1"]), 303)
check("YouTube account 2 connects through the same link in a second profile", yt_connect(anon2, "g2", ["yt_UC_B1"]), 303)
yt_saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json() if a["platform"] == "youtube"}
check("both YouTube channels are separate accounts", sorted(yt_saved), ["yt_UC_A1", "yt_UC_B1"])
with ctx.as_user(owner.id):
    accounts.set_limits("yt_UC_A1", daily_cap=3, min_gap_min=45)
    accounts.set_campaign_eligibility("yt_UC_A1", ["camp-yt"])
    accounts.set_paused("yt_UC_A1", True)
    accounts.set_approved("yt_UC_A1", True)
    accounts.link_brand_kit("yt_UC_A1", "kit-yt", "camp-yt", "ready")
yt_connect(anon, "g3", ["yt_UC_A1"])
yt_state_replay = LAST_STATE["youtube"]
with ctx.as_user(owner.id):
    yt_raw = accounts.get("yt_UC_A1")
yt_safe = next(a for a in owner_cl.get("/api/accounts").json() if a["id"] == "yt_UC_A1")
check("YouTube reconnect refreshes the token, keeps settings and kit, and adds no slot",
      (yt_raw.get("access_token") == "yt-1-new",
       yt_safe["limits"], yt_safe["campaign_eligibility"]["allowlist"], yt_safe["paused"],
       yt_safe["approved_for_live"], [k["id"] for k in yt_safe["brand_kits"]],
       next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == link_id)["connections"]),
      (True, {"daily_cap": 3, "min_gap_min": 45}, ["camp-yt"], True, True, ["kit-yt"], 2))
with ctx.as_user(owner.id):
    accounts.set_paused("yt_UC_A1", False)
before_replay = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
replay = record(anon.get("/oauth/youtube/callback", params={"code": "g2", "state": yt_state_replay}))
check("a reused YouTube link OAuth state is refused and saves nothing",
      (replay.status_code, "error" in replay.headers.get("location", "").lower(),
       sorted(a["id"] for a in owner_cl.get("/api/accounts").json()) == before_replay), (303, True, True))

# Instagram
check("Instagram account 1 connects through the link", direct_connect(anon, "instagram", "ig1"), 303)
check("Instagram account 2 connects through the same link", direct_connect(anon2, "instagram", "ig2"), 303)
ig_saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json() if a["platform"] == "instagram"}
check("both Instagram accounts are separate", (sorted(ig_saved), ig_saved.get("ig_17841", {}).get("name"),
                                                ig_saved.get("ig_17842", {}).get("name")),
      (["ig_17841", "ig_17842"], "@acctone", "@accttwo"))
with ctx.as_user(owner.id):
    accounts.set_limits("ig_17841", daily_cap=2, min_gap_min=15)
    accounts.set_campaign_eligibility("ig_17841", ["camp-ig"])
    accounts.set_paused("ig_17841", True)
    accounts.set_approved("ig_17841", True)
    accounts.link_brand_kit("ig_17841", "kit-ig", "camp-ig", "ready")
direct_connect(anon, "instagram", "ig3")
ig_replay_state = LAST_STATE["instagram"]
with ctx.as_user(owner.id):
    ig_raw = accounts.get("ig_17841")
ig_safe = next(a for a in owner_cl.get("/api/accounts").json() if a["id"] == "ig_17841")
check("Instagram reconnect refreshes the token, keeps settings and kit, and adds no slot",
      (ig_raw.get("token") == "ig-long-1b",
       ig_safe["limits"], ig_safe["campaign_eligibility"]["allowlist"], ig_safe["paused"],
       ig_safe["approved_for_live"], [k["id"] for k in ig_safe["brand_kits"]],
       next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == link_id)["connections"]),
      (True, {"daily_cap": 2, "min_gap_min": 15}, ["camp-ig"], True, True, ["kit-ig"], 4))
with ctx.as_user(owner.id):
    accounts.set_paused("ig_17841", False)
replay = record(anon.get("/oauth/instagram/callback", params={"code": "ig2", "state": ig_replay_state}))
check("a reused Instagram link OAuth state is refused", (replay.status_code,
      "error" in replay.headers.get("location", "").lower()), (303, True))

# TikTok
check("TikTok account 1 connects through the link", direct_connect(anon, "tiktok", "tt1"), 303)
check("TikTok account 2 connects through the same link", direct_connect(anon2, "tiktok", "tt2"), 303)
tt_saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json() if a["platform"] == "tiktok"}
check("both TikTok accounts are separate", (sorted(tt_saved), tt_saved.get("tt_oid1", {}).get("name"),
                                              tt_saved.get("tt_oid2", {}).get("name")),
      (["tt_oid1", "tt_oid2"], "@ttone", "@tttwo"))
with ctx.as_user(owner.id):
    accounts.set_limits("tt_oid1", daily_cap=4, min_gap_min=30)
    accounts.set_campaign_eligibility("tt_oid1", ["camp-tt"])
    accounts.set_paused("tt_oid1", True)
    accounts.set_approved("tt_oid1", True)
    accounts.link_brand_kit("tt_oid1", "kit-tt", "camp-tt", "ready")
direct_connect(anon, "tiktok", "tt3")
tt_replay_state = LAST_STATE["tiktok"]
with ctx.as_user(owner.id):
    tt_raw = accounts.get("tt_oid1")
tt_safe = next(a for a in owner_cl.get("/api/accounts").json() if a["id"] == "tt_oid1")
check("TikTok reconnect refreshes the token, keeps settings and kit, and adds no slot",
      (tt_raw.get("access_token") == "tt-acc-1-new",
       tt_safe["limits"], tt_safe["campaign_eligibility"]["allowlist"], tt_safe["paused"],
       tt_safe["approved_for_live"], [k["id"] for k in tt_safe["brand_kits"]],
       next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == link_id)["connections"]),
      (True, {"daily_cap": 4, "min_gap_min": 30}, ["camp-tt"], True, True, ["kit-tt"], 6))
with ctx.as_user(owner.id):
    accounts.set_paused("tt_oid1", False)
replay = record(anon.get("/oauth/tiktok/callback", params={"code": "tt2", "state": tt_replay_state}))
check("a reused TikTok link OAuth state is refused", (replay.status_code,
      "error" in replay.headers.get("location", "").lower()), (303, True))

# Twitch
check("Twitch channel 1 connects through the link", direct_connect(anon, "twitch", "tw1"), 303)
check("Twitch channel 2 connects through the same link", direct_connect(anon2, "twitch", "tw2"), 303)
tw_saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json() if a["platform"] == "twitch"}
check("both Twitch channels are separate accounts", (sorted(tw_saved), tw_saved.get("tw_111", {}).get("name"),
                                                       tw_saved.get("tw_222", {}).get("name")),
      (["tw_111", "tw_222"], "Channel One", "Channel Two"))
with ctx.as_user(owner.id):
    accounts.set_limits("tw_111", daily_cap=5, min_gap_min=60)
    accounts.set_campaign_eligibility("tw_111", ["camp-tw"])
    accounts.set_paused("tw_111", True)
    accounts.set_approved("tw_111", True)
    accounts.link_brand_kit("tw_111", "kit-tw", "camp-tw", "ready")
direct_connect(anon, "twitch", "tw3")
tw_replay_state = LAST_STATE["twitch"]
with ctx.as_user(owner.id):
    tw_raw = accounts.get("tw_111")
tw_safe = next(a for a in owner_cl.get("/api/accounts").json() if a["id"] == "tw_111")
check("Twitch reconnect refreshes the token, keeps settings and kit, and adds no slot",
      (tw_raw.get("access_token") == "tw-access-1-new",
       tw_safe["limits"], tw_safe["campaign_eligibility"]["allowlist"], tw_safe["paused"],
       tw_safe["approved_for_live"], [k["id"] for k in tw_safe["brand_kits"]],
       next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == link_id)["connections"]),
      (True, {"daily_cap": 5, "min_gap_min": 60}, ["camp-tw"], True, True, ["kit-tw"], 8))
with ctx.as_user(owner.id):
    accounts.set_paused("tw_111", False)
replay = record(anon.get("/oauth/twitch/callback", params={"code": "tw2", "state": tw_replay_state}))
check("a reused Twitch link OAuth state is refused", (replay.status_code,
      "error" in replay.headers.get("location", "").lower()), (303, True))

# link capacity, remaining slots, owner isolation, revoke and expiry
link_row = next(l for l in owner_cl.get("/api/connect-links").json()["links"] if l["id"] == link_id)
page = record(anon.get(link_path))
check("link shows 8 connected accounts, 2 remaining slots and all four platform names",
      (link_row["connections"], link_row["max_connections"] - link_row["connections"],
       "Accounts left on this link: 2" in page.text, "Connect YouTube" in page.text,
       "Connect Instagram" in page.text, "Connect TikTok" in page.text, "Connect Twitch" in page.text),
      (8, 2, True, True, True, True, True))
check("another signed-in user sees neither the link nor the accounts",
      (other_cl.get("/api/connect-links").json()["links"], other_cl.get("/api/accounts").json()), ([], []))
wrong_del = other_cl.delete("/api/accounts/yt_UC_A1", headers=ORIGIN)
wrong_app = other_cl.put("/api/accounts/yt_UC_A1/approved", json={"approved": False}, headers=ORIGIN)
with ctx.as_user(owner.id):
    still_owner = accounts.get("yt_UC_A1")
check("a wrong-workspace account ID cannot be changed or disconnected by another user",
      (wrong_del.status_code, wrong_del.json().get("disconnected"), wrong_app.status_code, bool(still_owner),
       still_owner.get("approved_for_live")), (200, False, 404, True, True))
before_bad_cb = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
_, _, bad_state = link_start(anon, "youtube")
bad_cb = record(anon.get("/oauth/youtube/callback", params={"code": "g-bad", "state": bad_state}))
check("a failed provider callback returns a clear error and saves nothing",
      (bad_cb.status_code, "error" in bad_cb.headers.get("location", "").lower(),
       sorted(a["id"] for a in owner_cl.get("/api/accounts").json()) == before_bad_cb), (303, True, True))
check("allowed platforms are enforced on the link",
      owner_cl.post("/api/connect-links", json={"platforms": ["youtube"]}, headers=ORIGIN).status_code, 200)
r = owner_cl.post("/api/connect-links", json={"platforms": ["youtube", "twitch"]}, headers=ORIGIN)
small = r.json()["link"]
small_token = urlparse(r.json()["url"]).path.rsplit("/", 1)[-1]
loc = urlparse(anon.get(f"/connect/{small_token}/start/instagram").headers.get("location", ""))
check("a YouTube/Twitch link refuses an Instagram sign-in", (loc.path, "error" in parse_qs(loc.query)),
      (f"/connect/{small_token}", True))

# full link: max_connections 1
r = owner_cl.post("/api/connect-links", json={"label": "One seat", "platforms": ["twitch"], "max_connections": 1},
                  headers=ORIGIN)
one = r.json()["link"]
one_token = urlparse(r.json()["url"]).path.rsplit("/", 1)[-1]
one_path = "/connect/" + one_token
st = parse_qs(urlparse(anon.get(f"{one_path}/start/twitch").headers.get("location", "")).query)["state"][0]
anon.get("/oauth/twitch/callback", params={"code": "tw1", "state": st})
full_start = anon.get(f"{one_path}/start/twitch")
full_loc = urlparse(full_start.headers.get("location", ""))
check("a full link refuses another connection with a limit error",
      (full_start.status_code, full_loc.path, "limit" in full_loc.query.lower()), (303, one_path, True))

# revoke and expiry
r = owner_cl.post("/api/connect-links", json={"label": "Revoke", "platforms": ["twitch"], "max_connections": 5},
                  headers=ORIGIN)
rev = r.json()["link"]
rev_token = urlparse(r.json()["url"]).path.rsplit("/", 1)[-1]
rev_path = "/connect/" + rev_token
st_rev = parse_qs(urlparse(anon.get(f"{rev_path}/start/twitch").headers.get("location", "")).query)["state"][0]
owner_cl.delete(f"/api/connect-links/{rev['id']}", headers=ORIGIN)
before_rev = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
rev_cb = anon.get("/oauth/twitch/callback", params={"code": "tw2", "state": st_rev})
rev_start = anon.get(f"{rev_path}/start/twitch")
check("a revoked link refuses start and callback and saves nothing",
      (rev_cb.status_code, "connect_error" in rev_cb.headers.get("location", ""), rev_start.status_code,
       "error" in parse_qs(urlparse(rev_start.headers.get("location", "")).query),
       sorted(a["id"] for a in owner_cl.get("/api/accounts").json()) == before_rev), (303, True, 303, True, True))
r = owner_cl.post("/api/connect-links", json={"label": "Expire", "platforms": ["twitch"], "expires_hours": 1,
                                               "max_connections": 5}, headers=ORIGIN)
exp = r.json()["link"]
exp_token = urlparse(r.json()["url"]).path.rsplit("/", 1)[-1]
exp_path = "/connect/" + exp_token
lf = Path(DATA, "connect_links.json")
raw_links = json.loads(lf.read_text(encoding="utf-8"))
for row in raw_links["links"]:
    if row["id"] == exp["id"]:
        row["expires_at"] = time.time() - 5
lf.write_text(json.dumps(raw_links), encoding="utf-8")
exp_start = anon.get(f"{exp_path}/start/twitch")
exp_loc = urlparse(exp_start.headers.get("location", ""))
check("an expired link page says expired and start is refused",
      (anon.get(exp_path).status_code, "expired" in anon.get(exp_path).text.lower(), exp_start.status_code,
       "expired" in exp_loc.query.lower()), (200, True, 303, True))

# no tokens in responses, pages or the operational log
api_text = " | ".join([owner_cl.get("/api/accounts").text, owner_cl.get("/api/connect-links").text,
                       " ".join(collected_text), (Path(DATA, "logs", "ops.jsonl").read_text(encoding="utf-8")
                                                 if Path(DATA, "logs", "ops.jsonl").exists() else "")])
leaked = [s for s in secret_values if s in api_text]
check("no raw provider token, client secret or ciphertext reaches API responses, pages or logs",
      (leaked, "fernet:" in api_text), ([], False))
with ctx.as_user(owner.id):
    raw_disk = (accounts._dir() / "accounts.json").read_text(encoding="utf-8")
check("saved accounts on disk encrypt every provider token",
      any(t in raw_disk for t in ("yt-1-new", "ig-long-1b", "tt-acc-1-new", "tw-access-1-new")), False)

# ================================================================ 3. backup and restore drill
bk_dir = Path(tempfile.mkdtemp(prefix="pc-beta-bk-"))
made = backup.create(out_dir=bk_dir)
with zipfile.ZipFile(made["archive"]) as z:
    names = z.namelist()
    manifest = json.loads(z.read("manifest.json"))
ver = backup.verify(made["archive"])
restore_dir = Path(tempfile.mkdtemp(prefix="pc-beta-restore-"))
restored = backup.restore(made["archive"], restore_dir)
restored_accounts = restore_dir / "users" / owner.id / "accounts" / "accounts.json"
restored_links = restore_dir / "connect_links.json"
con = sqlite3.connect(str(restore_dir / "peakcut.db"))
try:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    mig_rows = [r[0] for r in con.execute("SELECT id FROM schema_migrations ORDER BY id")]
    cols = {r[1] for r in con.execute("PRAGMA table_info(publish_jobs)")}
    integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
finally:
    con.close()
check("backup zip contains the database and state files but no .env, token key or logs",
      (made["ok"], "db.sqlite" in names, any(n.endswith("accounts.json") for n in names),
       any(n.endswith("connect_links.json") for n in names),
       not any(".env" in n or "token_key" in n.lower() or n.startswith("logs/") or "/logs/" in n for n in names)),
      (True, True, True, True, True))
check("backup verifies checksums and SQLite integrity", (ver["ok"], ver["errors"]), (True, []))
original_accounts = (Path(DATA) / "users" / owner.id / "accounts" / "accounts.json").read_bytes()
check("restore writes into an empty folder and keeps the database, migrations, idempotency column and encrypted accounts",
      (restored["ok"], integrity, "publish_jobs" in tables, "0008_publish_job_idempotency" in mig_rows,
       "idempotency_key" in cols, restored_accounts.is_file(), restored_links.is_file(),
       restored_accounts.is_file() and restored_accounts.read_bytes() == original_accounts),
      (True, "ok", True, True, True, True, True, True))
bad_zip = bk_dir / "tampered.zip"
with zipfile.ZipFile(bad_zip, "w") as z:
    z.writestr("manifest.json", json.dumps({"files": [{"path": "data/x.json", "size": 1, "sha256": "0" * 64}]}))
    z.writestr("data/x.json", "tampered")
rejected = ""
try:
    backup.restore(bad_zip, Path(tempfile.mkdtemp(prefix="pc-beta-badrestore-")))
except Exception as e:  # noqa: BLE001
    rejected = str(e)
check("a tampered backup fails verification and restore refuses it",
      (backup.verify(bad_zip)["ok"], "not pass verification" in rejected), (False, True))


shutil.rmtree(bk_dir, ignore_errors=True)
shutil.rmtree(restore_dir, ignore_errors=True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
db.engine.dispose()
shutil.rmtree(DATA, ignore_errors=True)
sys.exit(1 if fails else 0)
