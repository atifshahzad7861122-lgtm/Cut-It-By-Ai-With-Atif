"""Phase 0/1 safety and metadata checks: fail-closed publish/Drive guards, dry-run, structured error
categories, secret-safe events, additive migrations, workflow states with compare-and-set, provenance,
approval artifact fields and idempotency for download, render, storage upload and publish.

No network is used. All files and database rows stay in a temporary data folder.
"""
import contextlib
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-p1-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_KEY="", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY_FILE="", PEAKCUT_AI_BASE_URL="",
                  PEAKCUT_AI_PROVIDER="", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_CAMPAIGN_REFRESH="0", PEAKCUT_DRIVE_SYNC="0", PEAKCUT_AGENT_ACCESS="0",
                  PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_DRY_RUN="0", PEAKCUT_WORKFLOW_TRACKING="1")
os.environ["PEAKCUT_TEST_MODE"] = "1"
sys.path.insert(0, ".")

import httpx  # noqa: E402
import sqlalchemy as sa  # noqa: E402

from studio import (accounts, approvals, auth, config, ctx, db, drive, errors, events, idempotency, jobs,  # noqa: E402
                    media, migrations, posting, safety, workflow)

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


@contextlib.contextmanager
def env(**values):
    old = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def raises(fn, exc_type, contains=""):
    try:
        fn()
    except exc_type as e:
        return (True, contains in str(e) if contains else True)
    except Exception:  # noqa: BLE001
        return (False, False)
    return (False, False)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class GatewayTimeout(Exception):
    """A custom timeout error whose name is not httpx's or Python's TimeoutError."""


# ---------------------------------------------------------------- fail-closed guards and dry-run
check("publishing starts fail-closed (blocked)", safety.publish_mode(), "blocked")
with env(PEAKCUT_PUBLISH_MODE="banana"):
    check("an unknown publish mode is treated as blocked", safety.publish_mode(), "blocked")
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_TEST_MODE="0"):
    check("live is an explicit owner choice", safety.publish_mode(), "live")
    check("live allows a real external write", safety.require_external_write("publish"), "live")
with env(PEAKCUT_PUBLISH_MODE="dry_run"):
    check("dry_run publish mode is dry-run", safety.dry_run_mode(), True)
    check("dry_run returns a plan, not a send", safety.require_external_write("publish"), "dry_run")
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_DRY_RUN="1"):
    check("PEAKCUT_DRY_RUN=1 overrides live for a dry run", safety.require_external_write("publish"), "dry_run")
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_TEST_MODE="1"):
    check("test mode blocks a real publish even when mode is live", safety.external_mode("publish"), "blocked_test")
    ok, why = raises(lambda: safety.require_external_write("publish"), errors.ExternalActionBlocked, "test mode")
    check("test mode refuses the real call and names test mode", (ok, why), (True, True))
    check("a test double is allowed in test mode", safety.require_external_write("publish", mocked=True), "live")
with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="0"):
    ok, _ = raises(lambda: safety.require_external_write("publish"), errors.ExternalActionBlocked)
    check("the default refuses a real publish", ok, True)
    try:
        safety.require_external_write("publish")
    except errors.ExternalActionBlocked as e:
        check("a blocked publish is a PERMISSION_ERROR and never retried",
              (e.category, e.retryable, errors.is_retryable(errors.classify_exception(e))),
              ("PERMISSION_ERROR", False, False))

# The real uploader is guarded before any token or HTTP call (no HTTP patch here: a patched transport is
# allowed in test mode, so the default and test-mode guards must be checked with the real transport in place).
with env(PEAKCUT_PUBLISH_MODE="blocked", PEAKCUT_TEST_MODE="0"):
    ok, why = raises(lambda: accounts.youtube_upload({"id": "acc"}, Path("missing.mp4"), "T", "D", [], "public"),
                     errors.ExternalActionBlocked, "blocked")
    check("youtube upload is refused by default before any token or HTTP call", (ok, why), (True, True))
with env(PEAKCUT_PUBLISH_MODE="live", PEAKCUT_TEST_MODE="1"):
    ok, why = raises(lambda: accounts.tiktok_upload({"id": "acc"}, Path("missing.mp4"), "T", "public"),
                     errors.ExternalActionBlocked, "test mode")
    check("tiktok upload is refused in test mode before any token or HTTP call", (ok, why), (True, True))
with env(PEAKCUT_PUBLISH_MODE="dry_run", PEAKCUT_TEST_MODE="0"):
    check("tiktok upload dry-run returns a plan without HTTP",
          accounts.tiktok_upload({"id": "acc"}, Path("missing.mp4"), "T", "public"), ("dry-run-tiktok", ""))
    check("youtube upload dry-run returns a plan without HTTP",
          accounts.youtube_upload({"id": "acc"}, Path("missing.mp4"), "T", "D", [], "public"),
          ("dry-run-youtube", ""))

# ---------------------------------------------------------------- error taxonomy
check("plain validation errors are classified", errors.classify_exception(ValueError("bad input")), "VALIDATION_ERROR")
check("permission errors are classified", errors.classify_exception(PermissionError("forbidden")), "PERMISSION_ERROR")
check("rate limits are classified", errors.classify_exception(RuntimeError("429 rate limit")), "RATE_LIMITED")
check("timeouts are network errors", errors.classify_exception(httpx.ReadTimeout("timeout")), "NETWORK_ERROR")
check("custom timeout exception types are network errors too",
      errors.classify_exception(GatewayTimeout("late")), "NETWORK_ERROR")
check("all timeout exceptions are ambiguous external errors",
      [errors.is_ambiguous_external_error(x) for x in (TimeoutError("x"), httpx.ConnectTimeout("x"),
                                                       GatewayTimeout("late"), RuntimeError("request timed out"))],
      [True, True, True, True])
check("a plain validation error is not an ambiguous external error",
      errors.is_ambiguous_external_error(ValueError("bad input")), False)
check("server errors are transient provider errors",
      errors.classify_exception(RuntimeError("503 service unavailable")), "TRANSIENT_PROVIDER_ERROR")
check("media decode errors are classified", errors.classify_exception(RuntimeError("ffmpeg decode failed")),
      "MEDIA_DECODE_ERROR")
check("authorization errors are classified", errors.classify_exception(RuntimeError("401 unauthorized")), "AUTH_ERROR")
check("unknown failures are non-retryable", errors.classify_exception(RuntimeError("odd failure")),
      "NON_RETRYABLE_ERROR")
check("workflow error categories are kept", errors.classify_exception(errors.WorkflowError("QC_FAILED")), "QC_FAILED")
check("only rate-limit, network and transient errors retry",
      {c: errors.is_retryable(c) for c in ("RATE_LIMITED", "NETWORK_ERROR", "TRANSIENT_PROVIDER_ERROR",
                                           "PERMISSION_ERROR", "VALIDATION_ERROR")},
      {"RATE_LIMITED": True, "NETWORK_ERROR": True, "TRANSIENT_PROVIDER_ERROR": True,
       "PERMISSION_ERROR": False, "VALIDATION_ERROR": False})
masked = errors.safe_message("Bearer abc123 token=xyz password=pw https://x.test/a?token=1")
check("safe messages hide tokens, passwords and URLs",
      ("abc123" not in masked and "xyz" not in masked and "pw" not in masked and "https://" not in masked), True)

# ---------------------------------------------------------------- structured events and secret filtering
events.emit("workflow_started", user_id="u_test", run_id="run_safe_test", source_id="src_1",
            artifact_id="art_1", attempt_id="att_1", token="secret-token-value",
            authorization="Bearer super-secret", detail="safe detail", state_version=1)
log_path = Path(config.DATA_DIR) / "logs" / "ops.jsonl"
log_text = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
check("the ops log has the structured event line", '"event": "workflow_started"' in log_text, True)
check("the ops log never stores token/authorization fields",
      ("secret-token-value" not in log_text and "super-secret" not in log_text
       and '"token"' not in log_text and '"authorization"' not in log_text), True)
rows = events.list_for("run_safe_test")
check("the event is stored in workflow_events", any(r["event"] == "workflow_started" for r in rows), True)
check("the stored event hides secret fields too",
      any("secret-token-value" not in json.dumps(r["data"]) and "token" not in r["data"] for r in rows
          if r["event"] == "workflow_started"), True)
before_rows = len(events.list_for("run_safe_test"))
with env(PEAKCUT_WORKFLOW_TRACKING="0"):
    check("tracking off disables event DB writes", events.enabled(), False)
    events.emit("workflow_started", run_id="run_safe_test_off", detail="log only")
    check("...and writes no workflow_events row", len(events.list_for("run_safe_test_off")), 0)
check("tracking back on keeps earlier rows", len(events.list_for("run_safe_test")) >= before_rows, True)

# ---------------------------------------------------------------- additive migrations (fresh/old/up/down/repeat)
mig_path = Path(tempfile.mkdtemp(prefix="pc-p1-mig-")) / "old.db"
eng = sa.create_engine("sqlite:///" + str(mig_path).replace("\\", "/"))
with eng.begin() as c:
    c.execute(sa.text("CREATE TABLE approvals (id VARCHAR(24) PRIMARY KEY)"))
    c.execute(sa.text("CREATE TABLE agent_steps (id INTEGER PRIMARY KEY)"))
check("migrations start pending", [m["applied"] for m in migrations.status(eng)],
      [False, False, False, False, False, False, False, False])
applied = migrations.run(eng)
check("all eight additive migrations apply once", applied,
      ["0001_agent_steps_video", "0002_workflow_tables", "0003_approval_artifact_fields",
       "0004_approval_rules_binding", "0005_autonomy_and_learning", "0006_supervisor_decisions",
       "0007_publish_plans", "0008_publish_job_idempotency"])
with eng.connect() as c:
    cols = {x["name"] for x in sa.inspect(c).get_columns("approvals")}
    step_cols = {x["name"] for x in sa.inspect(c).get_columns("agent_steps")}
    tables = set(sa.inspect(c).get_table_names())
check("approval artifact columns are added without dropping approvals",
      {"id", "artifact_id", "artifact_hash", "artifact_version", "expires_at", "rules_version",
       "rules_hash"} <= cols, True)
check("agent_steps video column is added", "video" in step_cols, True)
check("workflow, autonomy, supervisor and publish plan tables are added", {"workflow_runs", "workflow_artifacts",
                                                              "workflow_events", "publish_attempts",
                                                              "idempotency_keys", "autonomy_runs",
                                                              "learning_history", "supervisor_decisions",
                                                              "publish_plans", "publish_jobs"} <= tables, True)
check("running migrations again changes nothing", migrations.run(eng), [])
check("status shows every migration applied", all(m["applied"] for m in migrations.status(eng)), True)
check("one migration can be reversed", migrations.down(eng, "0004_approval_rules_binding"), True)
with eng.connect() as c:
    cols2 = {x["name"] for x in sa.inspect(c).get_columns("approvals")}
check("reversing removes only its columns",
      ("rules_version" in cols2, "rules_hash" in cols2, {"id", "artifact_id", "artifact_hash"} <= cols2),
      (False, False, True))
check("reversing the same migration twice says it was not applied",
      migrations.down(eng, "0004_approval_rules_binding"), False)
check("up applies the reversed migration again", migrations.run(eng), ["0004_approval_rules_binding"])
check("down_all reverses applied migrations newest first", migrations.down_all(eng),
      ["0008_publish_job_idempotency", "0007_publish_plans", "0006_supervisor_decisions",
       "0005_autonomy_and_learning", "0004_approval_rules_binding", "0003_approval_artifact_fields",
       "0002_workflow_tables", "0001_agent_steps_video"])
check("up after down_all restores everything", migrations.run(eng),
      ["0001_agent_steps_video", "0002_workflow_tables", "0003_approval_artifact_fields",
       "0004_approval_rules_binding", "0005_autonomy_and_learning", "0006_supervisor_decisions",
       "0007_publish_plans", "0008_publish_job_idempotency"])
eng.dispose()

# ---------------------------------------------------------------- workflow state machine, CAS and provenance
run = workflow.start_run(user_id="u_test", job_id="job_state_test",
                         source={"type": "url", "url": "https://example.invalid/v?token=secret&x=1"}, state="CREATED")
check("a fresh run starts at CREATED, version 1", (run["state"], run["state_version"]), ("CREATED", 1))
check("source URL credentials are hidden in provenance",
      "secret" not in json.dumps(run["provenance"]) and "hidden" in run["provenance"]["source_url"].lower(), True)
check("the run stores a non-secret config snapshot",
      ("safety" in run["config_snapshot"] and "tools" in run["config_snapshot"]
       and "AI_KEY" not in json.dumps(run["config_snapshot"])), True)
moved = workflow.transition(run["id"], "DISCOVERED", message="Found")
check("a valid transition advances state and version", (moved["state"], moved["state_version"]), ("DISCOVERED", 2))
check("an invalid transition is refused",
      raises(lambda: workflow.transition(run["id"], "COMPLETED"), workflow.InvalidTransition)[0], True)
check("an unknown state is refused", raises(lambda: workflow.transition(run["id"], "NOPE"), ValueError)[0], True)
check("transitions write a state_transition event",
      any(e["event"] == "state_transition" and e["to_state"] == "DISCOVERED" for e in events.list_for(run["id"])), True)
same = workflow.transition(run["id"], "DISCOVERED")
check("the same state is a no-op, not a new version", (same["state"], same["state_version"]), ("DISCOVERED", 2))

cas = workflow.start_run(user_id="u_test", job_id="job_cas_test", source={"type": "url", "url": "https://x.test/v"},
                         state="CREATED")
barrier = threading.Barrier(2)
orig_row_dict = workflow._row_dict
local = threading.local()


def slow_row(row):
    out = orig_row_dict(row)
    if out["id"] == cas["id"] and not getattr(local, "waited", False):
        local.waited = True
        barrier.wait(timeout=5)
    return out


workflow._row_dict = slow_row
results, errs = [], []


def try_move(state):
    try:
        results.append(workflow.transition(cas["id"], state, message="race"))
    except Exception as e:  # noqa: BLE001
        errs.append(type(e).__name__)


try:
    t1 = threading.Thread(target=try_move, args=("DOWNLOAD_PENDING",))
    t2 = threading.Thread(target=try_move, args=("SOURCE_SELECTED",))
    t1.start(); t2.start(); t1.join(timeout=10); t2.join(timeout=10)
finally:
    workflow._row_dict = orig_row_dict
after = workflow.get_run(cas["id"])
check("compare-and-set lets only one race win", (len(results), len(errs), after["state_version"]), (1, 1, 2))

# source + transcript + QC provenance on a real file
job_dir = Path(tempfile.mkdtemp(prefix="pc-p1-job-"))
(job_dir / "clips").mkdir()
src_file = job_dir / "source.mp4"
src_file.write_bytes(b"source-bytes-123")
clip_file = job_dir / "clips" / "clip1.mp4"
clip_file.write_bytes(b"clip-bytes-456")
pjob = {"id": "job_prov_test", "user": "u_test", "dir": str(job_dir), "creator": "", "status": "running",
        "width": 1080, "height": 1920, "duration": 120, "options": {"lang": "en"},
        "source": {"type": "file", "name": "source.mp4"}, "clips": [
            {"id": "clip1", "start": 10.0, "end": 25.0, "version": 1, "status": "done", "file": "clip1.mp4",
             "checks": [], "title": "A clip"}]}
pclip = pjob["clips"][0]
workflow.start_run(user_id="u_test", job_id=pjob["id"], source=pjob["source"], state="DOWNLOAD_PENDING")
workflow.advance_job(pjob, "DOWNLOADED")
rec_src = workflow.record_source(pjob, info={"duration": 120, "width": 1080, "height": 1920, "fps": 30,
                                              "video_codec": "h264", "audio_codec": "aac", "audio_streams": 1,
                                              "container": "mp4"}, path=src_file)
check("source recording stores the file hash and size",
      (rec_src.get("source_hash"), rec_src.get("file_size")), (sha(src_file), len(src_file.read_bytes())))
workflow.note_transcript(pjob, "own", "sherpa-model", "sherpa-onnx")
workflow.advance_job(pjob, "CLIP_PLAN_READY")
rec_qc = workflow.record_qc(pjob, pclip, [])
check("clip artifact records its output hash", rec_qc.get("artifact_hash"), sha(clip_file))
check("clip provenance keeps transcript model and source hash",
      (rec_qc["artifact_id"].startswith("art_"), pclip.get("artifact_id") == rec_qc["artifact_id"]), (True, True))
art_row = workflow.artifact_for(pjob["id"], "clip1")
check("the clip artifact row stores hash, offsets, size and QC",
      (art_row["output_hash"], art_row["start_offset"], art_row["end_offset"], art_row["file_size"],
       art_row["qc_passed"], art_row["transcript_model"], art_row["transcript_version"], art_row["source_hash"]),
      (sha(clip_file), 10.0, 25.0, len(clip_file.read_bytes()), True, "sherpa-model", "sherpa-onnx", sha(src_file)))
pstate = workflow.run_for_job(pjob["id"])
check("the run moved through transcription and QC to QC_PASSED", pstate["state"], "QC_PASSED")
with env(PEAKCUT_WORKFLOW_TRACKING="0"):
    check("tracking off stops metadata writes", workflow.ensure_run_for_job(pjob).get("enabled"), False)
    off = workflow.record_clip_artifact(pjob, pclip)
    check("...but still computes the clip hash and version",
          (off["artifact_id"].startswith("art_"), off["artifact_hash"], off["artifact_version"]),
          (True, sha(clip_file), 1))

# ---------------------------------------------------------------- approval artifact fields and events
uid = auth.local_user().id
ajob = {"id": "job_approval_test", "user": uid, "dir": str(job_dir), "creator": "", "kind": "video",
        "status": "done", "title": "Approve me", "source": {"type": "file", "name": "source.mp4"},
        "clips": [{"id": "clipA", "start": 1.0, "end": 9.0, "version": 2, "status": "done", "file": "clip1.mp4",
                   "checks": [], "title": "Ask title", "description": "desc", "hashtags": ["tag"], "hook": "H"}]}
orig_jobs_get = jobs.get
jobs.get = lambda jid: ajob if jid == ajob["id"] else orig_jobs_get(jid)
try:
    with ctx.as_user(uid):
        asked = approvals.request(ajob["id"], "clipA", accounts="accA", now=time.time())
    check("an approval request stores artifact id, hash and version",
          (asked["artifact_id"].startswith("art_"), asked["artifact_hash"], asked["artifact_version"]),
          (True, sha(clip_file), 2))
    check("a waiting request has an expiry time",
          abs(asked["expires_at"] - (asked["created_at"] + approvals.KEEP_DAYS * 86400)) < 1, True)
    with ctx.as_user(uid):
        asked_row = next(x for x in approvals.list_for("waiting") if x["id"] == asked["id"])
    check("the stored approval row carries the same artifact fields",
          (asked_row["artifact_id"], asked_row["artifact_hash"], asked_row["artifact_version"]),
          (asked["artifact_id"], sha(clip_file), 2))
    with ctx.as_user(uid):
        approval_job = jobs.get(ajob["id"])
    aj = workflow.run_for_job(ajob["id"])
    check("approval request moves the run to APPROVAL_PENDING", aj["state"], "APPROVAL_PENDING")
    with ctx.as_user(uid):
        decided = approvals.decide(asked["id"], True, note="ok")
    check("approval decision is stored", decided["state"], "approved")
    check("approval decision moves the run to APPROVED", workflow.run_for_job(ajob["id"])["state"], "APPROVED")
    names = [e["event"] for e in events.list_for(workflow.run_id_for(ajob))]
    check("approval events are recorded", ("approval_requested" in names and "approval_decided" in names), True)

    # ---- stored approval artifact hash and version are enforced by can_publish
    with ctx.as_user(uid):
        check("an approved clip with unchanged media can publish",
              approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA"), (True, ""))
    orig_clip_bytes = clip_file.read_bytes()
    clip_file.write_bytes(b"changed-media-bytes")
    with ctx.as_user(uid):
        ok, why = approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA")
    check("changed media under the same version needs a new approval",
          (ok, "file changed" in why, "new approval" in why), (False, True, True))
    with ctx.as_user(uid):
        changed_row = next(x for x in approvals.list_for("approved")
                           if x["job_id"] == ajob["id"] and x["clip_id"] == "clipA")
    check("the owner list also marks changed media as not publishable",
          (changed_row["artifact_matches"], changed_row["still_matches"], changed_row["can_publish"]),
          (False, False, False))
    clip_file.write_bytes(orig_clip_bytes)
    with ctx.as_user(uid):
        check("the same media bytes still match the stored hash",
              approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA"), (True, ""))
    ajob["clips"][0]["version"] = 3
    with ctx.as_user(uid):
        ok, why = approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA")
    check("a changed clip version needs a new approval",
          (ok, "version changed" in why, "new approval" in why), (False, True, True))
    t = time.time()
    with ctx.as_user(uid):
        asked2 = approvals.request(ajob["id"], "clipA", accounts="accA", now=t)
        decided2 = approvals.decide(asked2["id"], True, note="new version", now=t + 0.1)
    check("a new approval records the new version and media hash",
          (asked2["artifact_version"], asked2["artifact_hash"], decided2["state"]),
          (3, sha(clip_file), "approved"))
    with ctx.as_user(uid):
        check("the new approval allows publishing the new version",
              approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA"), (True, ""))
    clip_file.unlink()
    with ctx.as_user(uid):
        ok, why = approvals.can_publish(ajob["id"], "clipA", user=uid, account="accA")
    check("missing media needs a new approval",
          (ok, "missing after it was approved" in why, "new approval" in why), (False, True, True))
    clip_file.write_bytes(orig_clip_bytes)
finally:
    jobs.get = orig_jobs_get

# ---- approval media hash/version and changed-media checks also work with tracking off
aoff = {"id": "job_approval_off_test", "user": uid, "dir": str(job_dir), "creator": "", "kind": "video",
        "status": "done", "title": "Approve off", "source": {"type": "file", "name": "source.mp4"},
        "clips": [{"id": "clipOff", "start": 1.0, "end": 9.0, "version": 4, "status": "done",
                   "file": "clip1.mp4", "checks": [], "title": "Off title", "description": "desc",
                   "hashtags": ["tag"], "hook": "H"}]}
jobs.get = lambda jid: aoff if jid == aoff["id"] else orig_jobs_get(jid)
try:
    with env(PEAKCUT_WORKFLOW_TRACKING="0"):
        clip_file.write_bytes(b"tracking-off-media")
        t = time.time()
        with ctx.as_user(uid):
            aoff_asked = approvals.request(aoff["id"], "clipOff", accounts="accOff", now=t)
        check("tracking off still stores the approval media hash and version",
              (aoff_asked["artifact_hash"], aoff_asked["artifact_version"]),
              (sha(clip_file), 4))
        with ctx.as_user(uid):
            aoff_decided = approvals.decide(aoff_asked["id"], True, note="ok", now=t + 0.1)
        check("an approval can be approved with tracking off", aoff_decided["state"], "approved")
        with ctx.as_user(uid):
            check("unchanged media can publish with tracking off",
                  approvals.can_publish(aoff["id"], "clipOff", user=uid, account="accOff"), (True, ""))
        clip_file.write_bytes(b"tracking-off-changed")
        with ctx.as_user(uid):
            ok, why = approvals.can_publish(aoff["id"], "clipOff", user=uid, account="accOff")
        check("changed media is blocked with tracking off",
              (ok, "file changed" in why, "new approval" in why), (False, True, True))
        with ctx.as_user(uid):
            off_rows = [x for x in approvals.list_for("approved") if x["job_id"] == aoff["id"]]
        check("tracking off still marks changed media in the owner list",
              [(x["artifact_matches"], x["can_publish"]) for x in off_rows], [(False, False)])
        check("tracking off writes no workflow artifact row", workflow.artifact_for(aoff["id"], "clipOff"), None)
        clip_file.write_bytes(b"tracking-off-media")
        aoff["clips"][0]["version"] = 5
        with ctx.as_user(uid):
            ok, why = approvals.can_publish(aoff["id"], "clipOff", user=uid, account="accOff")
        check("a changed clip version is blocked with tracking off",
              (ok, "version changed" in why), (False, True))
        clip_file.write_bytes(orig_clip_bytes)
finally:
    jobs.get = orig_jobs_get

# ---------------------------------------------------------------- idempotency helper
k1 = idempotency.make_key("x", 1, "a")
check("keys are stable and different for different input",
      (k1 == idempotency.make_key("x", 1, "a"), k1 != idempotency.make_key("x", 1, "b")), (True, True))
check("an unknown scope is refused", raises(lambda: idempotency.claim("unknown", "k"), ValueError)[0], True)
ik = idempotency.make_key("unit", "idem1")
first = idempotency.claim("render", ik)
check("first claim owns the work", (first["state"], first.get("claimed")), ("in_progress", True))
second = idempotency.claim("render", ik)
check("a duplicate claim does not own the work", (second["state"], second.get("claimed")), ("in_progress", False))
idempotency.finish("render", ik, "succeeded", result={"file": "c.mp4"}, result_ref="c.mp4",
                   attempt_id=first["attempt_id"])
replay = idempotency.claim("render", ik)
check("a finished key replays its result", (replay["state"], replay["result"].get("file")), ("succeeded", "c.mp4"))
fk = idempotency.make_key("unit", "idem_fail")
f1 = idempotency.claim("render", fk)
idempotency.finish("render", fk, "failed", result={"error_code": "NETWORK_ERROR"}, attempt_id=f1["attempt_id"])
f2 = idempotency.claim("render", fk)
check("a definite failure can be claimed again", (f2["state"], f2.get("claimed")), ("in_progress", True))
uk = idempotency.make_key("unit", "idem_unknown")
u1 = idempotency.claim("publish", uk)
idempotency.finish("publish", uk, "unknown", result={"error_code": "NETWORK_ERROR"}, attempt_id=u1["attempt_id"])
u2 = idempotency.claim("publish", uk)
check("an unknown outcome is never claimed for retry",
      (u2["state"], u2.get("claimed")), ("unknown", False))

# download replay: the same request returns the saved file, _yt is called once
d_dir = Path(tempfile.mkdtemp(prefix="pc-p1-dl-"))
yt_calls = []
orig_yt = media._yt


def fake_yt(url, work):
    yt_calls.append(url)
    (d_dir / "audio_src.m4a").write_bytes(b"audio")


media._yt = fake_yt
try:
    got1 = media.download_audio("https://example.invalid/video", d_dir)
    got2 = media.download_audio("https://example.invalid/video", d_dir)
    check("download replay returns the saved file and fetches once",
          (str(got1), str(got2), len(yt_calls)), (str(d_dir / "audio_src.m4a"), str(d_dir / "audio_src.m4a"), 1))
finally:
    media._yt = orig_yt

# storage upload replay: repeated _put_once returns the saved Drive result and calls _put once
drive_calls = []
orig_put = drive._put


def fake_put(c, uid_, conn, date, folder_kind, name, mime, data=None, path=None, file_id=""):
    drive_calls.append(name)
    return {"id": "drive-file-1", "folder_id": "folder-1", "size": len(data or b"")}


drive._put = fake_put
try:
    s1 = drive._put_once(None, uid, {}, "2026-01-01", "clip", "a.mp4", "video/mp4", "cache-key-1", data=b"abc")
    s2 = drive._put_once(None, uid, {}, "2026-01-01", "clip", "a.mp4", "video/mp4", "cache-key-1", data=b"abc")
    check("storage upload replay returns the same Drive file and uploads once",
          (s1["id"], s2["id"], len(drive_calls)), ("drive-file-1", "drive-file-1", 1))
finally:
    drive._put = orig_put

# render replay through render_one with a fake renderer
rjob_dir = Path(tempfile.mkdtemp(prefix="pc-p1-render-"))
(rjob_dir / "clips").mkdir()
rsrc = rjob_dir / "source.mp4"
rsrc.write_bytes(b"source")
render_calls = []
orig_render_clip = jobs.render.render_clip
orig_jobs_save = jobs.save
orig_jobs_shows = jobs.shows
orig_jobs_checks = jobs.CLIP_CHECKS
orig_creators_get = jobs.creators.get
orig_creators_log = jobs.creators.log


def fake_render_clip(src, out_dir, cid, local, near, width, height, extras=None):
    render_calls.append(cid)
    (Path(out_dir) / "rendered.mp4").write_bytes(b"rendered-clip")
    return {"file": "rendered.mp4", "cover": ""}


rclip = {"id": "clipR", "start": 1.0, "end": 4.0, "status": "queued", "version": 0, "captions": False,
         "heard": {"a": 0.0, "b": 60.0, "words": [], "lang": "en"}, "hook": "", "title": "R", "description": "",
         "hashtags": [], "score": 80}
rjob = {"id": "job_render_test", "user": uid, "dir": str(rjob_dir), "creator": "", "kind": "video", "status": "running",
        "title": "R", "source_path": str(rsrc), "duration": 60, "width": 1080, "height": 1920, "options": {},
        "lang": "en", "clips": [rclip]}
try:
    jobs.render.render_clip = fake_render_clip
    jobs.save = lambda job: None
    jobs.shows = lambda job, clip: (False, [])
    jobs.CLIP_CHECKS = False
    jobs.creators.get = lambda cid: None
    jobs.creators.log = lambda *a, **k: None
    jobs.render_one(rjob, rclip, [])
    check("the first render makes the clip", (rclip.get("status"), rclip.get("version"), len(render_calls)),
          ("done", 1, 1))
    rclip.update(status="queued", version=0)
    jobs.render_one(rjob, rclip, [])
    check("the same render replays the saved file and does not render twice",
          (rclip.get("status"), rclip.get("version"), rclip.get("file"), len(render_calls)),
          ("done", 1, "rendered.mp4", 1))
finally:
    jobs.render.render_clip = orig_render_clip
    jobs.save = orig_jobs_save
    jobs.shows = orig_jobs_shows
    jobs.CLIP_CHECKS = orig_jobs_checks
    jobs.creators.get = orig_creators_get
    jobs.creators.log = orig_creators_log

# publish replay and unknown-outcome protection through posting._post
pub_dir = Path(tempfile.mkdtemp(prefix="pc-p1-pub-"))
(pub_dir / "clips").mkdir()
(pub_dir / "clips" / "c1.mp4").write_bytes(b"clip-one")
(pub_dir / "clips" / "c2.mp4").write_bytes(b"clip-two")
pub_user = uid
pjob2 = {"id": "job_publish_test", "user": pub_user, "dir": str(pub_dir), "creator": "", "kind": "video",
         "status": "done", "title": "Publish test", "source": {"type": "file", "name": "x.mp4"},
         "clips": [{"id": "c1", "start": 0.0, "end": 2.0, "version": 1, "status": "done", "file": "c1.mp4",
                    "checks": [], "title": "One", "description": "d", "hashtags": ["h"], "hook": "H"},
                   {"id": "c2", "start": 2.0, "end": 4.0, "version": 1, "status": "done", "file": "c2.mp4",
                    "checks": [], "title": "Two", "description": "d", "hashtags": ["h"], "hook": "H"}]}
pub_calls = []
orig_jobs_get = jobs.get
orig_accounts_get = posting.accounts.get
orig_creators_get2 = posting.creators.get
orig_post_save = posting._save
orig_post_mirror = posting._mirror
orig_tt_upload = accounts.tiktok_upload


def fake_tt(acc, path, caption, privacy="public"):
    pub_calls.append(Path(path).name)
    if Path(path).name == "c2.mp4":
        raise GatewayTimeout("late")
    return "remote-1", "https://example.invalid/post/1"


try:
    jobs.get = lambda jid: pjob2 if jid == pjob2["id"] else orig_jobs_get(jid)
    posting.accounts.get = lambda aid: {"id": aid, "name": "Acc", "platform": "tiktok"}
    posting.creators.get = lambda cid: None
    posting._save = lambda: None
    posting._mirror = lambda p: None
    accounts.tiktok_upload = fake_tt
    with ctx.as_user(pub_user):
        for cid, acc_id in (("c1", "acc_p1"), ("c2", "acc_p1")):
            asked = approvals.request(pjob2["id"], cid, accounts=acc_id)
            approvals.decide(asked["id"], True)
    p1 = {"id": "post_replay_1", "user": pub_user, "job": pjob2["id"], "clip": "c1", "creator": None,
          "account": "acc_p1", "account_name": "Acc", "platform": "tiktok", "status": "scheduled",
          "due_at": time.time(), "title": "One", "tries": 0}
    p2 = {**p1, "status": "scheduled", "remote_id": "", "url": ""}
    orig_c1 = (pub_dir / "clips" / "c1.mp4").read_bytes()
    (pub_dir / "clips" / "c1.mp4").write_bytes(b"changed-clip-media")
    changed_post = {**p1}
    with ctx.as_user(pub_user):
        posting._post(changed_post)
    check("a post whose media changed waits for a new approval and sends nothing",
          (changed_post["status"], "new approval" in (changed_post.get("error") or ""), pub_calls),
          ("scheduled", True, []))
    (pub_dir / "clips" / "c1.mp4").write_bytes(orig_c1)
    with ctx.as_user(pub_user):
        posting._post(p1)
        posting._post(p2)
    check("the first publish posts and records the remote id",
          (p1["status"], p1["remote_id"], p1["url"]), ("posted", "remote-1", "https://example.invalid/post/1"))
    check("repeating the same post replays the result without uploading twice",
          (p2["status"], p2["remote_id"], pub_calls.count("c1.mp4")), ("posted", "remote-1", 1))
    p3 = {"id": "post_timeout_1", "user": pub_user, "job": pjob2["id"], "clip": "c2", "creator": None,
          "account": "acc_p1", "account_name": "Acc", "platform": "tiktok", "status": "scheduled",
          "due_at": time.time(), "title": "Two", "tries": 0}
    with ctx.as_user(pub_user):
        posting._post(p3)
    check("a timeout after send is marked failed with unknown outcome",
          (p3["status"], p3.get("unknown_outcome"), p3.get("error_code"), "Check the account" in (p3.get("error") or "")),
          ("failed", True, "NETWORK_ERROR", True))
    calls_after = len(pub_calls)
    with ctx.as_user(pub_user):
        posting._post({**p3, "status": "scheduled", "tries": 0})
    check("an unknown publish outcome is never sent again",
          (len(pub_calls), p3["status"], p3.get("unknown_outcome")), (calls_after, "failed", True))
finally:
    jobs.get = orig_jobs_get
    posting.accounts.get = orig_accounts_get
    posting.creators.get = orig_creators_get2
    posting._save = orig_post_save
    posting._mirror = orig_post_mirror
    accounts.tiktok_upload = orig_tt_upload

print(f"\n{len(fails)} FAILED: {fails}" if fails else "\nALL PASS")
sys.exit(1 if fails else 0)
