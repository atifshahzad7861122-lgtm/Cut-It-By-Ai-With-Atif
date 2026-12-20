"""Structured workflow events: one safe JSON line in logs/ops.jsonl and one row in workflow_events.

An event never raises and never stores tokens, keys, passwords or raw transcript text. Extra fields are
truncated. Set PEAKCUT_WORKFLOW_TRACKING=0 to turn off the database table writes (the text log stays on).
"""
import json
import time

from . import config, opslog

def enabled() -> bool:
    return str(config.env("PEAKCUT_WORKFLOW_TRACKING", "1")).strip().lower() not in ("0", "false", "no", "off")


def _safe_fields(fields: dict) -> dict:
    out = {}
    for k, v in fields.items():
        key = str(k)[:60]
        if any(w in key.lower() for w in opslog._SECRET_WORDS):
            continue
        if isinstance(v, str):
            out[key] = v[:500]
        elif v is None or isinstance(v, (int, float, bool)):
            out[key] = v
        else:
            out[key] = str(v)[:500]
    return out


def emit(event: str, **fields) -> None:
    """Record one workflow event. A logging failure must never stop the work it describes."""
    try:
        safe = _safe_fields(fields)
        opslog.write(event, **safe)
    except Exception:  # noqa: BLE001
        pass
    if not enabled():
        return
    try:
        from . import db
        detail = str(safe.get("detail", "") or "")[:400]
        columns = {
            "t": time.time(), "event": str(event or "event")[:60],
            "user_id": str(safe.get("user_id", "") or "")[:40],
            "run_id": str(safe.get("run_id", "") or "")[:48],
            "artifact_id": str(safe.get("artifact_id", "") or "")[:48],
            "attempt_id": str(safe.get("attempt_id", "") or "")[:48],
            "from_state": str(safe.get("from_state", "") or "")[:32],
            "to_state": str(safe.get("to_state", "") or "")[:32],
            "state_version": int(safe.get("state_version") or 0),
            "error_code": str(safe.get("error_code", "") or "")[:40],
            "detail": detail,
            "data": json.dumps(safe, default=str)[:4000],
        }
        with db.engine.begin() as c:
            c.execute(db.workflow_events.insert().values(**columns))
    except Exception:  # noqa: BLE001 - before the table exists, or a database outage: the line log is enough
        pass


def list_for(run_id: str = "", limit: int = 100) -> list:
    """Recent events from the database, newest last. Empty when the table is not ready."""
    try:
        from . import db
        import sqlalchemy as sa
        q = sa.select(db.workflow_events).order_by(db.workflow_events.c.id.desc()).limit(max(1, min(int(limit or 100), 500)))
        if run_id:
            q = q.where(db.workflow_events.c.run_id == str(run_id))
        with db.engine.connect() as c:
            rows = c.execute(q).all()
        return [dict(r._mapping, data=json.loads(r._mapping["data"] or "{}")) for r in reversed(rows)]
    except Exception:  # noqa: BLE001
        return []
