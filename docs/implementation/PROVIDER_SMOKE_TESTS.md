# Live provider smoke tests (opt-in, private only)

`tools/provider_smoke.py` checks one real connected account with one small clip. It is **off by default**, **never posts publicly**, and **does not print tokens or secrets**.

A smoke test is evidence about one account, one clip and one moment. It is not a substitute for the dashboard checklist or for each provider's review process.

## What it does and does not do

| Platform | Action | Visibility / result |
|---|---|---|
| YouTube | Uploads one clip through the saved account | Forced `private`; returns remote id and URL |
| Instagram | Uploads one Reel through the saved account | Private/only-me only when the server mode forces it; needs a Business/Creator account marked "Approved for live" under `private_only` |
| TikTok | Uploads one clip through the saved account | Server policy forces `private` (SELF_ONLY) in safety modes; TikTok may still require its own audit for any public posting |
| Twitch | Reads the saved channel identity through Helix only | No video upload: Twitch does not accept uploads from this server |

It does **not**: post publicly, publish a plan, approve a clip, bypass platform review, scrape cookies, automate a browser, or delete test posts on the platform.

## Safety gates (all must pass)

1. `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true` (or `1`/`yes`/`on`).
2. `PEAKCUT_TEST_MODE` is off.
3. `PEAKCUT_PUBLISH_MODE` is `private_only`, `approved_accounts_only` or `live` — never `blocked` or an unknown value.
4. Visibility requested is `private`. Any other value is refused.
5. `--execute` is on the command line. Without it the tool prints a preview and sends nothing.
6. Account belongs to the selected owner workspace, matches the platform, passes `safety.policy_for_account`, and passes media validation (real non-empty video file with a supported suffix).

Without the flag the tool is always refused. A refused call prints `{"refused": true, "reason": ...}` and exits with code 2; no provider call is made.

## Preparation

1. Stop or pause posting while testing: `PEAKCUT_PUBLISH_MODE=blocked` in normal operation, `PEAKCUT_TEST_MODE=0`.
2. Back up the data folder and the token encryption key (`PEAKCUT_TOKEN_KEY` / key file) using `docs/implementation/OPERATIONS_BETA.md`.
3. Use a **test account** and a small private test clip you own.
4. Set `PEAKCUT_PUBLIC_URL` to the server's public https address. YouTube/Instagram/TikTok fetch the clip from `/pub/{token}.mp4`; an unreachable localhost address will fail provider download.
5. Save the server app credentials for the platform (Settings → Connected apps, or `.env`). Connect one test account.
6. Decide the mode for the test:
   - `PEAKCUT_PUBLISH_MODE=private_only` — safest; YouTube/TikTok forced private, Instagram needs the account marked "Approved for live".
   - `PEAKCUT_PUBLISH_MODE=approved_accounts_only` — only accounts marked "Approved for live" may post; check the platform policy forces private where supported.
   - Do not use `live` for smoke tests unless the owner explicitly accepts public posting risk; even then this tool still sends private visibility where the platform allows it.
7. Add to the server environment (or set in the shell for one run):
   ```
   ENABLE_LIVE_PROVIDER_SMOKE_TESTS=true
   PEAKCUT_TEST_MODE=0
   PEAKCUT_PUBLISH_MODE=private_only
   ```

Run from the project folder with the project's Python:

```bash
.venv/Scripts/python.exe tools/provider_smoke.py --list
```

The list is read-only and does not call a provider.

## Preview, then execute one platform

Preview (no network call):

```bash
.venv/Scripts/python.exe tools/provider_smoke.py youtube --owner <user-id> \
  --account yt_xxx --clip F:/clips/smoke.mp4 --title "Private smoke test"
```

Execute only after reading the preview (platform, account name/id, mode, `private` visibility, clip path/size/title):

```bash
.venv/Scripts/python.exe tools/provider_smoke.py youtube --owner <user-id> \
  --account yt_xxx --clip F:/clips/smoke.mp4 --title "Private smoke test" --execute
```

Omit `--owner` when `PEAKCUT_ACCOUNTS` is off (single local workspace).

Same shape for the other platforms:

```bash
# Instagram (approved Business/Creator test account; private_only needs "Approved for live")
.venv/Scripts/python.exe tools/provider_smoke.py instagram --account ig_xxx --clip F:/clips/reel.mp4 \
  --title "Private smoke test" --caption "private smoke caption" --execute

# TikTok (policy forces private/SELF_ONLY in safety modes)
.venv/Scripts/python.exe tools/provider_smoke.py tiktok --account tt_xxx --clip F:/clips/smoke.mp4 \
  --title "Private smoke test" --execute

# Twitch identity check (read-only, never uploads)
.venv/Scripts/python.exe tools/provider_smoke.py twitch --account tw_xxx --execute
```

## After a successful smoke test

1. Open the provider dashboard/studio and confirm the uploaded test clip is **private** (or visible only to the test account). For TikTok and YouTube new apps, the provider may limit visibility until reviewed.
2. Record the result in `docs/implementation/BETA_VERIFICATION_CHECKLIST.md` (date, platform, account id, remote id/URL, visibility seen, mode, operator).
3. Delete or archive the test clip on the provider side if it is not wanted.
4. Set `ENABLE_LIVE_PROVIDER_SMOKE_TESTS=false` and return `PEAKCUT_PUBLISH_MODE=blocked` until the beta is ready.
5. If a platform returns an auth/scope/quota error, reconnect that one account and check platform app review/API access; do not switch mode to `live` to force a pass.

## Refusal cases (tested without network)

- Flag missing or false.
- `PEAKCUT_TEST_MODE=1`.
- `PEAKCUT_PUBLISH_MODE=blocked` or unknown.
- Visibility other than `private`.
- Twitch upload attempt (unsupported platform).
- Unknown account, wrong platform, paused/blocked by policy, missing/empty/non-video clip.

## Status in this change

The smoke tool is implemented and covered by local refusal/preview tests and a fake-network Twitch identity test. **No real provider smoke test was run** because the owner's real platform credentials and test accounts are not available to the coding agent. Run the steps above on the server before opening the beta.
