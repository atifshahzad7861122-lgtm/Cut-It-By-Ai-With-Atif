# Phase 3 Report: Autonomous Source Discovery

Date: 2026-12-17. Branch: `feat/phase1-correctness` (no commit was made). Built on Phase 2 after the owner's
Campaign Intelligence V2 report and browser check. All work is uncommitted.

## Goal

Phase 3 finds candidate source videos and channels for saved campaigns, so the owner does not have to look for
links by hand. It reads only what PeakCut already has: public campaign briefs, the owner's existing videos, and
the owner's saved streamers. It never opens a link, downloads media, starts a job, joins a campaign, or publishes
anything.

Every candidate keeps three things apart: where it came from, whether it is already known, and whether reuse
rights are confirmed. Rights are never confirmed automatically.

## What was added

### 1. Source discovery module

New `studio/source_discovery.py` with `discover(campaign_key="", limit=20, campaigns_limit=5)`:

- **Candidate links from public briefs.** It reads the saved public brief (or a matching My campaigns brief) and
  extracts web links in their own order. Only YouTube, Twitch and Kick links are candidates. Other hosts, local
  addresses and links with a user name or password go to `ignored` with a plain reason and are never fetched.
- **Link types:**
  - YouTube video (`watch?v=`, `youtu.be`, `shorts`, `live`, `embed`) and channels (`@handle`, `channel`, `c`, `user`);
  - Twitch clips, videos and channels (a `twitch.tv/<channel>/clip/<slug>` link is folded into its `clips.twitch.tv`
    address);
  - Kick videos and channels.
  Each link is reduced to one canonical address, so `youtu.be/...` and `watch?v=...` count as the same source.
- **Candidate search in the owner's library.** Existing videos made for the campaign are listed as candidates.
  Saved streamers that use the campaign add their saved channel links. Streamers on other campaigns are left out.
- **Rights guard.** Every candidate has `rights: {state: "needs_confirmation", confirmed: false, can_use: false}`
  and a plain reason:
  - a brief link says a link is not permission to reuse it;
  - an existing video says PeakCut has not checked who owns it;
  - a saved streamer channel says to confirm the campaign allows clips from it.
  No function in this phase confirms rights or starts a clip. The owner confirms reuse rights outside PeakCut
  before using a source.
- **Duplicate check.** A source already in the owner's videos is marked `duplicate.is_duplicate` with the existing
  video's id, title and status, and the advice says to reuse that video instead of adding the link again. A link
  also linked by another saved campaign lists those campaign titles. Duplicate links inside one brief are merged.
- **Answer shape:** `campaigns`, `candidates`, `ignored`, `summary` (`campaigns_checked`, `candidates`, `new`,
  `duplicates`, `needs_rights_confirmation`, `ignored_links`), `problem` and `limits`. Candidate fields include
  `key`, `canonical_url`, `platform`, `kind`, `label`, `campaign_key`, `campaign_title`, `origin` (`brief`, `job`
  or `creator`), short `source_text`, `rights`, `duplicate`, `recommendation` and `unknowns`.
  New candidates are sorted before duplicates. `limit` is clamped to 1–50 and `campaigns_limit` to 1–20.
- **No campaign key:** it checks the best saved scored campaigns (up to 5 by default, highest score first). Demo
  campaigns are never used. A campaign key can be a saved record key, a My campaigns key, or a campaign id.
- **No links:** a campaign with no links returns no candidates and a zero summary. An unknown key raises
  `LookupError`.

### 2. Agent door, Hermes bridge and owner view

- Agent tool `sources_discover` (`read`, changes nothing): arguments `campaign_key` (optional) and `limit`.
- Hermes bridge (`hermes/peakcut_mcp.py`): new `peakcut_sources_discover`. Total Hermes tools: **30**.
- Owner route `GET /api/sources/discover` with `campaign_key`, `limit` and `campaigns_limit`. An unknown campaign
  returns 404 with a plain sentence; a bad value returns 400 or 422; a failure returns 503.
- Agents > Campaigns tab now has a **Source discovery** card. It lists up to 5 candidates with campaign, platform,
  kind, rights reminder and a duplicate note. It shows a plain error when the route fails and an empty message when
  there are no links. It loads in parallel with the Campaign intelligence card.

## Phase 2 review and fixes made before Phase 3

- **Browser check of Agents > Campaigns Campaign intelligence card** (throwaway server with fake feed and temp data):
  - normal state showed two scored picks with warnings and recent changes;
  - empty state showed the plain "No scored campaigns yet" message;
  - source-error state showed the wrong empty message at first; fixed to show the plain `problem` text in red,
    and an API-route error is shown in the same place instead of the empty message.
- **Listing age** was shown as a decimal ("468.6 days listed"). `_age_days` now returns whole days, and the page
  uses "1 day" / "N days" correctly.
- **Simplified parallel loading:** the Campaigns tab now loads overview, public list, intelligence, source
  discovery and My campaigns in one `Promise.all`, with one simple fallback for each, instead of a sequential
  await and nested try/catch.
- Phase 2 tests gained checks for whole-day age, a dead source in a strategy plan, and the error text on the page.

## Files changed for Phase 3

| File | Change |
|---|---|
| `studio/source_discovery.py` | New: link extraction and classification, rights guard, duplicate check, campaign lookup, `discover()` |
| `studio/agenttools.py` | New read tool `sources_discover` |
| `studio/server.py` | Owner route `GET /api/sources/discover` |
| `hermes/peakcut_mcp.py` | New `peakcut_sources_discover` tool |
| `hermes/README.md` | Tool row added |
| `web/index.html` | Source discovery card; parallel Campaigns tab loading |
| `tests/test_source_discovery.py` | 44 checks: links, guard, duplicates, library, routes, tool and page |
| `tests/run.py` | New suite registered |
| `tests/test_campaign_intel.py` | Three extra checks from the Phase 2 review |
| `docs/implementation/*.md` | Status, architecture, limitations, Phase 2 addendum, this report |

## Verification

### Targeted tests (all passed)

- `tests/test_source_discovery.py` — "All source discovery checks passed." (44 checks, no network)
- `tests/test_campaign_intel.py` — "All campaign intelligence checks passed." (83 checks)
- `tests/test_agent_tools.py` — "All agent checks passed."
- `tests/test_dashboard.py` — "All Agent Control Center checks passed."
- `tests/test_agentloop.py` — "All in-app agent loop checks passed."
- `tests/test_production.py` — "All production checks passed."
- `py_compile` on the changed Python files: passed.
- `node --check` on the main script block of `web/index.html`: exit 0.

### Hermes bridge

- `hermes mcp test peakcut` connected and reported **30 tools discovered**, including
  `peakcut_sources_discover`.
- No production data, accounts or tokens were changed.

### Full gate

Command: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`

- Result: **90 suites, 2165 checks passed, 101 unittest cases (0 failures, 0 errors, 0 skipped), exit 0 — "All tests passed."**
- Compare with the Phase 2 gate: 2118 checks and 89 suites before; **+47 checks** (3 from the Phase 2 review and
  44 from the source discovery suite) and **+1 suite**. Same 101 unittest cases.
- `test_yt_limits.py` and all other suites stayed green.

## Browser check and review

Checked Agents > Campaigns in the local browser against a throwaway server with temporary data and a fake
campaign feed:

- **Normal:** five candidates showed campaign, platform, kind, rights reminder and the "check rights" pill, with
  no error.
- **Empty:** a saved campaign with a brief and no links showed "No source links found in saved campaign briefs or
  streamers yet." and no error.
- **Error:** a failed `/api/sources/discover` request showed the plain error in red and hid the empty message.
- **Review:** no behavior bug was found. `classify` now uses one host helper (`_on`) and one YouTube video helper
  (`_yt_video`) instead of repeated host checks and `_info` calls. `discover` classifies each saved video once and
  reuses the result for the duplicate map and campaign sources, drops the unused `source` field from internal
  campaign rows, and uses one small `add(candidate)` helper for de-duplication. All 44 checks in
  `tests/test_source_discovery.py` and `py_compile` still pass.

## Not checked / limits

- **Browser check used temporary data and a fake feed.** The error state was simulated by making the source route
  fail in the browser; no live campaign page was fetched and no production data was touched.
- **No external source search.** Discovery does not search YouTube, Twitch, Kick or the web for new videos. It
  only lists links already present in saved campaign briefs, existing videos and saved streamer channels.
- **Links are not opened.** Title, length, live state and whether a video still exists are unknown until the owner
  adds it in PeakCut.
- **Rights are not legal advice and are never automatic.** Every candidate needs owner confirmation; PeakCut does
  not check ownership, licences, music rights or platform reuse terms. Nothing starts or downloads automatically.
- **Reference files are not read.** Content Rewards' joined-only reference files and rules are still not readable;
  only the public brief text is searched for links.
- **Duplicate key is the canonical URL.** The same video uploaded at two addresses is not detected.
- **No saved candidate history.** Discovery is computed when asked from saved records, videos and streamers; it
  does not keep a separate candidate log or notify on new links.
- Phase 4 (Branding and Production Intelligence) was approved and is recorded in `PHASE_4_REPORT.md`.
