"""Idempotency keys for download, render, storage upload and publish.

The same (scope, key) pair returns the saved result, or a safe in-progress answer. A retry after a
definite failure can claim the key again. An unknown publish outcome (for example a timeout after the
provider may have accepted it) is never retried automatically. Nothing here stores secrets.
"""
import hashlib
import json
import secrets
import time

import sqlalchemy as sa

from . import db

SCOPES = ("download", "render", "storage_upload", "publish")
STATES = ("in_progress", "succeeded", "failed", "unknown")


def make_key(*parts) -> str:
    """A stable key of at most 160 characters from any number of parts."""
    raw = "\x1f".join("" if p is None else str(p) for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_attempt_id() -> str:
    return "att_" + secrets.token_hex(8)


def _row_dict(m) -> dict:
    try:
        result = json.loads(m["result"] or "{}")
    except (TypeError, ValueError):
        result = {}
    return {"scope": m["scope"], "key": m["key"], "user_id": m["user_id"], "run_id": m["run_id"],
            "artifact_id": m["artifact_id"], "attempt_id": m["attempt_id"], "state": m["state"],
            "result": result, "result_ref": m["result_ref"], "updated_at": m["updated_at"]}


def get(scope: str, key: str):
    try:
        with db.engine.connect() as c:
            row = c.execute(sa.select(db.idempotency_keys).where(
                db.idempotency_keys.c.scope == scope, db.idempotency_keys.c.key == key)).first()
        return _row_dict(row._mapping) if row else None
    except Exception:  # noqa: BLE001 - database not ready yet
        return None


def claim(scope: str, key: str, *, user_id: str = "", run_id: str = "", artifact_id: str = "",
          ttl_seconds: int = 3600, reclaim_stale: bool = True) -> dict:
    """Claim a key. Returns {'state': 'claimed'|'succeeded'|'in_progress'|'failed'|'unknown'|'unavailable', ...}.

    'claimed' means this call owns a new attempt and should do the work, then call finish().
    'unavailable' means the database is not ready; the caller may continue (only tests do this).
    """
    if scope not in SCOPES:
        raise ValueError("Unknown idempotency scope.")
    now = time.time()
    try:
        with db.engine.begin() as c:
            row = c.execute(sa.select(db.idempotency_keys).where(
                db.idempotency_keys.c.scope == scope, db.idempotency_keys.c.key == key)).first()
            if row:
                got = _row_dict(row._mapping)
                if got["state"] == "succeeded":
                    return {**got, "claimed": False}
                if got["state"] == "unknown":
                    return {**got, "claimed": False}
                if got["state"] == "in_progress":
                    stale = reclaim_stale and (now - float(got.get("updated_at") or 0) > ttl_seconds)
                    if not stale:
                        return {**got, "claimed": False}
                attempt = new_attempt_id()
                c.execute(sa.update(db.idempotency_keys).where(
                    db.idempotency_keys.c.scope == scope, db.idempotency_keys.c.key == key).values(
                    state="in_progress", attempt_id=attempt, result="{}", result_ref="",
                    updated_at=now, user_id=user_id or got.get("user_id") or "",
                    run_id=run_id or got.get("run_id") or "", artifact_id=artifact_id or got.get("artifact_id") or ""))
                return {"scope": scope, "key": key, "state": "in_progress", "claimed": True,
                        "attempt_id": attempt, "result": {}}
            attempt = new_attempt_id()
            c.execute(db.idempotency_keys.insert().values(
                scope=scope, key=key, user_id=str(user_id or "")[:40], state="in_progress",
                attempt_id=attempt, run_id=str(run_id or "")[:48], artifact_id=str(artifact_id or "")[:48],
                result_ref="", result="{}", created_at=now, updated_at=now))
            return {"scope": scope, "key": key, "state": "in_progress", "claimed": True,
                    "attempt_id": attempt, "result": {}}
    except Exception:  # noqa: BLE001 - old databases or a short database outage
        return {"scope": scope, "key": key, "state": "unavailable", "claimed": True,
                "attempt_id": new_attempt_id(), "result": {}}


def finish(scope: str, key: str, state: str, *, result=None, result_ref: str = "", attempt_id: str = "") -> None:
    if state not in STATES:
        raise ValueError("Unknown idempotency state.")
    payload = json.dumps(result if isinstance(result, (dict, list)) else {}, default=str)[:8000]
    try:
        with db.engine.begin() as c:
            values = {"state": state, "result": payload, "result_ref": str(result_ref or "")[:160],
                      "updated_at": time.time()}
            q = sa.update(db.idempotency_keys).where(
                db.idempotency_keys.c.scope == scope, db.idempotency_keys.c.key == key)
            if attempt_id:
                q = q.where(db.idempotency_keys.c.attempt_id == attempt_id)
            c.execute(q.values(**values))
    except Exception:  # noqa: BLE001
        pass

