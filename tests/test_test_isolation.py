"""Regression checks for test isolation.

The upgrade suite used to hard-stop its server, then open SQLite again from the test process. On Windows a
hard stop can leave WAL files behind and the next raw open can raise `sqlite3.OperationalError: disk I/O
error`. The deterministic fix reads the counts/tables while the suite's own server is alive, before the hard
stop. These checks keep that order, the dynamic port selection and the temp folder cleanup in place.
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
fails = []


def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}"))
    ok or fails.append(n)


upgrade = (ROOT / "tests" / "test_upgrade.py").read_text(encoding="utf-8")
runner = (ROOT / "tests" / "run.py").read_text(encoding="utf-8")
live_at = upgrade.find('con = sqlite3.connect(str(data / "peakcut.db"), timeout=30)')
stop_at = upgrade.find("server.terminate()")
counts_at = upgrade.find("counts = {t: con.execute")
check("upgrade suite reads database counts before it hard-stops the server",
      (live_at > 0, counts_at > 0, stop_at > 0, counts_at < stop_at), (True, True, True, True))
check("upgrade suite no longer retries a post-kill raw SQLite open",
      ("for attempt in range(12)" in upgrade, "Give SQLite a few fresh chances" in upgrade), (False, False))
check("upgrade suite picks a free port when PEAKCUT_UPGRADE_PORT is not set",
      ("PEAKCUT_UPGRADE_PORT" in upgrade and "bind((\"127.0.0.1\", 0))" in upgrade), True)
check("upgrade suite registers temp folder cleanup on every exit path",
      ("atexit.register" in upgrade and "shutil.rmtree(top, ignore_errors=True)" in upgrade), True)
check("main test runner picks a free port when PEAKCUT_TEST_PORT is not set",
      ("PEAKCUT_TEST_PORT" in runner and "bind((\"127.0.0.1\", 0))" in runner), True)
check("isolation regression is registered in tests/run.py", "tests/test_test_isolation.py" in runner, True)

# Runtime proof of the live-read pattern: a separate writer holds an open WAL database; the test process reads
# the same file while the writer is alive. This is deterministic and mirrors what test_upgrade now does.
tmp = Path(tempfile.mkdtemp(prefix="pc-isolation-"))
db = tmp / "live.db"
writer = r'''
import sqlite3, sys, time
p = sys.argv[1]
con = sqlite3.connect(p, timeout=30)
con.execute("PRAGMA journal_mode=WAL")
con.execute("CREATE TABLE users (id TEXT PRIMARY KEY)")
con.execute("CREATE TABLE usage (id INTEGER PRIMARY KEY)")
for i in range(25):
    con.execute("INSERT INTO users VALUES (?)", (str(i),))
    con.execute("INSERT INTO usage VALUES (?)", (i,))
con.commit()
print("ready", flush=True)
time.sleep(60)
'''
proc = subprocess.Popen([sys.executable, "-c", writer, str(db)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                        text=True, encoding="utf-8")
try:
    ready = proc.stdout.readline().strip() if proc.stdout else ""
    check("separate WAL writer started", ready, "ready")
    con = sqlite3.connect(str(db), timeout=30)
    try:
        users = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        usage = con.execute("SELECT COUNT(*) FROM usage").fetchone()[0]
        tables = sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    finally:
        con.close()
    check("live WAL read sees the committed rows before the writer stops", (users, usage, tables),
          (25, 25, ["usage", "users"]))
finally:
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    if proc.stdout:
        proc.stdout.close()
    if proc.stderr:
        proc.stderr.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
