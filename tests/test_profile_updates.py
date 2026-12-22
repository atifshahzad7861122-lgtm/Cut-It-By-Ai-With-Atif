"""Owner-approved YouTube profile updates through official API shapes only, with a local HTTP stand-in.

Covers dry-run current/proposed values, per-field owner approval, successful verified update, missing OAuth scope,
rejected kit, stale rules/preview/current value, wrong account/platform/owner, unknown rights/policy conflict,
partial success, API refusal, unconfirmed response and timeout. Nothing leaves this machine: `httpx` is replaced by
a fake that records every call; no real account is read or changed.
"""
import atexit
import copy
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-profile-")
atexit.register(lambda: shutil.rmtree(DATA, ignore_errors=True))
os.environ.update(PEAKCUT_DATA=DATA, DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_VERIFY_EMAIL="0",
                  # test-only key so fake tokens never depend on this computer's key store
                  PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.pop("PEAKCUT_BRANDING_MCP", None)
os.environ.pop("PEAKCUT_BRANDSYSTEM_MCP", None)
sys.path.insert(0, ".")
from fastapi.testclient import TestClient  # noqa: E402
from studio import accounts, agenttools, auth, brand_kits, campaign_rules, creators, ctx, db, profile_updates, server, templates  # noqa: E402

db.init()
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else "   got " + repr(got)))
    ok or fails.append(n)


def raises(fn, exc=Exception, text=""):
    try:
        fn()
        return "no error"
    except exc as e:
        return str(e) if text in str(e) else "wrong: " + str(e)


BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
ctx.set_uid(USER)                       # direct helper calls in this single-thread test run as the local owner
SCOPES_FULL = " ".join([accounts.YT_SCOPES, accounts.YT_PROFILE_SCOPE])
ACCT = "yt_UC123"
ACCT2 = "yt_UC999"
BIO_OLD = "Old channel bio."
BIO_NEW = "New short clips bio from the approved kit."

RULES = {"duration": "20-45", "aspect_ratio": "9:16", "captions": True, "watermark": {"text": "@BigCamp"},
         "hashtags": ["BigCamp", "ad"], "cta": "Follow for more", "mentions": ["BigCamp"], "disclosure": "#ad",
         "prohibited": ["scam"], "rights": "allowed", "platforms": ["YouTube"]}
REQUIRED = {"duration": True, "aspect_ratio": True, "captions": True, "watermark": True, "hashtags": True}
_seq = [0]


class R:
    def __init__(self, code, data=None, text=None):
        self.status_code = code
        self._d = data
        self.text = text if text is not None else json.dumps(data)
        self.headers = {}

    def json(self):
        if self._d is None:
            raise ValueError("no json")
        return copy.deepcopy(self._d)


STATE = {
    "calls": [],
    "channel": {
        "channel": {"title": "Old Channel Title", "description": BIO_OLD, "country": "US", "defaultLanguage": "en",
                    "keywords": "old keys", "trackingAnalyticsAccountId": "", "unsubscribedTrailer": ""},
        "image": {"bannerExternalUrl": "https://yt3.googleusercontent.com/old-banner.png",
                  "bannerMobileImageUrl": "https://yt3.googleusercontent.com/old-mobile.png"},
    },
    "mode": {},
}
BANNER_URL = "https://yt3.googleusercontent.com/new-banner.png"


def reset(**mode):
    STATE["calls"].clear()
    STATE["mode"] = dict(mode)
    STATE["channel"] = {
        "channel": {"title": "Old Channel Title", "description": BIO_OLD, "country": "US", "defaultLanguage": "en",
                    "keywords": "old keys", "trackingAnalyticsAccountId": "", "unsubscribedTrailer": ""},
        "image": {"bannerExternalUrl": "https://yt3.googleusercontent.com/old-banner.png",
                  "bannerMobileImageUrl": "https://yt3.googleusercontent.com/old-mobile.png"},
    }


def fake_get(url, params=None, headers=None, timeout=None):
    STATE["calls"].append(("GET", url, copy.deepcopy(params or {})))
    if url == profile_updates.YT_CHANNELS:
        if STATE["mode"].get("get_status"):
            return R(STATE["mode"]["get_status"], {"error": {"message": "channel read refused"}})
        return R(200, {"items": [{"id": "UC123", "brandingSettings": copy.deepcopy(STATE["channel"])}]})
    return R(404, {})


def fake_put(url, params=None, json=None, headers=None, timeout=None, content=None):
    STATE["calls"].append(("PUT", url, copy.deepcopy(params or {}), copy.deepcopy(json)))
    if STATE["mode"].get("put_timeout"):
        raise profile_updates.httpx.TimeoutException("timed out")
    if STATE["mode"].get("put_status"):
        return R(STATE["mode"]["put_status"], {"error": {"message": "description refused"}})
    if url == profile_updates.YT_CHANNELS and isinstance(json, dict):
        bs = json.get("brandingSettings") or {}
        if "image" in bs and not bs.get("channel"):
            return R(400, {"error": {"message": "brandingSettings.image needs channel properties"}})
        if "channel" in bs:
            STATE["channel"]["channel"].update(copy.deepcopy(bs["channel"]))
        if "image" in bs:
            STATE["channel"].setdefault("image", {}).update(copy.deepcopy(bs["image"]))
        resp = copy.deepcopy(STATE["channel"])
        if STATE["mode"].get("verify_mismatch"):
            resp["channel"]["description"] = "A value other than the proposed one"
        return R(200, {"id": "UC123", "brandingSettings": resp})
    return R(404, {})


def fake_post(url, data=None, json=None, headers=None, params=None, timeout=None, content=None):
    STATE["calls"].append(("POST", url, copy.deepcopy(params or {}), len(content or b"")))
    if url == "https://oauth2.googleapis.com/token":
        if STATE["mode"].get("refresh_fail"):
            return R(400, {"error": "invalid_grant", "error_description": "Token has been expired or revoked."})
        return R(200, {"access_token": "refreshed-access", "expires_in": 3600, "scope": SCOPES_FULL})
    if url == profile_updates.YT_BANNER_UPLOAD:
        if STATE["mode"].get("upload_timeout"):
            raise profile_updates.httpx.TimeoutException("upload timed out")
        if STATE["mode"].get("upload_status"):
            return R(STATE["mode"]["upload_status"], {"error": {"message": "banner upload refused"}})
        if content[:8] != b"\x89PNG\r\n\x1a\n":
            return R(400, {"error": {"message": "not a PNG"}})
        return R(200, {"url": BANNER_URL, "kind": "youtube#channelBannerResource"})
    return R(404, {})


accounts.httpx.get, accounts.httpx.put, accounts.httpx.post = fake_get, fake_put, fake_post


def writes():
    return [c for c in STATE["calls"] if c[0] in ("PUT", "POST") and not (c[1] == "https://oauth2.googleapis.com/token")]


def save_account(aid=ACCT, name="Test Channel", platform="youtube", scope=SCOPES_FULL, expires=None, refresh="fake-refresh"):
    with ctx.as_user(USER):
        accounts._put({"id": aid, "platform": platform, "name": name, "added": time.time(),
                       "access_token": "fake-access", "refresh_token": refresh,
                       "scope": scope, "expires": (time.time() + 3600) if expires is None else expires})


def new_campaign(platforms=None):
    _seq[0] += 1
    with ctx.as_user(USER):
        camp, _ = creators.lib_add({"name": "Profile campaign " + str(_seq[0]), "brief": "Use #BigCamp and say the name."})
        creators.lib_edit(camp["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                        "hashtags": ["BigCamp"], "ready": True})
        fields = copy.deepcopy(RULES)
        if platforms is not None:
            fields["platforms"] = platforms
        campaign_rules.save(camp["key"], {"fields": fields, "required": copy.deepcopy(REQUIRED)})
        return camp["key"]


def make_kit(account_id=ACCT, bio=BIO_NEW, platform="", platforms=None, approve=True, reject=False):
    key = new_campaign(platforms=platforms)
    with ctx.as_user(USER):
        kit = brand_kits.create(key, account_id=account_id, platform=platform,
                                owner_input={"display_name": "Big Highlights", "handle": "@bighighlights", "bio": bio})
        if approve and not reject:
            brand_kits.approve(kit["id"], note="looks right")
        elif reject:
            brand_kits.reject(kit["id"], note="not this one")
        return kit


def tamper(kit_id, fn):
    d = brand_kits._read()
    fn(d["kits"][kit_id])
    brand_kits._write(d)


# ---- 1. capability matrix and docs/source verify the old report claims again
cap = brand_kits.PROFILE_CAPABILITIES
yt, ig, tt, unk = cap["youtube"], cap["instagram"], cap["tiktok"], cap["unknown"]
check("YouTube display name and handle are not assumed supported",
      (yt["fields"]["display_name"]["status"], yt["fields"]["display_name"]["peakcut_status"],
       yt["fields"]["handle"]["status"], yt["fields"]["handle"]["peakcut_status"]),
      ("unsupported", "unsupported", "unsupported", "unsupported"))
check("YouTube bio and banner are separate supported fields with PeakCut adapters",
      (yt["fields"]["bio"]["status"], yt["fields"]["bio"]["peakcut_status"],
       yt["fields"]["banner"]["status"], yt["fields"]["banner"]["peakcut_status"], yt["api_fields"]),
      ("supported", "supported", "supported", "supported", ["bio", "banner"]))
check("YouTube avatar stays not verified and manual only",
      (yt["fields"]["avatar"]["status"], yt["fields"]["avatar"]["peakcut_status"], "avatar" in yt["manual_only_fields"]),
      ("not_verified", "unsupported", True))
check("YouTube profile-edit scope requirement is documented per field",
      (all(accounts.YT_PROFILE_SCOPE in yt["fields"][f]["required_scopes"] for f in ("bio", "banner")),
       accounts.YT_PROFILE_SCOPE == "https://www.googleapis.com/auth/youtube.force-ssl"),
      (True, True))
check("Normal YouTube Connect scopes stay unchanged and do not include profile edit",
      ("youtube.force-ssl" in accounts.YT_SCOPES, "youtube.upload" in accounts.YT_SCOPES, "youtube.readonly" in accounts.YT_SCOPES),
      (False, True, True))
check("Instagram has separate field entries, all unsupported, with official evidence URLs",
      (sorted(ig["fields"]), all(v["status"] == "unsupported" and v["peakcut_status"] == "unsupported" and v["url"].startswith("https://developers.facebook.com")
                                 for v in ig["fields"].values())),
      (["avatar", "banner", "bio", "display_name", "handle"], True))
check("TikTok has separate field entries, all unsupported, with official evidence URLs",
      (sorted(tt["fields"]), all(v["status"] == "unsupported" and v["peakcut_status"] == "unsupported" and v["url"].startswith("https://developers.tiktok.com")
                                 for v in tt["fields"].values())),
      (["avatar", "banner", "bio", "display_name", "handle"], True))
check("Unknown platform fields stay not verified", all(v["status"] == "not_verified" for v in unk["fields"].values()), True)
steps = accounts.youtube_profile_reauth_steps()
check("Owner reauthorization steps explain explicit scope and reconnect, not automatic escalation",
      (any("does not add profile-edit permission by itself" in s for s in steps), any("youtube.force-ssl" in s for s in steps),
       any("/oauth/youtube/start?profile=1" in s for s in steps)), (True, True, True))
check("Agent tools expose no write tool for profile updates or brand kits (only the existing read-only branding view)",
      [t["name"] for t in agenttools.catalogue() if t["changes_something"] and ("profile" in t["name"] or "brand" in t["name"])], [])

# ---- 2. dry-run preview: target account, current/proposed values, source, rules version, no write
reset()
save_account()
kit = make_kit()
with ctx.as_user(USER):
    preview = profile_updates.dry_run(kit["id"])
pu = preview["profile_update"]
byf = {x["field"]: x for x in pu["fields"]}
check("dry-run shows target account, platform and kit/rules versions",
      (pu["status"], pu["target_account"]["id"], pu["target_account"]["name"], pu["platform"],
       pu["campaign"]["rules_version"], preview["campaign"]["rules_version"], pu["kit"]["hash"]),
      ("preview", ACCT, "Test Channel", "youtube", preview["campaign"]["rules_version"], preview["campaign"]["rules_version"], kit["kit_hash"]))
check("dry-run shows current and proposed bio with brand-kit source and campaign rule version",
      (byf["bio"]["current"], byf["bio"]["proposed"], byf["bio"]["source_kit_field"], byf["bio"]["source_provenance"],
       byf["bio"]["campaign_rules_version"], byf["bio"]["status"]),
      (BIO_OLD, BIO_NEW, "bio", "owner input", preview["campaign"]["rules_version"], "proposed"))
check("dry-run shows banner current URL, proposed preview asset, source fields and 2560x1440 size",
      (byf["banner"]["current"].endswith("old-banner.png"), byf["banner"]["proposed"], byf["banner"]["asset"]["name"],
       byf["banner"]["asset"]["width"], byf["banner"]["asset"]["height"], byf["banner"]["asset"]["mime"],
       byf["banner"]["source_kit_field"], byf["banner"]["status"]),
      (True, "Generated preview: youtube_banner.png", "youtube_banner.png", 2560, 1440, "image/png",
       "display_name, handle, bio, palette", "proposed"))
check("dry-run says OAuth scope is present and no fields are sent",
      (pu["oauth"]["update_ok"], pu["oauth"]["banner_upload_ok"], writes()), (True, True, []))
check("dry-run records owner audit and preview hash",
      (bool(pu["preview_hash"]), [a["action"] for a in brand_kits.get(kit["id"])["audit"]][-1],
       brand_kits.get(kit["id"])["profile_updates"][-1]["action"]),
      (True, "profile_update_previewed", "preview"))
from PIL import Image  # noqa: E402
banner_path = Path(DATA) / "users" / USER / "brand_assets" / kit["id"] / "youtube_banner.png"
size = Image.open(banner_path).size
check("generated banner PNG is really 2560x1440 inside the kit asset folder", size, (2560, 1440))
with ctx.as_user(USER):
    asset_file = brand_kits.asset_path(kit["id"], "youtube_banner.png")
check("owner asset route lookup accepts only the approved youtube banner name",
      (asset_file.name, raises(lambda: brand_kits.asset_path(kit["id"], "other.png"), LookupError) not in ("no error",)),
      ("youtube_banner.png", True))

# ---- 3. successful update, verified by the API response, preserving existing channel fields
reset()
save_account()
kit = make_kit()
with ctx.as_user(USER):
    preview = profile_updates.dry_run(kit["id"])
    pu = preview["profile_update"]
    STATE["calls"].clear()
    done = profile_updates.apply(kit["id"], ["bio", "banner"], pu["preview_hash"], account_id=ACCT)
res = done["profile_update"]
byf = {x["field"]: x for x in res["fields"]}
check("owner-approved bio and banner are marked applied only after the API response verifies them",
      (res["status"], byf["bio"]["status"], byf["bio"]["verified"], byf["banner"]["status"], byf["banner"]["verified"],
       done["applied"]["profile"]["fields"]["bio"]["status"], done["applied"]["profile"]["fields"]["banner"]["status"]),
      ("applied", "applied", True, "applied", True, "applied", "applied"))
check("YouTube response state has the new bio and banner URL",
      (STATE["channel"]["channel"]["description"], STATE["channel"]["image"]["bannerExternalUrl"]),
      (BIO_NEW, BANNER_URL))
check("bio update preserved existing writable channel fields (YouTube overwrites omitted fields)",
      (STATE["channel"]["channel"]["title"], STATE["channel"]["channel"]["country"], STATE["channel"]["channel"]["defaultLanguage"],
       STATE["channel"]["channel"]["keywords"], STATE["channel"]["channel"]["trackingAnalyticsAccountId"]),
      ("Old Channel Title", "US", "en", "old keys", ""))
check("banner update preserved channel fields and other image fields, and never sent image alone",
      (STATE["channel"]["image"]["bannerMobileImageUrl"], all("channel" in (c[3] or {}).get("brandingSettings", {})
                                                             for c in STATE["calls"] if c[0] == "PUT")),
      ("https://yt3.googleusercontent.com/old-mobile.png", True))
check("update used official endpoints: one channelBanners.insert and channels.update calls",
      ([c[0] for c in writes()].count("POST") == 1, sum(1 for c in writes() if c[0] == "PUT") == 2,
       all(c[1] in (profile_updates.YT_CHANNELS, profile_updates.YT_BANNER_UPLOAD) for c in writes())),
      (True, True, True))
check("profile summary stays manual because display name, handle and picture are manual",
      (done["status"], done["applied"]["profile"]["status"], done["target_capability"]["manual_only_fields"]),
      ("approved", "manual_setup_required", ["display_name", "handle", "avatar"]))
check("manual checklist marks verified fields done and keeps manual ones open",
      ([(x["field"], x["done"], x["peakcut_status"]) for x in done["manual_checklist"] if x["field"] in ("bio", "banner", "display_name")],
       [x["field"] for x in res["manual_fields"]]),
      ([("display_name", False, "unsupported"), ("bio", True, "supported"), ("banner", True, "supported")],
       ["display_name", "handle", "avatar"]))
audit_actions = [a["action"] for a in brand_kits.get(kit["id"])["audit"]]
hist = brand_kits.get(kit["id"])["profile_updates"][-1]
check("audit records approval and verified result with kit, rules, account, OAuth and field values",
      (audit_actions[-2:] == ["profile_update_approved", "profile_update_applied"],
       hist["target_account"]["id"], hist["campaign"]["rules_version"], hist["kit_hash"],
       hist["approved_fields"], bool(hist["oauth"]["granted"]), hist["fields"][0]["status"]),
      (True, ACCT, kit["campaign"]["rules_version"], kit["kit_hash"], ["bio", "banner"], True, "applied"))
check("tokens are never written into kit previews, audit or history",
      all(t not in json.dumps(done) and t not in json.dumps(brand_kits.get(kit["id"])) for t in ("fake-access", "fake-refresh", "Bearer")), True)

# ---- 4. each field needs its own approval: bio only, then banner separately
reset()
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    one = profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT)
    writes_one = list(writes())
    banner_one = STATE["channel"]["image"]["bannerExternalUrl"]
    STATE["calls"].clear()
    two = profile_updates.apply(kit["id"], ["banner"], pu["preview_hash"], account_id=ACCT)
    writes_two = list(writes())
check("approving only bio sends no banner upload or banner setting",
      (one["profile_update"]["status"], len(writes_one), banner_one.endswith("old-banner.png"),
       [x["status"] for x in one["profile_update"]["fields"] if x["field"] == "banner"]),
      ("applied", 1, True, ["proposed"]))
check("approving banner separately then updates it without redoing bio",
      (two["profile_update"]["status"], [c[0] for c in writes_two], STATE["channel"]["image"]["bannerExternalUrl"],
       STATE["channel"]["channel"]["description"]),
      ("applied", ["POST", "PUT"], BANNER_URL, BIO_NEW))
check("already applied bio cannot be approved a second time from the same preview",
      raises(lambda: profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT),
             profile_updates.ProfileUpdateBlocked, "cannot be approved"), lambda s: "cannot be approved" in s)

# ---- 5. missing OAuth scope blocks preview/apply and gives reauthorization instructions
reset()
save_account(scope=accounts.YT_SCOPES)          # normal Connect scopes: upload + readonly only
kit = make_kit()
with ctx.as_user(USER):
    preview = profile_updates.dry_run(kit["id"])
pu = preview["profile_update"]
check("missing profile-edit scope makes dry-run visibly blocked with reauth steps and link",
      (pu["status"], pu["blocked_code"], all(x["status"] == "blocked" for x in pu["fields"]),
       any("does not add profile-edit permission" in s for s in pu["reauth_steps"]), pu["reauth_url"]),
      ("blocked", "missing_scope", True, True, "/oauth/youtube/start?profile=1"))
with ctx.as_user(USER):
    got = raises(lambda: profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT),
                 profile_updates.ProfileUpdateBlocked, "profile-edit scope")
check("missing scope apply is refused before any YouTube write", ("profile-edit scope" in got, writes()), (True, []))
check("missing scope refusal is audited", [a["action"] for a in brand_kits.get(kit["id"])["audit"]][-1], "profile_update_blocked")

# ---- 6. rejected kit, unknown rights and policy conflict block before any network write
reset()
save_account()
rej = make_kit(reject=True)
with ctx.as_user(USER):
    got_rej = raises(lambda: profile_updates.dry_run(rej["id"]), profile_updates.ProfileUpdateBlocked, "rejected")
    got_rej_apply = raises(lambda: profile_updates.apply(rej["id"], ["bio"], "x"), profile_updates.ProfileUpdateBlocked)
check("rejected brand kit cannot preview or apply a profile update",
      ("rejected" in got_rej, "approve" in got_rej_apply or "rejected" in got_rej_apply, writes()), (True, True, []))
with ctx.as_user(USER):
    risky = brand_kits.create(new_campaign(), account_id=ACCT, brand_guide_text="Brand name: Risk\nuse_logo_from: https://youtube.com/@someone")
    got_risk = raises(lambda: profile_updates.dry_run(risky["id"]), profile_updates.ProfileUpdateBlocked, "approve")
good = make_kit()


def break_validation(k):
    k["validation"]["ok"] = False
    k["validation"]["issues"] = [{"field": "prohibited", "code": "prohibited_content", "message": "Campaign policy conflict."}]


tamper(good["id"], break_validation)
with ctx.as_user(USER):
    got_policy = raises(lambda: profile_updates.dry_run(good["id"]), profile_updates.ProfileUpdateBlocked, "Resolve")
check("unknown rights or policy conflict blocks the update before any write",
      ("approve" in got_risk or "Resolve" in got_risk, "Resolve" in got_policy, writes()), (True, True, []))

# ---- 7. wrong account, non-owned account and wrong platform
reset()
save_account(ACCT, "Main Channel")
save_account(ACCT2, "Second Channel")
kit = make_kit(account_id=ACCT)
with ctx.as_user(USER):
    got_other = raises(lambda: profile_updates.dry_run(kit["id"], account_id=ACCT2), profile_updates.ProfileUpdateBlocked, "different account")
other, _ = auth._create("other-profile@example.com", "other", password_hash="x")
with ctx.as_user(other.id):
    accounts._put({"id": "yt_OTHER", "platform": "youtube", "name": "Not Mine", "added": time.time(),
                   "access_token": "other-access", "refresh_token": "other-refresh", "scope": SCOPES_FULL,
                   "expires": time.time() + 3600})
unattached = make_kit(account_id="", platform="youtube")
with ctx.as_user(USER):
    got_not_owned = raises(lambda: profile_updates.dry_run(unattached["id"], account_id="yt_OTHER"), profile_updates.ProfileUpdateBlocked,
                           "not connected")
ig = make_kit(account_id="", platform="instagram", platforms=["YouTube", "Instagram"])
with ctx.as_user(USER):
    accounts._put({"id": "ig_test", "platform": "instagram", "name": "IG Test", "added": time.time(),
                   "access_token": "ig-token", "expires": time.time() + 3600, "scope": accounts.IG_SCOPES})
    got_platform = raises(lambda: profile_updates.dry_run(ig["id"], account_id="ig_test"), profile_updates.ProfileUpdateBlocked,
                          "no verified profile-write API")
check("wrong saved account, another owner's account and wrong platform are refused",
      ("different account" in got_other, "not connected" in got_not_owned, "no verified" in got_platform, writes()),
      (True, True, True, []))
# kit for wrong platform (kit says YouTube, target account is Instagram)
wrong_target = make_kit(account_id=ACCT2, platform="youtube")
with ctx.as_user(USER):
    accounts._put({"id": ACCT2, "platform": "instagram", "name": "IG target", "added": time.time(),
                   "access_token": "ig-token", "expires": time.time() + 3600, "scope": accounts.IG_SCOPES})
    got_platform2 = raises(lambda: profile_updates.dry_run(wrong_target["id"], account_id=ACCT2), profile_updates.ProfileUpdateBlocked)
check("kit platform must match the connected account platform", got_platform2, lambda s: "no verified" in s or "match" in s)

# ---- 8. stale rules, stale preview, changed current value and expired OAuth
reset()
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    campaign_rules.save(kit["campaign"]["key"], {"fields": {**RULES, "watermark": {"text": "@ChangedRule"}}})
    got_stale_rules = raises(lambda: profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT),
                             profile_updates.ProfileUpdateStale, "rules changed")
    got_stale_preview_dry = raises(lambda: profile_updates.dry_run(kit["id"]), profile_updates.ProfileUpdateStale, "rules changed")
check("stale campaign rules block apply and a fresh preview",
      ("rules changed" in got_stale_rules, "rules changed" in got_stale_preview_dry, writes()), (True, True, []))

reset()
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["channel"]["channel"]["description"] = "Changed on YouTube after preview"
    got_changed = raises(lambda: profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT),
                         profile_updates.ProfileUpdateStale, "profile changed")
check("current YouTube value changing after preview blocks apply until a new preview",
      ("profile changed" in got_changed, writes()), (True, []))

reset()
save_account(expires=0, refresh="revoked-refresh")
reset(refresh_fail=True)
kit = make_kit()
with ctx.as_user(USER):
    preview = profile_updates.dry_run(kit["id"])
pu = preview["profile_update"]
check("expired or revoked OAuth blocks preview visibly with reconnect steps",
      (pu["status"], pu["blocked_code"], bool(pu["reauth_steps"]), writes()), ("blocked", "oauth_or_read_failed", True, []))
with ctx.as_user(USER):
    got_expired = raises(lambda: profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT),
                         profile_updates.ProfileUpdateBlocked)
check("expired OAuth apply never reaches a profile write",
      (any(x in got_expired.lower() for x in ("blocked", "reauthor", "sign-in", "reconnect")), writes()),
      (True, []))

# ---- 9. API refusal, unconfirmed response, partial success and uncertain timeout outcomes
reset(put_status=400)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    bad = profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT)
check("API 400 refusal is shown as failed, never applied",
      (bad["profile_update"]["status"], bad["profile_update"]["fields"][0]["status"],
       bad["profile_update"]["fields"][0]["verified"], bad["applied"]["profile"]["fields"]["bio"]["status"]),
      ("failed", "failed", False, "failed"))

reset(verify_mismatch=True)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    unconfirmed = profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT)
check("2xx response that does not confirm the proposed value is needs_manual_check, never applied",
      (unconfirmed["profile_update"]["status"], unconfirmed["profile_update"]["fields"][0]["status"],
       unconfirmed["profile_update"]["fields"][0]["verified"]),
      ("needs_manual_check", "needs_manual_check", False))

reset(upload_status=403)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    partial = profile_updates.apply(kit["id"], ["bio", "banner"], pu["preview_hash"], account_id=ACCT)
pby = {x["field"]: x for x in partial["profile_update"]["fields"]}
check("partial success shows applied bio and failed banner visibly",
      (partial["profile_update"]["status"], pby["bio"]["status"], pby["banner"]["status"],
       pby["banner"]["verified"], [a["action"] for a in brand_kits.get(kit["id"])["audit"]][-1]),
      ("partial", "applied", "failed", False, "profile_update_partial"))

reset(put_status=400)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    partial2 = profile_updates.apply(kit["id"], ["banner"], pu["preview_hash"], account_id=ACCT)
p2 = partial2["profile_update"]["fields"][1]
check("uploaded banner whose setting is refused stays needs_manual_check with a clear note",
      (partial2["profile_update"]["status"], p2["status"], "uploaded" in p2["result_note"].lower(), p2["verified"]),
      ("needs_manual_check", "needs_manual_check", True, False))

reset(put_timeout=True)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    timeout = profile_updates.apply(kit["id"], ["bio"], pu["preview_hash"], account_id=ACCT)
check("timeout on profile write is needs_manual_check and never pretends success",
      (timeout["profile_update"]["status"], timeout["profile_update"]["fields"][0]["status"],
       "may or may not" in timeout["profile_update"]["fields"][0]["result_note"].lower(),
       timeout["applied"]["profile"]["fields"]["bio"]["status"]),
      ("needs_manual_check", "needs_manual_check", True, "needs_manual_check"))

reset(upload_timeout=True)
save_account()
kit = make_kit()
with ctx.as_user(USER):
    pu = profile_updates.dry_run(kit["id"])["profile_update"]
    STATE["calls"].clear()
    timeout2 = profile_updates.apply(kit["id"], ["banner"], pu["preview_hash"], account_id=ACCT)
check("timeout on banner upload is needs_manual_check and sends no banner set call",
      (timeout2["profile_update"]["status"], timeout2["profile_update"]["fields"][1]["status"],
       len([c for c in writes() if c[0] == "PUT"])),
      ("needs_manual_check", "needs_manual_check", 0))

# ---- 10. server routes: preview, owner apply, validation errors and ownership
reset()
save_account()
kit = make_kit()
r = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/preview", json={"account_id": ACCT}, headers=ORIGIN)
route_pu = r.json().get("kit", {}).get("profile_update", {}) if r.status_code == 200 else {}
check("API preview returns the target account, proposed fields and preview hash without writing",
      (r.status_code, route_pu.get("target_account", {}).get("id"), route_pu.get("status"), bool(route_pu.get("preview_hash")), writes()),
      (200, ACCT, "preview", True, []))
r_bad = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/apply", json={"approved_fields": [], "preview_hash": route_pu.get("preview_hash")}, headers=ORIGIN)
check("API apply refuses an empty approval list", (r_bad.status_code, writes()), (409, []))
r_manual = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/apply",
                   json={"approved_fields": ["display_name"], "preview_hash": route_pu.get("preview_hash"), "account_id": ACCT}, headers=ORIGIN)
check("API apply refuses manual-only fields", (r_manual.status_code, writes()), (409, []))
r_wrong = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/apply",
                  json={"approved_fields": ["bio"], "preview_hash": "wrong", "account_id": ACCT}, headers=ORIGIN)
check("API apply refuses a stale or wrong preview hash", (r_wrong.status_code, writes()), (409, []))
r_owner = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/preview", json={"account_id": "yt_OTHER"}, headers=ORIGIN)
check("API preview refuses another owner's account", (r_owner.status_code, writes()), (403, []))
r_ok = cl.post(f"/api/brand-kits/{kit['id']}/profile-update/apply",
               json={"approved_fields": ["bio"], "preview_hash": route_pu.get("preview_hash"), "account_id": ACCT}, headers=ORIGIN)
check("API apply with explicit owner approval returns verified applied field",
      (r_ok.status_code, r_ok.json().get("kit", {}).get("profile_update", {}).get("status"),
       r_ok.json().get("kit", {}).get("applied", {}).get("profile", {}).get("fields", {}).get("bio", {}).get("status")),
      (200, "applied", "applied"))
r_asset = cl.get(f"/api/brand-kits/{kit['id']}/asset/youtube_banner.png", headers=ORIGIN)
check("owner asset route serves the generated YouTube banner PNG", (r_asset.status_code, r_asset.content[:8]),
      (200, b"\x89PNG\r\n\x1a\n"))

# ---- 11. UI shows target account, current/proposed values and separate approval controls
ui = Path("web/index.html").read_text(encoding="utf-8")
check("Brand kit UI shows target account, current/proposed values, separate field checkboxes and result states",
      all(x in ui for x in ("YouTube profile update", "Target account:", "Current on YouTube", "Proposed from brand kit",
                            "pu-chk", "agkitpu-preview", "agkitpu-apply", "Approve and update ticked fields",
                            "Reconnect YouTube for profile edit", "profile-update/preview", "profile-update/apply",
                            "needs_manual_check", "Last result:")), True)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
