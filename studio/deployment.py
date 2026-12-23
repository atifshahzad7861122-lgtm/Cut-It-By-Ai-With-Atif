"""Deployment verification: a safe read-only checklist for a PeakCut install.

It checks local configuration and services and never changes anything, calls a social platform or prints a
secret value. Live publishing, Docker and external PostgreSQL are listed as checks that need the owner or
operator; they are not run here.
"""
import os
import time

from . import config, ctx

LIMITS = ("Read-only checks on local settings and services. Nothing is sent to a platform, nothing is changed "
          "and no secret value is printed.")


def _row(name, status, detail, required=False):
    return {"name": name, "status": status, "detail": detail, "required": bool(required)}


def verify(user: str = None) -> dict:
    """Run the safe deployment checks and return plain results. No network call and no write."""
    now = time.time()
    uid = user or ctx.uid_or_none()
    checks = []

    # Configuration (local only; never touches the network)
    cfg = {}
    try:
        from . import safety
        cfg = safety.validate_config(check_db=False)
        if cfg.get("errors"):
            checks.append(_row("Configuration", "fail", "; ".join(cfg["errors"]), True))
        elif cfg.get("warnings"):
            checks.append(_row("Configuration", "warn", " ".join(cfg["warnings"]), False))
        else:
            checks.append(_row("Configuration", "pass",
                               f"Host {cfg.get('host') or 'local'}; sign-in {'on' if cfg.get('accounts') else 'off'}.",
                               False))
    except Exception as e:  # noqa: BLE001 - a broken settings check stays a plain row
        checks.append(_row("Configuration", "warn", "Configuration could not be checked: " + str(e)[:120], False))

    # Database reachable
    db_kind = "sqlite"
    try:
        import sqlalchemy as sa
        from . import db
        with db.engine.connect() as c:
            c.execute(sa.text("select 1"))
            try:
                db_kind = db.engine.url.get_backend_name()
            except Exception:  # noqa: BLE001
                db_kind = "sqlite"
        checks.append(_row("Database", "pass", f"Reachable ({db_kind}).", True))
    except Exception as e:  # noqa: BLE001 - no connection details in the message
        checks.append(_row("Database", "fail", "The database cannot be reached: " + str(e)[:120], True))

    # Data folder writable
    try:
        folder = config.user_dir(uid) if uid else getattr(config, "DATA_DIR", config.ROOT / "data")
        probe = folder
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        if probe.exists() and os.access(str(probe), os.W_OK):
            checks.append(_row("Data folder", "pass", f"Writable: {folder.name if folder == probe else probe.name}.",
                               True))
        else:
            checks.append(_row("Data folder", "fail", "The data folder is not writable by this process.", True))
    except Exception as e:  # noqa: BLE001
        checks.append(_row("Data folder", "warn", "The data folder could not be checked: " + str(e)[:120], False))

    # Publish safety mode
    try:
        from . import safety
        mode = safety.publish_mode()
        test = safety.test_mode()
        dry = safety.dry_run_mode()
        if test:
            checks.append(_row("Publish mode", "warn",
                               "PEAKCUT_TEST_MODE is on; real publishing and Drive writes are refused.", False))
        elif mode == "live":
            checks.append(_row("Publish mode", "warn",
                               "PEAKCUT_PUBLISH_MODE=live: real uploads are allowed when the owner approves them.",
                               False))
        elif dry:
            checks.append(_row("Publish mode", "pass", "Dry run: checks run and nothing is uploaded.", False))
        else:
            checks.append(_row("Publish mode", "pass", "Blocked (fail-closed); no real upload is possible.",
                               False))
    except Exception as e:  # noqa: BLE001
        checks.append(_row("Publish mode", "warn", "Publish mode could not be checked: " + str(e)[:120], False))

    # Token key (only the source name, never the value)
    key_state = str(cfg.get("token_key") or "")
    if key_state and key_state != "missing":
        checks.append(_row("OAuth token key", "pass", "Available (" + key_state.split(":", 1)[0] + ").", False))
    else:
        checks.append(_row("OAuth token key", "warn",
                           "Not available. Set PEAKCUT_TOKEN_KEY or PEAKCUT_TOKEN_KEY_FILE before connecting "
                           "social accounts.", False))

    # Video tools
    try:
        from . import tools as _tools
        missing = _tools.missing()
        if missing:
            checks.append(_row("Video tools", "fail",
                               "Missing: " + ", ".join(missing) + ". Install ffmpeg to clip videos.", True))
        else:
            checks.append(_row("Video tools", "pass", "ffmpeg and ffprobe are available.", True))
    except Exception as e:  # noqa: BLE001
        checks.append(_row("Video tools", "fail", "Video tools could not be checked: " + str(e)[:120], True))

    # Alert channels
    try:
        from . import alerts
        with ctx.as_user(uid) if uid else _null():
            ok = bool(alerts.configured())
        checks.append(_row("Report and alert channels", "pass" if ok else "warn",
                           "Discord or Telegram is set up." if ok else
                           "Not set up. Reports and alerts show only in the app.", False))
    except Exception as e:  # noqa: BLE001
        checks.append(_row("Report and alert channels", "warn",
                           "Channels could not be checked: " + str(e)[:120], False))

    # Connected account state (local saved data only)
    try:
        from . import autonomy
        summary = autonomy.account_summary(uid) if uid else {"accounts": [], "connection_expired": 0}
        expired = int(summary.get("connection_expired") or 0)
        total = len(summary.get("accounts") or [])
        if expired:
            checks.append(_row("Social accounts", "warn",
                               f"{expired} of {total} connected account(s) need the owner to reconnect with OAuth.",
                               False))
        elif not total:
            checks.append(_row("Social accounts", "warn", "No social account is connected yet.", False))
        else:
            checks.append(_row("Social accounts", "pass", f"{total} connected account(s).", False))
    except Exception as e:  # noqa: BLE001
        checks.append(_row("Social accounts", "warn", "Accounts could not be checked: " + str(e)[:120], False))

    # Checks that need an owner or operator and are never run from here
    checks.append(_row("Live publish and OAuth callback", "skip",
                       "Not run here. A live upload needs an owner-connected account, an https callback and "
                       "explicit owner authorization.", False))
    if db_kind != "postgresql":
        checks.append(_row("External PostgreSQL", "skip",
                           "This install uses SQLite. A Docker or external PostgreSQL check needs the operator.",
                           False))
    else:
        checks.append(_row("External PostgreSQL", "skip",
                           "Connected to PostgreSQL. A Docker or backup/restore drill needs the operator.", False))

    failed = [c for c in checks if c["status"] == "fail"]
    warned = [c for c in checks if c["status"] == "warn"]
    skipped = [c for c in checks if c["status"] == "skip"]
    return {"checked_at": now,
            "ok": not any(c["status"] == "fail" and c["required"] for c in checks) and not failed,
            "summary": {"passed": sum(1 for c in checks if c["status"] == "pass"),
                        "failed": len(failed), "warnings": len(warned), "skipped": len(skipped),
                        "total": len(checks)},
            "checks": checks, "limits": LIMITS}


class _null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False
