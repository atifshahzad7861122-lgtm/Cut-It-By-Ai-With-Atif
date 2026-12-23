"""Bulk connect links and multi-account management (Phases A-D).

Every platform answer is a local stand-in. No real OAuth grant, account, post or network call is made.
Covers: secure link storage and views, public page without dashboard login, repeat OAuth for YouTube,
Instagram and TikTok through one server app, duplicate reconnect preserving settings, link expiry/revoke/limit,
link-scoped state checks, owner isolation, bulk limits/campaigns/pause/disconnect, and secret redaction.
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

DATA = tempfile.mkdtemp(prefix="pc-bulk-")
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
from studio import accounts, approvals, auth, config, connect_links, ctx, db, jobs, posting, server  # noqa: E402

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


def person(email, admin=False):
    u, _ = auth._create(email, email.split("@")[0], password_hash="x")
    if admin:
        with db.engine.begin() as c:
            c.execute(db.users.update().where(db.users.c.id == u.id).values(is_admin=True))
    cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
    cl.cookies.set(auth.COOKIE, auth.start_session(u.id))
    return u, cl


owner, owner_cl = person("owner@example.com", admin=True)
other, other_cl = person("other@example.com")
other_admin, other_admin_cl = person("admin2@example.com", admin=True)
anon = TestClient(server.app, base_url=BASE, follow_redirects=False)
with ctx.as_user(owner.id):
    accounts.save_app("youtube", "g-client-123.apps", "google-secret-value")
    accounts.save_app("instagram", "1234567890", "instagram-secret-value")
    accounts.save_app("tiktok", "awtiktokkey123", "tiktok-secret-value")


class R:
    def __init__(self, code, data=None, headers=None, text=None):
        self.status_code, self._d, self.headers = code, data, headers or {}
        self.text = text if text is not None else json.dumps(data or {})

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


calls = []
GOOGLE_CODES = {"g1": ("yt-1", "ref-1"), "g2": ("yt-2", "ref-2"), "g3": ("yt-3", "ref-3")}
CHANNELS = {
    "Bearer yt-1": [{"id": "UC_A1", "snippet": {"title": "Alpha One", "customUrl": "@alphaone"}},
                    {"id": "UC_A2", "snippet": {"title": "Alpha Two", "customUrl": "@alphatwo"}}],
    "Bearer yt-2": [{"id": "UC_B1", "snippet": {"title": "Beta One", "customUrl": "@betaone"}}],
    "Bearer yt-3": [{"id": "UC_A1", "snippet": {"title": "Alpha One", "customUrl": "@alphaone"}}],
}
IG_CODES = {"ig1": ("ig-short-1", "17841"), "ig2": ("ig-short-2", "17842")}
IG_LONG = {"ig-short-1": ("ig-long-1", "17841", "acctone", "MEDIA_CREATOR"),
           "ig-short-2": ("ig-long-2", "17842", "accttwo", "BUSINESS")}
TT_CODES = {"tt1": ("tt-acc-1", "tt-ref-1", "oid1", "ttone", "TT One"),
            "tt2": ("tt-acc-2", "tt-ref-2", "oid2", "tttwo", "TT Two")}


def post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    calls.append(("POST", url, data or json or {}, headers or {}))
    if url == "https://oauth2.googleapis.com/token":
        access, refresh = GOOGLE_CODES.get(data.get("code"), ("", ""))
        if not access:
            return R(400, {"error": "invalid_grant"})
        return R(200, {"access_token": access, "refresh_token": refresh, "expires_in": 3600, "scope": accounts.YT_SCOPES})
    if url == "https://oauth2.googleapis.com/revoke":
        return R(200, {})
    if url == "https://api.instagram.com/oauth/access_token":
        short, uid = IG_CODES.get(data.get("code"), ("", ""))
        if not short:
            return R(400, {"error_message": "bad code"})
        return R(200, {"data": [{"access_token": short, "user_id": uid, "permissions": "instagram_business_basic,instagram_business_content_publish"}]})
    if url.endswith("/oauth/token/"):
        got = TT_CODES.get(data.get("code"))
        if not got:
            return R(400, {"error": {"code": "bad", "message": "bad code"}})
        access, refresh, oid, _, _ = got
        return R(200, {"access_token": access, "refresh_token": refresh, "expires_in": 7200, "open_id": oid,
                       "scope": "user.info.basic,video.publish", "error": {"code": "ok"}})
    if url.endswith("/post/publish/creator_info/query/"):
        tok = headers.get("Authorization", "").removeprefix("Bearer ")
        row = next((v for v in TT_CODES.values() if v[0] == tok), None)
        if not row:
            return R(401, {"error": {"code": "access_token_invalid", "message": "not valid"}})
        return R(200, {"data": {"creator_username": row[3], "creator_nickname": row[4],
                                "privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]}, "error": {"code": "ok"}})
    return R(404, {})


def get(url, params=None, headers=None, timeout=None):
    calls.append(("GET", url, params or {}, headers or {}))
    if url.endswith("/youtube/v3/channels"):
        return R(200, {"items": CHANNELS.get(headers.get("Authorization", ""), [])})
    if url == "https://graph.instagram.com/access_token":
        got = IG_LONG.get(params.get("access_token"))
        return R(200, {"access_token": got[0], "expires_in": 5183944}) if got else R(400, {"error": {"message": "bad token"}})
    if url == "https://graph.instagram.com/me":
        tok = headers.get("Authorization", "").removeprefix("Bearer ")
        got = next((v for v in IG_LONG.values() if v[0] == tok), None)
        return R(200, {"user_id": got[1], "username": got[2], "account_type": got[3]}) if got else R(401, {"error": {"message": "bad token"}})
    return R(404, {})


accounts.httpx.post, accounts.httpx.get = post, get


def link_file():
    return Path(DATA) / "connect_links.json"


def rows_file():
    return json.loads(link_file().read_text(encoding="utf-8"))


def edit_link(link_id, **changes):
    data = rows_file()
    for row in data["links"]:
        if row["id"] == link_id:
            row.update(changes)
    link_file().write_text(json.dumps(data, indent=1), encoding="utf-8")


def start(token, platform):
    r = anon.get(f"/connect/{token}/start/{platform}")
    return r, urlparse(r.headers.get("location", ""))


def state_of(r):
    return parse_qs(urlparse(r.headers["location"]).query).get("state", [""])[0]


def link_token(url):
    return urlparse(url).path.rsplit("/", 1)[-1]


# ---- 1. creating and listing links (owner only, no secrets stored in plain text)
check("bulk link APIs need a signed-in owner", anon.get("/api/connect-links").status_code, 401)
check("a bad platform is refused", owner_cl.post("/api/connect-links", json={"platforms": ["myspace"]}, headers=ORIGIN).status_code, 400)
check("an expiry over 7 days is refused", owner_cl.post("/api/connect-links", json={"expires_hours": 200}, headers=ORIGIN).status_code, 400)
check("a limit over 500 is refused", owner_cl.post("/api/connect-links", json={"max_connections": 501}, headers=ORIGIN).status_code, 400)
r = owner_cl.post("/api/connect-links", json={"label": "Team phones", "platforms": ["youtube", "instagram", "tiktok"],
                                               "expires_hours": 24, "max_connections": 50}, headers=ORIGIN)
check("owner makes one link for all three platforms", (r.status_code, r.json()["link"]["status"], r.json()["url"].startswith(BASE + "/connect/")), (200, "active", True))
main = r.json()["link"]
main_token = link_token(main["url"])
main_path = "/connect/" + main_token
raw_file = link_file().read_text(encoding="utf-8")
check("the raw link token is not stored in plain text", (main_token in raw_file, "fernet:" in raw_file), (False, True))
check("link JSON stores a hash, not the token as a field", ("token_hash" in raw_file, main_token in raw_file), (True, False))
listed = owner_cl.get("/api/connect-links").json()["links"]
check("the owner list hides token hash, ciphertext and owner id",
      any(k in json.dumps(listed) for k in ("token_hash", "token_enc", owner.id)), False)
check("another person does not see the owner's links", other_cl.get("/api/connect-links").json()["links"], [])
check("another person cannot turn off the owner's link", other_cl.delete(f"/api/connect-links/{main['id']}", headers=ORIGIN).status_code, 404)

# ---- 2. public page works in a browser with no dashboard login and shows no secrets
page = anon.get(main_path)
check("public connect page opens without sign-in", (page.status_code, "Connect YouTube" in page.text,
                                                      "Connect Instagram" in page.text, "Connect TikTok" in page.text), (200, True, True, True))
check("public page says it can repeat for more accounts", "Connect another account" in page.text, True)
check("public page never shows owner, app secrets or tokens",
      any(x in page.text for x in (owner.email, "google-secret-value", "instagram-secret-value", "tiktok-secret-value", "token_hash")), False)
check("a made-up link token is not found", anon.get("/connect/" + "x" * 43).status_code, 404)
check("public page is never cached", page.headers.get("cache-control"), "private, no-store")

# ---- 3. YouTube through the link: chooser, pending confirmation, many channels, repeat
r, loc = start(main_token, "youtube")
q = parse_qs(loc.query)
check("link OAuth uses the shared server app and Google account chooser",
      (r.status_code, loc.netloc, q.get("client_id"), "select_account" in q.get("prompt", [""])[0], q.get("access_type")),
      (303, "accounts.google.com", ["g-client-123.apps"], True, ["offline"]))
yt_state = q["state"][0]
check("the OAuth state is random and is not the link token", (yt_state != main_token, len(yt_state) >= 32), (True, True))
check("the OAuth state is not stored in plain text", yt_state in link_file().read_text(encoding="utf-8"), False)
back = anon.get("/oauth/youtube/callback", params={"code": "g1", "state": yt_state})
loc2 = urlparse(back.headers["location"])
pid = parse_qs(loc2.query).get("review", [""])[0]
check("YouTube callback returns to the public link page for confirmation", (back.status_code, loc2.path, bool(pid)), (303, main_path, True))
check("no YouTube account is saved before confirmation", owner_cl.get("/api/accounts").json(), [])
review = anon.get(main_path, params={"review": pid})
check("review page lists both channels and a confirm form",
      (review.status_code, "Alpha One" in review.text, "Alpha Two" in review.text, "Confirm and connect" in review.text,
       "Use another account" in review.text, "yt-refresh" in review.text), (200, True, True, True, True, False))
r = anon.post(main_path + "/confirm", data={"pending_id": pid, "account_ids": ["yt_UC_A1", "yt_UC_A2"]}, headers=ORIGIN)
check("public confirm saves two channels and returns to the link page",
      (r.status_code, urlparse(r.headers["location"]).path, parse_qs(urlparse(r.headers["location"]).query).get("connected")),
      (303, main_path, ["youtube"]))
saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
check("both channels are separate connections in the owner's workspace",
      (sorted(saved), saved["yt_UC_A1"]["name"], saved["yt_UC_A2"]["name"], saved["yt_UC_A1"]["platform"]),
      (["yt_UC_A1", "yt_UC_A2"], "Alpha One", "Alpha Two", "youtube"))
page2 = anon.get(main_path, params={"connected": "youtube"})
check("link page says connected and shows another-account action",
      ("Alpha One" in page2.text, "Connect another account" in page2.text, "Connect YouTube" in page2.text), (True, True, True))
check("link records two connected accounts", owner_cl.get("/api/connect-links").json()["links"][0]["connections"], 2)

# a second Google account adds a channel without overwriting the old two
r, _ = start(main_token, "youtube")
back = anon.get("/oauth/youtube/callback", params={"code": "g2", "state": state_of(r)})
pid2 = parse_qs(urlparse(back.headers["location"]).query)["review"][0]
anon.post(main_path + "/confirm", data={"pending_id": pid2, "account_ids": ["yt_UC_B1"]}, headers=ORIGIN)
saved = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
check("a second Google sign-in adds Beta One and preserves the first two channels",
      (sorted(saved), owner_cl.get("/api/connect-links").json()["links"][0]["connections"]),
      (["yt_UC_A1", "yt_UC_A2", "yt_UC_B1"], 3))

# reconnect the same channel through the link: settings stay, count does not grow
with ctx.as_user(owner.id):
    accounts.set_limits("yt_UC_A1", daily_cap=3, min_gap_min=45)
    accounts.set_campaign_eligibility("yt_UC_A1", ["camp-1"])
    accounts.set_paused("yt_UC_A1", True)
r, _ = start(main_token, "youtube")
back = anon.get("/oauth/youtube/callback", params={"code": "g3", "state": state_of(r)})
pid3 = parse_qs(urlparse(back.headers["location"]).query)["review"][0]
anon.post(main_path + "/confirm", data={"pending_id": pid3, "account_ids": ["yt_UC_A1"]}, headers=ORIGIN)
now = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
with ctx.as_user(owner.id):
    raw_a1 = accounts.get("yt_UC_A1")
check("reconnect updates the sign-in but keeps limits, campaigns and pause",
      (raw_a1["access_token"], raw_a1["limits"], raw_a1["allowed_campaigns"], raw_a1["paused"]),
      ("yt-3", {"daily_cap": 3, "min_gap_min": 45}, ["camp-1"], True))
check("reconnect does not double-count the same account", owner_cl.get("/api/connect-links").json()["links"][0]["connections"], 3)
check("a second person's dashboard still sees no accounts", other_cl.get("/api/accounts").json(), [])

# ---- 4. Instagram and TikTok through the same link, two accounts each; repeat signs in existing account
r, loc = start(main_token, "instagram")
check("link Instagram uses Instagram's own login page", (r.status_code, loc.netloc), (303, "www.instagram.com"))
back = anon.get("/oauth/instagram/callback", params={"code": "ig1#_", "state": state_of(r)})
check("Instagram first account connects and returns to the link page", (back.status_code, "connected=instagram" in back.headers["location"]), (303, True))
r, _ = start(main_token, "instagram")
anon.get("/oauth/instagram/callback", params={"code": "ig2", "state": state_of(r)})
r, loc = start(main_token, "tiktok")
q = parse_qs(loc.query)
check("link TikTok forces the authorization page and asks for posting",
      (r.status_code, loc.netloc, q.get("client_key"), q.get("scope"), q.get("disable_auto_auth")),
      (303, "www.tiktok.com", ["awtiktokkey123"], ["user.info.basic,video.publish"], ["1"]))
back = anon.get("/oauth/tiktok/callback", params={"code": "tt1", "state": state_of(r)})
check("TikTok first account connects and returns to the link page", (back.status_code, "connected=tiktok" in back.headers["location"]), (303, True))
r, _ = start(main_token, "tiktok")
anon.get("/oauth/tiktok/callback", params={"code": "tt2", "state": state_of(r)})
names = sorted(a["name"] for a in owner_cl.get("/api/accounts").json())
check("all seven accounts across three platforms are connected separately",
      (names, owner_cl.get("/api/connect-links").json()["links"][0]["connections"]),
      (["@acctone", "@accttwo", "@ttone", "@tttwo", "Alpha One", "Alpha Two", "Beta One"], 7))
check("account names appear on the link page, but no access tokens do",
      (lambda t: ("@acctone" in t, "ig-long-1" not in t, "tt-acc-1" not in t))(anon.get(main_path).text), (True, True, True))

# ---- 5. link limit, expiry, revoke, made-up and reused state
r = owner_cl.post("/api/connect-links", json={"label": "One only", "platforms": ["youtube"], "expires_hours": 1,
                                               "max_connections": 1}, headers=ORIGIN)
one = r.json()["link"]
one_token = link_token(one["url"])
one_path = "/connect/" + one_token
r, _ = start(one_token, "youtube")
back = anon.get("/oauth/youtube/callback", params={"code": "g1", "state": state_of(r)})
one_pid = parse_qs(urlparse(back.headers["location"]).query)["review"][0]
anon.post(one_path + "/confirm", data={"pending_id": one_pid, "account_ids": ["yt_UC_A1"]}, headers=ORIGIN)
full_page = anon.get(one_path)
check("a one-account link shows its limit after one account", (full_page.status_code, "account limit" in full_page.text, "Connect YouTube" in full_page.text), (200, True, False))
r, loc = start(one_token, "youtube")
check("a full link refuses another sign-in", (r.status_code, loc.path, "error" in parse_qs(loc.query)), (303, one_path, True))
r, _ = start(one_token, "instagram")
check("a link refuses platforms it was not made for", (r.status_code, "error" in parse_qs(urlparse(r.headers["location"]).query)), (303, True))

# selecting more channels than the link has room for is refused before saving
r = owner_cl.post("/api/connect-links", json={"label": "Room one", "platforms": ["youtube"], "max_connections": 1}, headers=ORIGIN)
room = r.json()["link"]; room_token = link_token(room["url"]); room_path = "/connect/" + room_token
r, _ = start(room_token, "youtube")
back = anon.get("/oauth/youtube/callback", params={"code": "g1", "state": state_of(r)})
room_pid = parse_qs(urlparse(back.headers["location"]).query)["review"][0]
bad = anon.post(room_path + "/confirm", data={"pending_id": room_pid, "account_ids": ["yt_UC_A1", "yt_UC_A2"]}, headers=ORIGIN)
check("confirming two channels when the link has room for one is refused", (bad.status_code, "error" in parse_qs(urlparse(bad.headers["location"]).query)), (303, True))
check("...and the pending confirmation stays available to choose fewer channels",
      (anon.get(room_path, params={"review": room_pid}).status_code, "Alpha One" in anon.get(room_path, params={"review": room_pid}).text), (200, True))
good = anon.post(room_path + "/confirm", data={"pending_id": room_pid, "account_ids": ["yt_UC_A2"]}, headers=ORIGIN)
check("choosing one channel fits the link", (good.status_code, "connected=youtube" in good.headers["location"]), (303, True))
check("room link records one account", next(x for x in owner_cl.get("/api/connect-links").json()["links"] if x["id"] == room["id"])["connections"], 1)

# expiry
r = owner_cl.post("/api/connect-links", json={"label": "Short", "expires_hours": 1, "max_connections": 10}, headers=ORIGIN)
exp = r.json()["link"]; exp_token = link_token(exp["url"]); exp_path = "/connect/" + exp_token
edit_link(exp["id"], expires_at=time.time() - 5)
p = anon.get(exp_path)
r, loc = start(exp_token, "instagram")
check("an expired link page says expired and refuses new sign-in", (p.status_code, "expired" in p.text, r.status_code, loc.path, "error" in parse_qs(loc.query)), (200, True, 303, exp_path, True))
# expired right before callback
r = owner_cl.post("/api/connect-links", json={"label": "Almost", "expires_hours": 1, "max_connections": 10}, headers=ORIGIN)
alm = r.json()["link"]; alm_token = link_token(alm["url"]); alm_path = "/connect/" + alm_token
r, _ = start(alm_token, "youtube")
alm_state = state_of(r)
edit_link(alm["id"], expires_at=time.time() - 5)
before_calls = len(calls)
back = anon.get("/oauth/youtube/callback", params={"code": "g2", "state": alm_state})
check("an expired link refuses the callback before exchanging the code",
      (back.status_code, urlparse(back.headers["location"]).path, "error" in parse_qs(urlparse(back.headers["location"]).query),
       any(c[1] == "https://oauth2.googleapis.com/token" for c in calls[before_calls:])), (303, alm_path, True, False))

# revoke
r = owner_cl.post("/api/connect-links", json={"label": "Revoke me", "expires_hours": 2, "max_connections": 10}, headers=ORIGIN)
rev = r.json()["link"]; rev_token = link_token(rev["url"]); rev_path = "/connect/" + rev_token
r, _ = start(rev_token, "tiktok")
rev_state = state_of(r)
rv = owner_cl.delete(f"/api/connect-links/{rev['id']}", headers=ORIGIN)
p = anon.get(rev_path)
r2, loc2 = start(rev_token, "tiktok")
before_accounts = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
anon.get("/oauth/tiktok/callback", params={"code": "tt1", "state": rev_state})
after_accounts = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
check("a revoked link says turned off, refuses start and callback, and changes no accounts",
      (rv.status_code, p.status_code, "turned off" in p.text, r2.status_code, loc2.path, "error" in parse_qs(loc2.query),
       before_accounts == after_accounts), (200, 200, True, 303, rev_path, True, True))

# made-up, reused and wrong-platform state
before_accounts = sorted(a["id"] for a in owner_cl.get("/api/accounts").json())
bad = anon.get("/oauth/instagram/callback", params={"code": "ig1", "state": "made-up-state-value-0000000000000000"})
check("a made-up state on a public callback saves nothing", (bad.status_code, sorted(a["id"] for a in owner_cl.get("/api/accounts").json()) == before_accounts), (303, True))
r = owner_cl.post("/api/connect-links", json={"label": "State test", "max_connections": 10}, headers=ORIGIN)
st = r.json()["link"]; st_token = link_token(st["url"]); st_path = "/connect/" + st_token
r, _ = start(st_token, "tiktok")
s1 = state_of(r)
used = anon.get("/oauth/tiktok/callback", params={"code": "tt1", "state": s1})
reuse = anon.get("/oauth/tiktok/callback", params={"code": "tt2", "state": s1})
check("a link OAuth state works once and a reused state fails",
      ("connected=tiktok" in used.headers["location"],
       not parse_qs(urlparse(reuse.headers.get("location", "")).query).get("connected")), (True, True))

# ---- 6. bulk multi-account management
r = owner_cl.post("/api/accounts/bulk", json={"action": "limits", "account_ids": ["yt_UC_A1", "yt_UC_A2", "missing"],
                                               "daily_cap": 2, "min_gap_min": 30}, headers=ORIGIN)
b = r.json()
accs = {a["id"]: a for a in owner_cl.get("/api/accounts").json()}
check("bulk limits update every chosen account and skip missing ones",
      (r.status_code, b["updated_count"], b["skipped"], accs["yt_UC_A1"]["limits"], accs["yt_UC_A2"]["limits"]),
      (200, 2, ["missing"], {"daily_cap": 2, "min_gap_min": 30}, {"daily_cap": 2, "min_gap_min": 30}))
check("unknown id is skipped and bad action is refused",
      (owner_cl.post("/api/accounts/bulk", json={"action": "launch", "account_ids": ["yt_UC_A1"]}, headers=ORIGIN).status_code,
       owner_cl.post("/api/accounts/bulk", json={"action": "pause", "account_ids": []}, headers=ORIGIN).status_code), (400, 400))
ig_id = next(a["id"] for a in accs.values() if a["name"] == "@acctone")
r = owner_cl.post("/api/accounts/bulk", json={"action": "eligibility", "account_ids": [ig_id], "campaigns": ["camp-2"]}, headers=ORIGIN)
check("bulk campaign assignment saves the allowlist", (r.status_code, r.json()["updated"][0]["campaign_eligibility"]["allowlist"]), (200, ["camp-2"]))
r = owner_cl.post("/api/accounts/bulk", json={"action": "pause", "account_ids": [ig_id, "yt_UC_B1"]}, headers=ORIGIN)
with ctx.as_user(owner.id):
    paused_ok = (accounts.get(ig_id)["paused"], accounts.get("yt_UC_B1")["paused"],
                 accounts.eligible_for_campaign(ig_id, "camp-2"), accounts.eligible_for_campaign("yt_UC_B1", "anything"))
check("bulk pause stops new campaign posts for the chosen accounts only",
      (r.status_code, paused_ok, next(a["paused"] for a in owner_cl.get("/api/accounts").json() if a["id"] == "yt_UC_A2")),
      (200, (True, True, False, False), False))
r = owner_cl.post("/api/accounts/bulk", json={"action": "resume", "account_ids": [ig_id]}, headers=ORIGIN)
with ctx.as_user(owner.id):
    resumed = (accounts.get(ig_id)["paused"], accounts.eligible_for_campaign(ig_id, "camp-2"), accounts.get("yt_UC_B1")["paused"])
check("bulk resume wakes only the chosen account", (r.status_code, resumed), (200, (False, True, True)))
check("only the owner can bulk-disconnect their account",
      (other_cl.post("/api/accounts/bulk", json={"action": "disconnect", "account_ids": [ig_id]}, headers=ORIGIN).json()["updated_count"],
       any(a["id"] == ig_id for a in owner_cl.get("/api/accounts").json())), (0, True))
ig2_id = next(a["id"] for a in owner_cl.get("/api/accounts").json() if a["name"] == "@accttwo")
r = owner_cl.post("/api/accounts/bulk", json={"action": "disconnect", "account_ids": [ig2_id, "yt_UC_A2"]}, headers=ORIGIN)
left = {a["id"] for a in owner_cl.get("/api/accounts").json()}
check("bulk disconnect removes only the selected accounts", (r.status_code, r.json()["updated_count"], ig2_id not in left, "yt_UC_A2" not in left, "yt_UC_A1" in left), (200, 2, True, True, True))
check("account tokens never reach the accounts API", any(t in owner_cl.get("/api/accounts").text for t in ("yt-3", "ref-3", "ig-long-1", "tt-acc-1")), False)
check("another user's link list never contains the owner's link token", main_token in other_cl.get("/api/connect-links").text, False)

# ---- 7. a platform kept to testers only: only an admin makes and runs its links
r = other_cl.post("/api/connect-links", json={"label": "Made before close", "platforms": ["tiktok"], "max_connections": 5}, headers=ORIGIN)
pre = r.json()["link"]; pre_token = link_token(pre["url"]); pre_path = "/connect/" + pre_token
with ctx.as_user(owner.id):
    accounts.save_app("tiktok", "awtiktokkey123", "tiktok-secret-value", opened=False)
check("the platform is now kept to testers only", accounts.app_open("tiktok"), False)
r = other_cl.post("/api/connect-links", json={"label": "Closed one", "platforms": ["youtube", "tiktok"]}, headers=ORIGIN)
check("a normal user cannot make a link for a tester-only platform", (r.status_code, "testers only" in r.text), (400, True))
r = other_cl.post("/api/connect-links", json={"label": "Open only", "platforms": ["youtube"]}, headers=ORIGIN)
open_link = r.json()["link"]; open_token = link_token(open_link["url"])
check("...and can still make a link for an open platform", r.status_code, 200)
r = owner_cl.post("/api/connect-links", json={"label": "Admin testers", "platforms": ["tiktok"], "max_connections": 5}, headers=ORIGIN)
admin_closed = r.json()["link"]; closed_token = link_token(admin_closed["url"]); closed_path = "/connect/" + closed_token
check("an admin can make a link for the tester-only platform", (r.status_code, admin_closed["platforms"]), (200, ["tiktok"]))
check("the public page does not offer a tester-only platform to visitors", "Connect TikTok" not in anon.get(closed_path).text, True)
check("...but the admin sees its Connect button on their own link page", "Connect TikTok" in owner_cl.get(closed_path).text, True)
r, loc = start(closed_token, "tiktok")
check("a visitor cannot start a tester-only platform through a link",
      (r.status_code, loc.path, "error" in parse_qs(loc.query)), (303, closed_path, True))
r, loc = start(pre_token, "tiktok")
check("a normal user's link from before the close cannot start the tester-only platform",
      (r.status_code, loc.path, "error" in parse_qs(loc.query)), (303, pre_path, True))
r = other_cl.get(f"/connect/{closed_token}/start/tiktok")
check("a signed-in normal user cannot start it either",
      (r.status_code, "error" in parse_qs(urlparse(r.headers["location"]).query)), (303, True))
r = owner_cl.get(f"/connect/{pre_token}/start/tiktok")
check("not even an admin can run a tester-only link made by a normal user",
      (r.status_code, urlparse(r.headers["location"]).path, "error" in parse_qs(urlparse(r.headers["location"]).query)),
      (303, pre_path, True))
r = other_admin_cl.get(f"/connect/{closed_token}/start/tiktok")
check("a different admin cannot run another admin's tester-only link",
      (r.status_code, "error" in parse_qs(urlparse(r.headers["location"]).query)), (303, True))
r = owner_cl.get(f"/connect/{closed_token}/start/tiktok")
loc = urlparse(r.headers["location"])
check("an admin can start the tester-only platform",
      (r.status_code, loc.netloc, parse_qs(loc.query).get("client_key")), (303, "www.tiktok.com", ["awtiktokkey123"]))
bad = anon.get("/oauth/tiktok/callback", params={"code": "tt1", "state": parse_qs(loc.query)["state"][0]})
check("its callback without the admin signed in is refused",
      (bad.status_code, urlparse(bad.headers["location"]).path, "error" in parse_qs(urlparse(bad.headers["location"]).query)),
      (303, closed_path, True))
r = owner_cl.get(f"/connect/{closed_token}/start/tiktok")
good = owner_cl.get("/oauth/tiktok/callback", params={"code": "tt1", "state": state_of(r)})
check("the admin's callback connects and returns to the link page",
      (good.status_code, urlparse(good.headers["location"]).path, "connected=tiktok" in good.headers["location"]),
      (303, closed_path, True))
r, loc = start(open_token, "youtube")
check("open platforms still work through a normal user's link while another platform is closed",
      (r.status_code, loc.netloc), (303, "accounts.google.com"))
with ctx.as_user(owner.id):
    accounts.save_app("tiktok", "awtiktokkey123", "tiktok-secret-value", opened=True)
check("opening the platform again lets normal users make links for it",
      other_cl.post("/api/connect-links", json={"platforms": ["tiktok"]}, headers=ORIGIN).status_code, 200)

# ---- 8. paused accounts get no new posts and are held at publish time
with ctx.as_user(owner.id):
    accounts.set_paused("yt_UC_A1", True)
    accounts.set_paused("yt_UC_B1", False)
    job = jobs.create({"type": "file", "path": "", "name": "paused.mp4"}, {}, enqueue=False)
    jdir = Path(job["dir"])
    (jdir / "clips").mkdir(parents=True, exist_ok=True)
    clips = []
    for i in range(3):
        (jdir / "clips" / f"p{i}.mp4").write_bytes(b"fake")
        clips.append({"id": f"p{i}", "status": "done", "file": f"p{i}.mp4", "cover": f"p{i}.jpg",
                      "title": f"Paused clip {i}", "start": 0, "end": 20, "score": 90, "made_at": time.time()})
    job["clips"], job["status"], job["campaign"] = clips, "done", "camp-1"
    jobs.save(job)
    made_campaign = posting.enqueue(job, clips[0], ["yt_UC_A1", "yt_UC_B1"])
check("paused accounts are skipped for a campaign post",
      sorted(p["account"] for p in made_campaign), ["yt_UC_B1"])
with ctx.as_user(owner.id):
    job2 = jobs.create({"type": "file", "path": "", "name": "plain.mp4"}, {}, enqueue=False)
    jd2 = Path(job2["dir"])
    (jd2 / "clips").mkdir(parents=True, exist_ok=True)
    (jd2 / "clips" / "p1.mp4").write_bytes(b"fake")
    clip2 = {"id": "p1", "status": "done", "file": "p1.mp4", "cover": "p1.jpg", "title": "Plain clip",
             "start": 0, "end": 20, "score": 90, "made_at": time.time()}
    job2["clips"], job2["status"] = [clip2], "done"
    jobs.save(job2)
    made_plain = posting.enqueue(job2, clip2, ["yt_UC_A1", "yt_UC_B1"])
check("paused accounts are skipped for a post with no campaign too",
      sorted(p["account"] for p in made_plain), ["yt_UC_B1"])
with ctx.as_user(owner.id):
    accounts.set_paused("yt_UC_A1", False)
    job3 = jobs.create({"type": "file", "path": "", "name": "hold.mp4"}, {}, enqueue=False)
    jd3 = Path(job3["dir"])
    (jd3 / "clips").mkdir(parents=True, exist_ok=True)
    (jd3 / "clips" / "p2.mp4").write_bytes(b"fake")
    clip3 = {"id": "p2", "status": "done", "file": "p2.mp4", "cover": "p2.jpg", "title": "Held clip",
             "start": 0, "end": 20, "score": 90, "made_at": time.time()}
    job3["clips"], job3["status"] = [clip3], "done"
    jobs.save(job3)
    held_q = posting.enqueue(job3, clip3, ["yt_UC_A1"])
    accounts.set_paused("yt_UC_A1", True)
    approvals.auto_approve(job3["id"], "p2", accounts="yt_UC_A1", note="paused test", user=owner.id)
    posting._post(held_q[0])
held_post = held_q[0] if held_q else {}
check("a queued post is held with a clear reason while its account is paused",
      (held_post.get("status"), held_post.get("error_code"), "paused" in (held_post.get("error") or "").lower()),
      ("scheduled", "ACCOUNT_PAUSED", True))
check("bulk limits refuse a fractional daily cap",
      owner_cl.post("/api/accounts/bulk", json={"action": "limits", "account_ids": ["yt_UC_A1"],
                                                  "daily_cap": 2.5}, headers=ORIGIN).status_code, 400)

# ---- 9. public page shows remaining slots from the full count, not only the 20 listed
r = owner_cl.post("/api/connect-links", json={"label": "Many", "platforms": ["youtube"], "max_connections": 22},
                  headers=ORIGIN)
many = r.json()["link"]; many_token = link_token(many["url"])
with ctx.as_user(owner.id):
    connect_links.record_accounts(many["id"], [{"id": f"yt_many_{i}", "platform": "youtube",
                                                "provider_account_id": f"many_{i}", "name": f"Many {i}"}
                                               for i in range(21)])
many_page = anon.get("/connect/" + many_token)
check("accounts left uses the full connection count after the 20 shown",
      "Accounts left on this link: 1" in many_page.text, True)

print("ALL PASSED" if not fails else f"{len(fails)} failed")
db.engine.dispose()
shutil.rmtree(DATA, ignore_errors=True)
sys.exit(1 if fails else 0)
