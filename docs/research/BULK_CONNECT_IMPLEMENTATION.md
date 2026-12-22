# Bulk connect links and multi-account management

Date: 2026-12-22

This document records the platform research, the security model and the implementation of the bulk multi-account
connect flow. The flow uses one shared platform OAuth app per server and lets the owner connect many YouTube,
Instagram and TikTok accounts without giving each account its own API keys.

## What was built

### Phase A: secure connect links

- `studio/connect_links.py` stores links in `data/connect_links.json`.
- A link token is 32 random bytes (URL-safe). Only its SHA-256 hash and an encrypted copy are stored. The plain
  token never appears in the file.
- A link records its owner, allowed platforms, expiry (1 hour to 7 days), connection limit (1 to 500) and a
  `connected` list of unique accounts saved through it.
- Revoking a link marks it revoked, removes its pending OAuth states and blocks new sign-ins. Existing accounts
  stay connected.
- OAuth states are random, stored only as hashes, expire after 15 minutes and are removed on first use.
- Public pages and routes:
  - `GET /connect/{token}`: public connect page. No dashboard login is needed.
  - `GET /connect/{token}/start/{platform}`: starts the platform's OAuth page.
  - `POST /connect/{token}/confirm`: confirms selected YouTube channel(s).
  - `POST /connect/{token}/cancel`: cancels a pending YouTube confirmation.
- Existing OAuth callbacks `/oauth/{platform}/callback` are used unchanged, so platform developer consoles do not
  need a new redirect address. Callbacks are open to the public only through a valid link state or an existing
  owner session. The state identifies the link owner; the callback runs as that user.
- No app secret, access token, refresh token or owner email is placed in a link or shown on the public page.
- Link pages send `Cache-Control: private, no-store` and `noindex`.
- A platform kept to testers only (Settings, Connected apps, "Open to all users" unticked) cannot be put in a
  link by a normal user. Only an admin can make such a link, and only a signed-in admin can start or finish its
  sign-in, on a link the admin owns. Open platforms in the same link keep working for everyone. Existing links
  for a platform that later becomes tester-only stop working for that platform.

### Phase B: repeat connections and duplicates

- After a successful connection, the link page says the account is connected, lists accounts connected through
  the link and offers the platform Connect buttons again.
- Google uses `prompt=select_account consent`, so the browser shows the Google account chooser. A Google account
  with several YouTube channels shows the existing channel confirmation page, now inside the link page.
- Meta uses `prompt=login` for Facebook login configurations. Meta can still continue with a signed-in account;
  the page explains "Add another account" and private-window steps.
- TikTok uses `disable_auto_auth=1`, so the authorization page is shown. The page explains that a browser already
  signed in to TikTok may reuse that account and how to add another.
- Accounts are saved by provider account ID. Reconnecting the same account updates its sign-in token but keeps
  its limits, campaign allowlist, brand kits and paused state. It does not use another slot on the link.

### Phase C: bulk account management

- `GET /api/connect-links`, `POST /api/connect-links`, `DELETE /api/connect-links/{id}`: owner-only link list,
  creation and revoke.
- `POST /api/accounts/bulk`: owner-only bulk action for limits, campaign allowlist, pause, resume and disconnect.
  Missing or other users' account IDs are skipped.
- Per-account `paused` state is saved on the account and stops that account from being eligible for new posts.
- Settings -> Connected apps shows:
  - Link creation with label, platforms, expiry and account limit.
  - Active, full, expired and revoked links with copy and turn-off controls.
  - Filters for platform, connection status and permission scope.
  - Account checkboxes with bulk limits, bulk campaigns, pause, resume and disconnect.
  - Per-account pause/resume.

### Phase D: tests

- `tests/test_bulk_connect.py` covers link creation and validation, hashed/encrypted storage, owner isolation,
  public page, repeat YouTube/Instagram/TikTok sign-ins through one server app, multiple channels, reconnect
  preserving settings, link expiry, revoke, full limit, wrong/reused state, capacity refusal and bulk actions.
- Existing OAuth suites `tests/test_connect.py` and `tests/test_multi_account.py` still pass.

## Platform research notes

- **Google / YouTube**
  - One OAuth client can authorize many Google accounts; each grant is per Google account.
  - `prompt=select_account consent` shows Google's account chooser. It chooses a Google account, not a YouTube
    channel. Channel choice needs the confirmation step already in PeakCut.
  - `access_type=offline` is needed for refresh tokens. Google limits refresh tokens per Google account and
    OAuth client; updating a saved account instead of making repeated new grants avoids hitting that limit.
  - YouTube Data API quota belongs to the Google Cloud project, not to each account. Current official default is
    100 `videos.insert` calls per day per project; more uploads need a quota request.
- **Instagram / Meta**
  - A production OAuth redirect must be HTTPS. Instagram Business/Creator accounts linked to a Facebook Page are
    required. App review/roles limit who can connect before approval.
  - `prompt=login` shows login choices for Facebook login configurations. An existing browser session may still
    continue with the signed-in Facebook account; "Add another account" or a private window helps.
  - Long-lived tokens last about 60 days; PeakCut renews weekly.
- **TikTok**
  - Login Kit authorization is per account. `disable_auto_auth=1` asks for the authorization page. There is no
    universal account picker guarantee; signing out or a private window helps when adding another account.
  - Unreviewed apps can post only privately and are limited to a small number of users per day (up to 5 users
    per 24 hours). Sandbox does not support public Content Posting.
  - Scopes `user.info.basic` and `video.publish` must be enabled/approved. Access tokens last about 2 hours;
    refresh tokens rotate and last about 180 days, so the new refresh token is saved immediately.
- **OAuth security**
  - Random server-side state, short expiry, single use, strict platform matching, per-account encrypted tokens,
    atomic refresh updates, and error redaction are kept for both owner and link flows.

## What is still blocked

Live OAuth and publishing verification still needs the owner to add the server's platform app keys and sign in
with test accounts. No live platform call was made here. Local tests use stand-in platform answers only.
