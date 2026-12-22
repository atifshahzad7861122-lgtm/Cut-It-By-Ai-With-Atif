# Account profile update capabilities (official evidence)

Date checked: 2026-12-21. Scope: PeakCut single-owner workflow. No live account was logged into, read, changed, verified or posted to while checking these capabilities. The capability matrix in `studio/brand_kits.py` (`PROFILE_CAPABILITIES`) is the code source for the UI checklist, capability API response and `studio/profile_updates.py` adapter.

Legend for `status`: `supported` means an official platform API document names a write operation or writable field for that field. `unsupported` means the reviewed official API reference documents only reads or does not expose that write. `not_verified` means PeakCut has no confirmed official evidence for that field. `peakcut_status` says whether PeakCut has an implemented adapter for that field: YouTube `bio` and `banner` are `supported` only after an owner preview, an explicit profile-edit OAuth scope and per-field owner approval; all other fields stay manual.

## YouTube Data API v3

Sources reviewed:

- `channels.update`: https://developers.google.com/youtube/data/reference/rest/v3/channels/update
- `channels` resource: https://developers.google.com/youtube/data/reference/rest/v3/channels
- `channelBanners.insert`: https://developers.google.com/youtube/v3/docs/channelBanners/insert
- `channels.list` / branding settings guide: https://developers.google.com/youtube/data/reference/rest/v3/channels/list and https://developers.google.com/youtube/data/guides/implementation/channels

| Field | Official API status | PeakCut status | Required OAuth scope | Evidence from the reviewed docs | Evidence URL |
| --- | --- | --- | --- | --- | --- |
| display_name (channel title) | unsupported | unsupported (manual) | none | `channels.update` ignores `brandingSettings.channel.title` and says to update the title in YouTube Studio. | https://developers.google.com/youtube/data/reference/rest/v3/channels |
| handle | unsupported | unsupported (manual) | none | `channels.update` writable fields have no handle; the channel handle must be changed in YouTube Studio. | https://developers.google.com/youtube/data/reference/rest/v3/channels/update |
| bio (channel description) | supported | supported (implemented adapter) | Any one of `youtube.force-ssl`, `youtube`, `youtubepartner` | `channels.update` writes `brandingSettings.channel.description` (maximum 1,000 characters). It overwrites all writable `brandingSettings.channel` fields, so PeakCut preserves the current channel values and changes only the description. | https://developers.google.com/youtube/data/reference/rest/v3/channels/update |
| avatar / profile picture | not_verified | unsupported (manual) | none | The `channels.update` writable-field list does not document an avatar/profile-picture write field. | https://developers.google.com/youtube/data/reference/rest/v3/channels/update |
| banner / cover | supported | supported (implemented adapter) | Upload: one of `youtube.upload`, `youtube`, `youtube.force-ssl`. Set on channel: one of `youtube.force-ssl`, `youtube`, `youtubepartner` | `channelBanners.insert` uploads an image (16:9, at least 2048x1152, recommended 2560x1440, max 6 MB, JPEG/PNG) and returns a URL; `channels.update` sets `brandingSettings.image.bannerExternalUrl`. A request with only `brandingSettings.image` returns HTTP 400, so PeakCut preserves the channel fields too. | https://developers.google.com/youtube/v3/docs/channelBanners/insert |

Normal PeakCut YouTube Connect still asks only for `https://www.googleapis.com/auth/youtube.upload` and `https://www.googleapis.com/auth/youtube.readonly` (`accounts.YT_SCOPES`). It does not add profile-edit permission automatically. A separate, explicit opt-in reauthorization route `/oauth/youtube/start?profile=1` requests `https://www.googleapis.com/auth/youtube.force-ssl`; the owner must choose it. The server owner must also enable YouTube Data API v3 and add that scope to the Google OAuth app/consent screen. If the saved sign-in lacks the scope, the preview and apply are blocked and show reauthorization steps.

## Implemented YouTube adapter behavior

- `POST /api/brand-kits/{id}/profile-update/preview` reads the current channel with `channels.list?part=brandingSettings&mine=true`, builds a deterministic 2560x1440 PNG banner from the kit's own fields and colours under the kit asset folder, and returns: target account (label, name, id), current and proposed values, brand-kit source field/provenance, campaign rule version/hash, kit version/hash, OAuth granted/missing scopes, banner asset SHA-256/dimensions, and a preview hash. It performs no profile write.
- `POST /api/brand-kits/{id}/profile-update/apply` requires the exact `preview_hash` and an explicit `approved_fields` list. Each selected field is approved separately. Manual-only fields (`display_name`, `handle`, `avatar`) and unknown fields are refused. Before any write, it rechecks kit approval/hash, current campaign rule version/hash, target account ownership/platform, OAuth scope/expiry, asset SHA-256, current YouTube values (stale preview refusal), unknown rights and policy conflicts.
- Writes use the official API only: `PUT channels?part=brandingSettings` for the description; `POST channelBanners.insert` then `PUT channels?part=brandingSettings` for the banner. Existing writable channel fields (title, country, default language, keywords, tracking, trailer) are preserved.
- A field is marked `applied` only when the API response contains the proposed value. HTTP 4xx refusal is `failed`. A 5xx, timeout, broken connection or 2xx response that does not confirm the value is `needs_manual_check`. Mixed results are `partial`; all failed is `failed`. Nothing is retried automatically after an uncertain answer.
- Real writes remain fail-closed by default through `studio/safety.py` (`PEAKCUT_PUBLISH_MODE=blocked`). Tests replace `httpx` with a local fake, so no real account is contacted.
- Audit records in the kit (`audit`, `profile_updates`) and `logs/ops.jsonl` store kit id/version/hash, campaign key/rule version/hash, target account id/platform/name, OAuth scope names (never tokens), approved fields, preview hash, current/proposed values (kit audit only), result states and timestamps. Tokens are never written to kit data or API responses.
- Agent tools (`/api/agent/v1/`) have no profile-update or brand-kit tool; the brand-kit routes stay owner-session routes and account ownership is checked with the current signed-in user.

## Instagram Graph API

Sources reviewed:

- IG User reference: https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user
- `/me` reference: https://developers.facebook.com/docs/instagram-platform/reference/me
- Instagram API with Instagram Login: https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login

Current PeakCut Instagram permissions are `instagram_business_basic,instagram_business_content_publish`. No profile-edit permission exists in the reviewed API. Manual setup in the Instagram app: edit the profile name, username, bio and profile picture by hand. PeakCut does not use browser automation, unofficial APIs or password login.

| Field | Official API status | PeakCut status | OAuth scope | Evidence from the reviewed docs | Evidence URL |
| --- | --- | --- | --- | --- | --- |
| display_name | unsupported | unsupported (manual) | none (profile is read-only with `instagram_business_basic`) | The IG User reference documents `name` as a returned profile field; no profile-update write operation was found in the reviewed reference. | https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user |
| handle (username) | unsupported | unsupported (manual) | none (profile is read-only with `instagram_business_basic`) | The `/me` reference documents `GET /me` and says creating is not supported; no username write was found. | https://developers.facebook.com/docs/instagram-platform/reference/me |
| bio | unsupported | unsupported (manual) | none (profile is read-only with `instagram_business_basic`) | The IG User reference lists `biography` as a returned field; no write endpoint is documented. | https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user |
| avatar / profile picture | unsupported | unsupported (manual) | none (profile is read-only with `instagram_business_basic`) | The IG User reference returns `profile_picture_url`; no profile-picture update operation was found. | https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user |
| banner / cover | unsupported | unsupported (manual) | none | No banner/cover update field or endpoint was found in the reviewed IG User reference. | https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user |

## TikTok API v2

Sources reviewed:

- Get user info: https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info
- Scopes reference: https://developers.tiktok.com/docs/en/tiktok-api-scopes
- User-info scope migration: https://developers.tiktok.com/bulletin/user-info-scope-migration

Current PeakCut TikTok permission is `user.info.basic,video.publish`; the reviewed user-info scopes are read-only. Manual setup in the TikTok app: edit the profile name, username, bio and profile picture by hand. PeakCut does not use browser automation, unofficial APIs or password login.

| Field | Official API status | PeakCut status | OAuth scope | Evidence from the reviewed docs | Evidence URL |
| --- | --- | --- | --- | --- | --- |
| display_name | unsupported | unsupported (manual) | none (profile is read-only with `user.info.basic`) | `GET /v2/user/info/` returns `display_name` under `user.info.basic`; no documented profile update endpoint was found. | https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info |
| handle (username) | unsupported | unsupported (manual) | none (profile is read-only with `user.info.profile`) | `GET /v2/user/info/` returns `username` under `user.info.profile`; no documented profile update endpoint was found. | https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info |
| bio | unsupported | unsupported (manual) | none (profile is read-only with `user.info.profile`) | `GET /v2/user/info/` returns `bio_description` under `user.info.profile`; no documented profile update endpoint was found. | https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info |
| avatar / profile picture | unsupported | unsupported (manual) | none (profile is read-only with `user.info.basic`) | `GET /v2/user/info/` returns avatar URL fields under `user.info.basic`; no documented avatar write endpoint was found. | https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info |
| banner / cover | unsupported | unsupported (manual) | none | No banner/cover profile field or update endpoint was found in the reviewed user/info reference. | https://developers.tiktok.com/docs/en/tiktok-api-v2-get-user-info |

## Unknown platforms

For any platform other than YouTube, Instagram or TikTok, all fields are `not_verified` with the evidence text "platform not verified in PeakCut" and no URL. PeakCut shows the same manual checklist and never guesses.

## Manual fallback steps

Every kit returns copy-ready text and a per-field checklist. A field that is `unsupported` or `not_verified` keeps `manual_setup_required`: copy the display name, handle, bio, CTA and hashtags from the kit preview, use the generated avatar and banner preview files from the kit assets where the platform allows, and change the field by hand in the platform's own app or studio. PeakCut does not mark the profile as fully applied and sends nothing to the platform for manual fields.

## What `apply` means

- `POST /api/brand-kits/{id}/apply` after owner approval creates an own PeakCut clipper template with the approved palette/caption style, stores the approved watermark text, length and generated preview assets, and moves the kit to `manual_setup_required`. The response includes `manual_checklist` (field, value, API status, PeakCut status, evidence text and evidence URL) and `profile_text` plus `manual_instructions` for copying. This route sends nothing to a social platform.
- Profile changes use the separate preview/apply routes above. A field is `applied` only after the verified API response; the overall profile stays manual while any manual-only field remains. No third-party MCP/package is used to work around an unsupported profile write.

## Owner setup steps for YouTube profile updates

1. Connect YouTube normally (upload and read-only access). This alone never allows profile edits.
2. To allow the implemented bio/banner update, the server owner must enable YouTube Data API v3 and add `https://www.googleapis.com/auth/youtube.force-ssl` to the Google OAuth app and consent screen.
3. Reconnect YouTube with the explicit profile-edit link (`/oauth/youtube/start?profile=1`, shown in the Brand kit tab when the scope is missing) and approve the permission on Google's page.
4. Approve the brand kit, then press **Preview YouTube profile update**. Check the target account, current values, proposed values, sources, rule version and banner preview.
5. Tick only the fields you approve and press **Approve and update ticked fields**, then confirm the dialog. Each field is sent and checked separately.
6. Read the result state for each field: `applied` is verified; `failed` means refused or not attempted; `needs_manual_check` or `partial` means check YouTube Studio before trying again.
7. Change display name, handle and profile picture manually in YouTube Studio. Instagram and TikTok profile fields are always manual.
