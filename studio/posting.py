"""Post queue: decides when each finished clip goes to which account, posts it, and tracks views."""
import atexit
import math
import os
import secrets
import socket
import threading
import time
from pathlib import Path

import json

import sqlalchemy as sa

from . import accounts, adapters, alerts, config, creators, ctx, db, errors as error_types, events, idempotency, jobs, live, safety, workflow

_lock = threading.RLock()
_FILE = config.DATA_DIR / "posts.json"
try:
    _posts: list = json.loads(_FILE.read_text(encoding="utf-8")) if _FILE.exists() else []
except ValueError:
    _posts = []

# One process owns the queue at a time. The lock holds its pid, this computer's name, and a nonce that only that
# process knows: a second copy of PeakCut can read posts but must never write them (until now both could, and the
# last one to save silently erased the other's work).
_owned_nonce = None
_loop_ok = True


def _mine() -> list:
    u = ctx.uid()
    return [p for p in _posts if p.get("user") == u]
OPEN = ("scheduled", "posting")


# ---------------------------------------------------------------- emergency stop
# A single owner switch that holds every waiting post and refuses new queue entries until it is turned off.
def _stop_file() -> Path:
    return config.DATA_DIR / "publish_stop.json"


def _stop_data() -> dict:
    try:
        data = json.loads(_stop_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _empty_stop() -> dict:
    return {"stopped": False, "at": 0.0, "by": "", "scope": ""}


def stop_status(user: str = None) -> dict:
    """Is the emergency stop on for this owner? Never raises; a missing or damaged file means it is off."""
    try:
        data = _stop_data()
        users = data.get("users")
        if not isinstance(users, dict):
            # old shared file format: one switch for everyone
            if data.get("stopped"):
                return {"stopped": True, "at": float(data.get("at") or 0), "by": str(data.get("by") or ""),
                        "scope": str(data.get("scope") or "all")}
            return _empty_stop()
        uid = user if user is not None else ctx.uid_or_none()
        row = users.get(str(uid)) if uid else None
        if not isinstance(row, dict):
            return _empty_stop()
        return {"stopped": bool(row.get("stopped")), "at": float(row.get("at") or 0),
                "by": str(row.get("by") or ""), "scope": str(row.get("scope") or "all")}
    except Exception:  # noqa: BLE001 - a status read never raises
        return _empty_stop()


def _write_stop(stopped: bool, user: str, scope: str = "all") -> None:
    uid = str(user or "")
    if not uid:
        return
    path = _stop_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _stop_data()
        users = dict(data.get("users")) if isinstance(data.get("users"), dict) else {}
        if stopped:
            users[uid] = {"stopped": True, "at": time.time(), "by": uid[:40], "scope": str(scope or "all")[:20]}
        else:
            users.pop(uid, None)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"users": users}), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _resume_problem(p: dict) -> tuple:
    """Why a held post must stay held on resume, or ('', '') when it is valid and authorized again."""
    try:
        with ctx.as_user(p.get("user") or ctx.uid()):
            if safety.publish_mode() == "blocked" and not safety.test_mode():
                return "PUBLISH_BLOCKED", "Publishing is blocked. Set PEAKCUT_PUBLISH_MODE first."
            from . import approvals
            ok, why = approvals.can_publish(p["job"], p["clip"], user=p.get("user"), account=p.get("account"))
            if not ok:
                return "APPROVAL_REQUIRED", why
            acc = accounts.get(p.get("account"))
            if not acc:
                return "NON_RETRYABLE_ERROR", "That account was disconnected."
            if accounts._connection_status(acc) != "connected":
                return "ACCOUNT_RECONNECT_REQUIRED", "The account connection needs reconnecting."
            if acc.get("paused"):
                return "ACCOUNT_PAUSED", "The account is paused."
            campaign_key = p.get("campaign") or ""
            if campaign_key and not accounts.eligible_for_campaign(p["account"], campaign_key):
                return "ACCOUNT_NOT_ELIGIBLE", "The account is not eligible for this campaign."
            allowed, policy_why, _ = safety.policy_for_account(acc)
            if not allowed:
                return "PERMISSION_ERROR", policy_why
            return "", ""
    except Exception as e:  # noqa: BLE001 - a check that fails never releases a post
        return "NON_RETRYABLE_ERROR", error_types.safe_message(e)


def stop_all(scope: str = "all", user: str = None) -> dict:
    """Emergency stop: hold every waiting post for this owner and refuse new queue entries.

    Already running uploads are not cancelled or corrupted; only waiting posts are held. Nothing is deleted.
    """
    scope = str(scope or "all").strip().lower()[:20] or "all"
    user = user or ctx.uid_or_none()
    if not user:
        raise ValueError("Sign in to use the emergency stop.")
    held = 0
    with _lock:
        for p in _posts:
            if p.get("user") != user:
                continue
            if p.get("status") == "scheduled":
                p["status"] = "held"
                p["held_at"] = time.time()
                p["error_code"] = "EMERGENCY_STOP"
                p["error"] = "Held by emergency stop. Resume publishing to send it again."
                held += 1
        if held:
            try:
                _save()
            except Exception:  # noqa: BLE001 - the stop switch must still be recorded
                pass
        _write_stop(True, user, scope=scope)
    try:
        from . import opslog
        opslog.write("publishing_emergency_stop", user=user or "", scope=scope, held=held)
    except Exception:  # noqa: BLE001
        pass
    try:
        ctx.bump(user or '')
    except Exception:  # noqa: BLE001
        pass
    return {**stop_status(user), "held": held}


def resume_all(user: str = None) -> dict:
    """Turn the emergency stop off and put back only held posts that are still valid and authorized."""
    user = user or ctx.uid_or_none()
    if not user:
        raise ValueError("Sign in to resume publishing.")
    resumed, kept = 0, 0
    with _lock:
        for p in _posts:
            if p.get("user") != user:
                continue
            if p.get("status") == "held":
                code, why = _resume_problem(p)
                if code:
                    p.update(status="held", error_code=code,
                             error="Not resumed: " + (why or code), held_checked_at=time.time())
                    kept += 1
                    continue
                due = max(float(p.get("due_at") or 0), time.time())
                p.update(status="scheduled", due_at=due, error_code="", error=None)
                p.pop("held_at", None)
                resumed += 1
        if resumed or kept:
            try:
                _save()
            except Exception:  # noqa: BLE001
                pass
        _write_stop(False, user)
    try:
        from . import opslog
        opslog.write("publishing_resumed", user=user or "", resumed=resumed, kept_held=kept)
    except Exception:  # noqa: BLE001
        pass
    try:
        ctx.bump(user or '')
    except Exception:  # noqa: BLE001
        pass
    return {**stop_status(user), "resumed": resumed, "kept_held": kept}


def views_by_campaign() -> dict:
    """Views the platforms reported, per campaign, for posts that really belong to one. Nothing is inferred."""
    out: dict = {}
    for p in _mine():
        key = p.get("campaign") or ""
        if not key or p.get("status") != "posted":
            continue
        try:
            v = int(p.get("views") or 0)
        except (TypeError, ValueError):
            v = 0
        out[key] = out.get(key, 0) + max(0, v)
    return out


def _lock_path() -> Path:
    return config.DATA_DIR / "posts.lock"


def _host() -> str:
    return socket.gethostname()


def _windows_pid_listed(pid: int) -> bool:
    """Is the process id in Windows' own process list? Used when it cannot be opened (another account, or a
    handle that will not open). If the list cannot be read either, say "alive": a lock is never taken over on a
    guess."""
    import ctypes
    from ctypes import wintypes

    class ENTRY(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ENTRY)]
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ENTRY)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)          # TH32CS_SNAPPROCESS
    if not snap or int(snap) == -1:
        return True                                           # cannot tell: fail closed
    try:
        entry = ENTRY()
        entry.dwSize = ctypes.sizeof(ENTRY)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if int(entry.th32ProcessID) == int(pid):
                return True
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        return False
    finally:
        kernel32.CloseHandle(snap)


def _pid_alive(pid: int) -> bool:
    """Is that process still running on this computer?"""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        handle = kernel32.OpenProcess(0x00100000, False, int(pid))          # SYNCHRONIZE
        if handle:
            try:
                if kernel32.WaitForSingleObject(handle, 0) == 0x102:        # WAIT_TIMEOUT: still running
                    return True
            finally:
                kernel32.CloseHandle(handle)
            return False
        return _windows_pid_listed(pid)                                    # access denied: look it up instead
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def lock_owner() -> dict:
    """What the lock file says, or None when there is no lock (or it cannot be read)."""
    try:
        data = json.loads(_lock_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def acquire_instance_lock() -> dict:
    """Take the queue for this process, or explain why not. A lock from a dead process on this computer is taken
    over; a lock from another computer is left alone (shared storage must fail closed, not guess)."""
    global _owned_nonce
    if config.env("PEAKCUT_POST_LOCK", "1") == "0":
        return {}
    path = _lock_path()
    me = {"pid": os.getpid(), "host": _host(), "nonce": secrets.token_hex(16), "started_at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            cur = lock_owner()
            if not cur or not cur.get("nonce") or not cur.get("pid"):
                raise ValueError("The post queue is locked, and the lock cannot be read. Close any other PeakCut, "
                                 "or delete posts.lock if you are sure nothing else is running.") from None
            if cur.get("host") == _host() and int(cur.get("pid") or 0) == os.getpid() and cur.get("nonce") == _owned_nonce:
                return cur                                    # already ours
            if cur.get("host") != _host():
                raise ValueError("The post queue is locked by another computer. Close PeakCut there first: two "
                                 "computers must not post from the same folder.")
            if int(cur.get("pid") or 0) != os.getpid() and _pid_alive(int(cur.get("pid") or 0)):
                raise ValueError("Another PeakCut is already running and managing the post queue. Close it first.")
            # same computer, that process is gone: this is a leftover lock from a crash
            try:
                path.unlink()
            except OSError:
                raise ValueError("Another PeakCut is already managing the post queue.") from None
            continue
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(me, f)
            _owned_nonce = me["nonce"]
            atexit.register(release_instance_lock)
            return me
    raise ValueError("The post queue lock could not be taken. Try again.")


def release_instance_lock() -> None:
    global _owned_nonce
    if not _owned_nonce:
        return
    cur = lock_owner()
    if cur and cur.get("nonce") == _owned_nonce:
        try:
            _lock_path().unlink()
        except OSError:
            pass
    _owned_nonce = None


def _assert_owner() -> None:
    """Before every write: is this still the process that owns the queue?"""
    if not _owned_nonce:
        return
    cur = lock_owner()
    if not cur or cur.get("nonce") != _owned_nonce:
        raise ValueError("Another PeakCut process has taken over the post queue. This one will not write to it.")


def _save():
    with _lock:
        _assert_owner()
        tmp = _FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_posts, indent=1), encoding="utf-8")
        tmp.replace(_FILE)


def mark_rules_stale(campaign_key: str, version: int, rules_hash: str, user: str = None) -> int:
    """After a campaign rule change: waiting posts for that campaign ask for a new review before they go out."""
    key = str(campaign_key or "")
    if not key:
        return 0
    changed = 0
    with _lock:
        for p in _posts:
            if p.get("campaign") != key or (user and p.get("user") != user):
                continue
            if p.get("status") in ("scheduled", "failed", "dry_run"):
                p.update(rules_stale=True, rules_version=int(version), rules_hash=str(rules_hash),
                         error="Campaign rules changed. Review this clip against the new rules before posting.",
                         error_code="APPROVAL_REQUIRED")
                if p.get("status") == "dry_run":
                    p["status"] = "scheduled"
                    p["due_at"] = time.time() + 30
                    p["dry_run"] = False
                changed += 1
        if changed:
            try:
                _save()
                ctx.bump(user or '')
            except Exception:  # noqa: BLE001 - keep the queue as it was if this process may not write it
                pass
    return changed


def forget(uid: str):
    """Drop everything queued or recorded for a deleted account, so nothing is posted or retried for it any more."""
    with _lock:
        for p in _posts:
            if p.get("user") == uid:
                p["status"] = "deleted"          # the posting loop may be holding this one already: it then skips it
        _posts[:] = [p for p in _posts if p.get("user") != uid]
        _save()


def _day(t):
    return time.strftime("%Y-%m-%d", time.localtime(t))


def _mirror(p):
    """Copy the post's state onto its clip so the clip card can show it."""
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    if clip is not None:
        clip.setdefault("posts", {})[p["id"]] = {k: p.get(k) for k in ("account", "account_name", "platform", "status", "url", "due_at", "error", "processing")}
        jobs.save(job)


def _effective_limits(account_id, gap_min, cap) -> tuple:
    """Combine the caller's spacing with the owner's limits for this exact account (the stricter wins)."""
    try:
        acc = accounts.get(account_id)
    except Exception:  # noqa: BLE001
        acc = None
    lim = accounts.account_limits(acc) if acc else {"daily_cap": None, "min_gap_min": None}
    gap = int(gap_min or 0)
    daily = int(cap) if cap is not None else None
    if lim.get("min_gap_min") is not None:
        gap = max(gap, int(lim["min_gap_min"]))
    if lim.get("daily_cap") is not None:
        daily = int(lim["daily_cap"]) if daily is None else min(daily, int(lim["daily_cap"]))
    return gap, (daily if daily is not None else 10 ** 6)


def _next_slot(account_id, gap_min, cap):
    """Earliest time that respects the gap between posts and the daily cap for this account."""
    gap_min, cap = _effective_limits(account_id, gap_min, cap)
    mine = [p for p in _mine() if p["account"] == account_id and p["status"] in OPEN + ("posted",)]
    # no gap: as soon as it's made, whatever else is queued; with a gap: that long after the account's last post
    t = time.time() if not gap_min else max(time.time(), max((p.get("posted_at") or p["due_at"] for p in mine), default=0) + gap_min * 60)
    for _ in range(30):
        if sum(1 for p in mine if _day(p.get("posted_at") or p["due_at"]) == _day(t)) < cap:
            break
        lt = time.localtime(t + 86400)
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1))  # 9:00 next day
    return t


def _cross_post_allowed(job: dict, clip: dict, campaign_key: str = "") -> bool:
    """Only an explicit owner/campaign allowance permits the same clip on more than one account."""
    for src in (job or {}, (job or {}).get("options") or {}, clip or {}):
        if isinstance(src, dict) and src.get("allow_cross_post") is True:
            return True
    key = str(campaign_key or (job or {}).get("campaign") or "")
    if key:
        try:
            from . import campaign_rules
            rules = (campaign_rules.current(key) or {}).get("rules") or {}
            fields = rules.get("fields") if isinstance(rules, dict) else None
            val = ((fields or {}).get("cross_post") or {}).get("value") if isinstance(fields, dict) else None
            if val is True or str(val or "").strip().lower() in ("true", "yes", "allowed"):
                return True
        except Exception:  # noqa: BLE001 - missing rules never allow an extra post
            pass
    return False


def _other_account_posted(post: dict, user: str = None) -> dict:
    return next((o for o in _posts if o is not post and o.get("job") == post.get("job")
                 and o.get("clip") == post.get("clip") and o.get("account") != post.get("account")
                 and o.get("user") == post.get("user") and o.get("status") in ("posted", "posting")), {})


def _approval_covers_cross(post: dict, other: dict) -> bool:
    """An approval that explicitly names both accounts permits the same clip on both."""
    if not other or not post.get("account") or not other.get("account"):
        return False
    try:
        from . import approvals
        st = approvals.state(post.get("job"), post.get("clip"), user=post.get("user"), account=post.get("account")) or {}
        accts = st.get("accounts") or []
        return st.get("state") == "approved" and bool(accts) and post["account"] in accts and other["account"] in accts
    except Exception:  # noqa: BLE001 - an approval check that fails never permits another post
        return False


def _account_cap_block(post: dict, acc: dict) -> str:
    """Per-account daily cap and minimum gap re-checked just before an upload."""
    lim = accounts.account_limits(acc)
    cap, gap = lim.get("daily_cap"), lim.get("min_gap_min")
    if cap is None and gap is None:
        return ""
    mine = [p for p in _mine() if p.get("id") != post.get("id") and p.get("account") == post.get("account")
            and p.get("status") in OPEN + ("posted", "posting")]
    if cap is not None:
        today = sum(1 for p in mine if _day(p.get("posted_at") or p.get("due_at")) == _day(time.time())
                    and p.get("status") in OPEN + ("posted", "posting"))
        if today >= int(cap):
            return f"daily cap reached for this account ({today} of {cap})."
    if gap:
        last = max((float(p.get("posted_at") or 0) for p in mine if p.get("status") in ("posted", "posting")), default=0.0)
        if last and time.time() - last < int(gap) * 60:
            return f"minimum gap for this account is {gap} minutes; the last post was too recent."
    return ""


MAX_AHEAD = 366 * 86400      # a post can be planned up to a year ahead


def _when(at) -> float:
    """A time picked by hand on the schedule: a Unix time, now or later (a minute's slack for a slow click)."""
    try:
        t = float(at)
    except (TypeError, ValueError):
        raise ValueError("Pick a date and time for this post.")
    if t != t or t < time.time() - 60:
        raise ValueError("That time has already passed. Pick a time from now on.")
    if t > time.time() + MAX_AHEAD:
        raise ValueError("Posts can be planned up to a year ahead.")
    return max(t, time.time())


def enqueue(job, clip, account_ids, now=False, at=None, day=None, gap_min=None, cap=None, visibility="") -> list:
    c = creators.get(job["creator"]) or creators.DEFAULTS
    gap_min = c["post_gap_min"] if gap_min is None else gap_min    # a campaign's auto-post brings its own spacing
    cap = c["daily_cap"] if cap is None else cap
    at = None if now or at is None else _when(at)
    visibility = str(visibility or "").strip().lower()
    if visibility not in ("", "private", "unlisted", "public"):
        raise ValueError("Visibility must be private, unlisted or public.")
    made = []
    with _lock:
        if stop_status(ctx.uid_or_none()).get("stopped"):
            raise ValueError("Publishing is stopped by the emergency stop. Resume publishing before adding posts.")
        if safety.publish_mode() == "blocked" and not safety.test_mode():
            raise ValueError("Publishing is blocked. Set PEAKCUT_PUBLISH_MODE to private_only or live before adding posts.")
        if day is not None and at is not None:  # added from a day on the calendar: that day's limit counts
            d0 = float(day)   # the limit is per platform: three a day means three on YouTube, three on Instagram, three on TikTok
            dcap = int(accounts.settings().get("day_limit", 3))
            want = {}
            for aid in account_ids:
                a = accounts.get(aid)
                if a and not a.get("paused"):
                    want[a["platform"]] = want.get(a["platform"], 0) + 1
            for plat, n in want.items():
                used = sum(1 for p in _mine() if p["status"] in OPEN + ("posted",) and p.get("platform") == plat
                           and d0 <= (p.get("posted_at") or p["due_at"]) < d0 + 86400)
                if used + n > dcap:
                    name = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}.get(plat, plat)
                    raise ValueError(f"{name} already has {used} of {dcap} posts on this day. Pick another day for {name}.")
        campaign_key = job.get("campaign") or c.get("campaign_use") or ""
        for aid in account_ids:
            acc = accounts.get(aid)
            if not acc or accounts._connection_status(acc) != "connected":
                continue  # no account is used unless it is explicitly connected
            if not adapters.supports_publish(acc.get("platform")):
                continue  # this platform cannot accept video posts
            if acc.get("paused"):
                continue  # paused accounts get no new posts, with or without a campaign
            if campaign_key and not accounts.eligible_for_campaign(aid, campaign_key):
                continue  # not eligible for this campaign
            if any(p["job"] == job["id"] and p["clip"] == clip["id"] and p["account"] == aid
                   and (p["status"] in OPEN + ("posted",) or p.get("unknown_outcome")) for p in _mine()):
                continue  # never post the same clip to the same account twice, even after an unknown upload outcome
            if not _cross_post_allowed(job, clip, campaign_key):
                other = next((p for p in _mine() if p["job"] == job["id"] and p["clip"] == clip["id"]
                              and p["account"] != aid and p["status"] in ("posted", "posting")), None)
                probe = {"job": job["id"], "clip": clip["id"], "account": aid, "user": ctx.uid()}
                if other and not _approval_covers_cross(probe, other):
                    continue  # duplicate on another account is blocked unless the campaign/approval allows it
            due = time.time() if now else at if at is not None else _next_slot(aid, gap_min, cap)
            p = {"id": secrets.token_hex(8), "user": ctx.uid(), "job": job["id"], "clip": clip["id"], "creator": job["creator"],
                 "campaign": campaign_key,
                 "account": aid, "account_name": acc["name"], "platform": acc["platform"], "status": "scheduled",
                 "due_at": due, "created": time.time(), "title": clip.get("title") or clip.get("hook") or "Clip",
                 "score": clip.get("score", 0), "tries": 0, "url": "", "remote_id": "", "error": None, "views": None,
                 "error_code": "", "artifact_id": clip.get("artifact_id") or workflow.artifact_id_for(job, clip),
                 "now": bool(now)}     # "Post now" was pressed: it goes out even while posting is paused
            if visibility:
                p["visibility"] = visibility
            _posts.append(p)
            made.append(p)
        _save()
    for p in made:
        _mirror(p)
    return made


def on_clip_ready(job, clip):
    """Called once when a clip first finishes rendering. A clip made for a campaign with auto-post on goes by the
    campaign's settings (from a video, an upload or a recording alike); otherwise by its streamer's auto-post."""
    e = creators.campaign(None, job.get("campaign")) if job.get("campaign") else None
    ap = (e or {}).get("autopost") or {}
    if e and e.get("ready", True) and ap.get("on") and ap.get("accounts"):
        if clip.get("score", 0) < ap["min_score"]:
            return  # includes hand-made clips (score 0): those wait for you to press Post
        mine = {a["id"] for a in accounts.list_accounts()}
        made = enqueue(job, clip, [a for a in ap["accounts"] if a in mine], gap_min=ap["gap_min"], cap=ap["cap"])
        if made and job.get("creator"):
            creators.log(job["creator"], f"{e['name']}: queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")
        return
    c = creators.get(job["creator"])
    if not c or not c["autopost"] or not c["accounts"]:
        return
    if clip.get("score", 0) < c["post_min_score"]:
        return  # includes hand-made clips (score 0): those wait for you to press Post
    made = enqueue(job, clip, c["accounts"])
    if made:
        creators.log(c["id"], f"Queued for {len(made)} account(s): {clip.get('title') or clip.get('hook')}")


def _caption(clip, creator):
    # A description the person wrote themselves is posted as it is, without the AI's hashtags added to it, and
    # one that already ends with its hashtags does not get them twice.
    tags = "" if clip.get("fixed_description") or clip.get("hashtags_in_description") else " ".join("#" + h for h in clip.get("hashtags", []))
    return "\n\n".join(x for x in (clip.get("description", ""), tags, creator.get("post_footer", "")) if x)


_yt_pause = [0.0]          # YouTube posts wait until this time (the app's daily allowance from Google is used up)
APPROVAL_WAIT = 600        # a post with no approval is looked at again in ten minutes


def _pacific_zone():
    """California's timezone, daylight saving included. Kept separate so a missing timezone database can be
    handled in one place (and tested)."""
    from zoneinfo import ZoneInfo
    return ZoneInfo("America/Los_Angeles")


def _pacific_midnight():
    """The next midnight in California, when Google's daily API allowance resets, or None when there is no
    timezone database to work it out with. It is never guessed: a wrong hour would send posts at the wrong time."""
    from datetime import datetime, timedelta
    try:
        now = datetime.now(_pacific_zone())
    except Exception:  # noqa: BLE001 - no tzdata (usually a Windows install without it)
        return None
    return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()


class _UploadFailed(Exception):
    """Wraps an upload exception so the outer catch can record the attempt safely."""

    def __init__(self, original):
        super().__init__(str(original))
        self.original = original


def _attempt_start(p, artifact_id, run_id, approval_id, acc, pkey, attempt_id):
    try:
        with db.engine.begin() as c:
            c.execute(db.publish_attempts.insert().values(
                id=attempt_id, user_id=str(p.get("user") or "")[:40], run_id=str(run_id or "")[:48],
                artifact_id=str(artifact_id or "")[:48], post_id=str(p.get("id") or "")[:40],
                platform=str(acc.get("platform") or "")[:20], account=str(p.get("account") or "")[:60],
                approval_id=str(approval_id or "")[:24], idempotency_key=str(pkey or "")[:160],
                state="started", started_at=time.time()))
    except Exception:  # noqa: BLE001 - the attempt record must not stop publishing, the approval check already ran
        pass


def _attempt_finish(attempt_id, state, *, remote_id="", response_status=None, response=None,
                    error_code="", error_message=""):
    if not attempt_id:
        return
    try:
        with db.engine.begin() as c:
            c.execute(sa.update(db.publish_attempts).where(db.publish_attempts.c.id == attempt_id).values(
                state=str(state)[:16], remote_id=str(remote_id or "")[:160], response_status=response_status,
                error_code=str(error_code or "")[:40], error_message=str(error_message or "")[:400],
                response=json.dumps(response or {}, default=str)[:4000], finished_at=time.time()))
    except Exception:  # noqa: BLE001
        pass


def _apply_publish_result(p, acc, title, result, replayed=False):
    rid, url = result.get("remote_id", ""), result.get("url", "")
    if acc.get("platform") == "youtube":
        p.update(status="posting", processing=True, uploaded_at=p.get("uploaded_at") or time.time(),
                 remote_id=rid, url=url, error=None, error_code="")
    else:
        p.update(status="posted", posted_at=p.get("posted_at") or time.time(), remote_id=rid, url=url,
                 error=None, error_code="")
        if not replayed:
            creators.log(p.get("creator"), f"Posted to {acc.get('name')}: {title}")


def _advance_publish_state(job, artifact_id, p):
    if not job:
        return
    workflow.advance_job(job, "APPROVED", artifact_id=artifact_id, message="Clip approved")
    workflow.advance_job(job, "PUBLISH_PENDING", artifact_id=artifact_id, message="Publishing started")
    if p.get("status") == "posted":
        workflow.advance_job(job, "PUBLISHED", artifact_id=artifact_id, message="Published")
        workflow.advance_job(job, "COMPLETED", artifact_id=artifact_id, message="Workflow completed")


def _post(p):
    from . import approvals      # imported here: approvals reads jobs, which this module also uses
    if stop_status(p.get("user") or ctx.uid_or_none()).get("stopped"):
        p.update(status="held", held_at=time.time(), error_code="EMERGENCY_STOP",
                 error="Held by emergency stop. Resume publishing to send it again.")
        _save()
        _mirror(p)
        return
    if safety.publish_mode() == "blocked" and not safety.test_mode():
        p.update(status="held", held_at=time.time(), error_code="PUBLISH_BLOCKED",
                 error="Held: publishing is blocked. Set PEAKCUT_PUBLISH_MODE to private_only or live first.")
        _save()
        _mirror(p)
        return
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    if job and clip:
        # Nothing is uploaded without the owner's approval of this clip, as it is now, for this account. A post
        # that fails this check stays in the queue and asks again later, so approving it afterwards lets it go out
        # without being added again. A post whose clip is gone falls through to the plain "no longer exists" error.
        ok, why = approvals.can_publish(p["job"], p["clip"], user=p.get("user"), account=p.get("account"))
        if not ok:
            p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error=f"Not posted: {why}",
                     error_code="APPROVAL_REQUIRED")
            _save()
            _mirror(p)
            return
    if p.get("platform") == "youtube" and time.time() < _yt_pause[0]:
        p.update(due_at=_yt_pause[0] + 60)
        _save()
        return
    acc = accounts.get(p["account"])
    if not acc:
        p.update(status="failed", error="That account was disconnected.", error_code="NON_RETRYABLE_ERROR")
        _save()
        _mirror(p)
        return
    if accounts._connection_status(acc) != "connected":
        p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error_code="APPROVAL_REQUIRED",
                 error="Not posted: this account connection needs reconnecting before it can post.")
        _save()
        _mirror(p)
        return
    if acc.get("paused"):
        p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error_code="ACCOUNT_PAUSED",
                 error="Not posted: this account is paused. Resume it in Connected apps to post again.")
        _save()
        _mirror(p)
        return
    campaign_key = p.get("campaign") or (job or {}).get("campaign") or ""
    if campaign_key and not accounts.eligible_for_campaign(p["account"], campaign_key):
        p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error_code="ACCOUNT_NOT_ELIGIBLE",
                 error="Not posted: this account is not eligible for this campaign. Update its campaign eligibility in Connected apps.")
        _save()
        _mirror(p)
        return
    if clip and not _cross_post_allowed(job or {}, clip, campaign_key):
        other = _other_account_posted(p)
        if other and not _approval_covers_cross(p, other):
            who = other.get("account_name") or other.get("account") or "another account"
            p.update(status="failed", error_code="DUPLICATE_BLOCKED",
                     error=f"Duplicate blocked: this clip was already posted to {who}. The campaign terms do not allow the same clip on multiple accounts.")
            _save()
            _mirror(p)
            return
    allowed, policy_why, privacy_override = safety.policy_for_account(acc)
    if not allowed:
        p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error_code="PERMISSION_ERROR",
                 error="Not posted: " + policy_why)
        _save()
        _mirror(p)
        return
    limit_why = _account_cap_block(p, acc)
    if limit_why:
        p.update(status="scheduled", due_at=time.time() + APPROVAL_WAIT, error_code="RATE_LIMITED",
                 error="Not posted: " + limit_why)
        _save()
        _mirror(p)
        return
    attempt_id = ""
    pkey = ""
    pscope = "publish"
    try:
        if clip and clip.get("status") in ("queued", "rendering"):
            # the clip is being made again with new changes: post the new version once it's ready
            p.update(status="scheduled", due_at=time.time() + 30)
            _save()
            return
        if not clip or clip.get("status") != "done":
            raise RuntimeError("The clip no longer exists or is not finished.")
        if not acc:
            raise RuntimeError("That account was disconnected.")
        path = Path(job["dir"]) / "clips" / clip["file"]
        if not path.is_file():                     # gone from this computer: fetch the copy saved to Google Drive
            from . import drive
            path = drive.ensure_local(p.get("user") or ctx.uid(), job["id"], clip["id"], clip["file"], job["dir"]) or path
        creator = creators.get(job["creator"]) or dict(creators.DEFAULTS, name="clips")
        title, cap = clip.get("title") or clip.get("hook") or "Clip", _caption(clip, creator)
        privacy = privacy_override or str(p.get("visibility") or creator["privacy"])
        if safety.publish_mode() == "live" and not safety.test_mode():
            try:
                from . import opslog
                opslog.write("live_publish_attempt", user=p.get("user", ""), account=p.get("account", ""),
                             platform=acc.get("platform", ""), privacy=privacy)
            except Exception:  # noqa: BLE001 - audit must not stop the upload
                pass
        # Remember the artifact identity/hash for this publish (also needed by the idempotency key).
        rec = workflow.record_clip_artifact(job, clip)
        aid, ahash = rec.get("artifact_id", ""), rec.get("artifact_hash", "")
        p["artifact_id"] = aid
        approval = approvals.state(p["job"], p["clip"], user=p.get("user"), account=p.get("account")) or {}
        approval_id = str(approval.get("id") or "")
        run = workflow.ensure_run_for_job(job, user_id=p.get("user") or ctx.uid())
        run_id = (run or {}).get("id") or workflow.run_id_for(job)
        if safety.dry_run_mode():
            p.update(status="dry_run", dry_run=True, remote_id="", url="", error=None, error_code="",
                     dry_run_at=time.time(), planned={"platform": acc["platform"], "account": acc.get("name", ""),
                                                       "title": title, "artifact_id": aid, "artifact_hash": ahash})
            events.emit("external_call_finished", user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                        error_code="", detail=f"Dry run: {acc['platform']} publish planned, nothing sent")
            _save()
            _mirror(p)
            return
        pkey = idempotency.make_key("publish", p.get("id"), p.get("job"), p.get("clip"), p.get("account"),
                                    approval_id, aid, ahash)
        claim = idempotency.claim(pscope, pkey, user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                                  reclaim_stale=False)
        cstate = claim.get("state")
        if cstate == "succeeded":
            res = claim.get("result") or {}
            _apply_publish_result(p, acc, title, res, replayed=True)
            _advance_publish_state(job, aid, p)
            events.emit("external_call_finished", user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                        attempt_id=claim.get("attempt_id", ""), error_code="",
                        detail=f"Reused saved {acc['platform']} publish result; nothing sent again")
            _save()
            _mirror(p)
            return
        if cstate in ("unknown", "in_progress") and not claim.get("claimed"):
            msg = ("A previous publish attempt may have reached the platform. Check the account before retrying."
                   if cstate in ("unknown", "in_progress") else "Publishing is busy. Try again later.")
            p.update(status="failed", error=msg, error_code="NON_RETRYABLE_ERROR", unknown_outcome=True)
            events.emit("external_call_finished", user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                        attempt_id=claim.get("attempt_id", ""), error_code="NON_RETRYABLE_ERROR", detail=msg)
            _save()
            _mirror(p)
            return
        attempt_id = claim.get("attempt_id") or idempotency.new_attempt_id()
        _attempt_start(p, aid, run_id, approval_id, acc, pkey, attempt_id)
        events.emit("external_call_started", user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                    attempt_id=attempt_id, detail=f"Starting {acc['platform']} publish")
        try:
            if acc["platform"] == "youtube":
                rid, url = accounts.youtube_upload(acc, path, title, cap + "\n\n#Shorts", clip.get("hashtags", []), privacy)
            elif acc["platform"] == "instagram":
                rid, url = accounts.instagram_upload(acc, path, f"{title}\n\n{cap}", job["id"])
            elif acc["platform"] == "tiktok":
                rid, url = accounts.tiktok_upload(acc, path, f"{title}\n\n{cap}", privacy)
            else:
                raise RuntimeError("That kind of account is no longer supported.")
        except Exception as upload_err:  # noqa: BLE001
            raise _UploadFailed(upload_err) from upload_err
        processing = acc["platform"] == "youtube"
        result = {"remote_id": rid, "url": url, "platform": acc["platform"], "processing": processing}
        idempotency.finish(pscope, pkey, "succeeded", result=result, result_ref=str(rid or ""), attempt_id=attempt_id)
        _attempt_finish(attempt_id, "succeeded", remote_id=rid, response_status=200, response=result)
        _apply_publish_result(p, acc, title, result)
        _advance_publish_state(job, aid, p)
        events.emit("external_call_finished", user_id=p.get("user", ""), run_id=run_id, artifact_id=aid,
                    attempt_id=attempt_id, error_code="", detail=f"{acc['platform']} publish finished")
    except _UploadFailed as wrapped:
        e = wrapped.original
        code = error_types.classify_exception(e)
        detail = error_types.safe_message(e)
        ambiguous = error_types.is_ambiguous_external_error(e)
        events.emit("external_call_finished", user_id=p.get("user", ""), run_id=workflow.run_id_for(job) if job else "",
                    artifact_id=p.get("artifact_id", ""), attempt_id=attempt_id, error_code=code,
                    detail="Publish outcome is unknown after a timeout" if ambiguous else f"Publish failed: {detail}")
        if pkey:
            if ambiguous:
                idempotency.finish(pscope, pkey, "unknown", result={"error_code": code}, attempt_id=attempt_id)
            else:
                idempotency.finish(pscope, pkey, "failed", result={"error_code": code}, attempt_id=attempt_id)
        if ambiguous:
            _attempt_finish(attempt_id, "unknown", error_code=code, error_message=detail)
            p.update(status="failed", error_code=code, unknown_outcome=True,
                     error="The platform may have received this post before the timeout. Check the account before retrying.")
            _save()
            _mirror(p)
            return
        text = str(e)
        quota = "quotaExceeded" in text or "dailyLimitExceeded" in text
        upload_limit = ("uploadLimitExceeded" in text or "exceeded the number of videos" in text) and p.get("waited", 0) < 3
        _attempt_finish(attempt_id, "failed", error_code="RATE_LIMITED" if quota or upload_limit else code,
                        error_message=detail)
        if quota:
            # the app's own daily allowance from Google (every channel together) is used up: every YouTube post waits
            # until it resets (midnight Pacific time), then goes out in order. Nothing fails.
            reset = _pacific_midnight()
            if reset is None:
                _yt_pause[0] = time.time() + 3600
                p.update(status="scheduled", due_at=_yt_pause[0], error_code="RATE_LIMITED",
                         error="YouTube's daily upload allowance is used up. It will try again in an hour.")
                _save()
                _mirror(p)
                return
            _yt_pause[0] = reset
            p.update(status="scheduled", due_at=_yt_pause[0] + 60, error_code="RATE_LIMITED",
                     error="YouTube's daily upload allowance is used up. It will post after it resets.")
            _save()
            _mirror(p)
            return
        if upload_limit:
            # YouTube's own limit on how many videos this channel may upload in a day: trying again in 10 minutes
            # only fails again, so this clip waits for tomorrow (up to three days), and the card says why.
            p["waited"] = p.get("waited", 0) + 1
            lt = time.localtime(time.time() + 86400)
            p.update(status="scheduled", error_code="RATE_LIMITED",
                     due_at=time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 9, 0, 0, 0, 0, -1)),
                     error="YouTube's daily upload limit for this channel was reached. It will post tomorrow.")
            _save()
            _mirror(p)
            return
        p["tries"] += 1
        p["error"] = detail
        p["error_code"] = code
        if error_types.is_retryable(code) and p["tries"] < 3 and clip and acc:
            p.update(status="scheduled", due_at=time.time() + 600)  # try again in 10 minutes
            events.emit("retry_scheduled", user_id=p.get("user", ""), run_id=workflow.run_id_for(job) if job else "",
                        artifact_id=p.get("artifact_id", ""), attempt_id=attempt_id, error_code=code,
                        detail=f"Publish retry scheduled (try {p['tries']} of 3)")
        else:
            p["status"] = "failed"
            creators.log(p["creator"], f"Post failed on {p['account_name']}: {p['error']}")
            alerts.notify(f"post failed on {p['account_name']} ({p['title']}): {p['error'][:200]}", kind="post")
            events.emit("workflow_failed", user_id=p.get("user", ""), run_id=workflow.run_id_for(job) if job else "",
                        artifact_id=p.get("artifact_id", ""), attempt_id=attempt_id, error_code=code,
                        detail=f"Publish failed on {acc.get('name', '')}: {detail}")
    except Exception as e:  # noqa: BLE001
        code = error_types.classify_exception(e)
        detail = error_types.safe_message(e)
        p["tries"] = p.get("tries", 0) + 1
        p["error"] = detail
        p["error_code"] = code
        if p["tries"] < 3 and error_types.is_retryable(code) and jobs.get(p["job"]):
            p.update(status="scheduled", due_at=time.time() + 600)
        else:
            p["status"] = "failed"
            creators.log(p.get("creator"), f"Post failed on {p.get('account_name')}: {p['error']}")
            alerts.notify(f"post failed on {p.get('account_name')} ({p.get('title')}): {p['error'][:200]}", kind="post")
    _save()
    _mirror(p)


def _go(p):
    try:
        with ctx.as_user(p["user"]):
            _post(p)
    except Exception:  # noqa: BLE001
        pass


def _run():
    # Posts go out on time: the queue is looked at every 3 seconds, and each due post uploads on its own thread,
    # so nine posts planned for 6 pm all start at 6 pm instead of waiting behind each other's uploads.
    while True:
        time.sleep(3)
        now = time.time()
        stopped = {}
        due = []
        for p in list(_posts):
            if p["status"] != "scheduled" or p["due_at"] > now or not p.get("user"):
                continue
            owner = p["user"]
            if owner not in stopped:
                stopped[owner] = stop_status(owner).get("stopped")
            if not stopped[owner]:
                due.append(p)
        for p in due:
            try:
                with ctx.as_user(p["user"]):
                    if accounts.settings()["paused"] and not p.get("now"):
                        continue        # paused stops the queue; a clip you pressed "Post now" on still goes
                    with _lock:
                        if p["status"] != "scheduled":
                            continue
                        p["status"] = "posting"
                threading.Thread(target=_go, args=(p,), daemon=True).start()
            except Exception:  # noqa: BLE001
                pass


PROCESSING_MAX = 3 * 3600      # YouTube is still busy after this long: counted as posted (the video is there)
REASONS = {"duplicate": "YouTube found it's the same as a video already on the channel.",
           "length": "YouTube says the video is too long.", "copyright": "YouTube rejected it for copyright.",
           "uploadAborted": "The upload stopped before it finished.", "tooSmall": "YouTube says the file is too small.",
           "codec": "YouTube couldn't read the video."}


def _processing():
    """Every 20 seconds: YouTube uploads still being processed by YouTube become posted once it's done, or failed
    (with YouTube's reason) if it turned them down."""
    while True:
        time.sleep(20)
        check_processing()


GONE_CHECK, _gone_at = 6 * 3600, [0.0]


def check_gone(days=14):
    """Every few hours: YouTube posts from the last two weeks that YouTube no longer has (deleted on the channel, or
    taken down) stop showing as posted, and say what happened."""
    recent = [p for p in list(_posts) if p.get("platform") == "youtube" and p["status"] == "posted" and p.get("remote_id")
              and p.get("user") and time.time() - float(p.get("posted_at") or 0) < days * 86400]
    changed = False
    for uid in {p["user"] for p in recent}:
        try:
            with ctx.as_user(uid):
                for aid in {p["account"] for p in recent if p["user"] == uid}:
                    acc = accounts.get(aid)
                    ps = [p for p in recent if p["user"] == uid and p["account"] == aid]
                    if not acc:
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("processed", ""))
                        if state in ("deleted", "rejected"):
                            p.update(status="failed", removed=True, error=REASONS.get(why) or "This video is no longer on YouTube: it was deleted on the channel or taken down by YouTube.")
                            _mirror(p)
                            changed = True
        except Exception:  # noqa: BLE001 - looked at again next time
            pass
    if changed:
        _save()


def check_processing():
    if time.time() - _gone_at[0] > GONE_CHECK:
        _gone_at[0] = time.time()
        try:
            check_gone()
        except Exception:  # noqa: BLE001
            pass
    """YouTube uploads still being processed: posted once YouTube is done, failed if it turned them down."""
    waiting = [p for p in list(_posts) if p["status"] == "posting" and p.get("processing") and p.get("user")]
    for uid in {p["user"] for p in waiting}:
        try:
            with ctx.as_user(uid):
                mine = [p for p in waiting if p["user"] == uid]
                for aid in {p["account"] for p in mine}:
                    acc = accounts.get(aid)
                    ps = [p for p in mine if p["account"] == aid]
                    if not acc:
                        for p in ps:
                            p.update(status="failed", processing=False, error="That account was disconnected.")
                            _mirror(p)
                        continue
                    states = accounts.youtube_states(acc, [p["remote_id"] for p in ps])
                    for p in ps:
                        state, why = states.get(p["remote_id"], ("uploaded", ""))
                        late = time.time() - p.get("uploaded_at", time.time()) > PROCESSING_MAX
                        if state == "processed" or (state == "uploaded" and late):
                            p.update(status="posted", processing=False, posted_at=time.time(), error=None)
                            creators.log(p["creator"], f"Posted to {p['account_name']}: {p.get('title', '')}")
                        elif state in ("failed", "rejected", "deleted"):
                            msg = REASONS.get(why) or ("The video was deleted on YouTube." if state == "deleted" else f"YouTube couldn't finish the video ({why or state}).")
                            p.update(status="failed", processing=False, error=msg)
                            creators.log(p["creator"], f"Post failed on {p['account_name']}: {msg}")
                            alerts.notify(f"post failed on {p['account_name']} ({p.get('title', '')}): {msg}", kind="post")
                        else:
                            continue
                        _mirror(p)
        except Exception:  # noqa: BLE001 - asked again in 20 seconds
            pass
    if waiting:
        _save()


def _stats_for(recent):
    """Refresh reported metrics for recent posts. One platform's failure never stops the others."""
    problems = []
    for aid in {p["account"] for p in recent if p["platform"] == "youtube"}:
        acc = accounts.get(aid)
        if not acc:
            continue
        mine = [p for p in recent if p["account"] == aid and p.get("remote_id")]
        ids = [p["remote_id"] for p in mine]
        try:
            if hasattr(accounts, "youtube_metrics"):
                metrics = accounts.youtube_metrics(acc, ids)
                for p in mine:
                    row = metrics.get(p["remote_id"])
                    if row:
                        if row.get("views") is not None:
                            p["views"] = row["views"]
                        p["stats"] = dict(row)
                if hasattr(accounts, "youtube_analytics_metrics"):
                    extra = accounts.youtube_analytics_metrics(acc, ids)
                    for p in mine:
                        row2 = extra.get(p["remote_id"]) if isinstance(extra, dict) else None
                        if row2:
                            stats = p.get("stats") if isinstance(p.get("stats"), dict) else {}
                            stats.update(row2)
                            p["stats"] = stats
            else:
                views = accounts.youtube_views(acc, ids)
                for p in mine:
                    if p["remote_id"] in views:
                        p["views"] = views[p["remote_id"]]
        except Exception as e:  # noqa: BLE001 - keep other platforms and posts
            problems.append("YouTube: " + (str(e)[:120] or e.__class__.__name__))
    for p in recent:
        if p.get("platform") != "instagram" or not p.get("remote_id"):
            continue
        acc = accounts.get(p["account"])
        if not acc:
            continue
        try:
            if hasattr(accounts, "instagram_metrics"):
                row = accounts.instagram_metrics(acc, p["remote_id"])
                if row.get("views") is not None:
                    p["views"] = row["views"]
                if row:
                    p["stats"] = dict(row)
            else:
                v = accounts.instagram_views(acc, p["remote_id"])
                if v is not None:
                    p["views"] = v
        except Exception as e:  # noqa: BLE001
            problems.append("Instagram: " + (str(e)[:120] or e.__class__.__name__))
    for aid in {p["account"] for p in recent if p["platform"] == "tiktok"}:
        acc = accounts.get(aid)
        if not acc or not hasattr(accounts, "tiktok_metrics"):
            continue
        mine = [p for p in recent if p["account"] == aid and p.get("remote_id")]
        try:
            metrics = accounts.tiktok_metrics(acc, [p["remote_id"] for p in mine])
            for p in mine:
                row = metrics.get(p["remote_id"])
                if row:
                    if row.get("views") is not None:
                        p["views"] = row["views"]
                    p["stats"] = dict(row)
        except Exception as e:  # noqa: BLE001
            problems.append("TikTok: " + (str(e)[:120] or e.__class__.__name__))
    return problems


def _stats():
    while True:
        for uid in {p.get("user") for p in _posts if p.get("user")}:
            try:
                with ctx.as_user(uid):
                    _stats_for([p for p in _mine() if p["status"] == "posted" and time.time() - p["posted_at"] < 14 * 86400])
            except Exception:  # noqa: BLE001
                pass
        _save()
        time.sleep(1800)


def refresh_views(user: str = None) -> dict:
    """Ask the platforms for fresh view counts on this user's recent posts now (the loop also does this every 30 min)."""
    uid = user or ctx.uid()
    checked, reported, problem = 0, 0, ""
    with ctx.as_user(uid):
        recent = [p for p in _mine() if p["status"] == "posted"
                  and time.time() - (p.get("posted_at") or 0) < 14 * 86400]
        checked = len(recent)
        if recent:
            try:
                problems = _stats_for(recent) or []
                problem = "; ".join(problems)[:300]
            except Exception as e:  # noqa: BLE001 - one platform's error must not stop the page
                problem = str(e)[:160] or e.__class__.__name__
            _save()
        reported = sum(1 for p in recent if p.get("views") is not None)
    return {"ok": not problem, "checked": checked, "posts_reported": reported, "error": problem}


def cancel(pid):
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be cancelled.")
        p["status"] = "cancelled"
        _save()
    _mirror(p)


def reschedule(pid, due_at, expected_due_at):
    """Move one waiting post, unless its schedule or posting state has changed."""
    if isinstance(due_at, bool) or not isinstance(due_at, (int, float)) or not math.isfinite(due_at):
        raise ValueError("Choose a valid date and time.")
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled" or p["due_at"] <= time.time():
            raise ValueError("This post is no longer waiting for a future time. Refresh the queue.")
        if p["due_at"] != expected_due_at:
            raise ValueError("This post's time has changed. Refresh the queue and try again.")
        if due_at <= time.time():
            raise ValueError("Choose a future date and time.")
        old_due_at = p["due_at"]
        p["due_at"] = due_at
        try:
            _save()
        except Exception:
            p["due_at"] = old_due_at
            raise
        ctx.bump()
    _mirror(p)


def retry(pid):
    if safety.publish_mode() == "blocked" and not safety.test_mode():
        raise ValueError("Publishing is blocked. Set PEAKCUT_PUBLISH_MODE to private_only or live before retrying posts.")
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] not in ("failed", "cancelled", "dry_run"):
            raise ValueError("Only failed or cancelled posts can be retried.")
        if p.get("unknown_outcome"):
            raise ValueError("The platform may already have this post from an unknown upload outcome. Check the "
                             "account first; PeakCut will not send it again automatically.")
        p.update(status="scheduled", due_at=time.time(), tries=0, error=None, error_code="",
                 dry_run=False, unknown_outcome=False)
        _save()
    _mirror(p)


def move(pid, at):
    """Give a waiting post a new time, picked on the schedule. The gap and daily cap do not apply: the time was chosen."""
    t = _when(at)
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be moved.")
        p.update(due_at=t, waited=0)
        _save()
    _mirror(p)
    return _row(p, {})


def post_now(pid):
    """Send a waiting post straight away, even while posting is paused (the same as pressing Post now on a clip)."""
    with _lock:
        p = next((p for p in _mine() if p["id"] == pid), None)
        if not p or p["status"] != "scheduled":
            raise ValueError("Only posts that are still waiting can be posted now.")
        p.update(due_at=time.time(), now=True)
        _save()
    _mirror(p)


def waiting() -> int:
    """How many of the signed-in user's posts are still to go out: the count beside Schedule in the sidebar."""
    return sum(1 for p in _mine() if p["status"] in OPEN)


def posted() -> int:
    """How many of the signed-in user's posts have gone out: the sidebar turns its dot green when this grows."""
    return sum(1 for p in _mine() if p["status"] == "posted")


def queue(limit: int = 50) -> list:
    """This account's posts: waiting ones by when they go out, the rest by when they went out."""
    names = {c["id"]: c["name"] for c in creators.all_creators()}
    rows = _mine()
    waiting_rows = sorted((p for p in rows if p["status"] in OPEN), key=lambda p: p["due_at"])
    rest = sorted((p for p in rows if p["status"] not in OPEN),
                  key=lambda p: -(p.get("posted_at") or p.get("due_at") or 0))
    return [_row(p, names) for p in (waiting_rows + rest)[:max(1, min(int(limit or 50), 200))]]


def _row(p, names) -> dict:
    """One post as the schedule shows it: never the owner's id, plus the clip's cover picture when it still exists."""
    r = {k: v for k, v in p.items() if k not in ("user", "remote_id", "tries", "waited")}
    r["creator_name"] = names.get(p.get("creator"), "")
    r["at"] = p.get("posted_at") if p["status"] == "posted" and p.get("posted_at") else p["due_at"]
    job = jobs.get(p["job"])
    clip = next((c for c in job["clips"] if c["id"] == p["clip"]), None) if job else None
    r["cover"] = f"/media/{job['id']}/{clip['cover']}?v={clip.get('version', 0)}" if clip and clip.get("cover") else ""
    r["clip_ok"] = bool(clip and clip.get("status") == "done")
    return r


def schedule(start, end) -> dict:
    """Every post of the signed-in user whose time falls in [start, end): waiting ones by when they go out, posted
    ones by when they went out. Cancelled ones are included so the page can show them when asked."""
    try:
        start, end = float(start), float(end)
    except (TypeError, ValueError):
        raise ValueError("Pick the days to show.")
    if not (start == start and end == end) or end <= start or end - start > 62 * 86400:
        raise ValueError("Show at most two months at a time.")
    names = {c["id"]: c["name"] for c in creators.all_creators()}
    rows = []
    for p in _mine():
        t = p.get("posted_at") if p["status"] == "posted" and p.get("posted_at") else p["due_at"]
        if start <= t < end:
            rows.append(_row(p, names))
    rows.sort(key=lambda r: r["at"])
    return {"posts": rows, "paused": accounts.settings()["paused"],
            "accounts": [{"id": a["id"], "platform": a["platform"], "name": a["name"]}
                         for a in accounts.list_accounts() if adapters.supports_publish(a["platform"])],
            "waiting": waiting(), "day_limit": int(accounts.settings().get("day_limit", 3))}


def overview() -> dict:
    today = _day(time.time())
    _posts = _mine()  # everything below is about the signed-in user only
    rows = []
    all_cs, all_js = creators.all_creators(), jobs.list_jobs()
    for c in all_cs:
        js = [j for j in all_js if j["creator"] == c["id"]]
        clips = [k for j in js for k in j["clips"] if k.get("status") == "done"]
        ps = [p for p in _posts if p["creator"] == c["id"]]
        views = sum(p["views"] or 0 for p in ps)
        # an estimate only where a post belongs to a real campaign with its own rate; never views x rate for the
        # creator's whole history (that is how invented earnings happened before)
        from . import earnings
        estimated = 0.0
        for p in ps:
            if p.get("status") == "posted" and p.get("campaign"):
                rate = earnings.rate_for(p["campaign"])
                if rate > 0:
                    estimated += (p.get("views") or 0) / 1000.0 * rate
        rows.append({
            "id": c["id"], "name": c["name"],
            "state": "recording" if live.active_for(c["id"]) else "waiting" if c["auto_watch"] and c["channel"] else "idle",
            "autopost": c["autopost"] and bool(c["accounts"]),
            "clips_today": sum(1 for k in clips if _day(k.get("made_at", 0)) == today), "clips_total": len(clips),
            "posted_today": sum(1 for p in ps if p["status"] == "posted" and _day(p["posted_at"]) == today),
            "posted_total": sum(1 for p in ps if p["status"] == "posted"),
            "queued": sum(1 for p in ps if p["status"] in OPEN), "failed": sum(1 for p in ps if p["status"] == "failed"),
            "views": views, "estimated_rewards": round(estimated, 2)})
    names = {c["id"]: c["name"] for c in all_cs}
    queue = sorted((p for p in _posts if p["status"] in OPEN), key=lambda p: p["due_at"])
    done = sorted((p for p in _posts if p["status"] in ("posted", "failed")), key=lambda p: -(p.get("posted_at") or p["due_at"]))[:15]
    show = [{**{k: v for k, v in p.items() if k != "user"}, "creator_name": names.get(p["creator"], "")} for p in queue + done]
    # last 14 days, oldest first, for the home graph
    days = [_day(time.time() - 86400 * i) for i in range(13, -1, -1)]
    made, posted, views = {d: 0 for d in days}, {d: 0 for d in days}, {d: 0 for d in days}
    for j in all_js:
        for k in j["clips"]:
            d = _day(k.get("made_at") or j["created"])
            if k.get("status") == "done" and d in made:
                made[d] += 1
    for p in _posts:
        if p["status"] == "posted" and _day(p["posted_at"]) in posted:
            posted[_day(p["posted_at"])] += 1
            views[_day(p["posted_at"])] += p["views"] or 0
    daily = [{"day": d, "clips": made[d], "posted": posted[d], "views": views[d]} for d in days]
    return {"paused": accounts.settings()["paused"], "creators": rows, "posts": show, "daily": daily,
            "alerts": alerts.configured(), "recording": len(live.active_mine())}


def digest_text() -> str:
    o = overview()
    lines = ["Cut it by Ai With Atif daily summary"]
    for r in o["creators"]:
        lines.append(f"- {r['name']}: {r['state']}, {r['clips_today']} clips today, {r['posted_today']} posted today, "
                     f"{r['queued']} waiting, {r['failed']} failed, {r['views']} views")
    if not o["creators"]:
        lines.append("No creators set up yet.")
    if o["paused"]:
        lines.append("Posting is paused.")
    try:
        from . import operations
        st = operations.status()
        lines.append("")
        lines.append(operations.report_text(st))
    except Exception:  # noqa: BLE001 - the daily digest must still go out
        pass
    return "\n".join(lines)


def _mark_interrupted_attempts():
    """A started publish attempt without a result is unknown, never retried blindly."""
    now = time.time()
    interrupted = []
    try:
        with db.engine.begin() as c:
            rows = c.execute(sa.select(db.publish_attempts).where(db.publish_attempts.c.state == "started")).all()
            for r in rows:
                m = r._mapping
                c.execute(sa.update(db.publish_attempts).where(db.publish_attempts.c.id == m["id"]).values(
                    state="unknown", error_code="NON_RETRYABLE_ERROR",
                    error_message="The studio closed during this upload; check the account before retrying.",
                    finished_at=now))
                if m["idempotency_key"]:
                    c.execute(sa.update(db.idempotency_keys).where(
                        db.idempotency_keys.c.scope == "publish", db.idempotency_keys.c.key == m["idempotency_key"],
                        db.idempotency_keys.c.state == "in_progress").values(
                        state="unknown", result=json.dumps({"error_code": "NON_RETRYABLE_ERROR"}), updated_at=now))
                interrupted.append(m)
    except Exception:  # noqa: BLE001 - the database may not be ready in an old test copy
        return
    for m in interrupted:
        events.emit("external_call_finished", user_id=m["user_id"], run_id=m["run_id"],
                    artifact_id=m["artifact_id"], attempt_id=m["id"], error_code="NON_RETRYABLE_ERROR",
                    detail="Publish attempt interrupted by restart; outcome unknown")


def start():
    global _loop_ok
    try:
        acquire_instance_lock()
    except ValueError as e:
        # read-only copy: clips can still be made, but posting (and the queue's files) belong to the other process
        _loop_ok = False
        print(f"\n  Posting is off in this copy of PeakCut: {e}\n", flush=True)
        return
    with _lock:
        _assert_owner()
        for p in _posts:
            if p["status"] == "posting" and not p.get("processing"):  # interrupted mid-upload last time
                p.update(status="failed", error_code="NON_RETRYABLE_ERROR", unknown_outcome=True,
                         error="The studio closed during this upload. Check the account before retrying.")
        _save()
    _mark_interrupted_attempts()
    jobs.on_clip_ready.append(on_clip_ready)
    threading.Thread(target=_run, daemon=True).start()
    threading.Thread(target=_stats, daemon=True).start()
    threading.Thread(target=_processing, daemon=True).start()
    threading.Thread(target=alerts.digest_loop, args=(digest_text,), daemon=True).start()
    threading.Thread(target=alerts.keep_awake_loop,
                     args=(lambda: bool(live.active()) or any(p["status"] in OPEN for p in _posts),), daemon=True).start()
