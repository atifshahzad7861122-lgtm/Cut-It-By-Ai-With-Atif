# Google Drive Storage Integration — Feasibility Report

Phase H deliverable. **Nothing was uploaded.** No Drive credential was used; no real file left this
machine. Facts below cite Google's own documentation where possible.

---

## 1. The distinction that matters

A **Google One 5 TB subscription** is a *storage quota* on a consumer Google account. The **Google Drive
API** is a separate service with its own OAuth scopes, per-project quotas, rate limits and review
requirements. Buying 5 TB does **not** grant special API capacity, unlimited requests, or the right to
use restricted scopes without review.

| Thing | What it gives you | What it does not |
|---|---|---|
| Google One 5 TB | 5 TB of storage across Drive/Gmail/Photos for that account | Any API quota, any scope approval |
| `drive.file` scope | Access **only** to files the app created or the user opened with it | Access to the user's other files |
| `drive` scope | Full Drive access (restricted scope) | Exemption from verification/security assessment |

## 2. API capabilities relevant to this app

| Capability | Detail |
|---|---|
| Max file size | **5 TB (5,120 GB)** per `files.create` |
| Upload type | **Resumable** recommended for large files |
| Session start | `POST https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable` → `Location` header is the session URI |
| Chunks | `PUT` to session URI with `Content-Range`; chunks must be multiples of **256 KiB** (262,144 B) except the last |
| Progress | Intermediate chunks return **308 Resume Incomplete** with a `Range` header; final returns 200/201 |
| Session lifetime | **~1 week**; save the session URI to resume after a crash |
| Status check after crash | Empty `PUT` with `Content-Range: bytes */TOTAL` → 308 + `Range` (bytes received) or 404 (expired → restart) |
| Quotas | Current model is **quota units per minute**: 1,000,000 units/min/project and 325,000 units/min/user; a create costs ~50 units, a download ~200. Older projects may still have the legacy 12,000 queries/60 s |
| Daily upload cap | Google documents **750 GB/day for Workspace users**; a consumer Google One cap is **not** published/verified. Do not assume 5 TB/day |
| Errors | 403 `rateLimitExceeded`, 429 `rateLimitExceeded`; use truncated exponential backoff **with jitter**, ceiling 32–64 s |
| `drive.file` review | Non-sensitive → basic verification only; avoids the restricted-scope security assessment |
| Personal use | Google documents an exception to review for the developer + a few known users, but unverified apps show a warning and have a user cap |

## 3. OAuth design for this application

Recommended:

1. Add **`https://www.googleapis.com/auth/drive.file`** to the existing Google OAuth flow, requested
   *incrementally* (only when the user turns on "Store on Google Drive"), so normal YouTube connection is
   unaffected.
2. Reuse `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` already supported in `config.google_client()`.
   Add the redirect `…/oauth/drive/callback` in the Cloud console.
3. Store: `refresh_token`, `access_token`, `expires`, `scope`, `email`. Reuse the token-refresh pattern
   in `accounts._yt_token`.
4. Never request the full `drive` scope. It triggers restricted-scope verification and a security
   assessment, and grants access to everything the user owns — unnecessary risk for a personal tool.

## 4. Recommended integration architecture

```
ingest → local staging (DATA_DIR/tmp) → FFmpeg → clips
                                   ↘ resumable upload → Drive folder
                                                    ↘ store file_id in DB

later: agent needs a source → files.get metadata → files.get?alt=media
       (or ranged download) → local cache → FFmpeg → delete cache
```

Key decisions:

| Decision | Recommendation | Reason |
|---|---|---|
| Where FFmpeg reads from | **Local disk only — hard requirement (Revision 2)** | A Drive mount is network I/O; seeking during cut/caption work will be slow and unpredictable. Google Drive is remote object storage; the render workspace is never a mount |
| Upload timing | After a clip is finished, upload in background | Keeps the render path fast |
| Metadata | Store `file_id`, parent folder id, name, size, sha256, mime, created/seen timestamps in `external_storage_objects` | Drive is path-less for the API; the id is the only stable handle |
| Folder layout | `/<project>/<creator>/<job-id>/source.mp4`, `.../clips/*.mp4` | Human-browsable in the Drive UI, id-addressable in code |
| Resume | Persist the resumable session URI next to the job; on restart query with `bytes */TOTAL` | Survives app crashes and multi-GB uploads |
| Deletion | Soft-delete locally first, Drive trash second, permanent only on explicit request | Avoids irreversible loss from an agent bug |
| Local temp | `DATA_DIR/tmp`, one subfolder per job, cleaned on success | Fits existing `storage.py` model |
| Cleanup policy | Keep clips on Drive; keep sources only for N days (configurable) | 5 TB is large but not infinite at 2–6 GB/recording |

## 5. Sizing

At 1080p H.264 ~4–8 Mbit/s, a 2-hour stream is roughly **3.6–7.2 GB**. 5 TB therefore holds on the order
of **700–1,300 hours** of source footage, or far more if only clips are stored. The practical limit will
be the daily upload cap (unverified for consumer accounts) and local bandwidth, not the 5 TB.

## 6. Risks and caveats

| # | Risk | Mitigation |
|---|---|---|
| D1 | Consumer daily upload cap unknown (750 GB/day is documented for Workspace only) | Throttle to a configurable GB/day; log failures with a distinct "quota" state |
| D2 | `drive.file` cannot see files the user later moves or re-shares | Treat the app's own folder as canonical; store ids |
| D3 | Resumable session expiry after a week | Query before resuming; restart upload if 404 |
| D4 | Rate limiting under bursty clip uploads | Queue uploads; exponential backoff with jitter |
| D5 | FFmpeg over a mount is slow/unreliable | Stage locally (non-negotiable) |
| D6 | Token loss on Windows (plaintext JSON) | Encrypt tokens with Fernet + DPAPI-wrapped key; see `SECURITY_AUDIT.md` S1 and `ENCRYPTION_DESIGN_P1_4.md` |
| D7 | Drive API scope review for public apps | Not an issue for personal use with `drive.file`; keep the app unverified and limited to the owner |
| D8 | Agents deleting the wrong file | All destructive Drive operations behind an approval node; trash-first policy |

## 7. Alternatives considered

| Option | Verdict |
|---|---|
| **rclone** (MIT) mount with `--vfs-cache-mode full` | Good for manual/backup use; write-back delays and cache eviction make it unsuitable as FFmpeg's working disk |
| **Google Drive for desktop** (stream/mirror) | Convenient, but streaming mode pulls on demand and mirror mode defeats the purpose (local copy) |
| **Direct API with local staging** | **Recommended, and the only approved architecture** |
| S3-compatible alternative (R2/B2) | Cheaper to operate programmatically, but the requirement is Google One personal storage |

## 8. Effort estimate

| Work | Estimate |
|---|---|
| OAuth + token storage + settings UI | 1–2 days |
| Resumable upload client with resume/backoff | 1–2 days |
| Download-to-cache + cleanup | 1 day |
| DB table + migration + tests (mocked Drive) | 1–2 days |
| Total | **~1 week** |

No code was written; this is a feasibility assessment only.
