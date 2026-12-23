"""Opt-in live provider smoke tests (one account, one clip, private visibility only).

Off by default. Nothing is sent to a provider unless ALL of these are true:
  * ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true (or 1/yes/on)
  * PEAKCUT_TEST_MODE is not on
  * PEAKCUT_PUBLISH_MODE is private_only, approved_accounts_only or live (never blocked)
  * private visibility is requested
  * --execute is passed (without it the tool only prints what it would do)

Examples (run from the project folder with the project's Python):
  python tools/provider_smoke.py --list
  python tools/provider_smoke.py youtube --account yt_123 --clip F:/clips/test.mp4 --title "Smoke test"
  python tools/provider_smoke.py youtube --account yt_123 --clip F:/clips/test.mp4 --title "Smoke test" --execute
  python tools/provider_smoke.py twitch --account tw_123 --execute

Read docs/implementation/PROVIDER_SMOKE_TESTS.md before turning this on.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studio import accounts, adapters, auth, config, ctx, db, safety  # noqa: E402

SMOKE_FLAG = "ENABLE_LIVE_PROVIDER_SMOKE_TESTS"
ALLOWED_MODES = ("private_only", "approved_accounts_only", "live")


class SmokeRefused(Exception):
    """The smoke test was refused before any provider call."""


def enabled() -> bool:
    return str(config.env(SMOKE_FLAG, "false") or "").strip().lower() in ("1", "true", "yes", "on")


def preflight(platform: str, visibility: str = "private") -> dict:
    """Check every opt-in gate. Raises SmokeRefused before any network call."""
    plat = str(platform or "").strip().lower()
    if plat not in adapters.CAPABILITIES:
        raise SmokeRefused(f"Unknown platform: {platform!r}. Pick youtube, instagram, tiktok or twitch.")
    if not enabled():
        raise SmokeRefused(f"Live provider smoke tests are off. Set {SMOKE_FLAG}=true to enable them.")
    if safety.test_mode():
        raise SmokeRefused("PEAKCUT_TEST_MODE is on. Turn it off for a real smoke test.")
    mode = safety.publish_mode()
    if mode not in ALLOWED_MODES:
        raise SmokeRefused("Publishing is blocked. Set PEAKCUT_PUBLISH_MODE to private_only, "
                           "approved_accounts_only or live before a smoke test.")
    if str(visibility or "").strip().lower() != "private":
        raise SmokeRefused("Smoke tests only allow private visibility. Public posting is never done by this tool.")
    return {"platform": plat, "mode": mode, "visibility": "private"}


def _accounts(owner: str) -> list:
    with ctx.as_user(owner):
        return list(accounts._all())


def _account(owner: str, aid: str) -> dict:
    acc = next((a for a in _accounts(owner) if a.get("id") == aid), None)
    if not acc:
        raise SmokeRefused(f"Account {aid!r} was not found in that owner's workspace.")
    return acc


def describe(platform: str, account: dict, visibility: str, content: dict = None) -> dict:
    """The exact facts printed before any provider call. Never contains tokens or secrets."""
    acc = account or {}
    content = content or {}
    return {"platform": platform, "publish_mode": safety.publish_mode(),
            "account_id": str(acc.get("id") or ""), "account_name": str(acc.get("name") or ""),
            "connection_status": accounts._connection_status(acc),
            "approved_for_live": bool(acc.get("approved_for_live")), "visibility": visibility,
            "content": {k: content.get(k) for k in ("path", "exists", "size_bytes", "title", "caption", "tags")}}


def _public_account(acc: dict) -> dict:
    return accounts._safe_account(acc)


def list_accounts(owner: str) -> dict:
    """Read-only local listing of safe account metadata. No provider call, flag not needed."""
    with ctx.as_user(owner):
        rows = [_public_account(a) for a in _accounts(owner)]
    return {"accounts": [{k: r.get(k) for k in ("id", "platform", "name", "connection_status", "paused",
                                                "approved_for_live")} for r in rows]}


def run_upload(owner: str, platform: str, account_id: str, clip_path: str, title: str, caption: str = "",
               tags: str = "", visibility: str = "private", execute: bool = False) -> dict:
    """Preflight and optionally upload one private clip through the provider adapter."""
    gates = preflight(platform, visibility)
    plat = gates["platform"]
    if not adapters.supports_publish(plat):
        raise SmokeRefused(f"{plat} does not accept video uploads from PeakCut. Use identity verification instead.")
    acc = _account(owner, account_id)
    if acc.get("platform") != plat:
        raise SmokeRefused(f"Account {account_id!r} is a {acc.get('platform')} account, not {plat}.")
    allowed, why, _privacy = safety.policy_for_account(acc)
    if not allowed:
        raise SmokeRefused("The account policy refuses this smoke test: " + (why or "not allowed"))
    path = Path(str(clip_path or ""))
    tag_list = [t.strip() for t in str(tags or "").split(",") if t.strip()]
    ok, why = adapters.adapter_for(plat).validate_media(acc, path)
    if not ok:
        raise SmokeRefused("The clip cannot be uploaded: " + (why or "invalid media"))
    content = {"path": str(path), "exists": path.is_file(), "size_bytes": path.stat().st_size if path.is_file() else 0,
               "title": title, "caption": caption, "tags": tag_list}
    plan = describe(plat, acc, "private", content)
    plan["will_execute"] = bool(execute)
    if not execute:
        plan["note"] = "Preview only. Nothing was sent. Add --execute to upload this one private clip."
        return plan
    with ctx.as_user(owner):
        rid, url = adapters.adapter_for(plat).upload_media(acc, path, title, caption, tag_list, visibility="private")
    plan["result"] = {"remote_id": str(rid or ""), "url": str(url or "")}
    try:
        from studio import opslog
        opslog.write("provider_smoke_upload", user=owner, account_id=str(acc.get("id") or ""),
                     platform=plat, visibility="private", remote_id=str(rid or ""))
    except Exception:  # noqa: BLE001 - audit never breaks a completed smoke test
        pass
    return plan


def run_twitch_identity(owner: str, account_id: str, execute: bool = False) -> dict:
    """Check one saved Twitch channel identity (read-only; never uploads)."""
    gates = preflight("twitch", "private")
    acc = _account(owner, account_id)
    if acc.get("platform") != "twitch":
        raise SmokeRefused(f"Account {account_id!r} is not a Twitch account.")
    plan = describe("twitch", acc, "private", {"purpose": "channel identity check"})
    plan["will_execute"] = bool(execute)
    if not execute:
        plan["note"] = "Preview only. Nothing was sent. Add --execute to refresh and read the channel identity."
        return plan
    with ctx.as_user(owner):
        token = accounts._twitch_token(acc)
        channel = adapters.twitch_channel(token)
    match = (str(channel.get("provider_account_id") or "") == str(acc.get("provider_account_id") or "")
             or str(channel.get("id") or "") == str(acc.get("id") or ""))
    plan["result"] = {"channel_id": str(channel.get("provider_account_id") or channel.get("id") or ""),
                      "login": str(channel.get("login") or ""),
                      "display_name": str(channel.get("display_name") or ""), "identity_matches_saved": match}
    try:
        from studio import opslog
        opslog.write("provider_smoke_twitch_identity", user=owner, account_id=str(acc.get("id") or ""),
                     identity_matches_saved=match)
    except Exception:  # noqa: BLE001
        pass
    return plan


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Opt-in private provider smoke test for one account and one clip.")
    ap.add_argument("platform", nargs="?", help="youtube, instagram, tiktok or twitch (twitch = identity check only)")
    ap.add_argument("--owner", default="", help="Owner user id (required when PEAKCUT_ACCOUNTS is on)")
    ap.add_argument("--account", default="", help="Connected account id from --list")
    ap.add_argument("--clip", default="", help="Path to one small test clip")
    ap.add_argument("--title", default="Private smoke test")
    ap.add_argument("--caption", default="")
    ap.add_argument("--tags", default="")
    ap.add_argument("--visibility", default="private", help="Only private is accepted")
    ap.add_argument("--execute", action="store_true", help="Actually call the provider (omit for a preview)")
    ap.add_argument("--list", action="store_true", help="List connected accounts locally (no provider call)")
    args = ap.parse_args(argv)
    try:
        db.init()
        owner = str(args.owner or "").strip()
        if not owner:
            if config.env("PEAKCUT_ACCOUNTS"):
                raise SmokeRefused("PEAKCUT_ACCOUNTS is on. Pass --owner with the workspace user id.")
            owner = str(auth.local_user().id)
        if args.list:
            print(json.dumps(list_accounts(owner), indent=2))
            return 0
        if not args.platform:
            raise SmokeRefused("Give a platform (youtube, instagram, tiktok or twitch) or use --list.")
        if not args.account:
            raise SmokeRefused("Pass --account with one connected account id (see --list).")
        if args.platform.lower() == "twitch":
            out = run_twitch_identity(owner, args.account, execute=args.execute)
        else:
            out = run_upload(owner, args.platform, args.account, args.clip, args.title, args.caption, args.tags,
                             args.visibility, execute=args.execute)
        print(json.dumps(out, indent=2))
        return 0
    except SmokeRefused as e:
        print(json.dumps({"refused": True, "reason": str(e)}, indent=2))
        return 2
    except Exception as e:  # noqa: BLE001 - keep output free of tokens even on failure
        from studio import errors
        print(json.dumps({"error": errors.safe_message(e)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
