"""Phase 2 branding and readiness completion: niche/audience/voice provenance, stale-rule checks, profile
completeness and a local readiness checklist with OAuth health, scopes, limits and honest warning state.

Runs against a throwaway data folder with fake local accounts. No network call, no live account and no
profile write are made.
"""
import copy
import json
import os
import stat
import tempfile
import time
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-ready-")
os.environ.update(PEAKCUT_DATA=DATA, DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_VERIFY_EMAIL="0", PEAKCUT_DRY_RUN="0",
                  PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="1",
                  PEAKCUT_TOKEN_KEY="MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=")
os.environ.pop("PEAKCUT_BRANDING_MCP", None)
os.environ.pop("PEAKCUT_BRANDSYSTEM_MCP", None)
import sys  # noqa: E402
sys.path.insert(0, ".")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from studio import (accounts, agenttools, auth, brand_kits, branding, campaign_rules, creators, ctx, db,  # noqa: E402
                    readiness, server)

db.init()
fails = []
USER = auth.local_user().id
ctx.set_uid(USER)
NOW = time.time()
BASE = "http://127.0.0.1:8765"
ORIGIN = {"Origin": BASE}
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else "   got " + repr(got)))
    ok or fails.append(n)


RULES = {"duration": "20-45", "aspect_ratio": "9:16", "captions": True, "watermark": {"text": "@BigCamp"},
         "hashtags": ["BigCamp", "ad"], "cta": "Follow for more", "mentions": ["BigCamp"], "disclosure": "#ad",
         "prohibited": ["scam"], "rights": "allowed", "platforms": ["YouTube"]}
REQUIRED = {"duration": True, "aspect_ratio": True, "captions": True, "watermark": True, "hashtags": True}
with ctx.as_user(USER):
    camp, _ = creators.lib_add({"name": "Readiness campaign", "brief": "Use #BigCamp and say the name."})
    creators.lib_edit(camp["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                    "hashtags": ["BigCamp"], "ready": True})
    KEY = camp["key"]
    campaign_rules.save(KEY, {"fields": copy.deepcopy(RULES), "required": copy.deepcopy(REQUIRED)})

# ---- 1. branding profile: niche, audience and voice provenance, completeness and stale rules
with ctx.as_user(USER):
    profile = branding.save_profile("campaign", KEY, {
        "display_name": "Ready Brand", "handle": "@readybrand", "bio": "Daily clips.",
        "niche": "Gaming", "audience": "new viewers", "tone": "Friendly and direct",
        "primary_color": "#FF8B33", "accent_color": "#2A1A12", "template": "b-clean",
        "hashtags": "ReadyBrand"})
check("branding profile saves niche, audience and brand voice",
      (profile["niche"], profile["audience"], profile["tone"]), ("Gaming", "new viewers", "Friendly and direct"))
check("branding fields carry provenance and a completeness summary",
      (profile["provenance"]["niche"], profile["provenance"]["tone"],
       profile["completeness"]["percent"], profile["completeness"]["complete"],
       profile["completeness"]["optional_present"]), ("owner input", "owner input", 100, True,
                                                     ["niche", "audience", "tone"]))
check("campaign branding profile is fresh against current rules",
      (profile["stale"], profile["rules_status"], bool(profile["rules_hash"])), (False, "current", True))
with ctx.as_user(USER):
    campaign_rules.save(KEY, {"fields": {**RULES, "cta": "New CTA"}, "required": REQUIRED})
    stale_profile = branding.profile_view("campaign", KEY)
check("campaign rule change makes the saved branding profile stale with a plain reason",
      (stale_profile["stale"], stale_profile["rules_status"], "rules changed" in stale_profile["stale_reason"].lower()),
      (True, "stale", True))
r = cl.get("/api/branding?scope=campaign&key=" + KEY)
check("branding route exposes provenance, completeness and stale state",
      (r.status_code, r.json()["profile"]["stale"], r.json()["profile"]["provenance"]["audience"],
       r.json()["profile"]["completeness"]["percent"]), (200, True, "owner input", 100))
with ctx.as_user(USER):
    fresh_profile = branding.save_profile("campaign", KEY, {
        "display_name": "Ready Brand", "handle": "@readybrand", "bio": "Daily clips.",
        "niche": "Gaming", "audience": "new viewers", "tone": "Friendly and direct",
        "primary_color": "#FF8B33", "accent_color": "#2A1A12", "template": "b-clean",
        "hashtags": "ReadyBrand"})
check("saving the profile again clears stale against the new rules",
      (fresh_profile["stale"], fresh_profile["rules_status"]), (False, "current"))
with ctx.as_user(USER):
    partial = branding.save_profile("default", "", {"display_name": "Only Name", "handle": "@onlyname"})
check("partial default profile shows required and optional gaps without guessing",
      (partial["ready"], partial["completeness"]["percent"] < 100, "bio" in partial["missing"],
       partial["optional_missing"]), (False, True, True, ["niche", "audience", "tone"]))

# ---- 2. brand kit niche/audience/voice provenance and validation
with ctx.as_user(USER):
    owned = brand_kits.create(KEY, owner_input={"display_name": "Owner Brand", "handle": "@ownerbrand", "bio": "Bio.",
                                                "primary_color": "#112233", "accent_color": "#FFAA00",
                                                "niche": "Cooking", "audience": "home cooks",
                                                "brand_voice": "Warm and clear", "hashtags": ["OwnTags"]})
check("owner niche, audience and brand voice alias are kept with owner provenance",
      (owned["fields"]["niche"]["value"], owned["fields"]["niche"]["provenance"],
       owned["fields"]["audience"]["value"], owned["fields"]["audience"]["provenance"],
       owned["fields"]["tone"]["value"], owned["fields"]["tone"]["provenance"]),
      ("Cooking", "owner input", "home cooks", "owner input", "Warm and clear", "owner input"))
check("all kit fields still use the provenance allowlist and limits",
      (set(owned["validation"]["provenance"].values()) <= set(brand_kits.PROVENANCE),
       owned["fields"]["niche"]["limit"], owned["fields"]["audience"]["limit"]), (True, 80, 120))
GUIDE = ("Brand name: Guide Brand\nHandle: @guidebrand\nBio: Guide bio.\nNiche: Fitness\n"
         "Audience: beginners\nBrand voice: Energetic\nPrimary color: #334455\nAccent color: #FFEE00\n")
with ctx.as_user(USER):
    guided = brand_kits.create(KEY, brand_guide_text=GUIDE)
check("brand guide niche, audience and brand voice are read with guide provenance and validation ok",
      (guided["fields"]["niche"]["value"], guided["fields"]["niche"]["provenance"],
       guided["fields"]["audience"]["value"], guided["fields"]["tone"]["value"],
       guided["fields"]["tone"]["provenance"], guided["validation"]["ok"]),
      ("Fitness", "existing brand guide", "beginners", "Energetic", "existing brand guide", True))
with ctx.as_user(USER):
    fallback = brand_kits.create(KEY)
    badniche = brand_kits.create(KEY, owner_input={"display_name": "Bad", "handle": "@badbrand", "bio": "Bio.",
                                                  "niche": "scam tips", "primary_color": "#112233",
                                                  "accent_color": "#FFAA00"})
check("kit falls back to saved branding profile niche, audience and voice as owner input",
      (fallback["fields"]["niche"]["value"], fallback["fields"]["niche"]["provenance"],
       fallback["fields"]["audience"]["value"], fallback["fields"]["tone"]["value"]),
      ("Gaming", "owner input", "new viewers", "Friendly and direct"))
with ctx.as_user(USER):
    nop, _ = creators.lib_add({"name": "No profile campaign", "brief": "Use #BigCamp."})
    creators.lib_edit(nop["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                    "hashtags": ["BigCamp"], "ready": True})
    campaign_rules.save(nop["key"], {"fields": copy.deepcopy(RULES), "required": copy.deepcopy(REQUIRED)})
    no_profile_kit = brand_kits.create(nop["key"], brand_guide_text="Brand name: X\nPrimary color: #112233\nAccent color: #FFAA00\n")
check("optional missing niche or audience is reported but does not invent rules",
      no_profile_kit["validation"]["optional_missing"], ["niche", "audience"])
check("prohibited word in niche fails kit validation",
      (badniche["validation"]["ok"], any(i["field"] == "prohibited" for i in badniche["validation"]["issues"])),
      (False, True))
with ctx.as_user(USER):
    reg = brand_kits.create(KEY)
    brand_kits.approve(reg["id"], note="test")
    applied = brand_kits.apply(reg["id"], account_id="", note="test")
check("kit apply still never marks a profile applied by API",
      (applied["status"], applied["applied"]["profile"]["applied_by_api"],
       applied["applied"]["profile"]["status"]), ("manual_setup_required", False, "manual_setup_required"))
check("profile capability remains manual for unsupported platforms and fields",
      (brand_kits.PROFILE_CAPABILITIES["tiktok"]["profile_edit"],
       brand_kits.PROFILE_CAPABILITIES["instagram"]["profile_edit"],
       brand_kits.PROFILE_CAPABILITIES["youtube"]["fields"]["display_name"]["peakcut_status"]),
      ("unsupported", "unsupported", "unsupported"))

# ---- 3. readiness checklist: profile, OAuth, scopes, limits, warnings, no network, no writes
with ctx.as_user(USER):
    accounts._put({"id": "yt_ready", "platform": "youtube", "name": "@ReadyChannel", "display_name": "Ready Channel",
                   "scopes": accounts.YT_SCOPES, "expires": time.time() + 3600,
                   "refresh_token": "secret-refresh-value", "added": time.time() - 2 * 86400,
                   "limits": {"daily_cap": 1, "min_gap_min": 60}})
    accounts._put({"id": "yt_normalscope", "platform": "youtube", "name": "@Normal", "scopes": accounts.YT_SCOPES,
                   "expires": time.time() + 3600, "added": time.time() - 2 * 86400})
    accounts._put({"id": "yt_expired", "platform": "youtube", "name": "@Expired", "needs_reauth": True,
                   "expires": time.time() - 3600, "added": time.time() - 2 * 86400})
    accounts._put({"id": "yt_missing_scope", "platform": "youtube", "name": "@MissingScope",
                   "scopes": "https://www.googleapis.com/auth/youtube.upload", "expires": time.time() + 3600,
                   "added": time.time() - 2 * 86400})
    accounts._put({"id": "yt_profile_scope", "platform": "youtube", "name": "@ProfileScope",
                   "scopes": accounts.YT_SCOPES + " " + accounts.YT_PROFILE_SCOPE, "expires": time.time() + 3600,
                   "added": time.time() - 2 * 86400})
    accounts._put({"id": "tt_ready", "platform": "tiktok", "name": "@ReadyTok", "scopes": accounts.TT_SCOPES,
                   "expires": time.time() + 3600, "added": time.time() - 2 * 86400})

acc_file = Path(DATA) / "users" / USER / "accounts" / "accounts.json"
brand_file = Path(DATA) / "users" / USER / "branding.json"
before_acc = acc_file.read_bytes() if acc_file.is_file() else b""
before_brand = brand_file.read_bytes() if brand_file.is_file() else b""
orig_get, orig_post = httpx.get, httpx.post


def no_net(*a, **k):
    raise AssertionError("readiness must not call the network")


httpx.get = httpx.post = no_net
try:
    with ctx.as_user(USER):
        ready = readiness.check(campaign_key=KEY, user=USER)
finally:
    httpx.get, httpx.post = orig_get, orig_post
rows = {a["account"]: a for a in ready["accounts"]}
yt = rows["yt_ready"]
items = {x["key"]: x for x in yt["checklist"]}
check("readiness checklist covers profile completeness, OAuth, scopes, limits and warnings",
      (list(items), {k: items[k]["status"] for k in items}),
      (["profile_completeness", "oauth_health", "scopes", "limits", "warnings", "warmup"],
       {"profile_completeness": "ok", "oauth_health": "ok", "scopes": "ok", "limits": "ok", "warnings": "not_verified",
        "warmup": "ok"}))
check("ready account shows complete profile, OAuth health, granted scopes and bounded limits",
      (yt["status"], yt["profile_completeness"]["percent"], yt["oauth_health"]["healthy"],
       yt["scopes"]["granted"] == sorted(set(accounts.YT_SCOPES.split())), yt["limits"]["suggested_daily_cap"],
       yt["limits"]["owner_max_posts_per_day"]), ("ready", 100, True, True,
                                                  yt["limits"]["suggested_daily_cap"],
                                                  yt["limits"]["owner_max_posts_per_day"]))
check("suggested limit stays inside owner caps",
      yt["limits"]["suggested_daily_cap"] <= min(yt["limits"]["owner_day_limit"], yt["limits"]["owner_max_posts_per_day"]),
      True)
check("official platform warnings are marked not_verified, not guessed",
      (yt["platform_warnings"]["status"], yt["platform_warnings"]["supported"], yt["platform_warnings"]["items"],
       "not verified" in yt["platform_warnings"]["note"].lower()), ("not_verified", False, [], True))
check("YouTube without profile-edit scope stays manual with owner reauthorization steps",
      (yt["scopes"]["profile_edit"]["status"], yt["scopes"]["profile_edit"]["ready"],
       bool(yt["scopes"]["profile_edit"].get("reauth_steps"))), ("manual_only", False, True))
exp = rows["yt_expired"]
check("expired OAuth blocks readiness and names the reconnect step",
      (exp["status"], exp["oauth_health"]["status"], any(x["key"] == "oauth_health" and x["status"] == "blocked"
                                                         for x in exp["checklist"])), ("blocked", "blocked", True))
miss = rows["yt_missing_scope"]
check("missing required scope makes readiness need attention",
      (miss["status"], miss["scopes"]["status"], bool(miss["scopes"]["missing"])), ("needs_attention", "missing", True))
tt = rows["tt_ready"]
check("TikTok profile edit stays manual and unsupported fields are never marked applied",
      (tt["scopes"]["profile_edit"]["status"], tt["scopes"]["profile_edit"]["ready"], tt["status"]),
      ("manual_only", False, "ready"))
ps = rows["yt_profile_scope"]
check("saved profile-edit scope is detected but still needs explicit owner approval, not automatic writes",
      (ps["scopes"]["profile_edit"]["status"], ps["scopes"]["profile_edit"]["ready"],
       "owner approval" in ps["scopes"]["profile_edit"]["note"].lower(), ps["status"]),
      ("owner_approval_required", True, True, "ready"))
check("readiness output never leaks saved token values",
      ("secret-refresh-value" not in json.dumps(ready, default=str),
       "refresh_token" not in json.dumps(ready, default=str)), (True, True))
after_acc = acc_file.read_bytes() if acc_file.is_file() else b""
after_brand = brand_file.read_bytes() if brand_file.is_file() else b""
check("readiness check changes no account or branding file", (before_acc == after_acc, before_brand == after_brand),
      (True, True))
check("readiness summary counts ready, attention and blocked accounts",
      (ready["summary"]["accounts"], ready["summary"]["ready"] >= 1, ready["summary"]["needs_attention"] >= 1,
       ready["summary"]["blocked"] >= 1), (6, True, True, True))
with ctx.as_user(USER):
    no_profile = readiness.check(account="yt_normalscope", user=USER)
check("partial fallback profile reports missing profile completeness",
      (no_profile["accounts"][0]["status"], no_profile["accounts"][0]["profile_completeness"]["percent"] < 100,
       {x["key"]: x["status"] for x in no_profile["accounts"][0]["checklist"]}.get("profile_completeness")),
      ("needs_attention", True, "missing"))
r = cl.get("/api/readiness?account=yt_ready&campaign_key=" + KEY)
check("owner readiness route returns the checklist and refuses a missing account",
      (r.status_code, r.json()["accounts"][0]["account"], cl.get("/api/readiness?account=missing").status_code),
      (200, "yt_ready", 404))
check("readiness is offered to agents as a read-only tool",
      (agenttools.TOOLS["readiness_check"]["scope"], agenttools.TOOLS["readiness_check"]["write"]), ("read", False))
hermes_src = Path("hermes/peakcut_mcp.py").read_text(encoding="utf-8")
check("Hermes bridge exposes the read-only readiness check", "def peakcut_readiness_check(" in hermes_src, True)
ui = Path("web/index.html").read_text(encoding="utf-8")
check("Agents publishing page shows the readiness checklist with profile, OAuth, scopes and limits",
      all(x in ui for x in ("Readiness checklist", "/api/readiness", "agReadiness", "Branding profile",
                            "checklist", "profile_completeness", "not_verified")), True)

# ---- 4. synthetic brand/readiness flow passes end to end
with ctx.as_user(USER):
    flow_profile = branding.save_profile("campaign", KEY, {
        "display_name": "Synthetic Flow", "handle": "@synthflow", "bio": "Synthetic clips.",
        "niche": "Synthetic gaming", "audience": "test viewers", "brand_voice": "Clear",
        "primary_color": "#112233", "accent_color": "#FFCC00", "template": "b-clean", "hashtags": "SynthFlow"})
    flow_kit = brand_kits.create(KEY, account_id="yt_ready", platform="YouTube")
    flow_readiness = readiness.check(campaign_key=KEY, user=USER)
flow_row = next(a for a in flow_readiness["accounts"] if a["account"] == "yt_ready")
check("synthetic brand/readiness flow passes with complete profile, valid kit and ready checklist",
      (flow_profile["ready"], flow_profile["stale"], flow_kit["validation"]["ok"],
       flow_row["status"], flow_row["profile"]["stale"], "profile_completeness" in
       {x["key"] for x in flow_row["checklist"]}), (True, False, True, "ready", False, True))

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
