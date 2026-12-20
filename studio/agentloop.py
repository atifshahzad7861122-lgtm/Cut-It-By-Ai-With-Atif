"""The in-app agent loop: PeakCut takes one job from plan to posted clips, one saved step at a time.

A run moves through fixed stages: check -> choose -> make -> selfcheck -> approve -> schedule -> review.
After every stage the loop writes a checkpoint (a row in agent_steps). A restart, a waiting owner, or a slow
video picks up from the first stage that is not complete. Every tool call goes through the same agent door
(agenttools.call_builtin) with an idempotency key, so a repeated call does not make a second video or post.

The publish gate does not move. A clip may go out only when approvals.can_publish says yes. The owner's saved
policy can approve a clip automatically (an approval row with the normal snapshot hash, asked_by "Auto policy"),
or the loop asks the owner with the normal approval request. The owner can pause and resume a run; a paused run
keeps its saved place and does not move until the owner resumes it. Agent tokens with the `runs:write` permission
can start, pause, resume and stop runs through the agent door. Approve-start, approvals and policy changes stay
on the dashboard's owner-only routes.

Nothing here starts a video without a run the owner asked for. A run needs a video link or a video already in
PeakCut (or a ready clip from the strategy shortlist). One run works on one video and one social account, and
stops with a plain reason instead of swapping the account, campaign or video on its own.
"""
import hashlib
import json
import secrets
import threading
import time
import traceback
from pathlib import Path

import sqlalchemy as sa

from . import accounts, agenttools, approvals, clipcheck, ctx, db, jobs, media, notices, opslog

STAGES = ("check", "choose", "make", "selfcheck", "approve", "schedule", "review")
STAGE_TITLES = {"check": "Check PeakCut", "choose": "Choose what to make", "make": "Make the video",
                "selfcheck": "Check each clip", "approve": "Approve the clips", "schedule": "Queue the posts",
                "review": "Review the results"}
STATES = ("running", "waiting", "paused", "done", "stopped", "failed")
FINISHED = ("done", "stopped", "failed")
ACTIVE = ("running", "waiting", "paused")
POLICY_DEFAULTS = {"enabled": False, "min_score": 80, "allow_campaigns": [], "daily_cap": 2}
MAX_VIDEOS = 3          # one run can work through up to this many videos, one after the other
MAX_TRIES = 3           # a stage that fails for a short time is tried again up to this many times in all
RETRY_DELAY = 10.0      # seconds to wait before the next try
MAX_SAVED_RUNS = 50     # older finished runs are removed so the run list stays small

_wake = threading.Event()
_active_lock = threading.Lock()
_active: set = set()
_worker_started = False


# ---------------------------------------------------------------- small helpers
def _flag(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _key(run_id: str, stage: str, tool: str, extra: str = "") -> str:
    """A stable name for one tool call, so the same step never does its work twice. Kept under the 80-char limit."""
    raw = f"{run_id}:{stage}:{tool}:{extra}"
    if len(raw) > 78:
        raw = raw[:58] + ":" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return raw


# ---------------------------------------------------------------- policy: saved by the owner, one row per social account
def _policy_from_row(row, account: str) -> dict:
    m = row._mapping
    return {"account": account, "enabled": bool(m["enabled"]), "min_score": int(m["min_score"]),
            "allow_campaigns": [x for x in str(m["allow_campaigns"] or "").split(",") if x],
            "daily_cap": int(m["daily_cap"]), "version": int(m["version"] or 1),
            "updated_at": m["updated_at"], "saved": True}


def _default_policy(account: str) -> dict:
    return {"account": account, **{k: (list(v) if isinstance(v, list) else v) for k, v in POLICY_DEFAULTS.items()},
            "version": 0, "updated_at": None, "saved": False}


def get_policy(account: str, user: str = None) -> dict:
    user = user or ctx.uid()
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.agent_policies).where(
            db.agent_policies.c.user_id == user, db.agent_policies.c.account == str(account or ""))).first()
    return _policy_from_row(row, account) if row else _default_policy(str(account or ""))


def list_policies(user: str = None) -> list:
    """One row per connected social account: the saved policy, or the safe default (off, ask first)."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = {r._mapping["account"]: r for r in c.execute(
            sa.select(db.agent_policies).where(db.agent_policies.c.user_id == user)).all()}
    out = []
    for a in accounts.list_accounts():
        p = _policy_from_row(rows[a["id"]], a["id"]) if a["id"] in rows else _default_policy(a["id"])
        p.update({"name": a["name"], "platform": a["platform"], "platform_label": a["label"]})
        out.append(p)
    return out


def _write_policy(c, user: str, account: str, vals: dict):
    have = c.execute(sa.select(db.agent_policies).where(
        db.agent_policies.c.user_id == user, db.agent_policies.c.account == account)).first()
    if have:
        c.execute(sa.update(db.agent_policies).where(
            db.agent_policies.c.user_id == user, db.agent_policies.c.account == account)
            .values(version=int(have._mapping["version"] or 1) + 1, **vals))
    else:
        c.execute(sa.insert(db.agent_policies).values(user_id=user, account=account, version=1, **vals))


def save_policy(account: str, patch: dict, user: str = None) -> dict:
    """Save the owner's policy for one social account, or for all connected accounts when asked.

    Unknown fields are ignored; numbers are checked. A run always asks the owner before it starts a video.
    """
    user = user or ctx.uid()
    account = str(account or "").strip()[:60]
    if not account or not accounts.get(account):
        raise ValueError("Connect that social account first. A policy belongs to one connected account.")
    old = get_policy(account, user)
    patch = patch or {}
    enabled = _flag(patch["enabled"]) if "enabled" in patch else old["enabled"]
    try:
        score = int(patch.get("min_score", old["min_score"]))
        cap = int(patch.get("daily_cap", old["daily_cap"]))
    except (TypeError, ValueError):
        raise ValueError("The score and the daily limit must be whole numbers.")
    if not 0 <= score <= 100:
        raise ValueError("The lowest score must be a whole number from 0 to 100.")
    if not 0 <= cap <= 50:
        raise ValueError("The daily limit must be a whole number from 0 to 50.")
    raw = patch.get("allow_campaigns", old["allow_campaigns"])
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").split(",")
    campaigns = list(dict.fromkeys(str(x).strip()[:80] for x in items if str(x).strip()))[:30]
    all_accounts = _flag(patch.get("all_accounts"))
    now = time.time()
    vals = {"enabled": enabled, "min_score": score, "ask_before_start": True,
            "allow_campaigns": ",".join(campaigns)[:600], "daily_cap": cap, "updated_at": now}
    with db.engine.begin() as c:
        _write_policy(c, user, account, vals)
        if all_accounts:
            for a in accounts.list_accounts():
                if a["id"] != account:
                    _write_policy(c, user, a["id"], vals)
    ctx.bump(user)
    out = get_policy(account, user)
    a = accounts.get(account) or {}
    out.update({"name": a.get("name", ""), "platform": a.get("platform", ""),
                "platform_label": accounts.PLATFORM_NAMES.get(a.get("platform"), "")})
    return out


# ---------------------------------------------------------------- runs and saved checkpoints
def _run_dict(row) -> dict:
    m = row._mapping if hasattr(row, "_mapping") else row
    try:
        target = json.loads(m["target"] or "{}")
    except (TypeError, ValueError):
        target = {}
    if not isinstance(target, dict):
        target = {}
    return {"id": m["id"], "user_id": m["user_id"], "goal": m["goal"], "account": m["account"],
            "state": m["state"], "stage": m["stage"], "stage_title": STAGE_TITLES.get(m["stage"], m["stage"]),
            "target": target, "job_id": m["job_id"], "reason": m["reason"],
            "stop_requested": bool(m["stop_requested"]), "created_at": m["created_at"],
            "updated_at": m["updated_at"], "ended_at": m["ended_at"]}


def get_run(run_id: str, user: str = None) -> dict:
    user = user or ctx.uid()
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.agent_runs).where(
            db.agent_runs.c.id == run_id, db.agent_runs.c.user_id == user)).first()
    if not row:
        return None
    run = _run_dict(row)
    run["gate"] = ("start" if run["stage"] == "make" else "approvals") if run["state"] == "waiting" else None
    run["steps"] = _steps(run_id, user)
    return run


def _run_any(run_id: str) -> dict:
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.agent_runs).where(db.agent_runs.c.id == run_id)).first()
    return _run_dict(row) if row else None


def _video_no(run: dict) -> int:
    """Which video in the batch this run is working on now. Starts at 1."""
    try:
        return max(1, int((run.get("target") or {}).get("video_no") or 1))
    except (TypeError, ValueError):
        return 1


def _steps(run_id: str, user: str) -> list:
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.agent_steps).where(
            db.agent_steps.c.run_id == run_id, db.agent_steps.c.user_id == user)
            .order_by(db.agent_steps.c.id)).all()
    out = []
    for r in rows:
        m = r._mapping
        try:
            res = json.loads(m["result"] or "null")
        except (TypeError, ValueError):
            res = None
        out.append({"stage": m["stage"], "stage_title": STAGE_TITLES.get(m["stage"], m["stage"]),
                    "attempt": m["attempt"], "state": m["state"], "video": int(m.get("video") or 1),
                    "tools": [t for t in str(m["tools"] or "").split(",") if t],
                    "approval_id": m["approval_id"], "note": m["note"], "result": res,
                    "started_at": m["started_at"], "ended_at": m["ended_at"]})
    return out


def _latest_step(run_id: str, stage: str, video: int = 1):
    with db.engine.connect() as c:
        row = c.execute(sa.select(db.agent_steps).where(
            db.agent_steps.c.run_id == run_id, db.agent_steps.c.stage == stage,
            db.agent_steps.c.video == int(video))
            .order_by(db.agent_steps.c.id.desc()).limit(1)).first()
    if not row:
        return None
    m = row._mapping
    try:
        res = json.loads(m["result"] or "null")
    except (TypeError, ValueError):
        res = None
    return {"id": m["id"], "stage": m["stage"], "attempt": m["attempt"], "state": m["state"],
            "tools": m["tools"], "note": m["note"], "result": res, "started_at": m["started_at"],
            "ended_at": m["ended_at"]}


def prune_runs(user: str = None, keep: int = MAX_SAVED_RUNS) -> int:
    """Keep only the newest runs for this owner. Older finished runs and their steps are removed."""
    user = user or ctx.uid()
    keep = max(1, int(keep))
    with db.engine.begin() as c:
        rows = c.execute(sa.select(db.agent_runs.c.id, db.agent_runs.c.created_at)
                         .where(db.agent_runs.c.user_id == user)
                         .order_by(db.agent_runs.c.created_at.desc())).all()
        old = [r[0] for r in rows[keep:]]
        if old:
            keep_active = c.execute(sa.select(db.agent_runs.c.id).where(
                db.agent_runs.c.id.in_(old), db.agent_runs.c.state.in_(ACTIVE))).all()
            old = [rid for rid in old if rid not in {r[0] for r in keep_active}]
        if old:
            c.execute(sa.delete(db.agent_steps).where(db.agent_steps.c.run_id.in_(old)))
            c.execute(sa.delete(db.agent_runs).where(db.agent_runs.c.id.in_(old)))
    if old:
        ctx.bump(user)
    return len(old)


def clear_finished(user: str = None) -> int:
    """Remove all finished runs for this owner. Active runs stay."""
    user = user or ctx.uid()
    with db.engine.begin() as c:
        rows = c.execute(sa.select(db.agent_runs.c.id).where(
            db.agent_runs.c.user_id == user,
            db.agent_runs.c.state.in_(("done", "stopped", "failed")))).all()
        ids = [r[0] for r in rows]
        if ids:
            c.execute(sa.delete(db.agent_steps).where(db.agent_steps.c.run_id.in_(ids)))
            c.execute(sa.delete(db.agent_runs).where(db.agent_runs.c.id.in_(ids)))
    if ids:
        ctx.bump(user)
    return len(ids)


def _count_steps(run_id: str, stage: str, video: int = 1) -> int:
    with db.engine.connect() as c:
        return len(c.execute(sa.select(db.agent_steps.c.id).where(
            db.agent_steps.c.run_id == run_id, db.agent_steps.c.stage == stage,
            db.agent_steps.c.video == int(video))).all())


def _save_run(run_id: str, **vals):
    vals["updated_at"] = time.time()
    with db.engine.begin() as c:
        c.execute(sa.update(db.agent_runs).where(db.agent_runs.c.id == run_id).values(**vals))


def _write_step(run: dict, stage: str, state: str, result, tools: list, note: str = ""):
    now = time.time()
    video = _video_no(run)
    vals = {"run_id": run["id"], "user_id": run["user_id"], "stage": stage, "video": video,
            "attempt": _count_steps(run["id"], stage, video) + 1, "state": state,
            "tools": ",".join(dict.fromkeys(tools))[:200], "note": (note or "")[:400],
            "result": json.dumps(result, default=str)[:20000] if result is not None else None,
            "started_at": now, "ended_at": now}
    with db.engine.begin() as c:
        c.execute(sa.insert(db.agent_steps).values(**vals))
    ctx.bump(run["user_id"])
    opslog.write("run_step", run=run["id"], user=run["user_id"], stage=stage, video=video, state=state,
                 attempt=vals["attempt"])


def _notice(run: dict, ref: str, title: str, body: str):
    """One bell note per run and event, so a repeated check never rings the bell twice."""
    notices.add(run["user_id"], "agent", title, body[:400], "/app/agents", ref=f"agentrun:{run['id']}:{ref}")


def list_runs(user: str = None, limit: int = 30) -> list:
    """This owner's runs, newest first, each with its saved steps."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.agent_runs).where(db.agent_runs.c.user_id == user)
                         .order_by(db.agent_runs.c.created_at.desc())
                         .limit(max(1, min(int(limit or 30), 100)))).all()
    names = {a["id"]: a for a in accounts.list_accounts()}
    out = []
    for r in rows:
        run = _run_dict(r)
        run["account_name"] = (names.get(run["account"]) or {}).get("name", run["account"])
        run["platform_label"] = (names.get(run["account"]) or {}).get("label", "")
        run["gate"] = ("start" if run["stage"] == "make" else "approvals") if run["state"] == "waiting" else None
        run["steps"] = _steps(run["id"], user)
        out.append(run)
    return out


def create_run(account: str, url: str = "", job_id: str = "", campaign_key: str = "", creator_id: str = "",
               goal: str = "", urls: list = None, job_ids: list = None, user: str = None) -> dict:
    """The owner starts one run. Nothing moves until advance() runs (the server's loop thread wakes at once).

    One run can work through up to MAX_VIDEOS videos, one after the other. The owner approves the start
    of each video. Give links or video ids, not both.
    """
    user = user or ctx.uid()
    acc = accounts.get(str(account or ""))
    if not acc:
        raise ValueError("Pick a connected social account first. A run posts only to the account you pick.")
    links = []
    for u in [url] + list(urls or []):
        u = str(u or "").strip()[:500]
        if not u:
            continue
        if not media.site_allowed(u):
            raise ValueError("That is not a YouTube, Twitch or Kick link. Paste a full video link.")
        if u not in links:
            links.append(u)
    jids = []
    for j in [job_id] + list(job_ids or []):
        j = str(j or "").strip()[:60]
        if not j:
            continue
        if not jobs.get(j):
            raise LookupError(j)
        if j not in jids:
            jids.append(j)
    if links and jids:
        raise ValueError("Give video links or video ids, not both.")
    if len(links) + len(jids) > MAX_VIDEOS:
        raise ValueError(f"A run can work on up to {MAX_VIDEOS} videos. Remove some and try again.")
    entries = [{"url": u, "job_id": "", "campaign_key": str(campaign_key or "")[:80],
                "creator_id": str(creator_id or "")[:60]} for u in links]
    entries += [{"url": "", "job_id": j, "campaign_key": str(campaign_key or "")[:80],
                 "creator_id": str(creator_id or "")[:60]} for j in jids]
    with db.engine.connect() as c:
        active = c.execute(sa.select(db.agent_runs.c.id).where(
            db.agent_runs.c.user_id == user, db.agent_runs.c.state.in_(ACTIVE))).first()
    if active:
        raise ValueError("Another agent run is already going. Stop it first, or wait for it to finish.")
    now, rid = time.time(), secrets.token_hex(8)
    first = entries[0] if entries else {"url": "", "job_id": "", "campaign_key": str(campaign_key or "")[:80],
                                         "creator_id": str(creator_id or "")[:60]}
    target = {**first, "start_approved": False, "video_no": 1, "batch": entries[1:] if entries else []}
    with db.engine.begin() as c:
        c.execute(sa.insert(db.agent_runs).values(
            id=rid, user_id=user, goal=str(goal or "")[:300], account=acc["id"], state="running",
            stage="check", target=json.dumps(target), job_id=first["job_id"], reason="",
            stop_requested=False, created_at=now, updated_at=now))
    ctx.bump(user)
    opslog.write("run_created", run=rid, user=user, account=acc["id"], stage="check")
    wake()
    return get_run(rid, user)


def stop_run(run_id: str, user: str = None) -> dict:
    """The owner's stop button. A waiting or paused run stops at once; a running one stops between stages."""
    user = user or ctx.uid()
    run = get_run(run_id, user)
    if not run:
        raise LookupError(run_id)
    if run["state"] in FINISHED:
        raise ValueError("That run is already finished.")
    _save_run(run_id, stop_requested=True)
    if run["state"] in ("waiting", "paused"):
        _finish(run, "stopped", "Stopped by you.")
    wake()
    return get_run(run_id, user)


def _park_paused(run: dict):
    """Save a run as paused and remember where it was, so resume puts it back in the same place."""
    target = dict(run.get("target") or {})
    was = run.get("state") if run.get("state") != "paused" else target.get("paused_from", "running")
    if was not in ("running", "waiting"):
        was = "running"
    target["paused_from"] = was
    if was == "waiting":
        target["paused_reason"] = run.get("reason") or ""
    else:
        target.pop("paused_reason", None)
    target.pop("pause_requested", None)
    _save_run(run["id"], target=json.dumps(target), state="paused", reason="Paused by you.")
    ctx.bump(run["user_id"])
    opslog.write("run_paused", run=run["id"], user=run["user_id"], stage=run.get("stage"), from_state=was)


def pause_run(run_id: str, user: str = None) -> dict:
    """Pause a run. A waiting run pauses at once; a running one pauses after its current step."""
    user = user or ctx.uid()
    run = get_run(run_id, user)
    if not run:
        raise LookupError(run_id)
    if run["state"] in FINISHED:
        raise ValueError("That run is already finished.")
    if run["state"] == "paused":
        return run
    if run.get("stop_requested"):
        raise ValueError("That run is already stopping.")
    with _active_lock:
        moving = run_id in _active
    if not moving:
        _park_paused(run)
        return get_run(run_id, user)
    target = dict(run["target"] or {})
    target["pause_requested"] = True
    _save_run(run_id, target=json.dumps(target), reason="Pausing after the current step.")
    ctx.bump(user)
    opslog.write("run_pause_requested", run=run_id, user=user, stage=run.get("stage"))
    return get_run(run_id, user)


def resume_run(run_id: str, user: str = None) -> dict:
    """Continue a paused run from the place where it stopped."""
    user = user or ctx.uid()
    run = get_run(run_id, user)
    if not run:
        raise LookupError(run_id)
    if run["state"] != "paused":
        raise ValueError("That run is not paused.")
    target = dict(run["target"] or {})
    prev = target.pop("paused_from", "running")
    if prev not in ("running", "waiting"):
        prev = "running"
    reason = target.pop("paused_reason", "") if prev == "waiting" else ""
    target.pop("pause_requested", None)
    _save_run(run_id, target=json.dumps(target), state=prev, reason=reason or "")
    ctx.bump(user)
    opslog.write("run_resumed", run=run_id, user=user, stage=run.get("stage"), state=prev)
    wake()
    return get_run(run_id, user)


def approve_start(run_id: str, user: str = None) -> dict:
    """The owner approves the start of a run that is waiting at the start gate."""
    user = user or ctx.uid()
    run = get_run(run_id, user)
    if not run:
        raise LookupError(run_id)
    if run["state"] != "waiting" or run["stage"] != "make":
        raise ValueError("That run is not waiting for you to approve a start.")
    target = dict(run["target"])
    target["start_approved"] = True
    target["start_approved_by"] = "you"
    _save_run(run_id, target=json.dumps(target), state="running", reason="")
    ctx.bump(user)
    opslog.write("run_start_approved", run=run_id, user=user, stage=run.get("stage"))
    wake()
    return get_run(run_id, user)


def _finish(run: dict, state: str, reason: str):
    now = time.time()
    _save_run(run["id"], state=state, reason=(reason or "")[:400], ended_at=now)
    ctx.bump(run["user_id"])
    opslog.write("run_finished", run=run["id"], user=run["user_id"], state=state, stage=run.get("stage"),
                 reason=(reason or "")[:300])
    try:
        prune_runs(run["user_id"])
    except Exception:  # noqa: BLE001 - tidying old runs must never break a run that just finished
        traceback.print_exc()
    if state == "failed":
        _notice(run, "failed", "Agent run stopped", reason or "The run could not finish.")
    elif state == "stopped":
        _notice(run, "stopped", "Agent run stopped", reason or "Stopped by you.")
    elif state == "done":
        _notice(run, "done", "Agent run finished", reason or "Done.")


# ---------------------------------------------------------------- stage results and errors
class _Wait(Exception):
    """Something outside the loop is still busy (a video in the queue): come back on the next pass."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _Waiting(Exception):
    """The owner must decide something before the run can go on."""

    def __init__(self, reason: str, result=None, tools=None):
        super().__init__(reason)
        self.reason = reason
        self.result = result
        self.tools = tools or []


class _Fail(Exception):
    """The run must stop with a plain reason. It never swaps the target or account on its own.

    A failure is not tried again unless it is marked retry=True (a temporary problem).
    """

    def __init__(self, reason: str, result=None, tools=None, retry: bool = False):
        super().__init__(reason)
        self.reason = reason
        self.result = result
        self.tools = tools or []
        self.retry = retry


def _detail(e: Exception) -> str:
    """The raw error text for the step record. It is not shown as the plain reason."""
    return (str(e)[:200] or e.__class__.__name__)


def _call(user: str, name: str, args: dict, key: str) -> dict:
    """One tool call through the agent door. A refusal becomes a plain stop reason."""
    try:
        out = agenttools.call_builtin(user, name, args, key=key)
    except agenttools.Refused as e:
        raise _Fail(str(e))
    return out


def _tool_list(res: dict) -> list:
    return [str(res.get("tool") or "")] if isinstance(res, dict) and res.get("tool") else []


# ---------------------------------------------------------------- the stages
def _stage_check(run: dict, user: str) -> tuple:
    t, rid, tools = run["target"], run["id"], []
    st = _call(user, "system_status", {}, _key(rid, "check", "system_status"))
    tools += _tool_list(st)
    args = {k: v for k, v in {"creator_id": t.get("creator_id", ""), "campaign_key": t.get("campaign_key", ""),
                              "job_id": run["job_id"] or t.get("job_id", ""), "url": t.get("url", "")}.items() if v}
    plan = _call(user, "production_plan", args, _key(rid, "check", "production_plan",
                                                      run["job_id"] or t.get("job_id") or t.get("url") or "plan"))
    tools += _tool_list(plan)
    p = plan.get("result") or {}
    if not p.get("can_start"):
        blockers = p.get("blockers") or ["PeakCut says this run cannot start now."]
        raise _Fail("Cannot start: " + " ".join(str(b) for b in blockers), result={"plan": p, "status": st.get("result")},
                    retry=False)
    return {"plan": p, "status": st.get("result"), "can_start": True}, tools


def _stage_choose(run: dict, user: str) -> tuple:
    t = dict(run["target"])
    rid, tools, notes = run["id"], [], []
    target = {"url": t.get("url", ""), "job_id": t.get("job_id", ""), "campaign_key": t.get("campaign_key", ""),
              "creator_id": t.get("creator_id", ""), "start_approved": bool(t.get("start_approved")),
              "start_approved_by": t.get("start_approved_by", ""), "batch": list(t.get("batch") or []),
              "video_no": int(t.get("video_no") or 1), "why": "", "other_options": []}
    if target["job_id"] or target["url"]:
        if target["job_id"]:
            job = jobs.get(target["job_id"])
            if not job:
                raise _Fail("The video for this run was not found.", retry=False)
            if not target["campaign_key"] and job.get("campaign"):
                target["campaign_key"] = job["campaign"]
            if not target["creator_id"] and job.get("creator"):
                target["creator_id"] = job["creator"]
            target["why"] = "You picked this video."
        else:
            target["why"] = "You gave this link."
        if target["url"] and not target["campaign_key"]:
            try:
                res = _call(user, "campaigns_strategy", {"top": 3}, _key(rid, "choose", "campaigns_strategy"))
                tools += _tool_list(res)
                picks = ((res.get("result") or {}).get("picks") or [])
                for item in picks:
                    if not isinstance(item, dict):
                        continue
                    key = item.get("key") or item.get("campaign_key") or (item.get("campaign") or {}).get("key") or ""
                    if key:
                        target["campaign_key"] = str(key)[:80]
                        target["other_options"] = [str((x.get("key") or x.get("campaign_key") or "")) for x in picks[1:4]
                                                   if isinstance(x, dict)]
                        target["why"] += " The campaign pick comes from campaigns_strategy."
                        break
            except _Fail as e:
                notes.append("The campaign shortlist was not available: " + str(e))
        return {**target, "notes": notes}, tools
    # nothing given: take the top ready clip from PeakCut's own shortlist, if there is one
    res = _call(user, "clips_strategy", {"top": 3}, _key(rid, "choose", "clips_strategy"))
    tools += _tool_list(res)
    ready = (res.get("result") or {}).get("ready") or []
    if not ready:
        raise _Fail("Nothing to make: give a video link, or have a video with a ready clip.", retry=False)
    pick = ready[0]
    job_id = str(pick.get("job_id") or "")
    job = jobs.get(job_id) if job_id else None
    if not job:
        raise _Fail("The shortlist named a video that is not in PeakCut any more.", retry=False)
    target.update({"job_id": job_id, "campaign_key": job.get("campaign") or "", "creator_id": job.get("creator") or "",
                   "why": f"Top ready clip from clips_strategy: {pick.get('title') or pick.get('clip_id')}",
                   "other_options": [f"{x.get('job_id')}/{x.get('clip_id')}" for x in ready[1:4] if isinstance(x, dict)]})
    return {**target, "notes": notes}, tools


def _stage_make(run: dict, user: str) -> tuple:
    t = dict(run["target"])
    rid, tools = run["id"], []
    job_id = run["job_id"] or t.get("job_id", "")
    if job_id:
        res = _call(user, "job_get", {"job_id": job_id}, _key(rid, "make", "job_get", job_id))
        tools += _tool_list(res)
        job = res.get("result") or {}
        status = job.get("status")
        if status in ("queued", "running"):
            raise _Wait("Waiting for the video to finish.")
        if status != "done":
            raise _Fail("The video stopped before it finished. Open the video to read why.")
        return {"job_id": job_id, "started": False, "status": status, "title": job.get("title") or ""}, tools
    url = t.get("url", "")
    if not url:
        raise _Fail("No video link or video was chosen.", retry=False)
    args = {"url": url}
    if t.get("creator_id"):
        args["creator_id"] = t["creator_id"]
    if t.get("campaign_key"):
        args["campaign_key"] = t["campaign_key"]
    res = _call(user, "production_start", args, _key(rid, "make", "production_start", url))
    tools += _tool_list(res)
    job = res.get("result") or {}
    new_id = str(job.get("id") or "")
    if not new_id:
        raise _Fail("PeakCut did not start a video for that link. It will try again.", result={"start": job}, retry=True)
    t["job_id"] = new_id
    cur = _run_any(rid) or {}
    if (cur.get("target") or {}).get("pause_requested"):
        t["pause_requested"] = True
    with db.engine.begin() as c:
        c.execute(sa.update(db.agent_runs).where(db.agent_runs.c.id == rid)
                  .values(job_id=new_id, target=json.dumps(t), updated_at=time.time()))
    return {"job_id": new_id, "started": True, "status": job.get("status") or "queued",
            "title": job.get("title") or ""}, tools


def _stage_selfcheck(run: dict, user: str) -> tuple:
    """Check every made clip with PeakCut's own checks and the campaign's rules. No AI watches it again."""
    job_id, tools = run["job_id"], []
    job = jobs.get(job_id)
    if not job:
        raise _Fail("The video for this run was not found.", retry=False)
    status = job.get("status")
    if status in ("queued", "running"):
        raise _Wait("Waiting for the video to finish.")
    if status != "done":
        raise _Fail("The video stopped before its clips were ready. Open the video to read why.")
    checked_now = []
    changed = False
    for clip in job.get("clips") or []:
        if not isinstance(clip, dict):
            continue
        if clip.get("status") != "done" or isinstance(clip.get("checks"), list):
            continue
        cid = str(clip.get("id") or "")
        # A missing or unreadable file must never stop the run. It is written down as not checked, and the
        # review below turns "not checked" into "needs a look", never a pass, so it cannot be auto-approved.
        try:
            duration = max(0.0, float(clip.get("end") or 0) - float(clip.get("start") or 0))
            start = float(clip.get("start") or 0)
            name = str(clip.get("file") or "")
            if not name:
                checked_now.append({"clip_id": cid, "checked_now": False,
                                    "note": "Its clip file is missing, so its sound and picture were not checked."})
                continue
            path = Path(jobs.job_dir(job_id)) / "clips" / name
            exists = path.exists()
        except Exception as e:  # noqa: BLE001 - one bad path or time must not crash the whole run
            checked_now.append({"clip_id": cid, "checked_now": False,
                                "note": "Its clip file could not be found, so its sound and picture were not checked.",
                                "detail": _detail(e)})
            continue
        if not exists:
            checked_now.append({"clip_id": cid, "checked_now": False,
                                "note": "Its clip file is missing, so its sound and picture were not checked."})
            continue
        if duration <= 0:
            checked_now.append({"clip_id": cid, "checked_now": False,
                                "note": "Its clip has no length, so its sound and picture were not checked."})
            continue
        try:
            m = clipcheck.measure(path, duration, clip.get("src") or None, start)
            found = clipcheck.judge(m, duration)
        except Exception as e:  # noqa: BLE001 - a clip file ffmpeg cannot read must never crash the run
            checked_now.append({"clip_id": cid, "checked_now": False,
                                "note": "Its clip file could not be read, so its sound and picture were not checked.",
                                "detail": _detail(e)})
            continue
        clip["checks"] = found
        checked_now.append({"clip_id": cid, "checked_now": True,
                            "problems": [x["text"] for x in found]})
        changed = True
    if changed:
        try:
            jobs.save(job)
        except Exception as e:  # noqa: BLE001 - a busy disk must not hide the review; the clip stays unchecked
            checked_now.append({"clip_id": "", "checked_now": False,
                                "note": "The check results could not be saved, so those clips stay unchecked.",
                                "detail": _detail(e)})
    res = _call(user, "production_review", {"job_id": job_id}, _key(run["id"], "selfcheck", "production_review", job_id))
    tools += _tool_list(res)
    review = res.get("result") or {}
    rows = review.get("clips") or []
    clips = [{"clip_id": c.get("clip_id"), "title": c.get("title") or "", "decision": c.get("decision"),
              "can_post": bool(c.get("can_post")), "score": c.get("score"),
              "reasons": (c.get("reasons") or [])[:4], "fix": c.get("fix") or ""} for c in rows]
    passed = [c for c in clips if c["decision"] == "pass" and c["can_post"]]
    needs = [c for c in clips if c["decision"] == "needs a look"]
    failed = [c for c in clips if c["decision"] not in ("pass", "needs a look")]
    if not clips:
        raise _Fail("The video finished but has no clips to check.", retry=False)
    return {"job_id": job_id, "clips": clips, "passed": passed, "needs_look": needs, "failed": failed,
            "checked_now": checked_now, "rules": review.get("rules"), "counts": review.get("counts")}, tools


def _policy_block(pol: dict, row: dict, campaign: str, used_today: int, job_id: str, clip_id: str,
                  user: str, owner_started: bool = False) -> str:
    """Why the saved policy does not auto-approve this clip, in plain words. Empty means it may."""
    if not pol["enabled"]:
        return "Auto-approve is off for this account."
    if not owner_started:
        return "You have not approved the start of this run, so the policy cannot auto-approve it."
    if pol["allow_campaigns"] and campaign not in pol["allow_campaigns"]:
        return "This campaign is not in the auto-approve list for this account."
    try:
        score = float(row.get("score"))
    except (TypeError, ValueError):
        return "The clip has no readiness score yet."
    if score < int(pol["min_score"]):
        return f"Its readiness score is {score:g}, below the auto-approve minimum of {pol['min_score']}."
    if used_today >= int(pol["daily_cap"]):
        return "The daily auto-approve limit for this account is reached."
    with db.engine.connect() as c:
        rej = c.execute(sa.select(db.approvals.c.id).where(
            db.approvals.c.user_id == user, db.approvals.c.job_id == str(job_id),
            db.approvals.c.clip_id == str(clip_id), db.approvals.c.state == "rejected").limit(1)).first()
    if rej:
        return "You rejected this clip before, so it waits for you."
    return ""


def _stage_approve(run: dict, user: str) -> tuple:
    prev = (_latest_step(run["id"], "selfcheck", _video_no(run)) or {}).get("result") or {}
    passed = prev.get("passed") or []
    account, job_id, rid = run["account"], run["job_id"], run["id"]
    pol = get_policy(account, user)
    job = jobs.get(job_id) or {}
    campaign = str(job.get("campaign") or run["target"].get("campaign_key") or "")
    # Auto-approve is allowed only for a run the owner actually started. A start the policy allowed by itself
    # (start_approved_by "policy") never counts, so the policy cannot approve clips behind the owner's back.
    owner_started = bool(run["target"].get("start_approved")) and run["target"].get("start_approved_by") == "you"
    used = approvals.auto_today(user, account)
    approved, waiting, skipped, tools = [], [], list(prev.get("needs_look") or []) + list(prev.get("failed") or []), []
    for row in passed:
        cid, title = str(row["clip_id"]), row.get("title") or ""
        why_not = _policy_block(pol, row, campaign, used, job_id, cid, user, owner_started=owner_started)
        if not why_not:
            try:
                ap = approvals.auto_approve(job_id, cid, accounts=account, user=user, note=(
                    f"Auto-approved by your policy: score {row.get('score')} is at least {pol['min_score']}; "
                    "the clip's self-check passed."))
            except (ValueError, LookupError) as e:
                skipped.append({"clip_id": cid, "title": title, "decision": "needs a look", "reasons": [str(e)]})
                continue
            if not ap.get("already"):
                used += 1
            approved.append({"clip_id": cid, "title": title, "approval_id": ap["id"], "how": "auto",
                             "state": "approved"})
            continue
        # the policy did not cover it: ask the owner with the normal approval request
        try:
            res = _call(user, "approvals_request", {
                "job_id": job_id, "clip_id": cid, "accounts": account,
                "note": "PeakCut in-app agent: self-check passed. Waiting for your decision."},
                _key(rid, "approve", "approvals_request", f"{cid}:{account}"))
            tools += _tool_list(res)
            a = res.get("result") or {}
            if a.get("can_publish"):
                approved.append({"clip_id": cid, "title": title, "approval_id": a.get("id", ""), "how": "owner",
                                 "state": "approved"})
            else:
                waiting.append({"clip_id": cid, "title": title, "approval_id": a.get("id", ""),
                                "why_waiting": why_not})
        except _Fail as e:
            skipped.append({"clip_id": cid, "title": title, "decision": "needs a look", "reasons": [str(e)]})
    return {"approved": approved, "waiting": waiting, "skipped": skipped, "policy": {
        "enabled": pol["enabled"], "min_score": pol["min_score"], "daily_cap": pol["daily_cap"],
        "used_today": used, "version": pol["version"]}}, tools


def _stage_schedule(run: dict, user: str) -> tuple:
    prev = (_latest_step(run["id"], "approve", _video_no(run)) or {}).get("result") or {}
    clips = list(prev.get("approved") or []) + list(prev.get("waiting") or [])
    job_id, account, rid = run["job_id"], run["account"], run["id"]
    queued, waiting, skipped, errors, tools = [], [], list(prev.get("skipped") or []), [], []
    for c in clips:
        cid = c.get("clip_id")
        ok, why = approvals.can_publish(job_id, cid, user=user, account=account)
        st = approvals.state(job_id, cid, user=user, account=account) or {}
        if ok:
            try:
                # the approval id is part of the key, so a second pass never queues the same post twice
                res = _call(user, "posts_schedule", {"job_id": job_id, "clip_id": cid, "accounts": account},
                            _key(rid, "schedule", "posts_schedule", f"{cid}:{st.get('id') or ''}:{account}"))
                tools += _tool_list(res)
                made = (res.get("result") or {}).get("queued") or []
                queued.append({"clip_id": cid, "approval_id": st.get("id"), "posts": [p.get("id") for p in made]})
            except _Fail as e:
                if "Nothing was queued" in str(e):
                    queued.append({"clip_id": cid, "approval_id": st.get("id"), "posts": [],
                                   "note": "already queued or posted"})
                else:
                    errors.append({"clip_id": cid, "error": str(e)})
        elif st.get("state") == "waiting":
            waiting.append({"clip_id": cid, "approval_id": st.get("id"), "why_waiting": why})
        else:
            skipped.append({"clip_id": cid, "decision": st.get("state") or "skipped",
                            "reasons": [why or "The approval is no longer valid."]})
    result = {"queued": queued, "waiting": waiting, "skipped": skipped, "errors": errors}
    if waiting:
        raise _Waiting(f"Waiting for you to answer {len(waiting)} approval request(s).", result=result, tools=tools)
    return result, tools


def _stage_review(run: dict, user: str) -> tuple:
    res = _call(user, "analytics_summary", {"days": 7}, _key(run["id"], "review", "analytics_summary"))
    tools = _tool_list(res)
    a = res.get("result") or {}
    return {"window_days": a.get("window_days", 7), "posts": a.get("posts"), "views": a.get("views")}, tools


_STAGE_FUNCS = {"check": _stage_check, "choose": _stage_choose, "make": _stage_make, "selfcheck": _stage_selfcheck,
                "approve": _stage_approve, "schedule": _stage_schedule, "review": _stage_review}


# ---------------------------------------------------------------- moving a run forward
def _next_video(run: dict) -> bool:
    """Move the same run to the next video in its batch. The next video also waits for the owner's start."""
    target = dict(run["target"] or {})
    batch = list(target.get("batch") or [])
    if not batch or run["stop_requested"]:
        return False
    nxt, rest = batch[0], batch[1:]
    video_no = _video_no(run) + 1
    target.update({"url": nxt.get("url", ""), "job_id": nxt.get("job_id", ""),
                   "campaign_key": nxt.get("campaign_key", ""), "creator_id": nxt.get("creator_id", ""),
                   "start_approved": False, "start_approved_by": "", "batch": rest, "video_no": video_no,
                   "why": "", "other_options": []})
    target.pop("retry_at", None)
    _save_run(run["id"], target=json.dumps(target), job_id=nxt.get("job_id", ""), stage="check", state="running",
              reason=f"Starting video {video_no} of {video_no + len(rest)}.")
    ctx.bump(run["user_id"])
    return True


def _next_stage(run: dict):
    cur = _run_any(run["id"])
    if cur and (cur["state"] == "paused" or cur["target"].get("pause_requested")):
        return
    stage = run["stage"]
    idx = STAGES.index(stage)
    if idx + 1 >= len(STAGES):
        if _next_video(run):
            return
        last = (_latest_step(run["id"], "schedule", _video_no(run)) or {}).get("result") or {}
        n = len(last.get("queued") or [])
        reason = f"Done. {n} post(s) queued." if n else "Done. No post was queued; read the steps for why."
        _finish(run, "done", reason)
        return
    _save_run(run["id"], stage=STAGES[idx + 1], reason="")
    ctx.bump(run["user_id"])


def _resumable(run: dict) -> bool:
    """Can a waiting run go on by itself? A waiting approval answered by the owner, or an approved start."""
    if run["stop_requested"]:
        return True
    if run["stage"] == "make":
        return bool(run["target"].get("start_approved"))
    last = _latest_step(run["id"], run["stage"], _video_no(run))
    if not last or last["state"] != "awaiting_human":
        return True
    if run["stage"] == "schedule":
        res = last.get("result") or {}
        ids = [w.get("approval_id") for w in (res.get("waiting") or []) if w.get("approval_id")]
        if not ids:
            return True
        for aid in ids:
            a = approvals.by_id(aid, run["user_id"])
            if a and a["state"] == "waiting":
                continue        # still waiting for the owner
            return True         # an approval was answered or withdrawn: look again
        return False
    return True


def _retry_or_fail(run: dict, stage: str, result, tools, reason: str, can_retry: bool = False, detail: str = ""):
    """Write the failed step. Only a temporary failure is tried again, up to MAX_TRIES in all.

    reason is the plain words shown to the owner. The raw error goes into the step result as detail.
    """
    if detail and result is None:
        result = {"detail": detail}
    _write_step(run, stage, "failed", result, tools, reason)
    cur = _run_any(run["id"]) or run
    if cur["target"].get("pause_requested") and not cur["stop_requested"]:
        _park_paused(cur)
        return
    tries = _count_steps(run["id"], stage, _video_no(run))
    target = dict(run["target"] or {})
    if can_retry and tries < MAX_TRIES and not run["stop_requested"]:
        target["retry_at"] = time.time() + max(0.0, float(RETRY_DELAY))
        _save_run(run["id"], target=json.dumps(target), state="running",
                  reason=f"Trying again soon (try {tries + 1} of {MAX_TRIES}). {reason[:240]}")
        ctx.bump(run["user_id"])
        return
    if "retry_at" in target:
        target.pop("retry_at", None)
        _save_run(run["id"], target=json.dumps(target))
    _finish(run, "failed", reason)


def _advance(run_id: str):
    run = _run_any(run_id)
    if not run:
        return
    if run["state"] in FINISHED:
        return
    if run["state"] == "paused":
        return
    if run["stop_requested"]:
        _finish(run, "stopped", "Stopped by you.")
        return
    if run["target"].get("pause_requested"):
        _park_paused(run)
        return
    if run["state"] == "waiting":
        if not _resumable(run):
            return
        _save_run(run_id, state="running", reason="")
        run = _run_any(run_id)
    try:
        agenttools.builtin_token(run["user_id"])
    except agenttools.Refused as e:
        _finish(run, "failed", str(e))
        return
    for _ in range(len(STAGES) + 3):
        run = _run_any(run_id)
        if not run or run["state"] in FINISHED:
            return
        if run["state"] == "paused":
            return
        if run["stop_requested"]:
            _finish(run, "stopped", "Stopped by you.")
            return
        if run["target"].get("pause_requested"):
            _park_paused(run)
            return
        retry_at = float(run["target"].get("retry_at") or 0)
        if retry_at:
            if time.time() < retry_at:
                return                      # wait for the short pause before the next try
            target = dict(run["target"])
            target.pop("retry_at", None)
            _save_run(run_id, target=json.dumps(target))
            run = _run_any(run_id) or run
        stage = run["stage"]
        if stage not in STAGES:
            _finish(run, "failed", "The run reached an unknown stage, so it stopped.")
            return
        last = _latest_step(run_id, stage, _video_no(run))
        if last and last["state"] == "completed":
            _next_stage(run)
            continue
        # the start gate: the owner always approves the start of each video. No policy skips this gate.
        if stage == "make" and not run["target"].get("start_approved"):
            _save_run(run_id, state="waiting", reason="Waiting for you to approve the start.")
            _notice(run, "waiting-start", "Agent run waits for you",
                    f"{run['goal'] or 'A run'} is ready to start. Open Agents to approve the start.")
            return
        try:
            result, tools = _STAGE_FUNCS[stage](run, run["user_id"])
        except _Wait as w:
            _save_run(run_id, state="running", reason=w.reason)
            return
        except _Waiting as w:
            _write_step(run, stage, "awaiting_human", w.result, w.tools, w.reason)
            cur = _run_any(run_id) or run
            if cur["target"].get("pause_requested") and not cur["stop_requested"]:
                cur = {**cur, "state": "waiting", "reason": w.reason[:400]}
                _park_paused(cur)
                return
            _save_run(run_id, state="waiting", reason=w.reason[:400])
            _notice(run, f"waiting-{stage}-{_count_steps(run_id, stage, _video_no(run))}", "Agent run waits for you", w.reason)
            return
        except _Fail as f:
            _retry_or_fail(run, stage, f.result, f.tools, f.reason, can_retry=f.retry)
            return
        except Exception as e:  # noqa: BLE001 - a run must stop with a message, never crash the server
            traceback.print_exc()
            reason = "Something went wrong in the agent run. Open the run's steps for details."
            _retry_or_fail(run, stage, None, [], reason, can_retry=True, detail=_detail(e))
            return
        _write_step(run, stage, "completed", result, tools)
        if stage == "choose" and isinstance(result, dict):
            target = {k: result.get(k, "") for k in (
                "url", "job_id", "campaign_key", "creator_id", "start_approved", "start_approved_by",
                "why", "other_options", "notes", "batch", "video_no")}
            cur = _run_any(run_id) or run
            if (cur.get("target") or {}).get("pause_requested"):
                target["pause_requested"] = True
            _save_run(run_id, target=json.dumps(target), job_id=str(target.get("job_id") or run["job_id"] or ""))
        cur = _run_any(run_id) or run
        if cur["stop_requested"]:
            _finish(cur, "stopped", "Stopped by you.")
            return
        if cur["state"] == "paused":
            return
        if cur["target"].get("pause_requested"):
            _park_paused(cur)
            return
        _next_stage(run)


def advance(run_id: str, user: str = None) -> dict:
    """Move one run forward until it finishes, waits for the owner, or waits for a video. Safe to call twice."""
    run = _run_any(run_id)
    if not run or (user and run["user_id"] != user):
        return {"ok": False, "reason": "No such run."}
    owner = run["user_id"]
    with _active_lock:
        if run_id in _active:
            return {"ok": False, "reason": "That run is already moving."}
        _active.add(run_id)
    try:
        with ctx.as_user(owner):
            _advance(run_id)
    finally:
        with _active_lock:
            _active.discard(run_id)
    return get_run(run_id, owner) or {"ok": False}


# ---------------------------------------------------------------- the background loop
def wake():
    _wake.set()


def _work_once():
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.agent_runs.c.id, db.agent_runs.c.user_id).where(
            db.agent_runs.c.state.in_(("running", "waiting")))).all()
    for rid, uid in rows:
        try:
            with ctx.as_user(uid):
                run = _run_any(rid)
                if not run:
                    continue
                if (run["state"] == "waiting" and not run["stop_requested"]
                        and not run["target"].get("pause_requested") and not _resumable(run)):
                    continue
                advance(rid)
        except Exception:  # noqa: BLE001 - one bad run must not stop the others
            traceback.print_exc()


def _loop():
    while True:
        _wake.wait(3.0)
        _wake.clear()
        try:
            _work_once()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def start():
    """Start the background loop that moves runs while the server is on. Called once at startup."""
    global _worker_started
    if _worker_started:
        return
    _worker_started = True
    threading.Thread(target=_loop, daemon=True, name="agent-loop").start()
