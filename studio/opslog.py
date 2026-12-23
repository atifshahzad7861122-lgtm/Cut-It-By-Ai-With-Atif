"""A small operational log for agent runs and refused agent calls.

Each line is one JSON object in `logs/ops.jsonl` inside the data folder. It records what happened and when, so
the owner (or Hermes) can read the recent history without opening the database. It never writes tokens, keys,
passwords or sign-in details. A logging problem must never stop a run or a tool call.
"""
import json
import threading
import time

from . import config, ctx, errors

_lock = threading.Lock()
MAX_BYTES = 1_000_000
_SECRET_WORDS = ("token", "secret", "password", "authorization", "cookie", "api_key", "apikey")
# Private media text is never written to the operational log (tokens are covered by _SECRET_WORDS).
_PRIVATE_WORDS = ("caption", "transcript", "description", "media_text", "prompt")


def _safe(fields: dict) -> dict:
    out = {}
    for k, v in fields.items():
        key = str(k)
        if any(word in key.lower() for word in _SECRET_WORDS + _PRIVATE_WORDS):
            continue
        if isinstance(v, str):
            v = errors.redact_secrets(v, 300)
        elif v is not None and not isinstance(v, (int, float, bool)):
            v = str(v)[:300]
        out[key] = v
    return out


def write(event: str, **fields):
    """Add one line to the operational log. Never raises."""
    try:
        folder = config.DATA_DIR / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "ops.jsonl"
        record = {"t": round(time.time(), 3), "event": str(event or "event")[:60], **_safe(fields)}
        rid = ctx.request_id()
        if rid and "request_id" not in record:
            record["request_id"] = rid
        line = json.dumps(record, default=str)[:2000] + "\n"
        with _lock:
            try:
                if path.exists() and path.stat().st_size > MAX_BYTES:
                    path.replace(path.with_name("ops.jsonl.1"))
            except OSError:
                pass
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:  # noqa: BLE001 - a log must never break the work it records
        pass
