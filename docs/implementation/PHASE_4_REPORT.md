# Phase 4 Report: Branding and Production Intelligence

Date: 2026-12-17. Branch: `feat/phase1-correctness` (no commit was made). Built on Phase 3 after the owner's
review and browser check. All work is uncommitted.

## Goal

Phase 4 gives each account, campaign or streamer a saved branding profile (identity text, voice notes, look,
brand hashtags), plain text ideas for that profile, and a consistency check that compares saved clips with the
profile. Production plans and reviews now know about the branding profile. No account is created or changed, no
handle is reserved, no image is made and nothing is published.

## What was added

### 1. Branding module

New `studio/branding.py`:

- **Profiles by scope.** Saved in `users/<user>/branding.json`. Scopes: `default` (whole account), `campaign`
  (campaign key), `creator` (streamer id) and `account` (connected social account id). A video uses the first
  saved profile in this order: campaign, streamer, account, default (`branding.effective`).
- **Fields:** display name, handle (stored with one `@`), bio, niche, audience, tone, link (http/https), caption
  colour (primary), highlight colour (accent), style id (existing templates), brand hashtags (up to 8, no `#`,
  no duplicates) and watermark text. Colours must be `#RRGGBB` and are stored in uppercase. Empty values clear
  fields. A save with no field is refused with a plain message.
- **Readiness:** a profile lists what is missing among display name, handle, bio, caption colour, highlight
  colour, style and brand hashtags. A profile is `ready` only when saved and none are missing.
- **Text ideas (`suggestions`):** plain names, handles, bios, style, colours, hashtags, three asset ideas
  (profile picture, banner, pinned clip) and a checklist. Ideas come from the saved profile and any saved
  campaign or streamer details given; they do not use AI and are labelled as suggestions, not facts. The
  response says PeakCut does not create accounts, reserve handles, make pictures or publish.
- **Consistency check (`check` / `issues_for_clip`):** compares each saved clip with the active profile:
  - style id (or template name): another style, or no recorded style;
  - brand hashtags: missing tags;
  - caption colour (`look.cap.color`) and highlight colour (`look.cap.hi`): another colour, or no recorded
    colours.
  Each difference has a plain reason and one thing to do. When no profile is saved for the video, the check is
  not active and says so.

### 2. Production intelligence uses branding

- `production.plan` now includes a `branding` block (`saved`, scope, label, display name, style, hashtags,
  ready, missing or a plain note when none is saved). When a profile is saved, the plan warns if the video
  would use another style than the profile asks for, and if profile hashtags are not in the campaign's saved
  hashtags.
- `production.review` now adds branding differences to each clip's problems (so a mismatch becomes
  "needs a look", never a pass for a changed look) and includes `branding` on each clip row and at the top.
  Campaign length and hashtag checks are unchanged. Without a saved profile, existing decisions are unchanged.

### 3. Owner routes, agent tools and Hermes bridge

- Owner routes:
  - `GET /api/branding?scope=&key=&campaign_key=&creator_id=` returns the profile, all saved profiles, ideas,
    style choices and limits.
  - `PUT /api/branding` saves or replaces one profile (email verification required when accounts are on).
  - `DELETE /api/branding?scope=&key=` clears one profile.
  - `GET /api/branding/check?job_id=` runs the consistency check (newest video when no id is given; returns a
    plain note when there are no videos yet).
  Unknown campaign, streamer or account returns 404; bad values return 400; busy failures return 503.
- Agent door read tools (no write): `branding_profile` and `branding_check`. No agent tool can save or clear
  branding.
- Hermes bridge: new `peakcut_branding_profile` and `peakcut_branding_check`. Total Hermes tools: **32**.
- `templates.choices()` returns the ready-made and own style ids and names for the profile picker.

### 4. Agents > Campaigns card

A new **Branding and production** card shows:

- scope picker (Default, each My campaign, each streamer, each connected account);
- the saved profile summary, completeness pill and missing items;
- text ideas with names, handles, bios, style, colour swatches, hashtags, asset ideas and checklist;
- a saved profiles list;
- an inline editor for display name, handle, bio, caption colour, highlight colour, style, brand hashtags and
  link, with Save and Clear buttons;
- the newest video branding check with per-clip issues and what to do.

The card loads with the Campaigns tab reads. A failed branding read shows a plain red error.

## Files changed for Phase 4

| File | Change |
|---|---|
| `studio/branding.py` | New: profiles, validation, ideas, effective profile, consistency checks |
| `studio/templates.py` | `choices()` for style pickers |
| `studio/production.py` | Branding block and warnings in plan; branding problems and details in review |
| `studio/agenttools.py` | Read tools `branding_profile`, `branding_check` |
| `studio/server.py` | Owner routes `/api/branding`, `/api/branding/check` |
| `hermes/peakcut_mcp.py` | `peakcut_branding_profile`, `peakcut_branding_check` |
| `hermes/README.md` | Tool rows added |
| `web/index.html` | Branding and production card, scope picker, editor and actions |
| `tests/test_branding.py` | 81 checks: validation, scopes, ideas, check, plan/review, routes, agent door, page |
| `tests/run.py` | New branding suite registered |
| `docs/implementation/*.md` | Status, architecture, limitations, this report |

## Verification

### Targeted tests (all passed)

- `tests/test_branding.py` — "All branding checks passed." (81 checks, no network)
- `tests/test_production.py` — "All production checks passed."
- `tests/test_agent_tools.py` — "All agent checks passed."
- `tests/test_dashboard.py` — "All Agent Control Center checks passed."
- `tests/test_source_discovery.py` — "All source discovery checks passed."
- `tests/test_campaign_intel.py` — "All campaign intelligence checks passed."
- `tests/test_agentloop.py` — "All in-app agent loop checks passed."
- `py_compile` on the changed Python files: passed.
- `node --check` on the main script block of `web/index.html`: exit 0.

### Hermes bridge

- `hermes/peakcut_mcp.py` defines **32** `@mcp.tool()` functions, including `peakcut_branding_profile` and
  `peakcut_branding_check`.

### Browser check of the Branding and production card

Checked Agents > Campaigns in the local browser against a throwaway server with temporary data and a fake
campaign feed:

- The card showed the saved default profile ("Profile complete"), text ideas, checklist, saved profiles list,
  editor fields and the newest video check with one mismatched clip and its reasons.
- Changing the scope picker to the campaign loaded that campaign's profile and fields.
- Saving an edited display name through the card updated the profile and showed the new name after reload.
- No error text showed in normal state and the console had no errors. The screenshot tool failed during this
  check, so the visual check used the card text and values rather than a picture.

### Full gate

Command: `PEAKCUT_STORAGE_RESERVE_GB=3 ./.venv/Scripts/python.exe tests/run.py`

- Result: **91 suites, 2246 checks passed, 101 unittest cases (0 failures, 0 errors, 0 skipped), exit 0 — "All tests passed."**
- Compare with the Phase 3 gate: 90 suites and 2165 checks before; **+81 checks** from the branding suite and **+1
  suite**. Same 101 unittest cases.
- `test_yt_limits.py` and all other suites stayed green.

## Not checked / limits

- **No account creation or social profile editing.** Branding profiles are saved text and colour choices.
  PeakCut does not create accounts, reserve handles, upload profile pictures or banners, edit bios or publish
  identity changes. Ideas are plain text suggestions, not availability checks.
- **Branding checks only compare saved records.** They look at the clip's saved style id, hashtags and caption
  look. They do not watch the clip, inspect a logo or watermark image, or check written captions in a video.
- **Saved profiles are local JSON.** `branding.json` is per user. No database table or migration was added.
- **No automatic applying of profile colours or hashtags to new clips.** The profile feeds plans, warnings and
  checks; the renderer and prompt settings still use the streamer/campaign style and hashtags. To make a video
  match, choose the brand style and hashtags in streamer/campaign settings or update the clip in review.
- **Browser check used temporary data.** No live social account, live campaign page or production data was
  touched.
- Phase 5 (Publishing Intelligence and Performance Learning) has not been started; it waits for the owner's
  approval of this report.
