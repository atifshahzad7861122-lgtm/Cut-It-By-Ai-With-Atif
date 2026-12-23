"""A small bridge: it gives Hermes PeakCut's tools, through PeakCut's own agent door.

Hermes starts this file and speaks to it over standard input and output (MCP over stdio). Each tool below makes
one call to POST /api/agent/v1/call on a PeakCut running on this computer, with an agent token. That means:

* PeakCut decides what this agent may do: the token carries `read`, `jobs:write` and/or `runs:write`.
* PeakCut writes every call down, so the owner can always see what the agent asked for and what it got.
* The bridge holds no sign-in, cannot read saved account tokens and cannot delete anything. It can put an
  approved clip in the post queue, and the queue asks for the owner's approval again before it uploads. It can
  start, pause, resume and stop in-app runs with `runs:write`, but it cannot approve a start, approve a clip or
  change a policy: those stay on the owner's dashboard.

The token comes from PEAKCUT_AGENT_TOKEN, or from the file named by PEAKCUT_AGENT_TOKEN_FILE (that is how
Hermes is set up here: Hermes does not pass its own .env to the programs it starts). Make one with
`python tools/agent_token.py new "Hermes" read jobs:write runs:write`. Without a token PeakCut refuses every
call, and each tool says so in plain words. PEAKCUT_URL changes PeakCut's address (the usual one is
http://127.0.0.1:8765).
"""
import json
import os
import urllib.error
import urllib.request

try:  # mcp 1.x, the version Hermes pins (FastMCP)
    from mcp.server.fastmcp import FastMCP
except ImportError:  # mcp 2.x renamed it
    from mcp.server.mcpserver import MCPServer as FastMCP

BASE = (os.environ.get("PEAKCUT_URL") or "http://127.0.0.1:8765").rstrip("/")
TIMEOUT = float(os.environ.get("PEAKCUT_TIMEOUT") or 60)


def _token() -> str:
    """The agent token: from the environment, or from the file its settings point at. Read on each call, so a
    new token works without restarting anything."""
    direct = (os.environ.get("PEAKCUT_AGENT_TOKEN") or "").strip()
    if direct:
        return direct
    path = (os.environ.get("PEAKCUT_AGENT_TOKEN_FILE") or "").strip()
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""
    return ""

mcp = FastMCP("peakcut")


def _call(tool: str, args: dict | None = None, key: str = ""):
    """One call through PeakCut's agent door. PeakCut's own refusal carries its words, so Hermes can tell the
    owner why instead of guessing."""
    token = _token()
    if not token:
        raise RuntimeError("No agent token is set. Make one with: python tools/agent_token.py new \"Hermes\" read "
                           "jobs:write runs:write  then put it in the file PEAKCUT_AGENT_TOKEN_FILE names, or in "
                           "PEAKCUT_AGENT_TOKEN.")
    body: dict = {"tool": tool, "args": args or {}}
    if key:
        body["idempotency_key"] = key
    req = urllib.request.Request(BASE + "/api/agent/v1/call", data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Agent-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            answer = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail")
        except Exception:  # noqa: BLE001 - the body may not be JSON at all
            detail = None
        raise RuntimeError(f"PeakCut answered {e.code}: {detail or e.reason}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"PeakCut is not answering at {BASE} ({e.reason}). Is it running?") from None
    return answer.get("result")


@mcp.tool()
def peakcut_status() -> dict:
    """Is PeakCut healthy: whether the disk is full, whether ffmpeg is missing, whether the AI key works, what
    the queue is doing and how many posts are waiting. Use this first."""
    return _call("system_status")


@mcp.tool()
def peakcut_jobs() -> list:
    """Every video PeakCut has been given, newest first, with its state and how many clips each has."""
    return _call("jobs_list")


@mcp.tool()
def peakcut_job(job_id: str) -> dict:
    """One video in full: its clips, the words for each clip, and any error it hit."""
    return _call("job_get", {"job_id": job_id})


@mcp.tool()
def peakcut_start_clip(url: str, style: str = "", details: str = "", idempotency_key: str = "") -> dict:
    """Give PeakCut a video link (YouTube, Twitch or Kick) to make clips from. Optional: a style name and
    free-text details for the AI. PeakCut needs a working AI key. Pass idempotency_key when you may retry: the
    same key then starts one video, not two."""
    args = {"url": url}
    if style:
        args["style"] = style
    if details:
        args["details"] = details
    return _call("job_start", args, idempotency_key)


@mcp.tool()
def peakcut_cancel_job(job_id: str, idempotency_key: str = "") -> dict:
    """Stop a video that is still being worked on. Finished clips are kept."""
    return _call("job_cancel", {"job_id": job_id}, idempotency_key)


@mcp.tool()
def peakcut_retry_job(job_id: str, idempotency_key: str = "") -> dict:
    """Start a video again after it stopped or failed."""
    return _call("job_retry", {"job_id": job_id}, idempotency_key)


@mcp.tool()
def peakcut_runs(limit: int = 20) -> dict:
    """PeakCut's in-app agent runs, newest first, with their state, stage, account and whether they wait for the
    owner. Needs a token with read."""
    return _call("runs_list", {"limit": limit})


@mcp.tool()
def peakcut_run(run_id: str) -> dict:
    """One in-app agent run in full, with every saved step and its reason. Needs a token with read."""
    return _call("run_get", {"run_id": run_id})


@mcp.tool()
def peakcut_run_start(account: str, url: str = "", job_id: str = "", campaign_key: str = "",
                      creator_id: str = "", goal: str = "", more: str = "", idempotency_key: str = "") -> dict:
    """Start one in-app agent run for a connected social account. Give a video link, a video id already in
    PeakCut, a goal, or a campaign. `more` takes extra videos, one link or video id per line (up to 2 more).
    Every video waits for the owner's start approval, and clips go out only after the owner's approval or saved
    policy allows them. Needs a token with runs:write. Pass idempotency_key when you may retry."""
    args: dict = {"account": account}
    for name, value in (("url", url), ("job_id", job_id), ("campaign_key", campaign_key),
                        ("creator_id", creator_id), ("goal", goal), ("more", more)):
        if value:
            args[name] = value
    return _call("run_start", args, idempotency_key)


@mcp.tool()
def peakcut_run_pause(run_id: str, idempotency_key: str = "") -> dict:
    """Pause an in-app agent run. A waiting run pauses at once; a running one pauses after its current step.
    Resume it later from the same saved place. Needs a token with runs:write."""
    return _call("run_pause", {"run_id": run_id}, idempotency_key)


@mcp.tool()
def peakcut_run_resume(run_id: str, idempotency_key: str = "") -> dict:
    """Continue a paused in-app agent run from the place where it stopped. Needs a token with runs:write."""
    return _call("run_resume", {"run_id": run_id}, idempotency_key)


@mcp.tool()
def peakcut_run_stop(run_id: str, idempotency_key: str = "") -> dict:
    """Stop an in-app agent run. A waiting or paused run stops at once; a running one stops between stages.
    Clips already made and posts already queued stay where they are. Needs a token with runs:write."""
    return _call("run_stop", {"run_id": run_id}, idempotency_key)


@mcp.tool()
def peakcut_campaigns() -> dict:
    """The clipping campaigns PeakCut reads from Content Rewards' public page, with where they came from."""
    return _call("campaigns_list")


@mcp.tool()
def peakcut_campaigns_evaluate(limit: int = 10, campaign_id: str = "", deep: bool = False) -> dict:
    """Score campaigns from 0 to 100 for pay, whether you can enter, how much work they need and how sure the
    numbers are. Each record says its source, whether that source proved it, and when it was last checked.
    deep=true opens each campaign's own page for its rules and reference files (slow, up to 8 pages)."""
    args: dict = {"limit": limit}
    if campaign_id:
        args["campaign_id"] = campaign_id
    if deep:
        args["deep"] = "true"
    return _call("campaigns_evaluate", args)


@mcp.tool()
def peakcut_campaigns_strategy(top: int = 5, deep: bool = False, platform: str = "", min_score: str = "",
                               max_effort: str = "", no_application: bool = False, source: str = "") -> dict:
    """A short plan: the best campaigns to work on now, why each one, what to do next, warnings about budget
    and competition, and what is still unknown. Optional filters: platform, min_score (0 to 100), max_effort
    (low, medium, high), no_application, source. It joins nothing and publishes nothing."""
    args: dict = {"top": top}
    if deep:
        args["deep"] = "true"
    for name, value in (("platform", platform), ("min_score", min_score), ("max_effort", max_effort),
                        ("source", source)):
        if value not in ("", None):
            args[name] = value
    if no_application:
        args["no_application"] = True
    return _call("campaigns_strategy", args)


@mcp.tool()
def peakcut_campaigns_changes(limit: int = 20) -> dict:
    """What changed in the saved campaign records: score, pay, budget, platform, rules-read or verification
    changes since the last check. Needs a token with read."""
    return _call("campaigns_changes", {"limit": limit})


@mcp.tool()
def peakcut_sources_discover(campaign_key: str = "", limit: int = 20) -> dict:
    """Candidate source videos and channels for saved campaigns, found in public briefs, existing videos and
    saved streamers. Each says what reuse rights you must confirm and whether it is already in your videos.
    It opens nothing, starts nothing and publishes nothing. Needs a token with read."""
    args: dict = {"limit": limit}
    if campaign_key:
        args["campaign_key"] = campaign_key
    return _call("sources_discover", args)


@mcp.tool()
def peakcut_videos_evaluate(job_id: str = "", limit: int = 10) -> dict:
    """What each video and each of its clips is: source, streamer and campaign, the speech found, why each clip
    was chosen, what its sound and picture checks found, how ready it is and how sure PeakCut is. Nothing is made
    or sent to an AI."""
    args: dict = {"limit": limit}
    if job_id:
        args["job_id"] = job_id
    return _call("videos_evaluate", args)


@mcp.tool()
def peakcut_clips_strategy(top: int = 5, job_id: str = "") -> dict:
    """Which clips can be posted now, which need a look first, which failed and which are still being made.
    It posts, deletes and changes nothing."""
    args: dict = {"top": top}
    if job_id:
        args["job_id"] = job_id
    return _call("clips_strategy", args)


@mcp.tool()
def peakcut_production_plan(creator_id: str = "", campaign_key: str = "", job_id: str = "", url: str = "") -> dict:
    """What a video would become: how many clips, how long, which look and hashtags, where each rule came
    from, and what stops a start. It starts nothing."""
    args: dict = {}
    for name, value in (("creator_id", creator_id), ("campaign_key", campaign_key), ("job_id", job_id),
                        ("url", url)):
        if value:
            args[name] = value
    return _call("production_plan", args)


@mcp.tool()
def peakcut_production_review(job_id: str = "") -> dict:
    """For each clip of a video: pass, needs a look or fail, with the reasons and the one thing to do. It checks
    the campaign's length and hashtags. It posts nothing."""
    return _call("production_review", {"job_id": job_id} if job_id else {})


@mcp.tool()
def peakcut_production_start(url: str, creator_id: str = "", campaign_key: str = "", style: str = "",
                            idempotency_key: str = "") -> dict:
    """Start a video for a streamer and campaign, so its clips follow that campaign's rules. PeakCut needs a
    working AI key. Pass idempotency_key when you may retry: the same key then starts one video, not two."""
    args = {"url": url}
    for name, value in (("creator_id", creator_id), ("campaign_key", campaign_key), ("style", style)):
        if value:
            args[name] = value
    return _call("production_start", args, idempotency_key)


@mcp.tool()
def peakcut_branding_profile(scope: str = "default", key: str = "", campaign_key: str = "",
                             creator_id: str = "") -> dict:
    """Saved branding profiles, plain text ideas for names, handles, bios, look and hashtags, and a checklist.
    It creates no account, reserves no handle and changes nothing."""
    args: dict = {"scope": scope}
    for name, value in (("key", key), ("campaign_key", campaign_key), ("creator_id", creator_id)):
        if value:
            args[name] = value
    return _call("branding_profile", args)


@mcp.tool()
def peakcut_branding_check(job_id: str = "") -> dict:
    """Compare a video's clips with the saved branding profile for its campaign or streamer: style, brand
    hashtags and caption colours, with what to do about each difference. It changes nothing."""
    return _call("branding_check", {"job_id": job_id} if job_id else {})


@mcp.tool()
def peakcut_approvals_request(job_id: str, clip_id: str, accounts: str = "", note: str = "",
                              idempotency_key: str = "") -> dict:
    """Ask the owner to approve this clip as it is now. The request keeps a copy of the exact text and times;
    changing the clip later needs a new approval. Only the owner can answer."""
    args = {"job_id": job_id, "clip_id": clip_id}
    if accounts:
        args["accounts"] = accounts
    if note:
        args["note"] = note
    return _call("approvals_request", args, idempotency_key)


@mcp.tool()
def peakcut_approvals(state: str = "", limit: int = 50) -> dict:
    """The approval requests for this account, newest first, with whether each clip still matches what was
    approved."""
    args: dict = {"limit": limit}
    if state:
        args["state"] = state
    return _call("approvals_list", args)


@mcp.tool()
def peakcut_approval_check(job_id: str, clip_id: str, account: str = "") -> dict:
    """May this clip be posted now, and if not, why not. Publishing must ask this first. Give an account to ask
    about posting to that account."""
    args = {"job_id": job_id, "clip_id": clip_id}
    if account:
        args["account"] = account
    return _call("approvals_check", args)


@mcp.tool()
def peakcut_posts_schedule(job_id: str, clip_id: str, accounts: str, now: str = "", at: str = "",
                           idempotency_key: str = "") -> dict:
    """Put an approved clip in the post queue. It is refused unless the owner approved this clip as it is now, for
    every account named. Pass now="true" to post as soon as possible, or at="<unix time>" for a chosen time."""
    args = {"job_id": job_id, "clip_id": clip_id, "accounts": accounts}
    if now:
        args["now"] = now
    if at:
        args["at"] = at
    return _call("posts_schedule", args, idempotency_key)


@mcp.tool()
def peakcut_posts_queue(limit: int = 50) -> dict:
    """This account's posts: waiting ones by when they go out, the rest newest first, with their state, any
    error, link and the views the platform reported."""
    return _call("posts_queue", {"limit": limit})


@mcp.tool()
def peakcut_analytics(days: int = 14) -> dict:
    """How posting did: what went out, views the platforms reported, best posts, and the four money numbers
    kept apart. Nothing is guessed."""
    return _call("analytics_summary", {"days": days})


@mcp.tool()
def peakcut_live_streams(lang: str = "en", kind: str = "gaming") -> dict:
    """Streamers who are live right now on Twitch, which PeakCut can record and clip."""
    return _call("live_streams", {"lang": lang, "kind": kind})


@mcp.tool()
def peakcut_earnings() -> dict:
    """What has been earned so far, kept apart honestly: estimated, confirmed, paid and received."""
    return _call("earnings_summary")


@mcp.tool()
def peakcut_publish_intel(days: int = 90) -> dict:
    """Account and queue health, why each waiting post is blocked, and which local posting times averaged the
    most platform-reported views. It changes and sends nothing."""
    return _call("publish_intel", {"days": days})


@mcp.tool()
def peakcut_learning(days: int = 90) -> dict:
    """What past posts show by platform, streamer, campaign and local posting time, using only platform-reported
    views with sample sizes and enough-data flags. It changes nothing."""
    return _call("learning_summary", {"days": days})


@mcp.tool()
def peakcut_revenue() -> dict:
    """Revenue kept apart as estimated, confirmed and paid, with a row per campaign, warnings and the evidence
    behind confirmed and paid records."""
    return _call("revenue_summary")


@mcp.tool()
def peakcut_operations() -> dict:
    """What needs the owner now: waiting runs and approvals, blocked queued posts, failed posts, revenue alerts,
    learning state and a plain daily report. It changes nothing."""
    return _call("operations_status")


@mcp.tool()
def peakcut_operations_plan(account: str = "", limit: int = 5) -> dict:
    """Safe next campaign steps per connected account from saved campaigns and source candidates, with policy
    state and required owner gates. It starts and publishes nothing."""
    args: dict = {"limit": limit}
    if account:
        args["account"] = account
    return _call("operations_plan", args)


@mcp.tool()
def peakcut_autonomy_status() -> dict:
    """Bounded-autonomy settings, real account statuses and recent run summaries. Read only: Hermes cannot start "
    "or approve runs, change allowlists, rules, accounts or publishing policy."""
    return _call("autonomy_status", {})


@mcp.tool()
def peakcut_autonomy_runs(limit: int = 10) -> dict:
    """Bounded-autonomy runs with stage, state, outcome and blocker reason. Read only."""
    return _call("autonomy_runs", {"limit": limit})


@mcp.tool()
def peakcut_learning_history(limit: int = 20) -> dict:
    """Versioned learning history with evidence, sample size, old/new value and owner approval status. Read only; "
    "Hermes cannot apply or roll back learning or touch safety settings."""
    return _call("learning_history", {"limit": limit})


@mcp.tool()
def peakcut_autonomy_report() -> dict:
    """Today's safe daily report summary and sheet names. Unknown numbers stay blank; no secrets are exported. """
    return _call("autonomy_report", {})


@mcp.tool()
def peakcut_warmup_plan(account: str = "") -> dict:
    """Suggested calm warm-up posting limits per connected account from account age, posted history and owner "
    "caps. Read only; it automates no engagement and posts nothing."""
    return _call("warmup_plan", {"account": account} if account else {})


@mcp.tool()
def peakcut_readiness_check(account: str = "", campaign_key: str = "") -> dict:
    """Read-only checklist of branding profile completeness, OAuth health, scopes, posting limits and warnings. """
    return _call("readiness_check", {k: v for k, v in (("account", account), ("campaign_key", campaign_key)) if v})


@mcp.tool()
def peakcut_deployment_verify() -> dict:
    """Safe read-only deployment checklist: config, database, data folder, video tools, publish mode and saved "
    "account state. No secret value is shown."""
    return _call("deployment_verify", {})


@mcp.tool()
def peakcut_accounts() -> dict:
    """Connected owner accounts with platform, connection status, campaign eligibility and blocker. Read only; "
    "PeakCut creates no accounts."""
    return _call("accounts_list", {})


@mcp.tool()
def peakcut_campaign_rules(campaign_key: str) -> dict:
    """The complete saved campaign rules, version and hash, with each field's status, source and open required "
    "problems. Read only; unknown rules stay unknown and are never guessed."""
    return _call("campaign_rules_get", {"campaign_key": campaign_key})


@mcp.tool()
def peakcut_supervisor_preflight() -> dict:
    """Hermes preflight before a supervised run: runtime, publish mode, accounts, approvals, runs, queue and "
    "campaign freshness, with blockers and warnings. Read only; it changes nothing and cannot start or publish."""
    return _call("supervisor_preflight", {})


@mcp.tool()
def peakcut_supervisor_decisions(run_id: str = "", limit: int = 50) -> dict:
    """Saved Hermes planner decisions, newest first, with evidence, rule version, accounts, planned actions, "
    "blockers and actor. Read only."""
    return _call("supervisor_decisions", {"run_id": run_id, "limit": limit} if run_id else {"limit": limit})


@mcp.tool()
def peakcut_supervisor_record_decision(run_id: str = "", decision: str = "", campaign_id: str = "",
                                       rule_version: str = "", account_ids: list[str] | None = None,
                                       planned_actions: list[str] | None = None,
                                       evidence_refs: list[str] | None = None,
                                       confidence_or_reason: str = "",
                                       blockers: list[str] | None = None) -> dict:
    """Save one machine-readable Hermes decision (proceed, skip, needs_owner, pause or stop) with its evidence, "
    "rule version, accounts, planned actions and blockers. Audit only: it approves nothing, changes no policy or "
    "gate and does not run tools."""
    args = {"decision": decision}
    for name, value in (("run_id", run_id), ("campaign_id", campaign_id), ("rule_version", rule_version),
                        ("confidence_or_reason", confidence_or_reason)):
        if value:
            args[name] = value
    for name, value in (("account_ids", account_ids), ("planned_actions", planned_actions),
                        ("evidence_refs", evidence_refs), ("blockers", blockers)):
        if value:
            args[name] = list(value)
    return _call("supervisor_decision_record", args)


if __name__ == "__main__":
    mcp.run()
