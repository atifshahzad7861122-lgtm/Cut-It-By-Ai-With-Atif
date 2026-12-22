# Hermes inside PeakCut's folder

Hermes Agent (MIT, `NousResearch/hermes-agent`) is a separate assistant program that can run tools. It is
installed here, in PeakCut's own folder, but in its **own** Python environment. PeakCut's environment and
`requirements.txt` are not changed by it.

| Item | Where |
|---|---|
| Hermes program | `hermes/.venv` (Python 3.14) |
| Hermes settings and its own secrets | `hermes/home/` (not in git: see `hermes/.gitignore`) |
| Bridge that gives Hermes PeakCut's tools | `hermes/peakcut_mcp.py` |
| Start command | `hermes.exe` inside `hermes/.venv/Scripts` |

## What the connection does

`hermes/peakcut_mcp.py` is a small MCP server. Hermes starts it and gets these tools:

| Tool | What it does | Permission |
|---|---|---|
| `peakcut_status` | Health and queue: disk full, ffmpeg missing, AI key working, posts waiting | read |
| `peakcut_jobs` | Every video PeakCut has, with its state and clip counts | read |
| `peakcut_job` | One video in full, with its clips | read |
| `peakcut_campaigns` | The campaigns read from Content Rewards' public page | read |
| `peakcut_campaigns_evaluate` | Each campaign scored 0–100 for pay, entry, work and certainty, with its source, proof and last-checked date | read |
| `peakcut_campaigns_strategy` | The best campaigns to work on now, why, what to do next, warnings about budget and competition, what is unknown, and optional filters (platform, lowest score, work limit, no application, source) | read |
| `peakcut_campaigns_changes` | What changed in the saved campaign records since the last check | read |
| `peakcut_sources_discover` | Candidate source videos and channels for saved campaigns, with reuse-rights reminders and duplicate checks | read |
| `peakcut_videos_evaluate` | What each video and clip is, how ready it is and how sure PeakCut is | read |
| `peakcut_clips_strategy` | Clips to post now, clips that need a look, and clips that failed | read |
| `peakcut_production_plan` | What a video would become, where its rules came from, and what stops a start | read |
| `peakcut_production_review` | Pass, needs a look or fail for each clip, with the reason and what to do | read |
| `peakcut_production_start` | Start a video for a streamer and a campaign | jobs:write |
| `peakcut_branding_profile` | Saved branding profiles, text ideas for names, handles, bios, look and hashtags, and a checklist | read |
| `peakcut_branding_check` | Compare a video's clips with the saved branding profile for style, brand hashtags and caption colours | read |
| `peakcut_approvals_request` | Ask the owner to approve a clip as it is now | jobs:write |
| `peakcut_approvals` | The approval requests, with whether each clip still matches | read |
| `peakcut_approval_check` | May this clip be posted now (for an account, if given), and if not, why not | read |
| `peakcut_posts_schedule` | Put an approved clip in the post queue (refused without the owner's approval) | jobs:write |
| `peakcut_posts_queue` | The posts: waiting ones, posted ones, errors, links and reported views | read |
| `peakcut_analytics` | What went out, reported views by platform, best posts, and the four money numbers | read |
| `peakcut_live_streams` | Streamers who are live now on Twitch | read |
| `peakcut_earnings` | Estimated, confirmed, paid and received, kept apart | read |
| `peakcut_publish_intel` | Account and queue health, blocked waiting posts, and best local posting times from reported views | read |
| `peakcut_learning` | What past posts show by platform, streamer, campaign and posting time, with sample sizes and enough-data flags | read |
| `peakcut_revenue` | Estimated, confirmed and paid money per campaign, with warnings and evidence references | read |
| `peakcut_operations` | Waiting runs and approvals, blocked queued posts, failed posts, revenue alerts and a plain daily report | read |
| `peakcut_operations_plan` | Safe next campaign steps per connected account from saved campaigns and source candidates, with policy state and owner gates | read |
| `peakcut_start_clip` | Give PeakCut a YouTube, Twitch or Kick link to clip | jobs:write |
| `peakcut_cancel_job` | Stop a video that is still being worked on | jobs:write |
| `peakcut_retry_job` | Start a video again after it stopped or failed | jobs:write |
| `peakcut_runs` | PeakCut's in-app agent runs, newest first, with state, stage and waiting gate | read |
| `peakcut_run` | One in-app agent run in full, with every saved step and its reason | read |
| `peakcut_run_start` | Start an in-app agent run for a connected account (each video still waits for the owner's start approval) | runs:write |
| `peakcut_run_pause` | Pause an in-app agent run; a running run pauses after its current step | runs:write |
| `peakcut_run_resume` | Continue a paused in-app agent run from its saved place | runs:write |
| `peakcut_run_stop` | Stop an in-app agent run (waiting or paused at once, running between stages) | runs:write |
| `peakcut_accounts` | Connected owner accounts with platform, connection status, campaign eligibility and blocker | read |
| `peakcut_campaign_rules` | Complete saved campaign rules, version and hash, with each field's status, source and open required problems | read |
| `peakcut_supervisor_preflight` | Hermes preflight: runtime, publish mode, accounts, approvals, runs, queue and campaign freshness | read |
| `peakcut_supervisor_decisions` | Saved Hermes planner decisions, newest first, with evidence, rule version and actor | read |
| `peakcut_supervisor_record_decision` | Save one machine-readable Hermes decision as an audit record (it approves nothing) | supervisor:write |

Each tool is one call to PeakCut's own agent door (`POST /api/agent/v1/call` on `http://127.0.0.1:8765`).
That door, not this file, decides what is possible:

- An **agent token** is the whole identity. It belongs to one account and carries its own permissions
  (`read`, `jobs:write`, `runs:write` and/or `supervisor:write`). A token without `runs:write` cannot start, pause,
  resume or stop an in-app run. A token without `supervisor:write` cannot save a planner decision.
- PeakCut **writes down every call**: which tool, which arguments, how long it took, what came back. The
  owner can read that list at `GET /api/agents/runs`.
- A call may carry an **idempotency key**. The same key twice does the work once, so a retried request never
  makes a second video.
- Nothing here can approve its own request, approve a run start, change a policy, delete a video, change
  settings or read a saved sign-in. It can put an approved clip in the post queue, and the queue asks for the
  owner's approval again before it uploads. Approve-start, approvals and policy changes stay on the owner's
  dashboard.

## Make a token first

In PeakCut's folder:

```bat
python tools\agent_token.py new "Hermes" read jobs:write runs:write supervisor:write
```

An older token with only `read jobs:write` keeps working for its old tools, but its run-control calls are refused
until the owner makes a token with `runs:write`. Existing tokens are never changed automatically.

It prints the token **once**. Put it in `hermes/home/.env` (that file is not in git):

```
PEAKCUT_AGENT_TOKEN=pk_...
```

`python tools\agent_token.py list` shows the tokens you have, and `python tools\agent_token.py off <id>` turns
one off for good; its record of calls stays. Never put a token in a file that goes into git.

## How to start Hermes on Windows

Double-click or run `hermes\start_hermes.cmd`. It sets `HERMES_HOME` to `hermes\home`, so Hermes keeps all its
settings and secrets inside PeakCut's folder, and then starts Hermes with whatever you add after it (for
example `hermes\start_hermes.cmd mcp test peakcut`).

If you prefer to do it by hand (write your own PeakCut folder where it says `C:\peakcut`):

```bat
set HERMES_HOME=C:\peakcut\hermes\home
"C:\peakcut\hermes\.venv\Scripts\hermes.exe"
```

The first time, run `hermes setup` (or `hermes model`) and choose an AI provider. Hermes needs its own model
key or subscription; PeakCut's AI key is not used or copied.

## Model provider already set up here (Google Gemini)

This install talks to Google Gemini. The key lives in `hermes/home/.env` (not in git):

```
GEMINI_API_KEY=...
```

The model is set in `hermes/home/config.yaml`:

```yaml
model:
  default: gemini-3.5-flash-lite
  provider: gemini
```

To change the model, run `hermes config set model.default <model-id>`. `gemini-2.5-flash` no longer works with
new Google keys: Google answers `404 ... no longer available to new users`.

The free tier of Gemini has a limit on input tokens per minute. A long Hermes prompt can use it up, and the
answer is `429 RESOURCE_EXHAUSTED`. Wait a minute and ask again, or use a paid key.

Quick test of the model alone:

```bat
hermes\start_hermes.cmd -z "Reply with exactly: SETUP OK"
```

## Check the connection

1. Start PeakCut: `python -m studio.server` (or the normal way you start it).
2. Put the token in `hermes/home/.env` as above.
3. Run, in a second window with `HERMES_HOME` set as above:

```bat
hermes mcp test peakcut
```

It should list the tools in the table above. Inside a chat, `/reload-mcp` picks up changes.

The bridge and the door can be checked without a model at all (this needs the token in the environment):

```bat
set PEAKCUT_AGENT_TOKEN=pk_...
hermes\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'hermes'); import peakcut_mcp as b; print(b.peakcut_status())"
```

`hermes/home/` is not in git (it holds Hermes's secrets), so on a new copy add the connection by hand to
`hermes/home/config.yaml`:

```yaml
mcp_servers:
  peakcut:
    command: "C:\\peakcut\\hermes\\.venv\\Scripts\\python.exe"
    args:
      - "C:\\peakcut\\hermes\\peakcut_mcp.py"
    enabled: true
    timeout: 120
    env:
      PEAKCUT_URL: "http://127.0.0.1:8765"
```

`PEAKCUT_AGENT_TOKEN` comes from `hermes/home/.env`, which Hermes loads into its own environment; the bridge
inherits it.

## Supervisor role and daily cycle

See `docs/implementation/HERMES_SUPERVISOR.md` for the gap report, tool inventory, cron setup and runbook. The
self-contained daily prompt is `hermes/supervisor_prompt.md`. Hermes Gateway is not running on this machine, so
no cron job fires yet; start or install the gateway first and test one manual chat cycle.

## Limits and safety

- **No token, no tools.** PeakCut refuses every call without a working token, whatever server it is.
- **PeakCut must be running** before Hermes uses the tools. If it is not, the tools say so in plain words.
- The token decides everything. A token with only `read` cannot start, stop or retry a video. A token without
  `runs:write` cannot start, pause, resume or stop an in-app run. A token without `supervisor:write` cannot save a
  planner decision. No token can approve a start or a clip.
- **Hermes pins `mcp==1.26.0`.** Do not install a newer `mcp` in `hermes/.venv`: Hermes reads
  `CallToolResult.isError`, and `mcp` 2.x renamed it, so every tool call fails with an `AttributeError`.
  `hermes/peakcut_mcp.py` imports `FastMCP` on 1.x and falls back to `MCPServer` on 2.x.
- To give Hermes fewer tools, remove names under `tools: exclude:` for the `peakcut` server in
  `hermes/home/config.yaml`.
- Hermes is not part of PeakCut's tests and does not join PeakCut's release. It is a local helper only.
