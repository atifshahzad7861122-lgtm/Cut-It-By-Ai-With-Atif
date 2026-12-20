# Sample brand-kit preview (synthetic data)

Synthetic campaign "Big campaign" and synthetic owner guide "Big Highlights". No real person, account or brand. Made with optional MCP tools off (PeakCut generator only), local data folder, no network. This fixture is also the one used for `docs/implementation/BRAND_KIT_UI_*.png` and `docs/implementation/brand_kit_preview_assets/`.

- Campaign rules: version `1`, hash `3350db697919d67c36b90d2edc31b479f6de6d3d8e9a0b7142ff59166c9225b4` (source `campaign_rules.current`)
- Kit: `bk-ed714f59c527`, version 1, final status `manual_setup_required`
- Kit hash: `0c91315dd544a927e58e542bba5eff666c9c04b5f993fa35a6b3097f3d9ece1f` (includes asset SHA-256 fingerprints)
- Identity basis: owner-provided (campaign name is not used as the owner identity)

## Inputs

Synthetic campaign rules (saved v1): duration 20-45 s, aspect 9:16, captions on, watermark `@BigCamp`, hashtags `BigCamp`, `ad`, CTA `Follow for more`, mentions `BigCamp`, disclosure `#ad`, prohibited `scam`, rights allowed, platforms YouTube. Required: duration, aspect ratio, captions, watermark, hashtags.

Synthetic owner brand guide (`key: value` text):

```
Brand name: Big Highlights
Handle: @bighighlights
Bio: Daily short clips from the stream.
Tone: warm and direct
Primary color: #112233
Accent color: #FFAA00
Hashtags: #BigBrand
```

Owner input: display name `Big Highlights`, tone `warm and direct`. Platform sent for the rules check: `youtube`.

## Per-field preview and provenance

| Field | Value | Provenance | Source | Limit |
| --- | --- | --- | --- | --- |
| display_name | Big Highlights | owner input | owner input | 60 |
| handle | @bighighlights | existing brand guide | brand guide | 40 |
| bio | Daily short clips from the stream. | existing brand guide | brand guide | 200 |
| cta | Follow for more | campaign rule | campaign rule | 120 |
| tone | warm and direct | owner input | owner input | 120 |
| palette | primary `#112233`, accent `#FFAA00` | existing brand guide | brand guide | - |
| watermark_text | @BigCamp | campaign rule | campaign rule | 60 |
| hashtags | `BigCamp`, `ad`, `BigBrand` | campaign rule | campaign rule + brand extras | 8 |
| mentions | `BigCamp` | campaign rule | campaign rule | - |
| disclosure | `#ad` | campaign rule | campaign rule | - |
| caption_style | anim pop, font Poppins ExtraBold, size 132, show True, primary `#112233`, highlight `#FFAA00`, template `b-bounce` | campaign rule | campaign rule | - |
| template | b-bounce | generated suggestion | PeakCut branding.suggestions | - |
| layout | blur | generated suggestion | template default | - |

## Generated preview assets (safe, deterministic, owner fields only)

Current code writes both SVG and PNG under `users/<uid>/brand_assets/<kit_id>/` from the owner's own display name/handle/bio/palette via local string drawing and Pillow. No third-party logo, face, name or owner identity is used. Asset fingerprints are part of the kit hash. Rights-risk requests (third-party assets without `rights_confirmed`) block all asset generation and use.

| Asset | Status | Brief | PNG SHA-256 (first 16) | SVG SHA-256 (first 16) |
| --- | --- | --- | --- | --- |
| avatar_preview | generated_preview | Big Highlights on #112233 with a thin #FFAA00 edge. | `3851cb2529c605a7` | `61e4bd703d2b4614` |
| logo_preview | generated_preview | Wordmark "Big Highlights" in #FFAA00 on #112233. | `b46f38f84185e1bb` | `cd403d1bcc7d5c60` |
| cover_preview | generated_preview | Big Highlights banner with #112233 and #FFAA00 blocks and "Daily short clips from the stream.". | `ec0c4e2cab988bc1` | `0d372418e915f287` |

Sample files are copied in `docs/implementation/brand_kit_preview_assets/` (`avatar.png`, `avatar.svg`, `logo.png`, `logo.svg`, `cover.png`, `cover.svg`).

## Clip settings passed after owner approval

`apply` creates an own template, adds validated `assets` (`avatar.png/svg`, `logo.png/svg`, `cover.png/svg` with path, SHA-256, MIME, size) to `clip_settings`, and ends at `manual_setup_required`:

```json
{
  "colors": {"primary": "#112233", "accent": "#FFAA00"},
  "template": "t-...",
  "layout": "blur",
  "watermark": true,
  "watermark_text": "@BigCamp",
  "captions_show": true,
  "min_len": 20,
  "max_len": 45,
  "assets": {
    "avatar.png": {"name": "avatar.png", "mime": "image/png", "width": 512, "height": 512, "sha256": "3851cb2529c605a7..."},
    "avatar.svg": {"name": "avatar.svg", "mime": "image/svg+xml", "width": 512, "height": 512, "sha256": "61e4bd703d2b4614..."},
    "logo.png": {"name": "logo.png", "mime": "image/png", "width": 1200, "height": 300, "sha256": "b46f38f84185e1bb..."},
    "cover.png": {"name": "cover.png", "mime": "image/png", "width": 1500, "height": 500, "sha256": "ec0c4e2cab988bc1..."}
  },
  "campaign_rules": {"version": 1, "hash": "3350db697919d67c36b90d2edc31b479f6de6d3d8e9a0b7142ff59166c9225b4"}
}
```

New campaign videos take the approved template, colours, watermark text, length and asset metadata. The clipper uses the approved logo overlay when the campaign has no logo; clip sidecar/render metadata carry kit hash, rule version/hash and asset hashes. Drive sync uploads approved previews as `brand-<kit_id>-<name>` in the date's clips folder.

## Copy-ready profile text

```
Display name: Big Highlights
Handle: @bighighlights
Bio: Daily short clips from the stream.
CTA: Follow for more
Watermark: @BigCamp
```

## Manual checklist (apply result, never `applied`)

| Field | API status | PeakCut status | Evidence summary |
| --- | --- | --- | --- |
| Display name | unsupported | unsupported | channels.update ignores brandingSettings.channel.title; change in YouTube Studio |
| Handle | unsupported | unsupported | channels.update writable parts are brandingSettings, invideoPromotion and localizations; no handle field |
| Bio | supported | unsupported | channels.update can write brandingSettings.channel.description, needs youtube / youtube.force-ssl scope PeakCut does not request |
| Profile picture | not verified | unsupported | channels.update writable-field list does not document an avatar/profile-picture write field |
| Cover / banner | supported | unsupported | channelBanners.insert uploads the image, then channels.update sets brandingSettings.image.bannerExternalUrl |

Profile setup stays manual. PeakCut did not change a profile and sent nothing to the platform. Full evidence URLs are in `docs/implementation/PROFILE_CAPABILITIES.md`.
