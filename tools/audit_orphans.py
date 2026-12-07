"""Count rows that point at a user who is no longer there. Read-only: nothing is changed or deleted.

    python tools/audit_orphans.py

Run this before switching SQLite foreign keys on (Phase 1, P1.5). If it reports rows, decide with the owner
whether to delete them: enabling the pragma never removes anything by itself.
"""
import sys

import sqlalchemy as sa

sys.path.insert(0, ".")
from studio import db  # noqa: E402


def count_orphans(conn) -> dict:
    users = sa.select(db.users.c.id)
    checks = {"sessions": db.sessions.c.user_id, "email_tokens": db.email_tokens.c.user_id,
              "notices": db.notices.c.user_id, "usage": db.usage.c.user_id}
    out = {}
    for name, column in checks.items():
        table = db.meta.tables[name]
        out[name] = int(conn.execute(sa.select(sa.func.count()).select_from(table).where(~column.in_(users))).scalar() or 0)
    # feedback keeps its row when an account goes (SET NULL), but an id that is neither NULL nor a user is an orphan
    fb = db.feedback.c.user_id
    out["feedback"] = int(conn.execute(sa.select(sa.func.count()).select_from(db.feedback)
                                     .where(fb.is_not(None), ~fb.in_(users))).scalar() or 0)
    return out


def main() -> int:
    db.init()
    with db.engine.connect() as conn:
        found = count_orphans(conn)
    total = sum(found.values())
    for name, n in found.items():
        print(f"{'PASS' if n == 0 else 'NOTE'} {name}: {n} row(s) without a user")
    print(f"\n{total} orphan row(s) in total. Nothing was changed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())