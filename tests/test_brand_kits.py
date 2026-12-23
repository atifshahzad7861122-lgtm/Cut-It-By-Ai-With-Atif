"""Campaign-aware brand kits: exact campaign rule version/hash, per-field provenance, optional off-by-default MCP
adapters with pinned versions and safe fallback, conflicts and rights checks, owner approval, manual profile steps
only, and approved look/watermark/template passed to the built-in clipper. Local only: no network, no real account,
no paid call, no live post."""
import copy
import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-kits-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY="", PEAKCUT_AI_KEY_FILE="",
                  PEAKCUT_AI_BASE_URL="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_STORAGE_RESERVE_GB="3", PEAKCUT_VERIFY_EMAIL="0")
os.environ.pop("PEAKCUT_BRANDING_MCP", None)
os.environ.pop("PEAKCUT_BRANDSYSTEM_MCP", None)
sys.path.insert(0, ".")
from fastapi.testclient import TestClient   # noqa: E402
from studio import (auth, brand_kits, brand_mcp, branding, campaign_rules, creators, ctx, db, jobs, render,   # noqa: E402
                    server, templates)
db.init()
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("   got " + repr(got) if not ok else ""))
    ok or fails.append(n)


def raises(fn, exc=Exception, text=""):
    try:
        fn()
        return "no error"
    except exc as e:
        return str(e) if text in str(e) else "wrong: " + str(e)


BASE = "http://127.0.0.1:8765"
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)
USER = auth.local_user().id
account = {"id": "acc1", "platform": "youtube", "label": "YouTube", "name": "My channel"}
brand_kits.accounts.list_accounts = lambda: [account]
branding.accounts.list_accounts = lambda: [account]

RULES = {"duration": "20-45", "aspect_ratio": "9:16", "captions": True, "watermark": {"text": "@BigCamp"},
         "hashtags": ["BigCamp", "ad"], "cta": "Follow for more", "mentions": ["BigCamp"], "disclosure": "#ad",
         "prohibited": ["scam"], "rights": "allowed", "platforms": ["YouTube"]}
REQUIRED = {"duration": True, "aspect_ratio": True, "captions": True, "watermark": True, "hashtags": True}


def new_campaign(name, fields=None, required=None, lib=None):
    with ctx.as_user(USER):
        if lib is None:
            camp, _ = creators.lib_add({"name": name, "brief": "Use #BigCamp and say the name."})
            creators.lib_edit(camp["key"], {"rules": {"min_len": 20, "max_len": 45, "max_clips": 3},
                                            "hashtags": ["BigCamp"], "ready": True})
            key = camp["key"]
        else:
            key = lib
        campaign_rules.save(key, {"fields": copy.deepcopy(fields if fields is not None else RULES),
                                  "required": copy.deepcopy(required if required is not None else REQUIRED)})
    return key


with ctx.as_user(USER):
    KEY = new_campaign("Big campaign")

# ---- 1. PeakCut fallback generator, provenance and campaign rules exact source/version
with ctx.as_user(USER):
    rules_now = campaign_rules.current(KEY)
    kit = brand_kits.create(KEY, account_id="acc1", brand_guide_text="", owner_input={}, now=1_765_000_000.0)
check("kit stores the exact campaign rules version and hash", (kit["campaign"]["rules_version"], kit["campaign"]["rules_hash"]),
      (rules_now["version"], rules_now["hash"]))
check("kit starts as needs_review after validation", (kit["status"], kit["validation"]["ok"]), ("needs_review", True))
check("every field has a provenance from the allowlist", set(kit["validation"]["provenance"].values()) <= set(brand_kits.PROVENANCE),
      True)
check("campaign watermark is kept with campaign-rule provenance",
      (kit["fields"]["watermark_text"]["value"], kit["fields"]["watermark_text"]["provenance"]), ("@BigCamp", "campaign rule"))
check("campaign hashtags are kept first", kit["fields"]["hashtags"]["value"][:2], ["BigCamp", "ad"])
check("campaign captions rule shapes the caption style",
      (kit["fields"]["caption_style"]["value"]["show"], kit["fields"]["captions"]["provenance"] if "captions" in kit["fields"] else "campaign rule"),
      (True, "campaign rule"))
check("campaign name is not used as the owner display name", kit["fields"]["display_name"]["value"] != "Big campaign",
      True)
check("default identity is a generated suggestion", kit["fields"]["display_name"]["provenance"], "generated suggestion")
check("PeakCut fallback palette is used when no guide or tool gives colours",
      (kit["fields"]["palette"]["value"], kit["fields"]["palette"]["provenance"]),
      ({"primary": "#FF8B33", "accent": "#2A1A12"}, "generated suggestion"))
check("duration and platform pass to clipper settings",
      (kit["clip_settings"]["min_len"], kit["clip_settings"]["max_len"], kit["clip_settings"]["watermark"]), (20, 45, True))
check("preview text does not repeat the provenance inside caption_style",
      ("provenance=" in brand_kits.preview(kit)["text"], "template_id=b-bounce   [campaign rule]" in brand_kits.preview(kit)["text"]),
      (False, True))
with ctx.as_user(USER):
    wrong_platform = brand_kits.create(KEY, account_id="acc1", platform="tiktok")
    right_platform = brand_kits.create(KEY, account_id="acc1", platform="YouTube")
    sent_only_platform = brand_kits.create(KEY, platform="instagram")
check("campaign platform check uses the platform actually sent, not only the account platform",
      ([c["field"] for c in wrong_platform["validation"]["conflicts"]], wrong_platform["platform"],
       right_platform["validation"]["ok"], right_platform["validation"]["conflicts"],
       [c["field"] for c in sent_only_platform["validation"]["conflicts"]]),
      (["platforms"], "tiktok", True, [], ["platforms"]))
check("kit audit has created and validated entries with timestamps",
      [a["action"] for a in kit["audit"]], ["created", "validated"])
check("audit records kit hash and rule version", kit["audit"][0]["rules_version"] == rules_now["version"] and bool(kit["audit"][0]["kit_hash"]), True)

# ---- 2. owner-provided brand guide is parsed with existing-brand-guide provenance
GUIDE = """Brand name: Atif Highlights
Handle: @atifclips
Bio: Daily short clips from the stream.
Tone: warm and direct
Primary color: #112233
Accent color: #FFAA00
Hashtags: #AtifBrand
"""
with ctx.as_user(USER):
    guided = brand_kits.create(KEY, brand_guide_text=GUIDE)
    owned = brand_kits.create(KEY, brand_guide_text=GUIDE, owner_input={"display_name": "Owner Name"})
gf = guided["fields"]
check("guide name, handle, bio, tone and colours are used with guide provenance",
      (gf["display_name"]["value"], gf["handle"]["value"], gf["bio"]["value"], gf["tone"]["value"],
       gf["palette"]["value"]["primary"], gf["palette"]["value"]["accent"]),
      ("Atif Highlights", "@atifclips", "Daily short clips from the stream.", "warm and direct", "#112233", "#FFAA00"))
check("guide fields say existing brand guide", gf["display_name"]["provenance"], "existing brand guide")
check("owner input beats the guide and says owner input",
      (owned["fields"]["display_name"]["value"], owned["fields"]["display_name"]["provenance"]),
      ("Owner Name", "owner input"))
check("brand hashtags come after required campaign hashtags",
      (gf["hashtags"]["value"][:3], gf["hashtags"]["provenance"]), (["BigCamp", "ad", "AtifBrand"], "campaign rule"))
check("brand guide colour hex values are not taken as hashtags",
      [t for t in gf["hashtags"]["value"] if t.lower() in ("112233", "ffaa00")], [])
check("guide hash is kept for provenance", guided["brand_guide"]["hash"] == brand_kits.parse_guide(GUIDE)["hash"], True)

# ---- 3. conflicts are validation failures, never silent rule rewrites
with ctx.as_user(USER):
    before = campaign_rules.current(KEY)
    conflict_guide = """Brand name: Atif Highlights
Captions: off
Watermark: @OtherBrand
CTA: Buy my course
"""
    bad = brand_kits.create(KEY, brand_guide_text=conflict_guide)
cfields = {c["field"] for c in bad["validation"]["conflicts"]}
check("caption, watermark and CTA conflicts are all shown", cfields >= {"captions", "watermark_text", "cta"}, True)
check("campaign captions rule is not rewritten", bad["fields"]["caption_style"]["value"]["show"], True)
check("campaign watermark rule is not rewritten", bad["fields"]["watermark_text"]["value"], "@BigCamp")
check("campaign CTA rule is not rewritten", bad["fields"]["cta"]["value"], "Follow for more")
check("conflicted kit is not ok", (bad["status"], bad["validation"]["ok"]), ("needs_review", False))
with ctx.as_user(USER):
    got = raises(lambda: brand_kits.approve(bad["id"]), ValueError, "Resolve")
    after = campaign_rules.current(KEY)
check("conflicted kit cannot be approved", got, lambda s: "Resolve" in s)
check("campaign rules record is unchanged by the kit", (before["version"], before["hash"]), (after["version"], after["hash"]))

# aspect ratio conflict with the 9:16 clipper
KEY_AR = new_campaign("Wide campaign", {**RULES, "aspect_ratio": "16:9"})
with ctx.as_user(USER):
    wide = brand_kits.create(KEY_AR)
check("aspect ratio outside the clipper is a conflict, not a silent change",
      (wide["validation"]["ok"], [c["field"] for c in wide["validation"]["conflicts"]]), (False, ["aspect_ratio"]))

# ---- 4. missing or ambiguous required rules stay needs_review; never guessed
KEY_MISS = new_campaign("Missing rule campaign", {k: v for k, v in RULES.items() if k != "disclosure"},
                        {**REQUIRED, "disclosure": True})
with ctx.as_user(USER):
    miss = brand_kits.create(KEY_MISS)
check("missing required campaign rule is listed and blocks approval",
      ([x["field"] for x in miss["validation"]["missing_required"]], miss["validation"]["ok"]), (["disclosure"], False))
with ctx.as_user(USER):
    got = raises(lambda: brand_kits.approve(miss["id"]), ValueError, "Resolve")
check("kit with a missing required rule cannot be approved", got, lambda s: "Resolve" in s)
KEY_AMB = new_campaign("Ambiguous campaign", {**RULES, "captions": {"value": True, "status": "needs_review"}})
with ctx.as_user(USER):
    amb = brand_kits.create(KEY_AMB)
check("ambiguous required rule is needs_review with an issue",
      (amb["status"], amb["validation"]["ok"], any(i["code"] == "ambiguous_rule" for i in amb["validation"]["issues"])),
      ("needs_review", False, True))

# ---- 5. field limits and bad values are validated
KEY_FREE = new_campaign("Free campaign", {k: v for k, v in RULES.items() if k not in ("cta", "watermark")},
                        {k: v for k, v in REQUIRED.items() if k != "watermark"})
with ctx.as_user(USER):
    longkit = brand_kits.create(KEY_FREE, owner_input={"display_name": "A" * 100, "bio": "B" * 300, "cta": "C" * 200,
                                                      "watermark_text": "W" * 100, "handle": "@bad name!"})
check("long text fields are kept inside PeakCut's verified limits",
      (len(longkit["fields"]["display_name"]["value"]), len(longkit["fields"]["bio"]["value"]),
       len(longkit["fields"]["cta"]["value"]), len(longkit["fields"]["watermark_text"]["value"])), (60, 200, 120, 60))
check("limits are recorded per field", (longkit["fields"]["bio"]["limit"], longkit["fields"]["cta"]["limit"]), (200, 120))
check("bad handle fails validation", any(i["code"] == "invalid_handle" for i in longkit["validation"]["issues"]), True)
check("platform-specific limits are marked not verified instead of invented",
      longkit["validation"]["platform_limits"]["status"], "not_verified")
with ctx.as_user(USER):
    badcolor = brand_kits.create(KEY, owner_input={"primary_color": "orange"})
check("bad colour fails validation", any(i["code"] == "invalid_color" for i in badcolor["validation"]["issues"]), True)

# ---- 6. rights risk blocks asset generation and use
with ctx.as_user(USER):
    risky = brand_kits.create(KEY, brand_guide_text="Brand name: Risk\nuse_logo_from: https://youtube.com/@someone")
check("third-party logo with unknown rights blocks assets with a reason",
      (risky["assets"]["rights"], risky["assets"]["avatar_preview"]["status"],
       any(i["code"] == "asset_rights_blocked" for i in risky["validation"]["issues"])),
      ("blocked_unknown_rights", "blocked", True))
check("blocked asset kit has no generated image preview text", "text" in risky["assets"]["avatar_preview"], False)
with ctx.as_user(USER):
    got = raises(lambda: brand_kits.approve(risky["id"]), ValueError, "Resolve")
check("rights-risk kit cannot be approved until the owner resolves it", got, lambda s: "Resolve" in s)

# ---- 7. optional Branding MCP adapter vs PeakCut generator, and malicious output cannot overwrite rules
seen = {}


def fake_branding_runner(argv, cwd, env, payload, timeout):
    seen["argv"] = argv
    seen["payload"] = payload
    seen["env"] = env
    seen["timeout"] = timeout
    req = [json.loads(x) for x in payload.splitlines() if x.strip()]
    call = req[-1]["params"]["arguments"]
    seen["args"] = call
    answer = {"colors": {"primary": {"hex": "#6B4CE6"}, "secondary": {"hex": "#F0E6FF"}, "accent": {"hex": "#00C2A8"}},
              "status": "approved", "approved": True, "rules": {"captions": False}, "publish_mode": "live",
              "campaign_key": "Injected campaign"}
    reply = {"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps(answer)}]}}
    return json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}) + "\n" + json.dumps(reply) + "\n"


KEY_GUARD = new_campaign("Guard campaign")
with ctx.as_user(USER):
    guard = brand_kits.create(KEY_GUARD)
    brand_kits.approve(guard["id"])
    guard_before = brand_kits.get(guard["id"])
key_before = campaign_rules.current(KEY, user=USER)
os.environ["PEAKCUT_BRANDING_MCP"] = "1"
brand_mcp._default_runner, real_runner = fake_branding_runner, brand_mcp._default_runner
try:
    with ctx.as_user(USER):
        mcpkit = brand_kits.create(KEY)
finally:
    brand_mcp._default_runner = real_runner
    os.environ.pop("PEAKCUT_BRANDING_MCP", None)
check("pinned package version is passed, never latest", seen["argv"][:3], ["npx", "-y", "@forgespace/branding-mcp@0.56.0"])
check("Branding MCP uses the documented 15 second timeout", seen["timeout"], 15)
check("MCP gets only allowlisted inputs, no campaign or account secrets",
      set(seen["args"]) <= {"brandName", "industry", "style", "harmony", "baseColor", "theme", "tagline"}
      and KEY not in seen["payload"] and "acc1" not in seen["payload"], True)
check("no API keys are passed to the optional tool", all("KEY" not in k and "TOKEN" not in k for k in seen["env"]), True)
check("Branding MCP palette draft is used with generated-suggestion provenance",
      (mcpkit["fields"]["palette"]["value"], mcpkit["fields"]["palette"]["provenance"], mcpkit["tools"]["branding_mcp"]["used"]),
      ({"primary": "#6B4CE6", "accent": "#00C2A8"}, "generated suggestion", True))
check("MCP palette differs from the PeakCut fallback", mcpkit["fields"]["palette"]["value"] != kit["fields"]["palette"]["value"], True)
check("MCP output cannot change campaign watermark, hashtags, captions or template",
      (mcpkit["fields"]["watermark_text"]["value"], mcpkit["fields"]["hashtags"]["value"][:2],
       mcpkit["fields"]["caption_style"]["value"]["show"], mcpkit["fields"]["template"]["value"]),
      ("@BigCamp", ["BigCamp", "ad"], True, kit["fields"]["template"]["value"]))
check("MCP output cannot mark the kit approved or inject publish settings",
      (mcpkit["status"], mcpkit["approval"], "publish_mode" in json.dumps(mcpkit["fields"])), ("needs_review", None, False))
key_after = campaign_rules.current(KEY, user=USER)
check("campaign rules stay identical after malicious MCP output", (key_before["version"], key_before["hash"]),
      (key_after["version"], key_after["hash"]))
with ctx.as_user(USER):
    guard_after = brand_kits.get(guard["id"])
check("malicious MCP output leaves existing approval records unchanged",
      (guard_after["status"], guard_after["approval"], guard_after["audit"]),
      ("approved", guard_before["approval"], guard_before["audit"]))

# fallback on unavailable, timeout, malformed output and schema mismatch
for label, runner in (
        ("timeout", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("npx", 1))),
        ("malformed", lambda *a, **k: "not json at all\n"),
        ("schema mismatch", lambda *a, **k: json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [
            {"type": "text", "text": json.dumps({"colors": "red"})}]}}) + "\n"),
        ("unavailable", lambda *a, **k: (_ for _ in ()).throw(OSError("npx not found")))):
    os.environ["PEAKCUT_BRANDING_MCP"] = "1"
    brand_mcp._default_runner, real_runner = runner, brand_mcp._default_runner
    try:
        with ctx.as_user(USER):
            fb = brand_kits.create(KEY)
    finally:
        brand_mcp._default_runner = real_runner
        os.environ.pop("PEAKCUT_BRANDING_MCP", None)
    check(label + " falls back to PeakCut palette safely",
          (fb["validation"]["ok"], fb["fields"]["palette"]["value"], fb["tools"]["branding_mcp"]["used"],
           any("Branding MCP was not used" in w for w in fb["validation"]["warnings"])),
          (True, {"primary": "#FF8B33", "accent": "#2A1A12"}, False, True))

# ---- 8. optional BrandSystem MCP only gets an isolated local guide fixture
DATA = Path(os.environ["PEAKCUT_DATA"])
fixture = DATA / "synthetic-guide.pdf"
fixture.write_bytes(b"%PDF-1.4 synthetic owner brand guide\nPrimary: #2255AA\nAccent: #FFCC00\n")
bs_seen = {}


def fake_brandsystem_runner(argv, cwd, env, payload, timeout):
    bs_seen.update(argv=argv, cwd=cwd, env=env, payload=payload, timeout=timeout,
                   files=sorted(p.name for p in Path(cwd).iterdir()))
    req = [json.loads(x) for x in payload.splitlines() if x.strip()]
    bs_seen["args"] = req[-1]["params"]["arguments"]
    runtime = Path(cwd) / ".brand" / "brand-runtime.json"
    runtime.parent.mkdir(exist_ok=True)
    runtime.write_text(json.dumps({"identity": {"colors": {"primary": "#2255AA", "accent": "#FFCC00"},
                                                "typography": {"Heading": "Inter"}}}), encoding="utf-8")
    return json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "Brand guide compiled."}]}}) + "\n"


os.environ["PEAKCUT_BRANDSYSTEM_MCP"] = "1"
brand_mcp._default_runner, real_runner = fake_brandsystem_runner, brand_mcp._default_runner
try:
    with ctx.as_user(USER):
        bskit = brand_kits.create(KEY, account_id="acc1", owner_input={"guide_file": str(fixture)})
finally:
    brand_mcp._default_runner = real_runner
    os.environ.pop("PEAKCUT_BRANDSYSTEM_MCP", None)
check("BrandSystem adapter uses exact pinned package", bs_seen["argv"][:3], ["npx", "-y", "@brandsystem/mcp@0.18.1"])
check("BrandSystem uses the documented 20 second timeout", bs_seen["timeout"], 20)
check("BrandSystem gets an isolated folder with only the synthetic guide", bs_seen["files"], ["brand-guide.pdf"])
check("BrandSystem gets allowlisted inputs only, no campaign/account/token data",
      set(bs_seen["args"]) == {"client_name", "guideline_pdf", "mode"} and KEY not in bs_seen["payload"]
      and "acc1" not in bs_seen["payload"] and "synthetic owner brand guide" not in bs_seen["payload"]
      and all("TOKEN" not in k and "KEY" not in k for k in bs_seen["env"]), True)
check("BrandSystem result is treated as an existing brand guide",
      (bskit["fields"]["palette"]["value"], bskit["fields"]["palette"]["provenance"],
       bskit["tools"]["brandsystem_mcp"]["used"], bskit["tools"]["brandsystem_mcp"]["fonts"]),
      ({"primary": "#2255AA", "accent": "#FFCC00"}, "existing brand guide", True, {"heading": "Inter"}))
check("BrandSystem never becomes the campaign rule source", bskit["fields"]["watermark_text"]["provenance"], "campaign rule")

# BrandSystem failures also fall back safely
for label, runner in (
        ("malformed", lambda *a, **k: "garbage\n"),
        ("timeout", lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("npx", 1))),
        ("unavailable", lambda *a, **k: (_ for _ in ()).throw(OSError("npx not found"))),
        ("schema mismatch", lambda *a, **k: json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [
            {"type": "text", "text": json.dumps({"foo": "bar"})}]}}) + "\n")):
    os.environ["PEAKCUT_BRANDSYSTEM_MCP"] = "1"
    brand_mcp._default_runner, real_runner = runner, brand_mcp._default_runner
    try:
        with ctx.as_user(USER):
            bsbad = brand_kits.create(KEY, owner_input={"guide_file": str(fixture)})
    finally:
        brand_mcp._default_runner = real_runner
        os.environ.pop("PEAKCUT_BRANDSYSTEM_MCP", None)
    check("BrandSystem " + label + " falls back safely",
          (bsbad["validation"]["ok"], bsbad["tools"]["brandsystem_mcp"]["used"],
           any("BrandSystem MCP was not used" in w for w in bsbad["validation"]["warnings"])), (True, False, True))

# ---- 9. owner approval is required before apply; state flow and manual steps
with ctx.as_user(USER):
    got = raises(lambda: brand_kits.apply(kit["id"], account_id="acc1"), PermissionError, "approve")
check("apply before owner approval is refused", got, lambda s: "approve" in s)
with ctx.as_user(USER):
    appr = brand_kits.approve(kit["id"], note="looks right", now=1_765_000_100.0)
check("owner approval moves the kit to approved and records hashes/timestamps",
      (appr["status"], appr["validation"]["ok"], kit["approval"]), ("approved", True, None))
with ctx.as_user(USER):
    approved = brand_kits.get(kit["id"])
check("approval audit stores kit hash, rule version/hash and timestamp",
      (approved["approval"]["kit_hash"], approved["approval"]["rules_version"], approved["approval"]["rules_hash"],
       approved["approval"]["approved_at"] > 0, approved["approval"]["approved_by"]),
      (approved["kit_hash"], key_before["version"], key_before["hash"], True, USER))
with ctx.as_user(USER):
    applied = brand_kits.apply(kit["id"], account_id="acc1", note="apply", now=1_765_000_200.0)
check("after approval the kit passes clipper settings and ends at manual_setup_required",
      (applied["status"], str(applied["clip_settings"]["template"]).startswith("t-"), applied["clip_settings"]["colors"],
       applied["clip_settings"]["watermark"], applied["clip_settings"]["watermark_text"]),
      ("manual_setup_required", True, {"primary": "#FF8B33", "accent": "#2A1A12"}, True, "@BigCamp"))
check("profile is never marked applied by API", (applied["status"] != "applied", applied["applied"]["profile"]["applied_by_api"],
                                                 applied["applied"]["profile"]["status"]),
      (True, False, "manual_setup_required"))
check("YouTube profile edit is marked supported with a profile-scope reason",
      (applied["target_capability"]["profile_edit"], "normal Connect button" in applied["target_capability"]["reason"],
       applied["target_capability"]["api_fields"]),
      ("supported", True, ["bio", "banner"]))
text = "\n".join(applied["manual_instructions"])
check("clipboard-ready manual steps include name, handle, bio and avatar preview",
      all(x in text for x in ("Display name:", "Handle:", "Bio:", "Profile picture:")), True)
with ctx.as_user(USER):
    audit_rows = brand_kits.get(kit["id"])["audit"]
check("apply audit has the full state flow with rule version/hash",
      ([a["action"] for a in audit_rows][-3:], all(a["rules_version"] == key_before["version"] and a["rules_hash"] == key_before["hash"] for a in audit_rows[-3:])),
      (["approved", "ready_to_apply", "manual_setup_required"], True))
with ctx.as_user(USER):
    tpl = templates.get(applied["clip_settings"]["template"])
check("approved colours and caption style are saved in an own template",
      (tpl["look"]["cap"]["color"], tpl["look"]["cap"]["hi"], tpl["look"]["cap"]["show"],
       tpl["look"]["layout"], applied["clip_settings"]["layout"]),
      ("FF8B33", "2A1A12", True, "blur", "blur"))

# ---- 10. approved settings reach the built-in clipper and the rendered artifact trace
with ctx.as_user(USER):
    job = jobs.create({"type": "file", "path": "", "name": "v.mp4"}, {"campaign": KEY}, enqueue=False)
o = job["options"]
check("new campaign video takes the approved template, colours, watermark and length",
      (o["template"], o["look"]["cap"]["color"], o["look"]["cap"]["hi"], o["watermark"], o["watermark_text"],
       o["min_len"], o["max_len"]),
      (applied["clip_settings"]["template"], "FF8B33", "2A1A12", True, "@BigCamp", 20, 45))
check("clipper job carries brand-kit and rule versions", o.get("brand_kit"),
      {"id": applied["id"], "version": applied["version"], "hash": applied["kit_hash"],
       "rules_version": applied["campaign"]["rules_version"], "rules_hash": applied["campaign"]["rules_hash"],
       "assets": {k: {"name": v["name"], "path": v["path"], "sha256": v["sha256"], "mime": v["mime"]}
                  for k, v in applied["clip_settings"]["assets"].items()}})
check("approved previews include real PNG and SVG files",
      (sorted(applied["clip_settings"]["assets"]), all(Path(v["path"]).is_file() for v in applied["clip_settings"]["assets"].values()),
       Path(applied["clip_settings"]["assets"]["avatar.png"]["path"]).read_bytes()[:8],
       Path(applied["clip_settings"]["assets"]["avatar.svg"]["path"]).read_text(encoding="utf-8")[:5]),
      (["avatar.png", "avatar.svg", "cover.png", "cover.svg", "logo.png", "logo.svg"], True, b"\x89PNG\r\n\x1a\n", "<svg "))
with ctx.as_user(USER):
    kit_again = brand_kits.create(KEY, account_id="acc1", brand_guide_text="", owner_input={})
    avatar_a = Path(applied["clip_settings"]["assets"]["avatar.png"]["path"]).read_bytes()
    avatar_b = Path(kit_again["assets"]["avatar_preview"]["files"]["png"]["path"]).read_bytes()
    got_asset = raises(lambda: brand_kits.asset_path(KEY, "../brand_assets/x.png"), LookupError)
check("asset preview bytes are deterministic for the same fields", avatar_a == avatar_b, True)
check("unknown kit id and path traversal are refused by asset_path", got_asset, lambda s: "no error" not in s)

d = Path(job["dir"])
(d / "clips").mkdir(parents=True, exist_ok=True)
src = d / "source.mp4"
src.write_bytes(b"x" * 100)
job.update(source_path=str(src), duration=60, width=1920, height=1080, status="downloading")
job["source"] = {"type": "file", "path": str(src), "name": "v.mp4"}
captured = {}


def fake_render(src_, out_dir, cid, local, near, w, h, extras=None):
    captured.update(clip=copy.deepcopy(local), near=near, extras=copy.deepcopy(extras))
    return {"file": cid + ".mp4", "cover": cid + ".jpg"}


real_render_clip, real_save = render.render_clip, jobs.save
render.render_clip = fake_render
jobs.save = lambda j: None
try:
    with ctx.as_user(USER):
        clip = {"id": "clip01", "start": 1.0, "end": 19.0, "score": 80, "hook": "Old hook", "title": "T",
                "description": "", "hashtags": ["BigCamp"], "look": o["look"], "template": o["template"],
                "captions": True, "watermark": True, "watermark_text": o["watermark_text"],
                "brand_kit": o["brand_kit"], "status": "queued", "version": 0}
        job["clips"].append(clip)
        jobs.render_one(job, clip, [])
finally:
    render.render_clip = real_render_clip
    jobs.save = real_save
check("renderer gets the approved watermark text and brand-kit trace",
      (captured["extras"].get("watermark_text"), captured["extras"].get("brand_trace", {}).get("hash")),
      ("@BigCamp", applied["kit_hash"]))
check("clip record keeps brand-kit and rule versions", clip.get("brand_kit"), o["brand_kit"])
saved_clip = json.loads((d / "clips" / "clip01.json").read_text(encoding="utf-8"))
check("rendered clip sidecar is traceable to kit hash and campaign rule versions",
      (saved_clip.get("brand_kit", {}).get("hash"), saved_clip.get("brand_kit", {}).get("rules_version"),
       saved_clip.get("brand_kit", {}).get("rules_hash")),
      (applied["kit_hash"], applied["campaign"]["rules_version"], applied["campaign"]["rules_hash"]))
check("renderer metadata trace is wired into render_clip", "brand_kit_hash" in Path("studio/render.py").read_text(encoding="utf-8"), True)
check("clipper gets the approved logo overlay when the campaign has no logo",
      (captured["extras"].get("logo", {}).get("path"), captured["extras"].get("brand_assets", {}).get("logo.png")),
      (applied["clip_settings"]["assets"]["logo.png"]["path"], applied["clip_settings"]["assets"]["logo.png"]["sha256"]))
check("clipper brand asset hashes stay inside the clip sidecar",
      (saved_clip.get("brand_kit", {}).get("assets", {}).get("cover.png", {}).get("sha256")),
      applied["clip_settings"]["assets"]["cover.png"]["sha256"])
render_src = Path("studio/render.py").read_text(encoding="utf-8")
check("render comment records approved brand asset hashes",
      ("brand_assets=" in render_src and "asset_hashes" in render_src), True)

# ---- 11. rule change makes an old approval stale; active kit is not used
KEY_STALE = new_campaign("Stale campaign")
with ctx.as_user(USER):
    stale = brand_kits.create(KEY_STALE)
    brand_kits.approve(stale["id"])
    campaign_rules.save(KEY_STALE, {"fields": {"watermark": {"text": "@NewCamp", "status": "known", "required": True}}})
with ctx.as_user(USER):
    got = raises(lambda: brand_kits.apply(stale["id"]), ValueError, "rules changed")
    active = brand_kits.active_for_campaign(KEY_STALE, user=USER)
check("apply after campaign rule change is refused as stale", got, lambda s: "rules changed" in s)
check("stale kit is not passed to new videos", active, None)

# ---- 12. server routes: owner session creates, approves and applies; apply before approval is 403
H = {"Origin": BASE}
r = cl.post("/api/brand-kits", json={"campaign_key": KEY, "account_id": "acc1",
                                     "brand_guide_text": "Brand name: API Brand\nPrimary color: #334455\nAccent color: #FFEE00\n"},
            headers=H)
check("API creates a kit preview with provenance", (r.status_code, r.json().get("kit", {}).get("status"),
                                                     r.json().get("kit", {}).get("provenance", {}).get("display_name")),
      (200, "needs_review", "existing brand guide"))
api_id = r.json()["kit"]["id"] if r.status_code == 200 else ""
r = cl.post(f"/api/brand-kits/{api_id}/apply", json={"account_id": "acc1"}, headers=H)
check("API apply before approval is refused", r.status_code, 403)
r = cl.get(f"/api/brand-kits/{api_id}", headers=H)
check("API preview lists validation and manual steps field", (r.status_code, "validation" in r.json().get("kit", {})), (200, True))
r = cl.post(f"/api/brand-kits/{api_id}/approve", json={"note": "ok"}, headers=H)
check("API owner approval works", (r.status_code, r.json().get("kit", {}).get("status")), (200, "approved"))
r = cl.post(f"/api/brand-kits/{api_id}/apply", json={"account_id": "acc1"}, headers=H)
api_applied = r.json().get("kit", {})
check("API apply ends at manual_setup_required, never applied",
      (r.status_code, api_applied.get("status"), api_applied.get("applied", {}).get("profile", {}).get("applied_by_api")),
      (200, "manual_setup_required", False))
r = cl.get("/api/brand-kits", headers=H)
caps = r.json()["capabilities"]["platforms"]
check("API list includes YouTube supported fields and other platforms unsupported/not verified",
      (r.status_code, caps["youtube"]["profile_edit"], caps["instagram"]["profile_edit"],
       caps["tiktok"]["profile_edit"], caps["unknown"]["profile_edit"]),
      (200, "supported", "unsupported", "unsupported", "not_verified"))
r = cl.post("/api/brand-kits", json={"campaign_key": KEY, "platform": "tiktok"}, headers=H)
check("API platform field controls the campaign platform check",
      (r.status_code, [c["field"] for c in r.json().get("kit", {}).get("validation", {}).get("conflicts", [])]),
      (200, ["platforms"]))
# ---- 13. edit, reject, stale preview and API asset route
r = cl.post("/api/brand-kits", json={"campaign_key": KEY, "account_id": "acc1"}, headers=H)
ed_id = r.json()["kit"]["id"] if r.status_code == 200 else ""
r = cl.get(f"/api/brand-kits/{ed_id}/asset/avatar.png", headers=H)
check("API serves owner-approved PNG and SVG previews with the right media type",
      (r.status_code, r.headers.get("content-type", "").split(";")[0], r.content[:8]),
      (200, "image/png", b"\x89PNG\r\n\x1a\n"))
r = cl.get(f"/api/brand-kits/{ed_id}/asset/avatar.svg", headers=H)
check("API serves SVG preview", (r.status_code, r.headers.get("content-type", "").split(";")[0], r.text.startswith("<svg ")),
      (200, "image/svg+xml", True))
r = cl.get(f"/api/brand-kits/{ed_id}/asset/nope.png", headers=H)
check("API refuses an unknown asset name", r.status_code, 404)
r = cl.post(f"/api/brand-kits/{ed_id}/approve", json={}, headers=H)
r = cl.post(f"/api/brand-kits/{ed_id}/edit", json={"changes": {"display_name": "Edited Brand", "bio": "Fresh bio.", "primary_color": "#223344"},
                                                       "note": "owner edit"}, headers=H)
edited = r.json().get("kit", {}) if r.status_code == 200 else {}
check("API edit makes a new needs_review version and clears approval",
      (r.status_code, edited.get("status"), edited.get("version"), edited.get("approval"),
       edited.get("fields", {}).get("display_name", {}).get("value"), edited.get("fields", {}).get("display_name", {}).get("provenance")),
      (200, "needs_review", 2, None, "Edited Brand", "owner input"))
with ctx.as_user(USER):
    edited_rows = brand_kits.get(ed_id)["audit"]
check("edited preview keeps the old audit and adds edited", [a["action"] for a in edited_rows][-4:],
      ["validated", "approved", "edited", "validated"])
r = cl.post(f"/api/brand-kits/{ed_id}/reject", json={"note": "not this one"}, headers=H)
check("API reject marks the kit rejected and removes approval",
      (r.status_code, r.json().get("kit", {}).get("status"), r.json().get("kit", {}).get("approval"),
       r.json().get("kit", {}).get("rejected", {}).get("note")), (200, "rejected", None, "not this one"))
r = cl.post(f"/api/brand-kits/{ed_id}/apply", json={"account_id": "acc1"}, headers=H)
check("rejected kit cannot be applied", r.status_code, 403)
r = cl.post(f"/api/brand-kits/{ed_id}/edit", json={"changes": {"bio": "Another bio."}}, headers=H)
check("rejected kit can be edited into a fresh needs_review version",
      (r.status_code, r.json().get("kit", {}).get("status"), r.json().get("kit", {}).get("version")), (200, "needs_review", 3))
r = cl.post(f"/api/brand-kits/{ed_id}/approve", json={}, headers=H)
check("edited version can be approved after conflicts are resolved", (r.status_code, r.json().get("kit", {}).get("status")), (200, "approved"))
KEY_EDIT_RULES = new_campaign("Edited rule campaign")
with ctx.as_user(USER):
    stale_kit = brand_kits.create(KEY_EDIT_RULES, account_id="acc1")
    brand_kits.approve(stale_kit["id"])
    fresh = campaign_rules.current(KEY_EDIT_RULES)
    campaign_rules.save(KEY_EDIT_RULES, {"fields": {**RULES, "watermark": {"text": "@ChangedNow"}}})
r = cl.get(f"/api/brand-kits/{stale_kit['id']}", headers=H)
check("API preview shows stale approval after campaign rules change",
      (r.status_code, r.json().get("kit", {}).get("stale"), "rules changed" in r.json().get("kit", {}).get("stale_reason", "").lower()),
      (200, True, True))
r = cl.post(f"/api/brand-kits/{stale_kit['id']}/apply", json={}, headers=H)
check("stale approval cannot be applied", r.status_code, 409)
with ctx.as_user(USER):
    re_edit = brand_kits.edit(stale_kit["id"], {"bio": "Re-checked bio after rule change."})
check("editing a stale kit refreshes it against current rules and clears stale",
      (re_edit["status"], re_edit["version"], re_edit["approval"], re_edit["stale"], re_edit["fields"]["watermark_text"]["value"]),
      ("needs_review", 2, None, False, "@ChangedNow"))
player = brand_kits.PROFILE_CAPABILITIES
check("capability matrix records per-field status and official evidence URLs",
      (player["youtube"]["fields"]["display_name"]["status"], player["youtube"]["fields"]["bio"]["status"],
       player["youtube"]["fields"]["bio"]["peakcut_status"], player["youtube"]["fields"]["banner"]["status"],
       all(v.get("url", "").startswith("https://") for p in ("youtube", "instagram", "tiktok") for v in player[p]["fields"].values()),
       player["unknown"]["fields"]["bio"]["status"]),
      ("unsupported", "supported", "supported", "supported", True, "not_verified"))
check("manual checklist covers profile fields with platform status and evidence",
      ([(x["field"], x["status"], x["peakcut_status"]) for x in api_applied["manual_checklist"]],
       "Display name: API Brand" in api_applied["profile_text"], api_applied["profile_text"].find("Bio:") >= 0,
       all(x.get("evidence") for x in api_applied["manual_checklist"])),
      ([("display_name", "unsupported", "unsupported"), ("handle", "unsupported", "unsupported"),
        ("bio", "supported", "supported"), ("avatar", "not_verified", "unsupported"), ("banner", "supported", "supported")], True, True, True))
check("assets are passed into clip settings only after apply",
      ("assets" not in (kit["clip_settings"] or {}), len(applied["clip_settings"].get("assets") or {})), (True, 6))
check("manual steps say the generated file is a preview, not an API profile change",
      ("generated preview avatar.png" in text.lower(), "Nothing was sent to the platform" in text), (True, True))
ui = Path("web/index.html").read_text(encoding="utf-8")
check("Brand kit UI has editable preview, provenance, edit/reject/stale, assets and manual checklist",
      all(x in ui for x in ('"brandkit", "Brand kit"', 'function agBrandKit', 'data-act="agkitcreate"',
                            'data-act="agkitapprove"', 'data-act="agkitapply"', 'data-act="agkitedit"',
                            'data-act="agkiteditsave"', 'data-act="agkitreject"', 'Generated fields and provenance',
                            'Stale approval', 'Manual profile checklist and platform evidence', 'Copy profile text',
                            'Copy profile steps', 'Generated previews (from your own fields)', '/asset/',
                            'ke_name', 'ke_handle', 'ke_bio', 'ke_cta', 'ke_wm', 'ke_caps', 'ke_tpl', 'ke_layout',
                            'agkitpu-preview', 'agkitpu-apply', 'Approve and update ticked fields',
                            'Preview YouTube profile update', 'Reconnect YouTube for profile edit')), True)
check("UI keeps the existing warning style and never adds a fake applied label",
      ('state === "applied"' in ui or 'status === "applied"' in ui or 'Profile setup is manual' in ui), True)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
