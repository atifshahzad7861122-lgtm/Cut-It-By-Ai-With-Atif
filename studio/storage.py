"""Where PeakCut keeps everything: one folder, which the owner can see, open and move.

Everything PeakCut makes or downloads lives in one folder: the videos, the clips, the recordings, the list of
creators, the database and the speech model. By default that is the "data" folder inside PeakCut's own folder.
It can be moved (to a bigger drive, for instance) from Settings, Storage: the choice is written to storage.json,
and the next time PeakCut starts it moves what is there and carries on from the new place (see config.py; nothing
is moved while PeakCut is running, when files are open)."""
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, load

_used = {"at": 0.0, "bytes": 0}
_user_used: dict = {}                    # user -> (when, bytes)
_reserved: dict = {}                     # reservation id -> (user, bytes, when)
_res_lock = threading.Lock()
RESERVE_SECONDS = 6 * 3600               # an abandoned upload's reservation is let go after this


def _size(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def used_bytes() -> int:
    """How much PeakCut's folder holds. Added up at most once a minute."""
    if time.time() - _used["at"] > 60:
        _used.update(at=time.time(), bytes=_size(config.DATA_DIR))
    return _used["bytes"]


def drive_of(path: Path) -> str:
    p = Path(path).resolve()
    return p.drive or p.anchor or str(p)


def full_message() -> str:
    """What to tell someone when there is no room for a new video: which drive, how much is left, what to do."""
    try:
        free = shutil_free(config.DATA_DIR)
    except OSError:
        free = 0.0
    return (f"The drive Cut it by Ai With Atif saves to ({drive_of(config.DATA_DIR)}) is almost full: {free:.1f} GB free, and Cut it by Ai With Atif needs "
            f"at least {load.MIN_FREE_DISK_GB:g} GB to make clips safely. Free up some space on that drive, or move "
            f"Cut it by Ai With Atif's folder to a bigger drive in Settings, Storage.")


def shutil_free(path: Path) -> float:
    import shutil
    return shutil.disk_usage(path).free / 1e9


def reserve_gb() -> float:
    """How much room must always be left free on the drive (15 GB by default, PEAKCUT_STORAGE_RESERVE_GB)."""
    return max(0.0, float(config.STORAGE_RESERVE_GB))


def _free_gb() -> float:
    try:
        return shutil_free(config.DATA_DIR)
    except OSError:
        return 0.0


def budget_bytes() -> int:
    """What PeakCut may use in total: the drive's real free space minus the reserve. Never a fixed 40 GB."""
    return int(max(0.0, _free_gb() - reserve_gb()) * 1e9)


def user_used_bytes(uid: str) -> int:
    """One account's folder, added up at most once a minute."""
    got = _user_used.get(uid)
    if not got or time.time() - got[0] > 60:
        try:
            got = (time.time(), _size(config.user_dir(uid)))
        except (OSError, ValueError):
            got = (time.time(), 0)
        _user_used[uid] = got
    return got[1]


def reserved_bytes(uid: str = None) -> int:
    with _res_lock:
        now = time.time()
        for rid, (_u, _n, at) in list(_reserved.items()):
            if now - at > RESERVE_SECONDS:
                _reserved.pop(rid, None)
        return sum(n for (u, n, _at) in _reserved.values() if uid is None or u == uid)


def reserve(uid: str, size: int) -> str:
    """Hold room for an upload that is about to start. Two uploads cannot both fit into the last free gigabyte:
    the account limit and the global budget are checked together, under one lock."""
    try:
        size = int(size)
    except (TypeError, ValueError):
        raise ValueError("Bad file size.") from None
    if size <= 0:
        raise ValueError("Bad file size.")
    with _res_lock:
        now = time.time()
        for rid, (_u, _n, at) in list(_reserved.items()):
            if now - at > RESERVE_SECONDS:
                _reserved.pop(rid, None)
        used = user_used_bytes(uid)
        mine = sum(n for (u, n, _at) in _reserved.values() if u == uid)
        account_limit = config.MAX_USER_GB * 1e9
        if used + mine + size > account_limit:
            raise ValueError("There isn't room for this file in your storage. Delete some older videos to make room.")
        if used_bytes() + sum(n for (_u, n, _at) in _reserved.values()) + size > budget_bytes():
            raise ValueError(f"There isn't room on this drive: {_free_gb():.1f} GB free, and PeakCut must keep "
                             f"{reserve_gb():g} GB free. Free up some space, or move PeakCut's folder to a bigger drive.")
        rid = secrets.token_hex(8)
        _reserved[rid] = (uid, size, now)
        return rid


def release(rid: str) -> None:
    """An upload finished, failed or was cancelled: its held room goes back."""
    if not rid:
        return
    with _res_lock:
        _reserved.pop(rid, None)


def pending() -> str:
    """A new folder that was chosen and takes effect at the next start, or ""."""
    try:
        d = json.loads(config.STORAGE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    p = str(d.get("path") or "")
    return p if p and Path(p).resolve() != config.DATA_DIR.resolve() else ""


def info(local: bool) -> dict:
    import shutil
    free = _free_gb()
    try:
        total = shutil.disk_usage(config.DATA_DIR).total / 1e9
    except OSError:
        total = 0.0
    return {"path": str(config.DATA_DIR.resolve()), "drive": drive_of(config.DATA_DIR), "free_gb": round(free, 1),
            "total_gb": round(total, 1), "used_gb": round(used_bytes() / 1e9, 2), "min_free_gb": load.MIN_FREE_DISK_GB,
            "reserve_gb": reserve_gb(), "budget_gb": round(budget_bytes() / 1e9, 1),
            "account_limit_gb": round(min(config.MAX_USER_GB, budget_bytes() / 1e9), 1),
            "full": free < load.MIN_FREE_DISK_GB, "fixed": config.DATA_FROM == "env", "pending": pending(),
            # opening a folder or showing a "choose folder" window only makes sense on the computer PeakCut runs on
            "local": bool(local)}


def open_folder():
    """Show PeakCut's folder in the computer's file manager."""
    p = str(config.DATA_DIR.resolve())
    if sys.platform == "win32":
        os.startfile(p)                                   # noqa: S606 - the owner's own folder, on their own computer
    elif sys.platform == "darwin":
        subprocess.Popen(["open", p])
    else:
        subprocess.Popen(["xdg-open", p])


_PICK = ("import tkinter as tk\nfrom tkinter import filedialog\nr = tk.Tk()\nr.withdraw()\nr.attributes('-topmost', True)\n"
         "print(filedialog.askdirectory(title='Choose where Cut it by Ai With Atif keeps its videos and clips') or '')\n")


def pick_folder() -> str:
    """The computer's own "choose a folder" window. Returns the folder, or "" if it was closed or cannot be shown."""
    try:
        r = subprocess.run([sys.executable, "-c", _PICK], capture_output=True, text=True, timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    out = (r.stdout or "").strip().splitlines()
    return str(Path(out[-1])) if r.returncode == 0 and out and out[-1].strip() else ""


def change(path: str, move: bool = True) -> dict:
    """Choose a new folder. It is checked now (it can be made, written to, and has room) and used from the next
    start; with `move`, what is in the current folder is moved there then."""
    if config.DATA_FROM == "env":
        raise ValueError("The folder is set with PEAKCUT_DATA in the .env file. Change it there, or remove that line to choose it here.")
    raw = str(path or "").strip().strip('"')
    if not raw:
        raise ValueError("Choose a folder.")
    new = Path(os.path.expanduser(raw))
    if not new.is_absolute():
        raise ValueError("Give the whole path of the folder, for example D:\\CutItByAiWithAtif.")
    new, old = new.resolve(), config.DATA_DIR.resolve()
    if new == old:
        raise ValueError("That is the folder Cut it by Ai With Atif already uses.")
    if old in new.parents or new in old.parents:
        raise ValueError("Choose a folder that is not inside Cut it by Ai With Atif's current folder (or the other way round).")
    try:
        new.mkdir(parents=True, exist_ok=True)
        probe = new / ".peakcut-write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        raise ValueError("Cut it by Ai With Atif can't write to that folder. Choose another one, or check the drive is connected.")
    need = used_bytes() / 1e9 if move and drive_of(new) != drive_of(old) else 0.0
    if shutil_free(new) < need + load.MIN_FREE_DISK_GB:
        raise ValueError(f"There isn't enough room there: {shutil_free(new):.1f} GB free, and Cut it by Ai With Atif needs about "
                         f"{need + load.MIN_FREE_DISK_GB:.1f} GB.")
    data = {"path": str(new)}
    if move:
        data["move_from"] = str(old)
    tmp = config.STORAGE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(config.STORAGE_FILE)
    return {"path": str(new), "move": bool(move)}


def cancel_change():
    """Forget a chosen folder that has not taken effect yet."""
    if pending():
        if config.DATA_FROM == "chosen":
            config.STORAGE_FILE.write_text(json.dumps({"path": str(config.DATA_DIR.resolve())}, indent=1), encoding="utf-8")
        else:
            config.STORAGE_FILE.unlink(missing_ok=True)
