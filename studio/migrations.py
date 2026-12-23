"""Small, additive, in-repo database migrations.

Run automatically at startup by db.init() after the new tables are made. Each migration is recorded in
schema_migrations and runs once in a transaction. Every migration has a down step for rollback.

    python -m studio.migrations status
    python -m studio.migrations up
    python -m studio.migrations down <migration-id>
"""
import sys
import time

import sqlalchemy as sa


def _tables(conn) -> set:
    return set(sa.inspect(conn).get_table_names())


def _columns(conn, table: str) -> set:
    if table not in _tables(conn):
        return set()
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def _add_column(conn, table: str, column: str, ddl: str):
    if table in _tables(conn) and column not in _columns(conn, table):
        conn.execute(sa.text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))


def _drop_column(conn, table: str, column: str):
    if table in _tables(conn) and column in _columns(conn, table):
        conn.execute(sa.text(f"ALTER TABLE {table} DROP COLUMN {column}"))


# ---------------------------------------------------------------- migrations

def m0001_agent_steps_video(conn):
    _add_column(conn, "agent_steps", "video", "INTEGER NOT NULL DEFAULT 1")


def d0001_agent_steps_video(conn):
    _drop_column(conn, "agent_steps", "video")


def m0002_workflow_tables(conn):
    from . import db
    for table in (db.workflow_runs, db.workflow_artifacts, db.workflow_events, db.publish_attempts,
                  db.idempotency_keys):
        table.create(conn, checkfirst=True)


def d0002_workflow_tables(conn):
    for name in ("workflow_events", "publish_attempts", "idempotency_keys", "workflow_artifacts", "workflow_runs"):
        conn.execute(sa.text(f"DROP TABLE IF EXISTS {name}"))


def m0003_approval_artifact_fields(conn):
    _add_column(conn, "approvals", "artifact_id", "VARCHAR(48) NOT NULL DEFAULT ''")
    _add_column(conn, "approvals", "artifact_hash", "VARCHAR(64) NOT NULL DEFAULT ''")
    _add_column(conn, "approvals", "artifact_version", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "approvals", "expires_at", "FLOAT")


def d0003_approval_artifact_fields(conn):
    for col in ("expires_at", "artifact_version", "artifact_hash", "artifact_id"):
        _drop_column(conn, "approvals", col)


def m0004_approval_rules_binding(conn):
    _add_column(conn, "approvals", "rules_version", "INTEGER NOT NULL DEFAULT 0")
    _add_column(conn, "approvals", "rules_hash", "VARCHAR(64) NOT NULL DEFAULT ''")


def d0004_approval_rules_binding(conn):
    _drop_column(conn, "approvals", "rules_hash")
    _drop_column(conn, "approvals", "rules_version")


def m0005_autonomy_and_learning(conn):
    from . import db
    for col, ddl in (("mime_type", "VARCHAR(120) NOT NULL DEFAULT ''"),
                     ("checksum", "VARCHAR(80) NOT NULL DEFAULT ''"),
                     ("sync_status", "VARCHAR(20) NOT NULL DEFAULT 'uploaded'"),
                     ("folder_path", "VARCHAR(300) NOT NULL DEFAULT ''"),
                     ("permission_verified", "BOOLEAN NOT NULL DEFAULT FALSE")):
        _add_column(conn, "drive_files", col, ddl)
    db.autonomy_runs.create(conn, checkfirst=True)
    db.learning_history.create(conn, checkfirst=True)


def d0005_autonomy_and_learning(conn):
    conn.execute(sa.text("DROP TABLE IF EXISTS learning_history"))
    conn.execute(sa.text("DROP TABLE IF EXISTS autonomy_runs"))
    for col in ("permission_verified", "folder_path", "sync_status", "checksum", "mime_type"):
        _drop_column(conn, "drive_files", col)


def m0006_supervisor_decisions(conn):
    from . import db
    db.supervisor_decisions.create(conn, checkfirst=True)


def d0006_supervisor_decisions(conn):
    conn.execute(sa.text("DROP TABLE IF EXISTS supervisor_decisions"))


def m0007_publish_plans(conn):
    from . import db
    db.publish_plans.create(conn, checkfirst=True)
    db.publish_jobs.create(conn, checkfirst=True)


def d0007_publish_plans(conn):
    conn.execute(sa.text("DROP TABLE IF EXISTS publish_jobs"))
    conn.execute(sa.text("DROP TABLE IF EXISTS publish_plans"))


def m0008_publish_job_idempotency(conn):
    _add_column(conn, "publish_jobs", "idempotency_key", "VARCHAR(160) NOT NULL DEFAULT ''")


def d0008_publish_job_idempotency(conn):
    _drop_column(conn, "publish_jobs", "idempotency_key")


MIGRATIONS = [
    {"id": "0001_agent_steps_video", "description": "add video number to saved agent steps", "apply": m0001_agent_steps_video,
     "down": d0001_agent_steps_video},
    {"id": "0002_workflow_tables", "description": "add workflow runs, artifacts, events, publish attempts and idempotency keys",
     "apply": m0002_workflow_tables, "down": d0002_workflow_tables},
    {"id": "0003_approval_artifact_fields", "description": "record artifact identity, hash, version and expiration on approvals",
     "apply": m0003_approval_artifact_fields, "down": d0003_approval_artifact_fields},
    {"id": "0004_approval_rules_binding", "description": "bind each approval to the campaign rules version and hash it was checked against",
     "apply": m0004_approval_rules_binding, "down": d0004_approval_rules_binding},
    {"id": "0005_autonomy_and_learning", "description": "add bounded autonomy runs, learning history and Drive media metadata",
     "apply": m0005_autonomy_and_learning, "down": d0005_autonomy_and_learning},
    {"id": "0006_supervisor_decisions", "description": "add the auditable record of Hermes supervisor decisions",
     "apply": m0006_supervisor_decisions, "down": d0006_supervisor_decisions},
    {"id": "0007_publish_plans", "description": "add publish plans and per-target publish jobs",
     "apply": m0007_publish_plans, "down": d0007_publish_plans},
    {"id": "0008_publish_job_idempotency", "description": "add a stable idempotency key to publish jobs",
     "apply": m0008_publish_job_idempotency, "down": d0008_publish_job_idempotency},
]
_BY_ID = {m["id"]: m for m in MIGRATIONS}


def run(engine) -> list:
    """Apply every pending migration in order. Returns the ids applied by this call."""
    with engine.begin() as c:
        c.execute(sa.text("CREATE TABLE IF NOT EXISTS schema_migrations (id VARCHAR(80) PRIMARY KEY, applied_at FLOAT NOT NULL)"))
    with engine.connect() as c:
        applied = {r[0] for r in c.execute(sa.text("SELECT id FROM schema_migrations"))}
    done = []
    for mig in MIGRATIONS:
        if mig["id"] in applied:
            continue
        with engine.begin() as c:
            mig["apply"](c)
            c.execute(sa.text("INSERT INTO schema_migrations (id, applied_at) VALUES (:id, :t)"),
                      {"id": mig["id"], "t": time.time()})
        done.append(mig["id"])
    return done


def status(engine) -> list:
    """Every migration with whether it is applied."""
    try:
        with engine.connect() as c:
            rows = c.execute(sa.text("SELECT id, applied_at FROM schema_migrations")).all()
        got = {r[0]: r[1] for r in rows}
    except Exception:  # noqa: BLE001 - the table may not exist yet
        got = {}
    return [{"id": m["id"], "description": m["description"], "applied": m["id"] in got,
             "applied_at": got.get(m["id"])} for m in MIGRATIONS]


def down(engine, migration_id: str) -> bool:
    """Reverse one applied migration (most recent first is safest). False when it was not applied."""
    mig = _BY_ID.get(migration_id)
    if not mig:
        raise ValueError(f"Unknown migration: {migration_id}")
    with engine.connect() as c:
        try:
            row = c.execute(sa.text("SELECT id FROM schema_migrations WHERE id = :id"), {"id": migration_id}).first()
        except Exception:  # noqa: BLE001
            row = None
    if not row:
        return False
    with engine.begin() as c:
        mig["down"](c)
        c.execute(sa.text("DELETE FROM schema_migrations WHERE id = :id"), {"id": migration_id})
    return True


def down_all(engine) -> list:
    """Reverse every applied migration, newest first."""
    done = []
    for mig in reversed(MIGRATIONS):
        if down(engine, mig["id"]):
            done.append(mig["id"])
    return done


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from . import db
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        from . import config  # noqa: F401 - reading settings is part of using the database
        for row in status(db.engine):
            print(f"{'applied' if row['applied'] else 'pending'}  {row['id']}  {row['description']}")
        return 0
    if cmd == "up":
        db.init()
        print("Database is up to date.")
        return 0
    if cmd == "down" and len(argv) >= 2:
        ok = down(db.engine, argv[1])
        print(f"{'Reversed ' + argv[1] if ok else 'Not applied: ' + argv[1]}")
        return 0 if ok else 1
    print("Usage: python -m studio.migrations [status|up|down <migration-id>]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
