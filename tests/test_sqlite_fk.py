"""SQLite foreign keys: switched on for SQLite only, with cascades that really fire. Nothing here touches a real
database: it makes its own throwaway one in a temporary folder."""
import os
import subprocess
import sys
import tempfile
import time

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-fk-")
os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_TOKEN_KEY", None)
sys.path.insert(0, ".")

import sqlalchemy as sa  # noqa: E402

from studio import config, db  # noqa: E402

fails = []


def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + (f"   {extra}" if extra and not ok else ""))
    if not ok:
        fails.append(name)


db.init()
with db.engine.connect() as c:
    on = int(c.execute(sa.text("PRAGMA foreign_keys")).scalar() or 0)
check("foreign keys are on for a SQLite connection", on == 1, f"got {on}")

uid, now = "u_fk_test", time.time()
with db.engine.begin() as c:
    c.execute(db.users.insert().values(id=uid, email="fk@example.com", name="FK", created_at=now))
    c.execute(db.sessions.insert().values(token_hash="s" * 64, user_id=uid, created_at=now, expires_at=now + 60))
    c.execute(db.notices.insert().values(user_id=uid, t=now, kind="clips", title="Hello"))
    c.execute(db.email_tokens.insert().values(token_hash="e" * 64, user_id=uid, purpose="verify", expires_at=now + 60))
    c.execute(db.usage.insert().values(user_id=uid, t=now, purpose="test"))
check("a child row is accepted while its user exists", True)

with db.engine.begin() as c:
    c.execute(db.users.delete().where(db.users.c.id == uid))
with db.engine.connect() as c:
    left = {name: int(c.execute(sa.select(sa.func.count()).select_from(db.meta.tables[name])).scalar() or 0)
            for name in ("sessions", "notices", "email_tokens", "usage")}
check("deleting a user removes their sessions, notices, email links and usage rows", all(v == 0 for v in left.values()), str(left))

refused = False
try:
    with db.engine.begin() as c:
        c.execute(db.sessions.insert().values(token_hash="x" * 64, user_id="u_nobody", created_at=now, expires_at=now + 60))
except sa.exc.IntegrityError:
    refused = True
check("a row pointing at a user who isn't there is refused", refused)

# feedback keeps its row (SET NULL), which is deliberate; a made-up id is still refused
refused = False
try:
    with db.engine.begin() as c:
        c.execute(db.feedback.insert().values(user_id="u_nobody", t=now, kind="bug", message="x", updated_at=now))
except sa.exc.IntegrityError:
    refused = True
check("feedback cannot point at a user who isn't there either", refused)

# ---- PostgreSQL never gets a SQLite statement: on PostgreSQL there is no SQLite listener at all
pg_data = tempfile.mkdtemp(prefix="pc-fk-pg-")
env = {**os.environ, "PEAKCUT_DATA": pg_data, "DATABASE_URL": "postgresql+psycopg://u:p@127.0.0.1:1/none"}
out = subprocess.run([sys.executable, "-c",
                      "from studio import db; print('SQLITE', db._SQLITE); print('LISTENER', hasattr(db, '_fast_sqlite'))"],
                     capture_output=True, text=True, env=env, encoding="utf-8", errors="replace")
check("the PostgreSQL connection path does not register the SQLite listener",
      "SQLITE False" in out.stdout and "LISTENER False" in out.stdout, out.stdout + out.stderr[-300:])
source = open("studio/db.py", encoding="utf-8").read()
check("the foreign-key pragma sits inside the SQLite-only block",
      "PRAGMA foreign_keys=ON" in source and source.index("if _SQLITE:") < source.index("PRAGMA foreign_keys=ON"))

print("\nALL PASSED" if not fails else f"\n{len(fails)} failed")
sys.exit(1 if fails else 0)