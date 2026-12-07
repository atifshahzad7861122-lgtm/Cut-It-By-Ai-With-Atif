"""Two PeakCut processes must never write the same posts.json. This starts a real second process, so the check is
not just about threads in one interpreter."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DATA = tempfile.mkdtemp(prefix="pc-lock-")
os.environ["PEAKCUT_DATA"] = DATA
os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_POST_LOCK", None)
sys.path.insert(0, ".")

from studio import posting  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


lock = posting._lock_path()
check("the lock lives beside posts.json, not in the code", lock.parent == Path(DATA).resolve() or lock.parent == Path(DATA))

# ---- one process takes it, then lets go
posting.acquire_instance_lock()
owner = posting.lock_owner() or {}
check("taking the lock writes this process's pid and a nonce", owner.get("pid") == os.getpid() and len(str(owner.get("nonce"))) >= 16)
posting.release_instance_lock()
check("letting go leaves no lock", not lock.exists())

# ---- a second, real process takes it; while it is alive this one is refused
HOLD = ("import sys, time; sys.path.insert(0, '.'); from studio import posting; "
        "posting.acquire_instance_lock(); print('GOT', flush=True); time.sleep(30)")
child = subprocess.Popen([sys.executable, "-c", HOLD], cwd=os.getcwd(), env=os.environ, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
try:
    line = child.stdout.readline().strip()
    check("a second process can take the lock once the first let go", line == "GOT", line)
    refused = False
    try:
        posting.acquire_instance_lock()
    except ValueError as e:
        refused = "another" in str(e).lower() or "already" in str(e).lower()
    check("while it is alive, this process is refused", refused)
finally:
    holder = int((posting.lock_owner() or {}).get("pid") or 0)
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
    if holder and holder != os.getpid():
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(holder)], capture_output=True)
        else:
            try:
                os.kill(holder, 15)
            except OSError:
                pass
    for _ in range(50):
        if not posting._pid_alive(holder):
            break
        time.sleep(0.1)

# ---- a dead process's lock is taken over, so a crash does not stop posting for ever
check("the lock is still there after the other process died", lock.is_file())
posting.acquire_instance_lock()
owner = posting.lock_owner() or {}
check("a dead owner's lock is taken over", owner.get("pid") == os.getpid() and owner.get("nonce") == posting._owned_nonce)

# ---- ownership is checked before every write, with the nonce
real = posting._owned_nonce
posting._owned_nonce = "not-the-one-in-the-file"
try:
    posting._assert_owner()
    refused = False
except ValueError:
    refused = True
finally:
    posting._owned_nonce = real
check("a write is refused when the nonce no longer matches", refused)

# ---- a lock from another computer is never taken over (shared storage must fail closed)
lock.write_text(json.dumps({"pid": 999999, "host": "some-other-pc", "nonce": "n" * 16, "started_at": time.time()}),
                encoding="utf-8")
posting._owned_nonce = None
refused = False
try:
    posting.acquire_instance_lock()
except ValueError as e:
    refused = "computer" in str(e).lower() or "another" in str(e).lower()
check("a lock held by another computer is left alone", refused)

# ---- a damaged lock is not guessed at
lock.write_text("{not json", encoding="utf-8")
refused = False
try:
    posting.acquire_instance_lock()
except ValueError:
    refused = True
check("a damaged lock fails closed instead of being overwritten", refused)

# ---- clean release
lock.unlink(missing_ok=True)
posting.acquire_instance_lock()
posting.release_instance_lock()
check("releasing removes the lock", not lock.exists())
posting.acquire_instance_lock()
check("and the next start can take it again", (posting.lock_owner() or {}).get("pid") == os.getpid())
posting.release_instance_lock()

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)