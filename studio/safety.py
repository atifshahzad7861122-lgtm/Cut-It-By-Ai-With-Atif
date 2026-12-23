"""Safety switches for real external writes.

Publishing is fail-closed by default:

    PEAKCUT_PUBLISH_MODE=live       real uploads are allowed (an explicit owner choice)
    PEAKCUT_PUBLISH_MODE=blocked    real uploads are refused (the default)
    PEAKCUT_PUBLISH_MODE=dry_run    checks run, but nothing is sent; the plan is recorded
    PEAKCUT_DRY_RUN=1               the same as publish mode dry_run for uploads and publishing
    PEAKCUT_TEST_MODE=1             real external publishing and Drive writes are refused;
                                    test doubles (patched HTTP or a mock transport) still work

An unknown mode value is treated as blocked. A refusal raises ExternalActionBlocked, which has the
error category PERMISSION_ERROR and is never retried.
"""
import os

from .errors import ExternalActionBlocked

MODES = ("live", "dry_run", "blocked", "private_only", "approved_accounts_only")

# Plain words for each mode, used in status pages and the runbook.
MODE_NOTES = {
    "live": "Real uploads are allowed for every connected account.",
    "dry_run": "Checks run and a plan is saved; nothing is sent.",
    "blocked": "Real uploads are refused.",
    "private_only": "YouTube and TikTok uploads stay private. Instagram posts need an account marked approved for live.",
    "approved_accounts_only": "Only accounts marked approved for live may post, on every platform.",
}


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def publish_mode() -> str:
    raw = str(_env("PEAKCUT_PUBLISH_MODE", "blocked") or "blocked").strip().lower()
    return raw if raw in MODES else "blocked"


def test_mode() -> bool:
    return str(_env("PEAKCUT_TEST_MODE", "0")).strip().lower() in ("1", "true", "yes", "on")


def dry_run_mode() -> bool:
    if str(_env("PEAKCUT_DRY_RUN", "0")).strip().lower() in ("1", "true", "yes", "on"):
        return True
    return publish_mode() == "dry_run"


def external_mode(action: str, *, mocked: bool = False) -> str:
    """'live', 'dry_run', 'blocked' or 'blocked_test' for one external write."""
    if dry_run_mode():
        return "dry_run"
    if mocked:
        return "live"                  # a test double or mock transport is not a real external write
    if test_mode():
        return "blocked_test"
    return publish_mode()


def policy_for_account(account: dict) -> tuple:
    """Apply the global publishing mode to one account before a real post.

    Returns (allowed, reason, privacy): privacy is 'private' when the mode forces a private upload, else ''.
    The blocked and dry_run modes keep their existing handling in the upload guard, so they are allowed here.
    """
    mode = publish_mode()
    acc = account if isinstance(account, dict) else {}
    platform = str(acc.get("platform") or "").strip().lower()
    approved = bool(acc.get("approved_for_live"))
    if mode == "private_only":
        if platform in ("youtube", "tiktok"):
            return True, "", "private"
        if platform == "instagram" and not approved:
            return False, ("Instagram posts are limited to approved test accounts while private-only publishing "
                           "is on. Mark the account approved for live in Connected accounts first."), ""
        return True, "", ""
    if mode == "approved_accounts_only" and not approved:
        return False, ("This account is not approved for live publishing. Mark it approved for live in Connected "
                       "accounts, or change PEAKCUT_PUBLISH_MODE."), ""
    return True, "", ""


def require_external_write(action: str, *, mocked: bool = False) -> str:
    """Return 'live' or 'dry_run', or raise ExternalActionBlocked when real writes are closed."""
    mode = external_mode(action, mocked=mocked)
    if mode == "dry_run":
        return "dry_run"
    if mode == "live":
        return "live"
    if mode == "blocked_test":
        raise ExternalActionBlocked(
            f"{action} is blocked in test mode. Real publishing and Drive writes are off in tests.")
    if mode in ("private_only", "approved_accounts_only"):
        return "live"                  # allowed, with the account-level policy checked before the upload
    raise ExternalActionBlocked(
        f"{action} is blocked. Publishing is fail-closed: set PEAKCUT_PUBLISH_MODE=live to allow real "
        f"publishing, or PEAKCUT_PUBLISH_MODE=dry_run to record a plan without sending it.")


def status() -> dict:
    """Safe values for logs, the API and the runbook (never a secret)."""
    return {"publish_mode": publish_mode(), "dry_run": dry_run_mode(), "test_mode": test_mode(),
            "mode_note": MODE_NOTES.get(publish_mode(), MODE_NOTES["blocked"])}


def validate_config(check_db: bool = True) -> dict:
    """Check the production settings at startup. Never prints or returns a secret value.

    Problems that make the app unsafe to reach from other machines are warnings (the app stays fail-closed for
    publishing); a database that cannot be reached at all is an error. Names only, never values.
    """
    from . import config
    warnings, errors = [], []
    raw = str(_env("PEAKCUT_PUBLISH_MODE", "") or "").strip().lower()
    if raw and raw not in MODES:
        warnings.append("PEAKCUT_PUBLISH_MODE is not a known mode (" + ", ".join(MODES) + "). Publishing stays "
                        "blocked until it is set to one of those values.")
    if test_mode():
        warnings.append("PEAKCUT_TEST_MODE is on: real publishing and Drive writes are refused.")
    host = str(_env("PEAKCUT_HOST", str(getattr(config, "HOST", "") or "")) or "")
    local = host in ("127.0.0.1", "localhost", "::1")
    public = str(_env("PEAKCUT_PUBLIC_URL", str(getattr(config, "PUBLIC_URL", "") or "")) or "")
    accounts_on = str(_env("PEAKCUT_ACCOUNTS", "1" if getattr(config, "ACCOUNTS", False) else "0")).strip() == "1"
    if not local and not accounts_on:
        warnings.append("PEAKCUT_HOST accepts connections from other machines while sign-in is off "
                        "(PEAKCUT_ACCOUNTS=0). Set PEAKCUT_ACCOUNTS=1, or bind to 127.0.0.1.")
    if not local and not public.startswith("https://"):
        warnings.append("PEAKCUT_PUBLIC_URL is not https while the app is reachable from other machines; "
                        "OAuth sign-in callbacks need https.")
    db_url = str(getattr(config, "DATABASE_URL", "") or "")
    kind = "postgresql" if db_url.startswith("postgresql") else "sqlite"
    key_state = "missing"
    try:
        from . import crypto
        info = crypto.key_info(create=False)
        key_state = str(info.get("source") or "set")
    except Exception:  # noqa: BLE001 - missing key, or a key file that cannot be read
        warnings.append("OAuth token key is not available. Set PEAKCUT_TOKEN_KEY or PEAKCUT_TOKEN_KEY_FILE before "
                        "connecting social accounts.")
    if check_db:
        try:
            from . import db
            import sqlalchemy as sa
            with db.engine.connect() as c:
                c.execute(sa.text("select 1"))
        except Exception:  # noqa: BLE001 - startup report only, no error text with connection details
            errors.append("The database cannot be reached. Check DATABASE_URL and that the database is running.")
    return {"ok": not errors, "errors": errors, "warnings": warnings, "publish_mode": publish_mode(),
            "dry_run": dry_run_mode(), "test_mode": test_mode(), "host": host, "host_local": local,
            "public_url": public, "accounts": accounts_on,
            "database": kind, "token_key": key_state}
