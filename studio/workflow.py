"""Workflow runs, state transitions, artifacts and provenance (Phase 1).

Each video job or processing run gets one stable run_id. State changes are validated and carry a
monotonically increasing state_version. Artifacts, source details, tool versions, configured
transcript model, QC checks and approval pointers are stored beside the run. The old job.json fields
stay the working state; this layer is additive and never blocks the existing pipeline.

Set PEAKCUT_WORKFLOW_TRACKING=0 to turn off these writes. Publishing idempotency in posting.py stays on
because it is a safety control.
"""
import hashlib
import json
import os
import platform
import secrets
import shutil
import time
from pathlib import Path

import sqlalchemy as sa

from . import config, db, errors, events, opslog, safety

STATES = (
    "CREATED", "DISCOVERED", "SOURCE_SELECTED", "DOWNLOAD_PENDING", "DOWNLOADED",
    "TRANSCRIPTION_PENDING", "TRANSCRIBED", "CLIP_PLAN_READY", "RENDERED",
    "QC_PENDING", "QC_PASSED", "QC_FAILED", "APPROVAL_PENDING", "APPROVED",
    "REJECTED", "APPROVAL_EXPIRED", "PUBLISH_PENDING", "PUBLISHED",
    "PUBLISH_FAILED", "COMPLETED", "MANUAL_REVIEW",
)

ALLOWED = {
    "CREATED": {"CREATED", "DISCOVERED", "SOURCE_SELECTED", "DOWNLOAD_PENDING", "MANUAL_REVIEW"},
    "DISCOVERED": {"DISCOVERED", "SOURCE_SELECTED", "MANUAL_REVIEW"},
    "SOURCE_SELECTED": {"SOURCE_SELECTED", "DOWNLOAD_PENDING", "MANUAL_REVIEW"},
    "DOWNLOAD_PENDING": {"DOWNLOAD_PENDING", "DOWNLOADED", "MANUAL_REVIEW"},
    "DOWNLOADED": {"DOWNLOADED", "TRANSCRIPTION_PENDING", "CLIP_PLAN_READY", "MANUAL_REVIEW"},
    "TRANSCRIPTION_PENDING": {"TRANSCRIPTION_PENDING", "TRANSCRIBED", "MANUAL_REVIEW"},
    "TRANSCRIBED": {"TRANSCRIBED", "CLIP_PLAN_READY", "MANUAL_REVIEW"},
    "CLIP_PLAN_READY": {"CLIP_PLAN_READY", "RENDERED", "MANUAL_REVIEW"},
    "RENDERED": {"RENDERED", "QC_PENDING", "QC_PASSED", "QC_FAILED", "APPROVAL_PENDING", "MANUAL_REVIEW"},
    "QC_PENDING": {"QC_PENDING", "QC_PASSED", "QC_FAILED", "MANUAL_REVIEW"},
    "QC_PASSED": {"QC_PASSED", "QC_PENDING", "RENDERED", "APPROVAL_PENDING", "COMPLETED", "MANUAL_REVIEW"},
    "QC_FAILED": {"QC_FAILED", "QC_PENDING", "RENDERED", "APPROVAL_PENDING", "MANUAL_REVIEW"},
    "APPROVAL_PENDING": {"APPROVAL_PENDING", "APPROVED", "REJECTED", "APPROVAL_EXPIRED", "MANUAL_REVIEW"},
    "APPROVED": {"APPROVED", "APPROVAL_PENDING", "APPROVAL_EXPIRED", "PUBLISH_PENDING", "MANUAL_REVIEW"},
    "REJECTED": {"REJECTED", "MANUAL_REVIEW"},
    "APPROVAL_EXPIRED": {"APPROVAL_EXPIRED", "APPROVAL_PENDING", "MANUAL_REVIEW"},
    "PUBLISH_PENDING": {"PUBLISH_PENDING", "PUBLISHED", "PUBLISH_FAILED", "MANUAL_REVIEW"},
    "PUBLISH_FAILED": {"PUBLISH_PENDING", "APPROVAL_PENDING", "MANUAL_REVIEW"},
    "PUBLISHED": {"PUBLISHED", "COMPLETED", "MANUAL_REVIEW"},
    "COMPLETED": {"COMPLETED"},
    "MANUAL_REVIEW": {"MANUAL_REVIEW", "APPROVAL_PENDING"},
}
_TOOLS = {}


class InvalidTransition(ValueError):
    """A state change that the workflow contract does not allow."""


def enabled() -> bool:
    return str(config.env("PEAKCUT_WORKFLOW_TRACKING", "1")).strip().lower() not in ("0", "false", "no", "off")


def _now() -> float:
    return time.time()


def _json(text, default):
    if isinstance(text, (dict, list)):
        return text
    try:
        got = json.loads(text or "")
        return got if isinstance(got, type(default)) else default
    except (TypeError, ValueError):
        return default


def _safe_extra(values: dict) -> dict:
    out = {}
    for k, v in (values or {}).items():
        key = str(k)[:60]
        if any(w in key.lower() for w in opslog._SECRET_WORDS):
            continue
        if isinstance(v, (int, float, bool)) or v is None:
            out[key] = v
        else:
            out[key] = str(v)[:300]
    return out


def _clean_url(url: str) -> str:
    """Store a source URL without one-time credential query values."""
    raw = str(url or "").strip()
    if "?" not in raw:
        return raw[:600]
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    try:
        parts = urlsplit(raw)
        pairs = []
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            pairs.append((k, "[hidden]" if any(w in k.lower() for w in ("token", "key", "sig", "auth", "password", "secret")) else v))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), ""))[:600]
    except Exception:  # noqa: BLE001
        return raw[:600]


def canonical_source(job: dict) -> tuple:
    """(source_id, stored source URL) derived only from the job's source dict."""
    src = (job or {}).get("source") or {}
    kind = str(src.get("type") or "")
    if kind == "url":
        url = str(src.get("url") or "").strip()
        sid = "src_" + hashlib.sha256(("url\n" + url).encode("utf-8")).hexdigest()[:20]
        return sid, _clean_url(url)
    if kind == "file":
        key = str(src.get("path") or "") or str(src.get("name") or "")
        sid = "src_" + hashlib.sha256(("file\n" + key).encode("utf-8")).hexdigest()[:20]
        return sid, ""
    key = str(src.get("url") or src.get("name") or json.dumps(src, sort_keys=True, default=str))
    sid = "src_" + hashlib.sha256((kind + "\n" + key).encode("utf-8")).hexdigest()[:20]
    return sid, _clean_url(src.get("url") or "")


def run_id_for(job: dict) -> str:
    jid = str((job or {}).get("id") or "")
    if jid:
        return "run_" + hashlib.sha256(("job\n" + jid).encode("utf-8")).hexdigest()[:20]
    return "run_" + secrets.token_hex(8)


def artifact_id_for(job: dict, clip: dict) -> str:
    raw = f"{job.get('id', '')}\n{clip.get('id', '')}\n{int(clip.get('version') or 1)}"
    return "art_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def file_sha256(path, limit_bytes: int = 512 * 1024 * 1024) -> tuple:
    """(sha256 hex, size). Empty hash when the file is missing or larger than the limit."""
    p = Path(str(path)) if path else None
    if not p or not p.is_file():
        return "", 0
    try:
        size = p.stat().st_size
        if size > limit_bytes:
            return "", size
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest(), size
    except OSError:
        return "", 0


def tool_versions() -> dict:
    """Tool and library versions used for provenance. Cached; never raises."""
    if _TOOLS:
        return dict(_TOOLS)
    out = {"app": getattr(config, "RELEASE", ""), "python": platform.python_version()}
    try:
        import yt_dlp
        out["yt_dlp"] = str(getattr(yt_dlp, "version", "") or getattr(yt_dlp, "__version__", ""))
    except Exception:  # noqa: BLE001
        pass
    try:
        from importlib import metadata
        for name in ("sherpa-onnx", "sqlalchemy", "cryptography"):
            try:
                out[name.replace("-", "_")] = metadata.version(name)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    try:
        # Do not start ffmpeg just to read its version: job creation and live tests must not spawn processes.
        exe = "ffmpeg"
        if getattr(config, "FFMPEG_DIR", ""):
            cand = Path(config.FFMPEG_DIR) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            if cand.is_file():
                exe = str(cand)
        out["ffmpeg_available"] = bool(shutil.which(exe)) if not Path(exe).is_absolute() else Path(exe).is_file()
    except Exception:  # noqa: BLE001
        pass
    _TOOLS.update(out)
    return dict(out)


def config_snapshot(extra: dict = None) -> dict:
    """The non-secret configuration that shaped a run."""
    snap = {
        "app_release": getattr(config, "RELEASE", ""),
        "safety": safety.status(),
        "max_video_hours": getattr(config, "MAX_VIDEO_HOURS", None),
        "job_workers": getattr(config, "JOB_WORKERS", None),
        "max_live": getattr(config, "MAX_LIVE_TOTAL", None),
        "allowed_sites": list(getattr(config, "ALLOWED_SITES", ())),
        "yt_transcript": getattr(config, "YT_TRANSCRIPT", None),
        "skip_static": getattr(config, "SKIP_STATIC", None),
        "asr_model": getattr(config, "ASR_MODEL_NAME", ""),
        "asr_model_ar": getattr(config, "ASR_MODEL_AR", ""),
        "tools": tool_versions(),
    }
    if extra:
        snap.update(_safe_extra(extra))
    return snap


def _row_dict(row) -> dict:
    m = row._mapping if hasattr(row, "_mapping") else row
    return {
        "id": m["id"], "user_id": m["user_id"], "job_id": m["job_id"], "source_id": m["source_id"],
        "state": m["state"], "state_version": int(m["state_version"] or 0),
        "error_code": m["error_code"], "error_message": m["error_message"],
        "config_snapshot": _json(m["config_snapshot"], {}), "provenance": _json(m["provenance"], {}),
        "created_at": m["created_at"], "updated_at": m["updated_at"], "completed_at": m["completed_at"],
    }


def get_run(run_id: str):
    try:
        with db.engine.connect() as c:
            row = c.execute(sa.select(db.workflow_runs).where(db.workflow_runs.c.id == run_id)).first()
        return _row_dict(row) if row else None
    except Exception:  # noqa: BLE001
        return None


def run_for_job(job_id: str):
    try:
        with db.engine.connect() as c:
            row = c.execute(sa.select(db.workflow_runs).where(db.workflow_runs.c.job_id == str(job_id))
                            .order_by(db.workflow_runs.c.created_at.desc())).first()
        return _row_dict(row) if row else None
    except Exception:  # noqa: BLE001
        return None


def _guess_state(job: dict) -> str:
    status = str((job or {}).get("status") or "")
    clips = (job or {}).get("clips") or []
    if any(c.get("status") == "done" for c in clips) or status == "done":
        return "RENDERED"
    if status in ("error", "stopped"):
        return "MANUAL_REVIEW"
    if status == "running":
        return "DOWNLOAD_PENDING"
    if (job or {}).get("source"):
        return "SOURCE_SELECTED"
    return "CREATED"


def start_run(user_id: str = "", job_id: str = "", source: dict = None, state: str = "CREATED",
              extra_provenance: dict = None) -> dict:
    """Create one run row and its workflow_started event. Returns the run dict."""
    if state not in STATES:
        raise ValueError("Unknown workflow state.")
    now = _now()
    if job_id:
        job = {"id": job_id, "source": source or {}}
        run_id = run_id_for(job)
        sid, url = canonical_source(job)
    else:
        run_id = "run_" + secrets.token_hex(8)
        sid, url = canonical_source({"source": source or {}})
    prov = {"source_url": url, "tool_versions": tool_versions(), **_safe_extra(extra_provenance or {})}
    values = {"id": run_id, "user_id": str(user_id or "")[:40], "job_id": str(job_id or "")[:60],
              "source_id": sid, "state": state, "state_version": 1, "error_code": "", "error_message": "",
              "config_snapshot": json.dumps(config_snapshot()), "provenance": json.dumps(prov),
              "created_at": now, "updated_at": now}
    try:
        with db.engine.begin() as c:
            c.execute(db.workflow_runs.insert().values(**values))
    except sa.exc.IntegrityError:
        old = get_run(run_id)
        if old:
            return old
        raise
    events.emit("workflow_started", run_id=run_id, user_id=values["user_id"], source_id=sid,
                to_state=state, state_version=1, detail="Workflow run started")
    return get_run(run_id) or values


def ensure_run_for_job(job: dict, user_id: str = None, state: str = None) -> dict:
    """The stable run for this job. Creates one for jobs made before this layer existed."""
    rid = run_id_for(job)
    if not enabled():
        return {"id": rid, "user_id": user_id or (job or {}).get("user", ""), "job_id": (job or {}).get("id", ""),
                "source_id": canonical_source(job)[0], "state": state or _guess_state(job), "state_version": 0,
                "config_snapshot": {}, "provenance": {}, "error_code": "", "error_message": "", "enabled": False}
    old = get_run(rid)
    if old:
        return old
    uid = user_id
    if uid is None:
        uid = (job or {}).get("user")
    if not uid:
        try:
            from . import ctx
            uid = ctx.uid_or_none() or ""
        except Exception:  # noqa: BLE001
            uid = ""
    initial = state or _guess_state(job)
    try:
        return start_run(user_id=uid, job_id=str((job or {}).get("id") or ""), source=(job or {}).get("source") or {},
                         state=initial, extra_provenance={"title": str((job or {}).get("title") or "")[:200]})
    except Exception:  # noqa: BLE001 - workflow metadata must not break a job
        return {"id": rid, "user_id": uid, "job_id": (job or {}).get("id", ""),
                "source_id": canonical_source(job)[0], "state": initial, "state_version": 0,
                "config_snapshot": {}, "provenance": {}, "error_code": "", "error_message": "", "enabled": False}


def transition(run_id: str, to_state: str, *, error_code: str = "", message: str = "",
               source_id: str = "", artifact_id: str = "", attempt_id: str = "", detail: str = "",
               user_id: str = "") -> dict:
    """Validate and save one state transition with compare-and-set on state_version."""
    if to_state not in STATES:
        raise ValueError(f"Unknown workflow state: {to_state}")
    if error_code and error_code not in errors.CATEGORIES:
        raise ValueError(f"Unknown error code: {error_code}")
    now = _now()
    with db.engine.begin() as c:
        row = c.execute(sa.select(db.workflow_runs).where(db.workflow_runs.c.id == run_id)).first()
        if not row:
            raise LookupError(run_id)
        cur = _row_dict(row)
        if cur["state"] == to_state:
            return cur
        if to_state not in ALLOWED.get(cur["state"], set()):
            raise InvalidTransition(f"{cur['state']} -> {to_state} is not allowed")
        version = cur["state_version"] + 1
        values = {"state": to_state, "state_version": version, "updated_at": now,
                  "error_code": str(error_code or "")[:40],
                  "error_message": str(message or "")[:400]}
        if to_state in ("COMPLETED", "MANUAL_REVIEW") and not cur.get("completed_at"):
            values["completed_at"] = now
        got = c.execute(sa.update(db.workflow_runs).where(
            db.workflow_runs.c.id == run_id, db.workflow_runs.c.state_version == cur["state_version"]).values(**values))
        if got.rowcount != 1:
            raise RuntimeError("Workflow state changed at the same time. Reload and try again.")
    events.emit("state_transition", user_id=user_id or cur.get("user_id", ""), run_id=run_id,
                source_id=source_id or cur.get("source_id", ""), artifact_id=artifact_id, attempt_id=attempt_id,
                from_state=cur["state"], to_state=to_state, state_version=version, error_code=error_code,
                detail=message or detail or "State changed")
    return get_run(run_id) or cur


def advance_job(job: dict, to_state: str, *, error_code: str = "", message: str = "", artifact_id: str = "",
                attempt_id: str = "", user_id: str = "") -> dict:
    """Best-effort state advance for an existing pipeline hook. Returns the run or None."""
    if not enabled():
        return None
    try:
        run = ensure_run_for_job(job, user_id=user_id or None)
        if not run or not run.get("id") or run.get("state_version", 0) == 0:
            return run
        if run["state"] == to_state:
            return run
        if to_state not in ALLOWED.get(run["state"], set()):
            return None
        return transition(run["id"], to_state, error_code=error_code, message=message, artifact_id=artifact_id,
                          attempt_id=attempt_id, user_id=user_id or run.get("user_id", ""))
    except Exception:  # noqa: BLE001 - metadata must never stop the pipeline
        return None


def update_provenance(run_id: str, **fields) -> None:
    if not run_id or not enabled():
        return
    try:
        with db.engine.begin() as c:
            row = c.execute(sa.select(db.workflow_runs.c.provenance).where(db.workflow_runs.c.id == run_id)).first()
            if not row:
                return
            prov = _json(row[0], {})
            prov.update(_safe_extra(fields))
            c.execute(sa.update(db.workflow_runs).where(db.workflow_runs.c.id == run_id).values(
                provenance=json.dumps(prov), updated_at=_now()))
    except Exception:  # noqa: BLE001
        pass


def start_job(job: dict) -> None:
    """Call when a video job is created."""
    if not enabled():
        return
    try:
        run = ensure_run_for_job(job)
        if run and run.get("state_version", 0) and run["state"] == "CREATED" and (job or {}).get("source"):
            advance_job(job, "SOURCE_SELECTED", message="Source selected")
    except Exception:  # noqa: BLE001
        pass


def record_source(job: dict, info: dict = None, path=None, extra: dict = None) -> dict:
    """Store what is known about the source media. Hash is recorded when the source file is available."""
    if not enabled():
        return {}
    run = ensure_run_for_job(job)
    if not run or not run.get("id"):
        return {}
    info = info or {}
    sid, url = canonical_source(job)
    local = str(path or "") if path else ""
    if not local and (job or {}).get("source_path"):
        local = str(job.get("source_path"))
    hash_path = local if local and Path(local).is_file() else None
    source_hash, size = file_sha256(hash_path) if hash_path else ("", 0)
    if hash_path and not source_hash:
        update_provenance(run["id"], source_hash="not computed (file too large)")
    now = _now()
    values = {"run_id": run["id"], "user_id": str(run.get("user_id") or "")[:40],
              "job_id": str((job or {}).get("id") or "")[:60], "clip_id": "", "kind": "source",
              "local_path": local[:600], "storage_key": "", "source_url": url[:600],
              "canonical_source_id": sid, "source_hash": source_hash, "output_hash": "",
              "file_size": int(size or 0), "start_offset": 0.0,
              "end_offset": float(info.get("duration") or (job or {}).get("duration") or 0) or None,
              "duration": float(info.get("duration") or (job or {}).get("duration") or 0) or None,
              "width": int(info.get("width") or (job or {}).get("width") or 0) or None,
              "height": int(info.get("height") or (job or {}).get("height") or 0) or None,
              "fps": float(info["fps"]) if info.get("fps") not in (None, "") else None,
              "video_codec": str(info.get("video_codec") or "")[:60],
              "audio_codec": str(info.get("audio_codec") or "")[:60],
              "audio_streams": int(info["audio_streams"]) if info.get("audio_streams") is not None else None,
              "container": str(info.get("container") or "")[:120],
              "transcript_model": "", "transcript_version": "", "scene_detector_version": "not_run",
              "fingerprint_visual": "", "fingerprint_audio": "", "qc_result": "{}", "qc_passed": None,
              "version": 1, "updated_at": now}
    try:
        with db.engine.begin() as c:
            old = c.execute(sa.select(db.workflow_artifacts.c.id).where(db.workflow_artifacts.c.id == sid)).first()
            if old:
                c.execute(sa.update(db.workflow_artifacts).where(db.workflow_artifacts.c.id == sid).values(**values))
            else:
                c.execute(db.workflow_artifacts.insert().values(id=sid, created_at=now, **values))
        run_prov = {"source_id": sid, "source_url": url}
        for key in ("duration", "width", "height", "fps", "video_codec", "audio_codec", "audio_streams", "container",
                    "source_hash"):
            if values.get(key) not in (None, ""):
                run_prov[key] = values[key]
        run_prov.update(_safe_extra(extra or {}))
        update_provenance(run["id"], **run_prov)
        events.emit("artifact_created", user_id=run.get("user_id", ""), run_id=run["id"], source_id=sid,
                    artifact_id=sid, detail="Source media recorded")
        return {"artifact_id": sid, "source_id": sid, "source_hash": source_hash, "file_size": size}
    except Exception:  # noqa: BLE001
        return {}


def note_transcript(job: dict, source: str, model: str = "", version: str = "") -> None:
    """Record the transcript source and model version, and advance the workflow state."""
    if not enabled():
        return
    try:
        run = ensure_run_for_job(job)
        if run and run.get("state_version", 0):
            update_provenance(run["id"], transcript_source=str(source or ""), transcript_model=str(model or ""),
                              transcript_version=str(version or ""))
            advance_job(job, "TRANSCRIBED", message="Transcript ready")
    except Exception:  # noqa: BLE001
        pass


def clip_media_state(job: dict, clip: dict) -> tuple:
    """(sha256, size, version, path) for the clip file on disk now. Empty hash when missing or too large."""
    version = int(clip.get("version") or 1)
    d = Path(str(job.get("dir") or ""))
    file_name = str(clip.get("file") or "")
    path = d / "clips" / file_name if file_name and str(job.get("dir") or "") else None
    digest, size = file_sha256(path) if path else ("", 0)
    return digest, size, version, path


def record_clip_artifact(job: dict, clip: dict, qc_record=None, extra: dict = None) -> dict:
    """Record one rendered clip artifact (hash, offsets, size, QC checks) and return its identity."""
    rid = run_id_for(job)
    if not enabled():
        # Approval media binding and publish checks still need the real hash/version when metadata writes are off.
        digest, size, version, path = clip_media_state(job, clip)
        return {"artifact_id": artifact_id_for(job, clip), "artifact_hash": digest, "artifact_version": version,
                "file_size": int(size or 0), "local_path": str(path) if path else "", "qc_result": [],
                "run_id": rid}
    try:
        run = ensure_run_for_job(job)
        rid = (run or {}).get("id") or rid
        aid = artifact_id_for(job, clip)
        digest, size, version, path = clip_media_state(job, clip)
        checks = qc_record if qc_record is not None else clip.get("checks")
        if checks is None:
            qc = {}
        elif isinstance(checks, list):
            qc = {"checks": checks[:50], "count": len(checks), "advisory": True}
        else:
            qc = checks if isinstance(checks, dict) else {"value": str(checks)[:500]}
        prov = {}
        if run and run.get("state_version", 0):
            prov = run.get("provenance") or {}
        src = {}
        try:
            with db.engine.connect() as c:
                row = c.execute(sa.select(db.workflow_artifacts).where(
                    db.workflow_artifacts.c.run_id == rid, db.workflow_artifacts.c.kind == "source")).first()
                if row:
                    src = dict(row._mapping)
        except Exception:  # noqa: BLE001
            src = {}
        now = _now()
        values = {"run_id": rid, "user_id": str(run.get("user_id") or job.get("user") or "")[:40],
                  "job_id": str(job.get("id") or "")[:60], "clip_id": str(clip.get("id") or "")[:60], "kind": "clip",
                  "local_path": str(path) if path else "", "storage_key": "",
                  "source_url": str(src.get("source_url") or prov.get("source_url") or "")[:600],
                  "canonical_source_id": str(src.get("canonical_source_id") or (run or {}).get("source_id") or "")[:80],
                  "source_hash": str(src.get("source_hash") or prov.get("source_hash") or "")[:64],
                  "output_hash": digest, "file_size": int(size or 0),
                  "start_offset": float(clip.get("start") or 0), "end_offset": float(clip.get("end") or 0),
                  "duration": max(0.0, float(clip.get("end") or 0) - float(clip.get("start") or 0)) or None,
                  "width": int(job.get("width") or 0) or None, "height": int(job.get("height") or 0) or None,
                  "fps": src.get("fps"), "video_codec": str(src.get("video_codec") or "")[:60],
                  "audio_codec": str(src.get("audio_codec") or "")[:60], "audio_streams": src.get("audio_streams"),
                  "container": str(src.get("container") or "")[:120],
                  "transcript_model": str(prov.get("transcript_model") or "")[:160],
                  "transcript_version": str(prov.get("transcript_version") or prov.get("transcript_source") or "")[:120],
                  "scene_detector_version": "not_run", "fingerprint_visual": "", "fingerprint_audio": "",
                  "qc_result": json.dumps(qc, default=str)[:8000],
                  "qc_passed": (True if isinstance(checks, list) and len(checks) == 0 else False) if checks is not None else None,
                  "version": version, "updated_at": now}
        with db.engine.begin() as c:
            old = c.execute(sa.select(db.workflow_artifacts.c.id).where(db.workflow_artifacts.c.id == aid)).first()
            if old:
                c.execute(sa.update(db.workflow_artifacts).where(db.workflow_artifacts.c.id == aid).values(**values))
            else:
                c.execute(db.workflow_artifacts.insert().values(id=aid, created_at=now, **values))
        # Keep the clip's small identity fields so later steps can find the artifact.
        clip["artifact_id"] = aid
        if digest:
            clip["output_hash"] = digest
        if extra:
            update_provenance(rid, **extra)
        events.emit("artifact_created", user_id=values["user_id"], run_id=rid, artifact_id=aid,
                    source_id=values["canonical_source_id"], detail=f"Clip artifact recorded (v{version})")
        return {"artifact_id": aid, "artifact_hash": digest, "artifact_version": version, "file_size": int(size or 0),
                "local_path": values["local_path"], "qc_result": checks if qc_record is not None else clip.get("checks"),
                "run_id": rid}
    except Exception:  # noqa: BLE001 - provenance must never stop rendering
        version = int(clip.get("version") or 1)
        return {"artifact_id": artifact_id_for(job, clip), "artifact_hash": "", "artifact_version": version,
                "file_size": 0, "local_path": "", "qc_result": [], "run_id": rid}


def artifact_for(job_id: str, clip_id: str):
    """The newest stored artifact for a clip, or None."""
    try:
        with db.engine.connect() as c:
            q = sa.select(db.workflow_artifacts).where(
                db.workflow_artifacts.c.job_id == str(job_id), db.workflow_artifacts.c.clip_id == str(clip_id),
                db.workflow_artifacts.c.kind == "clip").order_by(db.workflow_artifacts.c.version.desc())
            row = c.execute(q).first()
        if not row:
            return None
        m = dict(row._mapping)
        m["qc_result"] = _json(m.get("qc_result"), {})
        return m
    except Exception:  # noqa: BLE001
        return None


def record_qc(job: dict, clip: dict, checks: list, artifact_id: str = "") -> dict:
    """Store QC checks and move the run through QC_PENDING to QC_PASSED or QC_FAILED (advisory in Phase 1)."""
    rec = record_clip_artifact(job, clip, qc_record=checks if isinstance(checks, list) else [])
    aid = artifact_id or rec.get("artifact_id", "")
    state = "QC_PASSED" if isinstance(checks, list) and not checks else "QC_FAILED"
    advance_job(job, "RENDERED", artifact_id=aid, message="Clip rendered")
    advance_job(job, "QC_PENDING", artifact_id=aid, message="Checking rendered clip")
    advance_job(job, state, artifact_id=aid, message="QC passed" if state == "QC_PASSED" else "QC warnings need a look")
    return rec
