"""Google Drive storage for the owner's clips, daily data and Excel report.

When Google Drive is connected (Settings, Storage), PeakCut saves every finished clip to the folder of its date:

    PeakCut/2026-12-16/clips/<job>-<clip>.mp4
    PeakCut/2026-12-16/clips/<job>-<clip>.jpg   (cover image)
    PeakCut/2026-12-16/clips/<job>-<clip>.txt   (caption: title, description, hashtags)
    PeakCut/2026-12-16/clips/<job>-<clip>.srt   (on-screen captions, when word times are known)
    PeakCut/2026-12-16/daily-data.json          (counts and details for that day)
    PeakCut/2026-12-16/report.xlsx              (Excel: summary, campaigns, creators, clips, posts, accounts, 14 days)

A background loop syncs each day while PeakCut runs, and a clip uploads in the background when it is ready. The
first sync after connecting saves today and the last few days only (PEAKCUT_DRIVE_RECENT_DAYS, default 3); later
syncs save today and any missed days since the last check, at most the last 7 days. Old clips are never uploaded
by themselves. If a local clip file is gone when a post goes out, PeakCut downloads it from Drive first. Drive is
storage only: videos are always made on the local disk, never from a mounted Drive.

    PEAKCUT_DRIVE_SYNC=0             never sync in the background (Sync now still works)
    PEAKCUT_DRIVE_SYNC_EVERY=300     seconds between background checks (minimum 30)
    PEAKCUT_DRIVE_RECENT_DAYS=3      days saved by the first sync (today and the days before it, 1 to 14)

The connection uses the existing Google app (the same one as YouTube) with only the drive.file scope: PeakCut can
reach only files it made itself. Sign-ins are encrypted on disk with the same key as the social accounts.
"""
import datetime
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx
import sqlalchemy as sa

from . import accounts, campaigns, config, creators, crypto, ctx, db, errors, events, idempotency, jobs, posting, safety, workflow, xlsx

SCOPE = "https://www.googleapis.com/auth/drive.file"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
FOLDER_MIME = "application/vnd.google-apps.folder"
ROOT_NAME = "PeakCut"
ON = config.env("PEAKCUT_DRIVE_SYNC", "1") != "0"
try:
    EVERY = max(30, int(config.env("PEAKCUT_DRIVE_SYNC_EVERY") or 300))
except ValueError:
    EVERY = 300
try:
    RECENT_DAYS = max(1, min(14, int(config.env("PEAKCUT_DRIVE_RECENT_DAYS") or 3)))
except ValueError:
    RECENT_DAYS = 3

_transport = None        # tests put an httpx.MockTransport here; tests only
_lock = threading.RLock()
_started = False


# ---------------------------------------------------------------- the connection, kept per account
def _file(uid: str) -> Path:
    return config.user_dir(uid) / "drive.json"


def _read(uid: str) -> dict:
    try:
        raw = json.loads(_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out = dict(raw)
    for k in ("refresh_token", "access_token"):
        v = out.get(k)
        if isinstance(v, str) and crypto.is_encrypted(v):
            out[k] = crypto.decrypt_text(v)
    return out


def _write(uid: str, data: dict):
    out = dict(data)
    for k in ("refresh_token", "access_token"):
        v = out.get(k)
        if isinstance(v, str) and v and not crypto.is_encrypted(v):
            out[k] = crypto.encrypt_text(v)
    d = config.user_dir(uid)
    d.mkdir(parents=True, exist_ok=True)
    tmp = _file(uid).with_name(f"drive.json.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(out, indent=1), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(_file(uid))


def _conn(uid: str):
    """The account's Drive connection with readable tokens, or None when it is not connected."""
    if not _file(uid).is_file():
        return None
    try:
        c = _read(uid)
    except Exception:  # noqa: BLE001 - a damaged token file must ask for a new connection, not crash the app
        return None
    return c if c.get("refresh_token") else None


def connected(uid: str = None) -> bool:
    return _conn(uid or ctx.uid()) is not None


def ready() -> bool:
    """Can this server connect Google Drive? It uses the Google app already set up for YouTube."""
    return accounts.can_connect("youtube")


def redirect_uri() -> str:
    return f"{config.PUBLIC_URL}/oauth/drive/callback"


def connect_url() -> str:
    if not ready():
        raise ValueError("Google sign-in isn't set up on this server yet. In Settings, Connected apps, set up YouTube's "
                         "Google app first: Google Drive uses the same Google app.")
    cid, _ = accounts.app_keys("google")
    state = accounts._new_state("drive")
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": cid, "redirect_uri": redirect_uri(), "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})


def _json(r, what):
    if r.status_code >= 400:
        try:
            msg = ((r.json() or {}).get("error") or {}).get("message") or r.text[:200]
        except ValueError:
            msg = r.text[:200]
        raise RuntimeError(f"{what} failed ({r.status_code}): {msg}")
    try:
        return r.json()
    except ValueError:
        raise RuntimeError(f"{what} did not answer with readable data.") from None


def _new_client(timeout: float = 60.0) -> httpx.Client:
    if _transport is not None:
        return httpx.Client(timeout=timeout, transport=_transport)
    return httpx.Client(timeout=timeout)


def connect_finish(code: str, state: str) -> dict:
    """Google sent the browser back with a code: save the sign-in and return the public status."""
    accounts._take_state(state, "drive")
    code = (code or "").split("#")[0]
    if not code:
        raise ValueError("Google did not send a sign-in code. Try again.")
    cid, secret = accounts.app_keys("google")
    if not cid or not secret:
        raise ValueError("Google sign-in isn't set up on this server yet.")
    with _new_client(timeout=40) as c:
        tok = _json(c.post("https://oauth2.googleapis.com/token", data={
            "code": code, "client_id": cid, "client_secret": secret,
            "redirect_uri": redirect_uri(), "grant_type": "authorization_code"}), "Google sign-in")
        if not tok.get("access_token"):
            raise RuntimeError("Google did not return a sign-in.")
        about = _json(c.get(API + "/about", params={"fields": "user"},
                            headers={"Authorization": f"Bearer {tok['access_token']}"}), "Reading the Google account")
    user = (about or {}).get("user") or {}
    uid = ctx.uid()
    old = _read(uid)
    refresh = tok.get("refresh_token") or old.get("refresh_token") or ""
    if not refresh:
        raise ValueError("Google did not return a long-lived sign-in. Remove PeakCut's access in your Google account "
                         "and connect again.")
    data = {**old, "refresh_token": refresh, "access_token": tok["access_token"],
            "expires": time.time() + float(tok.get("expires_in") or 3600) - 60,
            "scope": str(tok.get("scope") or SCOPE), "email": str(user.get("emailAddress") or "")[:200],
            "name": str(user.get("displayName") or "")[:120], "connected_at": time.time(),
            "auto": old.get("auto", True)}
    with _lock:
        _write(uid, data)
    return public_status(uid)


def _token(uid: str, conn: dict = None) -> str:
    """A valid access token, refreshed when it has expired."""
    with _lock:
        conn = conn if conn is not None else _conn(uid)
        if not conn:
            raise RuntimeError("Google Drive is not connected.")
        if conn.get("access_token") and float(conn.get("expires") or 0) > time.time() + 30:
            return conn["access_token"]
        cid, secret = accounts.app_keys("google")
        with _new_client(timeout=40) as c:
            tok = _json(c.post("https://oauth2.googleapis.com/token", data={
                "client_id": cid, "client_secret": secret, "refresh_token": conn["refresh_token"],
                "grant_type": "refresh_token"}), "Refreshing the Google Drive sign-in")
        if not tok.get("access_token"):
            raise RuntimeError("Google Drive needs to be connected again.")
        conn.update(access_token=tok["access_token"], expires=time.time() + float(tok.get("expires_in") or 3600) - 60)
        _write(uid, conn)
        return conn["access_token"]


def _headers(uid: str, conn: dict) -> dict:
    return {"Authorization": f"Bearer {_token(uid, conn)}"}


def set_settings(uid: str = None, patch: dict = None) -> dict:
    uid = uid or ctx.uid()
    with _lock:
        conn = _conn(uid)
        if not conn:
            raise ValueError("Connect Google Drive first.")
        if isinstance((patch or {}).get("auto"), bool):
            conn["auto"] = patch["auto"]
        _write(uid, conn)
    return public_status(uid)


def disconnect(uid: str = None):
    uid = uid or ctx.uid()
    with _lock:
        try:
            _file(uid).unlink(missing_ok=True)
        except OSError:
            pass
        try:
            with db.engine.begin() as c:
                c.execute(sa.delete(db.drive_files).where(db.drive_files.c.user_id == uid))
        except Exception:  # noqa: BLE001 - the connection is gone either way
            pass
    ctx.bump(uid)


# ---------------------------------------------------------------- talking to the Drive API
def _iso(ts) -> str:
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        ts = 0.0
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts > 0 else ""


def _err(r) -> str:
    try:
        d = r.json() or {}
        return str(((d.get("error") or {}).get("message") if isinstance(d.get("error"), dict) else d.get("error")) or r.text[:200])[:200]
    except ValueError:
        return r.text[:200]


def _call(make, what):
    """Run one Drive request, trying again a couple of times when Google is busy or rate limits."""
    last = None
    for n in range(3):
        try:
            r = make()
        except httpx.HTTPError as e:
            last = e
        else:
            if r.status_code in (429, 500, 503):
                last = RuntimeError(f"{what} failed ({r.status_code}): {_err(r)}")
            elif r.status_code >= 400:
                raise RuntimeError(f"{what} failed ({r.status_code}): {_err(r)}")
            else:
                return r
        if n < 2:
            time.sleep(0.3 * (2 ** n))
    raise RuntimeError(f"{what} failed: {last}")


def _folder_id(c: httpx.Client, uid: str, conn: dict, name: str, parent: str = None) -> str:
    q = f"name='{name.replace(chr(39), '')}' and mimeType='{FOLDER_MIME}' and trashed=false"
    if parent:
        q += f" and '{parent}' in parents"
    r = _call(lambda: c.get(API + "/files", params={"q": q, "fields": "files(id,name)", "pageSize": 10},
                             headers=_headers(uid, conn)), "Finding the Drive folder")
    files = (r.json() or {}).get("files") or []
    if files:
        return files[0]["id"]
    if safety.require_external_write("Google Drive folder creation", mocked=_transport is not None) == "dry_run":
        return "dry-run-folder"
    meta = {"name": name, "mimeType": FOLDER_MIME}
    if parent:
        meta["parents"] = [parent]
    r = _call(lambda: c.post(API + "/files", params={"fields": "id"}, json=meta,
                             headers=_headers(uid, conn)), "Creating the Drive folder")
    return (r.json() or {})["id"]


def _date_folders(c: httpx.Client, uid: str, conn: dict, date: str):
    """(date folder id, clips folder id) under PeakCut/<date>, created once and remembered."""
    root = conn.get("root_id") or ""
    if not root:
        root = _folder_id(c, uid, conn, ROOT_NAME)
        conn["root_id"] = root
    cache = conn.setdefault("date_folders", {})
    got = cache.get(date)
    if isinstance(got, list) and len(got) == 2:
        return got[0], got[1]
    day = _folder_id(c, uid, conn, date, root)
    clips = _folder_id(c, uid, conn, "clips", day)
    cache[date] = [day, clips]
    while len(cache) > 30:
        cache.pop(next(iter(cache)))
    return day, clips


def _upload_new(c: httpx.Client, uid: str, conn: dict, name: str, folder: str, mime: str,
                data: bytes = None, path: Path = None):
    size = len(data) if data is not None else path.stat().st_size
    if safety.require_external_write("Google Drive upload", mocked=_transport is not None) == "dry_run":
        return {"id": "dry-run-drive", "size": size}
    start = _call(lambda: c.post(UPLOAD + "/files", params={"uploadType": "resumable", "fields": "id,size"},
                                 json={"name": name, "parents": [folder]},
                                 headers={**_headers(uid, conn), "X-Upload-Content-Type": mime,
                                          "X-Upload-Content-Length": str(size)}), "Starting the Google Drive upload")
    loc = start.headers.get("Location") or start.headers.get("location")
    if not loc:
        raise RuntimeError("Google Drive did not give an upload address.")
    if data is not None:
        r = _call(lambda: c.put(loc, content=data, headers={**_headers(uid, conn), "Content-Type": mime}),
                  "Uploading to Google Drive")
    else:
        def send():
            with path.open("rb") as f:
                return c.put(loc, content=f, headers={**_headers(uid, conn), "Content-Type": mime})
        r = _call(send, "Uploading to Google Drive")
    return r.json() or {}


def _upload_update(c: httpx.Client, uid: str, conn: dict, file_id: str, mime: str, data: bytes):
    if safety.require_external_write("Google Drive update", mocked=_transport is not None) == "dry_run":
        return {"id": file_id, "size": len(data)}
    _call(lambda: c.patch(UPLOAD + f"/files/{file_id}", params={"uploadType": "media"}, content=data,
                          headers={**_headers(uid, conn), "Content-Type": mime}), "Updating the Google Drive file")
    return {"id": file_id, "size": len(data)}


def _put_once(c: httpx.Client, uid: str, conn: dict, date: str, folder_kind: str, name: str, mime: str,
              cache_key: str, data: bytes = None, path: Path = None, file_id: str = "", force: bool = False):
    """Upload one Drive file with an idempotency key: repeating a finished upload returns the saved result."""
    payload_hash = hashlib.sha256(data).hexdigest() if data is not None else workflow.file_sha256(path)[0]
    if not payload_hash and path is not None and Path(path).is_file():
        payload_hash = "size:" + str(Path(path).stat().st_size)
    nonce = secrets.token_hex(4) if force else ""
    ukey = idempotency.make_key("storage_upload", "drive", uid, cache_key, payload_hash, file_id, nonce)
    claim = idempotency.claim("storage_upload", ukey, user_id=uid)
    if claim.get("state") == "succeeded" and isinstance(claim.get("result"), dict) and claim["result"].get("id"):
        return claim["result"]
    if claim.get("state") == "in_progress" and not claim.get("claimed"):
        raise RuntimeError("That Drive upload is already in progress. Try again in a moment.")
    events.emit("external_call_started", user_id=uid, detail=f"Google Drive upload: {folder_kind}")
    try:
        got = _put(c, uid, conn, date, folder_kind, name, mime, data=data, path=path, file_id=file_id)
    except Exception as e:  # noqa: BLE001
        code = errors.classify_exception(e)
        idempotency.finish("storage_upload", ukey, "failed", result={"error_code": code},
                           attempt_id=claim.get("attempt_id", ""))
        events.emit("external_call_finished", user_id=uid, error_code=code,
                    detail=f"Google Drive upload failed: {folder_kind}")
        raise
    idempotency.finish("storage_upload", ukey, "succeeded", result=got, result_ref=str(got.get("id", "")),
                       attempt_id=claim.get("attempt_id", ""))
    events.emit("external_call_finished", user_id=uid, detail=f"Google Drive upload finished: {folder_kind}")
    return got


def _put(c: httpx.Client, uid: str, conn: dict, date: str, folder_kind: str, name: str, mime: str,
         data: bytes = None, path: Path = None, file_id: str = ""):
    """Upload a new file, or update one already there. A folder deleted in Drive is made again once."""
    for attempt in range(2):
        day, clips = _date_folders(c, uid, conn, date)
        folder = clips if folder_kind == "clip" else day
        try:
            if file_id:
                out = _upload_update(c, uid, conn, file_id, mime, data if data is not None else path.read_bytes())
            else:
                out = _upload_new(c, uid, conn, name, folder, mime, data=data, path=path)
            return {**out, "folder_id": folder}
        except RuntimeError as e:
            if attempt == 0 and "404" in str(e):
                conn.pop("date_folders", None)
                conn.pop("root_id", None)
                _write(uid, conn)
                continue
            raise


def _download(c: httpx.Client, uid: str, conn: dict, file_id: str, dest: Path):
    r = _call(lambda: c.get(API + f"/files/{file_id}", params={"alt": "media"},
                            headers=_headers(uid, conn)), "Downloading from Google Drive")
    tmp = dest.with_name(dest.name + ".drv.tmp")
    try:
        tmp.write_bytes(r.content)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- what was uploaded (the record)
def _row_save(uid: str, key: str, date: str, kind: str, name: str, file_id: str, folder_id: str, size: int,
              job_id: str = "", clip_id: str = "", mime_type: str = "", checksum: str = "",
              sync_status: str = "uploaded", folder_path: str = "", permission_verified: bool = False):
    now = time.time()
    vals = {"date": date, "kind": kind, "name": name, "file_id": file_id, "folder_id": folder_id,
            "size": int(size or 0), "job_id": job_id, "clip_id": clip_id, "uploaded_at": now,
            "mime_type": str(mime_type or ""), "checksum": str(checksum or ""),
            "sync_status": str(sync_status or "uploaded"), "folder_path": str(folder_path or "")[:300],
            "permission_verified": bool(permission_verified)}
    with db.engine.begin() as c:
        old = c.execute(sa.select(db.drive_files.c.key).where(
            db.drive_files.c.user_id == uid, db.drive_files.c.key == key)).first()
        if old:
            c.execute(sa.update(db.drive_files).where(db.drive_files.c.user_id == uid,
                                                      db.drive_files.c.key == key).values(**vals))
        else:
            c.execute(sa.insert(db.drive_files).values(user_id=uid, key=key, **vals))


def _rows(uid: str, date: str = None) -> list:
    try:
        with db.engine.connect() as c:
            q = sa.select(db.drive_files).where(db.drive_files.c.user_id == uid)
            if date:
                q = q.where(db.drive_files.c.date == date)
            rows = c.execute(q.order_by(db.drive_files.c.uploaded_at.desc())).all()
    except Exception:  # noqa: BLE001 - before the table exists, nothing was uploaded
        return []
    out = []
    for r in rows:
        m = r._mapping
        out.append({"key": m["key"], "date": m["date"], "kind": m["kind"], "name": m["name"],
                    "file_id": m["file_id"], "folder_id": m["folder_id"], "size": m["size"],
                    "job_id": m["job_id"], "clip_id": m["clip_id"], "uploaded_at": m["uploaded_at"],
                    "uploaded_at_text": _iso(m["uploaded_at"]),
                    "mime_type": m.get("mime_type") or "", "checksum": m.get("checksum") or "",
                    "sync_status": m.get("sync_status") or "uploaded",
                    "folder_path": m.get("folder_path") or "",
                    "permission_verified": bool(m.get("permission_verified"))})
    return out


def file_for(uid: str, key: str):
    return next((r for r in _rows(uid) if r["key"] == key), None)


# ---------------------------------------------------------------- one clip
def clip_key(job_id: str, clip_id: str) -> str:
    return f"clip:{job_id}:{clip_id}"


def clip_date(job: dict, clip: dict) -> str:
    made = clip.get("made_at") or job.get("created") or time.time()
    return time.strftime("%Y-%m-%d", time.localtime(float(made)))


def _recent_dates(today: str = None, count: int = None) -> list:
    """The recent days, oldest first, ending on today: today and the days before it."""
    try:
        end = datetime.date.fromisoformat(today or time.strftime("%Y-%m-%d", time.localtime()))
    except ValueError:
        end = datetime.date.today()
    n = max(1, min(14, int(count or RECENT_DAYS)))
    return [(end - datetime.timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _clip_stem(clip: dict) -> str:
    name = str(clip.get("file") or clip.get("id") or "clip")
    return Path(name).stem or str(clip.get("id") or "clip")


def caption_text(clip: dict) -> str:
    """The clip's post caption as plain text: its title, caption (description) and hashtags. Empty when there is none."""
    title = str(clip.get("title") or clip.get("hook") or "").strip()
    desc = str(clip.get("description") or "").strip()
    tags = clip.get("hashtags") or []
    if not isinstance(tags, (list, tuple)):
        tags = str(tags).split()
    line = " ".join("#" + str(t).lstrip("#") for t in tags if str(t).strip())
    parts = []
    if title:
        parts.append(f"Title: {title}")
    if desc:
        parts.append(f"Caption:\n{desc}")
    if line:
        parts.append(f"Hashtags: {line}")
    return ("\n\n".join(parts) + "\n") if parts else ""


def clip_srt(job: dict, clip: dict) -> str:
    """The clip's on-screen captions as an .srt file, when the video's word times are known. Empty when not."""
    try:
        words_path = Path(job["dir"]) / "words.json"
        if not words_path.is_file():
            return ""
        start, end = float(clip.get("start") or 0), float(clip.get("end") or 0)
        if end <= start:
            return ""
        words = json.loads(words_path.read_text(encoding="utf-8"))
        inside = [w for w in words if start <= float(w.get("s", 0)) < end]
        if not inside:
            return ""
        from . import subtitles
        rel = [dict(w, s=float(w.get("s", 0)) - start, e=float(w.get("e", 0)) - start) for w in inside]
        return subtitles.write_track(rel, format="srt", duration=end - start)
    except Exception:  # noqa: BLE001 - an optional file must never stop the clip upload
        return ""


def upload_clip(uid: str, job: dict, clip: dict, conn: dict = None, force: bool = False) -> dict:
    """Save one finished clip to Google Drive under its date, with its cover image and caption file.

    Already-saved files are skipped unless force. The clip video is required; the cover, caption and subtitle files
    are saved when they exist. Returns the file ids, the date and which parts were uploaded or skipped.
    """
    key = clip_key(job["id"], clip["id"])
    old = file_for(uid, key)
    conn = conn if conn is not None else _conn(uid)
    if not conn:
        raise RuntimeError("Google Drive is not connected.")
    path = Path(job["dir"]) / "clips" / str(clip.get("file") or "")
    date = clip_date(job, clip)
    stem = _clip_stem(clip)
    name = f"{job['id']}-{clip.get('file') or (stem + '.mp4')}"
    mode = safety.require_external_write("Google Drive clip upload", mocked=_transport is not None)
    if mode == "dry_run":
        planned = ["clip"] + (["cover"] if clip.get("cover") else []) + (["caption"] if caption_text(clip) else [])
        return {"key": key, "date": date, "file_id": "", "name": name, "dry_run": True,
                "size": path.stat().st_size if path.is_file() else 0, "uploaded": [], "skipped": True,
                "planned": planned}
    uploaded, skipped = [], []
    with _lock:
        with _new_client() as c:
            if old and not force:
                skipped.append("clip")
            else:
                if not path.is_file():
                    raise RuntimeError("The clip file is not on this computer.")
                got = _put_once(c, uid, conn, date, "clip", name, "video/mp4", key, path=path,
                                file_id=(old["file_id"] if old else ""), force=force)
                _row_save(uid, key, date, "clip", name, got["id"], got.get("folder_id", ""), path.stat().st_size,
                          job_id=job["id"], clip_id=clip["id"])
                uploaded.append("clip")
            # cover image: the clip's own .jpg, in the same date's clips folder
            cover_key = f"cover:{job['id']}:{clip['id']}"
            cover_old = file_for(uid, cover_key)
            cover_name = str(clip.get("cover") or "")
            if cover_name and (force or not cover_old):
                cover_path = Path(job["dir"]) / "clips" / cover_name
                if cover_path.is_file():
                    cname = f"{job['id']}-{cover_name}"
                    data = cover_path.read_bytes()
                    got = _put_once(c, uid, conn, date, "clip", cname, "image/jpeg", cover_key, data=data,
                                    file_id=(cover_old["file_id"] if cover_old else ""), force=force)
                    _row_save(uid, cover_key, date, "cover", cname, got["id"], got.get("folder_id", ""), len(data),
                              job_id=job["id"], clip_id=clip["id"])
                    uploaded.append("cover")
            elif cover_old:
                skipped.append("cover")
            # caption file: title, caption (description) and hashtags as plain text
            cap_key = f"caption:{job['id']}:{clip['id']}"
            cap_old = file_for(uid, cap_key)
            text = caption_text(clip)
            if text and (force or not cap_old):
                cname = f"{job['id']}-{stem}.txt"
                data = text.encode("utf-8")
                got = _put_once(c, uid, conn, date, "clip", cname, "text/plain; charset=utf-8", cap_key, data=data,
                                file_id=(cap_old["file_id"] if cap_old else ""), force=force)
                _row_save(uid, cap_key, date, "caption", cname, got["id"], got.get("folder_id", ""), len(data),
                          job_id=job["id"], clip_id=clip["id"])
                uploaded.append("caption")
            elif cap_old:
                skipped.append("caption")
            # on-screen captions as an .srt file, when the video's word times are known
            srt_key = f"srt:{job['id']}:{clip['id']}"
            srt_old = file_for(uid, srt_key)
            if force or not srt_old:
                srt = clip_srt(job, clip)
                if srt:
                    sname = f"{job['id']}-{stem}.srt"
                    data = srt.encode("utf-8")
                    got = _put_once(c, uid, conn, date, "clip", sname, "application/x-subrip", srt_key, data=data,
                                    file_id=(srt_old["file_id"] if srt_old else ""), force=force)
                    _row_save(uid, srt_key, date, "subtitles", sname, got["id"], got.get("folder_id", ""),
                              len(data), job_id=job["id"], clip_id=clip["id"])
                    uploaded.append("subtitles")
            elif srt_old:
                skipped.append("subtitles")
            # owner-approved brand-kit previews: generated from the owner's own fields, never third-party files
            bk_assets = ((clip.get("brand_kit") or {}).get("assets") or {})
            if isinstance(bk_assets, dict):
                kit_id = str((clip.get("brand_kit") or {}).get("id") or "kit")
                for asset_kind, asset in bk_assets.items():
                    if not isinstance(asset, dict):
                        continue
                    apath = Path(str(asset.get("path") or ""))
                    if not apath.is_file():
                        continue
                    data = apath.read_bytes()
                    if asset.get("sha256") and hashlib.sha256(data).hexdigest() != str(asset.get("sha256")):
                        continue
                    aname = str(asset.get("name") or apath.name)
                    asset_key = f"brandasset:{kit_id}:{aname}"
                    asset_old = file_for(uid, asset_key)
                    if force or not asset_old:
                        dname = f"brand-{kit_id}-{aname}"
                        got = _put_once(c, uid, conn, date, "clip", dname, str(asset.get("mime") or "application/octet-stream"),
                                        asset_key, data=data, file_id=(asset_old["file_id"] if asset_old else ""), force=force)
                        _row_save(uid, asset_key, date, "brand_asset", dname, got["id"], got.get("folder_id", ""),
                                  len(data), job_id=job["id"], clip_id=clip["id"], mime_type=str(asset.get("mime") or ""))
                        uploaded.append("brand_asset")
                    elif asset_old:
                        skipped.append("brand_asset")
    if uploaded:
        _write(uid, conn)
    row = file_for(uid, key) or (old or {})
    size = row.get("size") or (path.stat().st_size if path.is_file() else 0)
    return {"key": key, "date": date, "file_id": row.get("file_id", ""), "name": row.get("name", name),
            "size": size, "uploaded": uploaded, "skipped": not uploaded}


def ensure_local(uid: str, job_id: str, clip_id: str, file_name: str, job_dir: str):
    """The local clip file. If it is gone and Drive has a copy, download it first. None when there is no copy."""
    path = Path(job_dir) / "clips" / file_name
    if path.is_file():
        return path
    row = file_for(uid, clip_key(job_id, clip_id))
    conn = _conn(uid)
    if not row or not row.get("file_id") or not conn:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _lock:
            with _new_client() as c:
                _download(c, uid, conn, row["file_id"], path)
        return path if path.is_file() else None
    except Exception:  # noqa: BLE001 - the post says plainly that the file is missing
        return None


# ---------------------------------------------------------------- owner-configured media folders, checksums and retry-safe registry
def _media_folder(c: httpx.Client, uid: str, conn: dict, folder_path: str) -> str:
    """Find or make a folder path under PeakCut, one part at a time. The connection remembers the ids."""
    root = conn.get("root_id") or ""
    if not root:
        root = _folder_id(c, uid, conn, ROOT_NAME)
        conn["root_id"] = root
    cache = conn.setdefault("media_folders", {})
    parent = root
    for part in [p.strip()[:80] for p in str(folder_path or "").split("/") if p.strip()]:
        ck = parent + "|" + part
        if ck not in cache:
            cache[ck] = _folder_id(c, uid, conn, part, parent)
        parent = cache[ck]
    return parent


def _verify_file(c: httpx.Client, uid: str, conn: dict, file_id: str, size: int) -> tuple:
    """Ask Drive about the file just saved. True only when it exists, is not trashed and has the same size."""
    r = _call(lambda: c.get(API + f"/files/{file_id}", params={
        "fields": "id,size,mimeType,md5Checksum,trashed,permissions(id,role,type)"}, headers=_headers(uid, conn)),
        "Checking the Google Drive file")
    meta = r.json() or {}
    try:
        same_size = int(meta.get("size") or -1) == int(size)
    except (TypeError, ValueError):
        same_size = False
    ok = str(meta.get("id") or "") == str(file_id) and not bool(meta.get("trashed")) and same_size
    perms = meta.get("permissions")
    return ok, bool(ok and isinstance(perms, list) and len(perms) > 0)


def store_media(uid: str, kind: str, name: str, data: bytes = None, path=None, mime: str = "application/octet-stream",
                key: str = "", date: str = None, folder_path: str = "", job_id: str = "", clip_id: str = "") -> dict:
    """Save one campaign, source, clip, thumbnail or report file in the configured Drive folder.

    Idempotent by key and checksum: calling again with the same bytes returns the saved file. A failed upload leaves
    a `failed` row and never removes the local file, so the same call can try again later.
    """
    uid = uid or ctx.uid()
    date = date or time.strftime("%Y-%m-%d", time.localtime())
    _bounds(date)
    key = str(key or f"media:{kind}:{name}")[:160]
    if data is None and path is not None:
        path = Path(path)
        if not path.is_file():
            raise ValueError("The local file is not there, so it cannot be saved to Google Drive.")
        data = path.read_bytes()
    if data is None:
        raise ValueError("Give the file bytes or a local path to save to Google Drive.")
    checksum = hashlib.sha256(data).hexdigest()
    size = len(data)
    old = file_for(uid, key)
    if old and old.get("checksum") == checksum and old.get("file_id") and old.get("sync_status") == "verified":
        return {**old, "ok": True, "cached": True}
    mode = safety.require_external_write("Google Drive upload", mocked=_transport is not None)
    if mode == "dry_run":
        _row_save(uid, key, date, kind, name, "", "", size, job_id=job_id, clip_id=clip_id, mime_type=mime,
                  checksum=checksum, sync_status="pending", folder_path=folder_path, permission_verified=False)
        return {**file_for(uid, key), "ok": True, "dry_run": True}
    conn = _conn(uid)
    if not conn:
        _row_save(uid, key, date, kind, name, "", "", size, job_id=job_id, clip_id=clip_id, mime_type=mime,
                  checksum=checksum, sync_status="failed", folder_path=folder_path, permission_verified=False)
        return {**file_for(uid, key), "ok": False, "error": "Connect Google Drive first (Settings, Storage)."}
    try:
        with _lock:
            with _new_client() as c:
                folder = _media_folder(c, uid, conn, folder_path)
                if old and old.get("file_id"):
                    got = _upload_update(c, uid, conn, old["file_id"], mime, data)
                    file_id = old["file_id"]
                    folder_id = old.get("folder_id") or folder
                else:
                    got = _upload_new(c, uid, conn, name, folder, mime, data=data)
                    file_id = str(got.get("id") or "")
                    folder_id = str(got.get("folder_id") or folder)
                if not file_id:
                    raise RuntimeError("Google Drive did not return a file id.")
                ok, perm_ok = _verify_file(c, uid, conn, file_id, size)
                _write(uid, conn)
        status = "verified" if ok else "failed"
        _row_save(uid, key, date, kind, name, file_id, folder_id, size, job_id=job_id, clip_id=clip_id,
                  mime_type=mime, checksum=checksum, sync_status=status, folder_path=folder_path,
                  permission_verified=perm_ok)
        return {**file_for(uid, key), "ok": ok, "error": "" if ok else "The Drive copy could not be checked."}
    except Exception as e:  # noqa: BLE001 - keep the local file and leave a row the owner can retry
        _row_save(uid, key, date, kind, name, old.get("file_id", "") if old else "", "", size, job_id=job_id,
                  clip_id=clip_id, mime_type=mime, checksum=checksum, sync_status="failed", folder_path=folder_path,
                  permission_verified=False)
        return {**file_for(uid, key), "ok": False, "error": str(e)[:240] or "Google Drive upload failed."}


def retry_media(uid: str, key: str, data: bytes = None, path=None) -> dict:
    """Try a failed or pending Drive file again with the same key and bytes."""
    row = file_for(uid or ctx.uid(), key)
    if not row:
        raise LookupError(key)
    return store_media(uid or ctx.uid(), row["kind"], row["name"], data=data, path=path,
                       mime=row.get("mime_type") or "application/octet-stream", key=key, date=row.get("date"),
                       folder_path=row.get("folder_path") or "", job_id=row.get("job_id") or "",
                       clip_id=row.get("clip_id") or "")


def verified_link(uid: str, key: str) -> str:
    """A Drive web link only when the file upload and its permission check are both verified."""
    row = file_for(uid, key)
    if not row or row.get("sync_status") != "verified" or not row.get("permission_verified") or not row.get("file_id"):
        return ""
    return "https://drive.google.com/file/d/" + str(row["file_id"]) + "/view"


def cleanup_local(uid: str, key: str, local_path, allow_delete: bool = False) -> dict:
    """Remove a local clip only when the owner allows it and a verified, checksum-matching Drive copy exists."""
    row = file_for(uid, key)
    p = Path(local_path)
    if not allow_delete:
        return {"removed": False, "reason": "local cleanup is off"}
    if not row or row.get("sync_status") != "verified" or not row.get("file_id") or not row.get("permission_verified"):
        return {"removed": False, "reason": "no verified Drive copy"}
    if not p.is_file():
        return {"removed": False, "reason": "local file is already gone"}
    if hashlib.sha256(p.read_bytes()).hexdigest() != row.get("checksum"):
        return {"removed": False, "reason": "local file changed since upload"}
    p.unlink()
    return {"removed": True, "reason": ""}


# ---------------------------------------------------------------- the day's data and Excel report
def _bounds(date: str):
    try:
        d = datetime.date.fromisoformat(date)
    except ValueError:
        raise ValueError("Use a date like 2026-12-16.") from None
    t = time.mktime((d.year, d.month, d.day, 0, 0, 0, 0, 0, -1))
    nxt = d + datetime.timedelta(days=1)
    e = time.mktime((nxt.year, nxt.month, nxt.day, 0, 0, 0, 0, 0, -1))
    return t, e


def _within(t, start, end) -> bool:
    try:
        t = float(t or 0)
    except (TypeError, ValueError):
        return False
    return start <= t < end


def _text_time(ts) -> str:
    try:
        ts = float(ts or 0)
    except (TypeError, ValueError):
        ts = 0.0
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts > 0 else ""


def day_report(uid: str, date: str) -> dict:
    """Everything PeakCut knows about one date: counts, lists, and the sheets of the Excel report."""
    start, end = _bounds(date)
    now = time.time()
    with ctx.as_user(uid):
        # creators
        all_creators = creators.all_creators()
        creators_today = [c for c in all_creators if _within(c.get("created"), start, end)]
        creator_rows = [{"id": c.get("id", ""), "name": c.get("name", ""), "added": c.get("created") or 0,
                         "channel": c.get("channel", ""), "campaign": c.get("campaign_name", ""),
                         "added_text": _text_time(c.get("created"))} for c in all_creators]
        # accounts
        try:
            accs = accounts.list_accounts()
        except Exception:  # noqa: BLE001
            accs = []
        accs_today = [a for a in accs if _within(a.get("added"), start, end)]
        account_rows = [{"platform": a.get("platform", ""), "name": a.get("name", ""), "added": a.get("added") or 0,
                         "added_text": _text_time(a.get("added"))} for a in accs]
        # campaigns: the public list, the saved scores, and My campaigns (followed)
        cst = campaigns.status()
        try:
            campaigns_found = len(campaigns.listing())
        except Exception:  # noqa: BLE001
            campaigns_found = int(cst.get("count") or 0)
        try:
            from . import campaign_intel
            saved = campaign_intel.saved(limit=200)
        except Exception:  # noqa: BLE001
            saved = []
        saved_rows = []
        for r in saved:
            rec = r.get("record") if isinstance(r.get("record"), dict) else {}
            saved_rows.append({"key": r.get("key", ""), "title": r.get("title", ""), "source": r.get("source", ""),
                               "verification": r.get("verification", ""), "score": r.get("score"),
                               "first_seen": r.get("first_seen") or 0, "last_checked_text": r.get("last_checked_text", ""),
                               "url": rec.get("url") or rec.get("source_url") or ""})
        new_campaigns = [r for r in saved_rows if _within(r["first_seen"], start, end)]
        try:
            mine_camps = creators.lib_all()
        except Exception:  # noqa: BLE001
            mine_camps = []
        followed_today = [e for e in mine_camps if _within(e.get("added"), start, end)]
        my_keys = {e.get("key") for e in mine_camps}
        # videos and clips
        try:
            all_jobs = jobs.list_jobs()
        except Exception:  # noqa: BLE001
            all_jobs = []
        videos_today = [j for j in all_jobs if _within(j.get("created"), start, end)]
        rows_for_day = _rows(uid, date)
        uploaded_clips = [f for f in rows_for_day if f["kind"] == "clip"]
        uploaded_keys = {f["key"] for f in uploaded_clips}
        cover_keys = {f["key"] for f in rows_for_day if f["kind"] == "cover"}
        caption_keys = {f["key"] for f in rows_for_day if f["kind"] == "caption"}
        clip_rows = []
        for j in all_jobs:
            for k in j.get("clips") or []:
                if k.get("status") == "done" and _within(k.get("made_at") or j.get("created"), start, end):
                    key = clip_key(j["id"], k["id"])
                    clip_rows.append({"key": key, "job": j["id"], "clip": k["id"],
                                      "title": k.get("title") or k.get("hook") or "", "score": k.get("score"),
                                      "file": k.get("file", ""), "made_at": k.get("made_at") or j.get("created") or 0,
                                      "made_at_text": _text_time(k.get("made_at") or j.get("created")),
                                      "uploaded": key in uploaded_keys,
                                      "drive_file": next((f["file_id"] for f in uploaded_clips if f["key"] == key), ""),
                                      "cover_saved": f"cover:{j['id']}:{k['id']}" in cover_keys,
                                      "caption_saved": f"caption:{j['id']}:{k['id']}" in caption_keys})
        # posts
        try:
            post_rows_all = posting.queue(limit=200)
        except Exception:  # noqa: BLE001
            post_rows_all = []
        posted_today = [p for p in post_rows_all if p.get("status") == "posted" and _within(p.get("posted_at"), start, end)]
        waiting = [p for p in post_rows_all if p.get("status") in posting.OPEN]
        failed = [p for p in post_rows_all if p.get("status") == "failed"]
        planned_today = [p for p in waiting if _within(p.get("due_at"), start, end)]
        post_rows = [{"id": p.get("id", ""), "title": p.get("title", ""), "creator": p.get("creator_name", ""),
                      "account": p.get("account_name", ""), "platform": p.get("platform", ""),
                      "status": p.get("status", ""), "due_at": p.get("due_at") or 0,
                      "posted_at": p.get("posted_at") or 0,
                      "when_text": _text_time(p.get("posted_at") if p.get("status") == "posted" else p.get("due_at")),
                      "url": p.get("url") or "", "error": p.get("error") or ""} for p in post_rows_all]
        # last 14 days, for the graph sheet
        try:
            history = posting.overview().get("daily") or []
        except Exception:  # noqa: BLE001
            history = []
    summary = {
        "date": date, "generated_at": now, "generated_at_text": _iso(now),
        "campaigns_found": campaigns_found, "campaigns_new": len(new_campaigns),
        "campaigns_followed": len(mine_camps), "campaigns_followed_today": len(followed_today),
        "campaigns_last_checked": cst.get("last_checked_text", ""),
        "creators_found": len(all_creators), "creators_found_today": len(creators_today),
        "videos_generated": len(videos_today),
        "clips_generated": len(clip_rows), "clips_uploaded": len(uploaded_clips),
        "clip_covers_uploaded": sum(1 for c in clip_rows if c["cover_saved"]),
        "clip_captions_uploaded": sum(1 for c in clip_rows if c["caption_saved"]),
        "clips_posted_today": len(posted_today), "clips_waiting": len(waiting),
        "clips_failed": len(failed), "posts_planned_today": len(planned_today),
        "accounts_connected": len(accs), "accounts_created_today": len(accs_today),
    }
    sheets = [
        ("Summary", [["Measure", "Count"], ["Date", date],
                     ["Campaigns found (Content Rewards list)", summary["campaigns_found"]],
                     ["New campaigns checked today", summary["campaigns_new"]],
                     ["Campaigns followed (My campaigns)", summary["campaigns_followed"]],
                     ["Campaigns added today", summary["campaigns_followed_today"]],
                     ["Creators found", summary["creators_found"]], ["Creators added today", summary["creators_found_today"]],
                     ["Videos generated today", summary["videos_generated"]],
                     ["Clips generated today", summary["clips_generated"]],
                     ["Clips saved to Google Drive", summary["clips_uploaded"]],
                     ["Clip covers saved to Google Drive", summary["clip_covers_uploaded"]],
                     ["Clip caption files saved to Google Drive", summary["clip_captions_uploaded"]],
                     ["Clips posted today", summary["clips_posted_today"]],
                     ["Clips waiting to post", summary["clips_waiting"]],
                     ["Clips failed", summary["clips_failed"]],
                     ["Posts planned today", summary["posts_planned_today"]],
                     ["Accounts connected", summary["accounts_connected"]],
                     ["Accounts added today", summary["accounts_created_today"]],
                     ["Campaigns last checked", summary["campaigns_last_checked"]],
                     ["Report made", summary["generated_at_text"]]]),
        ("Campaigns", [["Title", "Source", "Verification", "Score", "Last checked", "URL", "In My campaigns"]] +
         [[r["title"], r["source"], r["verification"], r["score"], r["last_checked_text"], r["url"],
           "Yes" if r["key"] in my_keys or any(e.get("id") and e.get("id") == r["key"].split(":")[-1] for e in mine_camps) else "No"]
          for r in saved_rows]),
        ("My campaigns", [["Name", "Pay per 1K views", "Set up", "Added", "Link"]] +
         [[e.get("name", ""), e.get("rate", 0), "Yes" if e.get("ready", True) else "No",
           _text_time(e.get("added")), e.get("url", "")] for e in mine_camps]),
        ("Creators", [["Name", "Added", "Channel", "Campaign in use"]] +
         [[c["name"], c["added_text"], c["channel"], c["campaign"]] for c in creator_rows]),
        ("Clips", [["Clip", "Title", "Video", "Score", "Made", "Saved to Drive", "Drive file", "Cover saved", "Caption saved"]] +
         [[c["clip"], c["title"], c["job"], c["score"], c["made_at_text"],
           "Yes" if c["uploaded"] else "No", c["drive_file"],
           "Yes" if c["cover_saved"] else "No", "Yes" if c["caption_saved"] else "No"] for c in clip_rows]),
        ("Posts", [["Title", "Creator", "Account", "Platform", "Status", "When", "URL", "Problem"]] +
         [[p["title"], p["creator"], p["account"], p["platform"], p["status"], p["when_text"], p["url"], p["error"][:300]]
          for p in post_rows]),
        ("Accounts", [["Platform", "Name", "Added"]] +
         [[a["platform"], a["name"], a["added_text"]] for a in account_rows]),
        ("Last 14 days", [["Day", "Clips made", "Clips posted", "Views"]] +
         [[h.get("day", ""), h.get("clips", 0), h.get("posted", 0), h.get("views", 0)] for h in history]),
    ]
    report = {"summary": summary, "campaigns": saved_rows, "my_campaigns": [
        {"key": e.get("key", ""), "name": e.get("name", ""), "rate": e.get("rate", 0),
         "ready": bool(e.get("ready", True)), "added": e.get("added") or 0, "url": e.get("url", "")} for e in mine_camps],
        "creators": creator_rows, "clips": clip_rows, "posts": post_rows, "accounts": account_rows,
        "last_14_days": history, "sheets": sheets}
    try:
        from . import autonomy
        report["sheets"] = autonomy.extend_sheets(uid, date, report, sheets, now)
    except Exception:  # noqa: BLE001 - an extra report sheet must not stop the existing sync
        pass
    return report


def _stamp(report: dict) -> str:
    s = {k: v for k, v in report["summary"].items() if k not in ("generated_at", "generated_at_text")}
    body = {"s": s, "c": [c["key"] for c in report["clips"]],
            "p": [(p["id"], p["status"], p["url"]) for p in report["posts"]]}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def sync_day(uid: str = None, date: str = None, force: bool = False) -> dict:
    """Save every clip of the date that is not on Drive yet, then update that day's data and Excel report."""
    uid = uid or ctx.uid()
    date = date or time.strftime("%Y-%m-%d", time.localtime())
    _bounds(date)                                  # a bad date is refused before any network call
    with _lock:
        conn = _conn(uid)
    if not conn:
        raise ValueError("Connect Google Drive first (Settings, Storage).")
    if safety.dry_run_mode():
        report = day_report(uid, date)
        return {"ok": True, "dry_run": True, "date": date, "uploaded_clips": 0, "skipped_clips": 0,
                "errors": [], "summary": report["summary"], "drive": public_status(uid)}
    safety.require_external_write("Google Drive sync", mocked=_transport is not None)
    uploaded, skipped, errs = 0, 0, []
    try:
        with ctx.as_user(uid):
            try:
                all_jobs = jobs.list_jobs()
            except Exception:  # noqa: BLE001
                all_jobs = []
            for j in all_jobs:
                for k in j.get("clips") or []:
                    if k.get("status") != "done":
                        continue
                    if clip_date(j, k) != date:
                        continue
                    key = clip_key(j["id"], k["id"])
                    had = bool(file_for(uid, key))
                    path = Path(j["dir"]) / "clips" / str(k.get("file") or "")
                    if not path.is_file() and not had:
                        continue                    # only on Drive already, or gone: the report still counts it
                    try:
                        with _lock:
                            got = upload_clip(uid, j, k, conn=conn, force=force)
                            _write(uid, conn)
                        if "clip" in (got.get("uploaded") or []):
                            uploaded += 1
                        else:
                            skipped += 1
                    except Exception as e:  # noqa: BLE001 - one clip must not stop the rest or the report
                        errs.append(f"{k.get('title') or k.get('id')}: {str(e)[:160]}")
            with _lock:
                conn = _conn(uid) or conn
            report = day_report(uid, date)
            stamp = _stamp(report)
            prev = (conn.get("reported") or {}).get(date)
            data_row = file_for(uid, f"daily:{date}:data")
            report_row = file_for(uid, f"daily:{date}:report")
            if force or prev != stamp or not data_row or not report_row:
                payload = json.dumps(report, indent=1, default=str).encode("utf-8")
                book = xlsx.build(report["sheets"])
                with _lock:
                    with _new_client() as c:
                        got_data = _put_once(c, uid, conn, date, "data", "daily-data.json", "application/json",
                                             f"daily:{date}:data", data=payload,
                                             file_id=(data_row["file_id"] if data_row else ""), force=force)
                        got_book = _put_once(c, uid, conn, date, "data", "report.xlsx",
                                             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                             f"daily:{date}:report", data=book,
                                             file_id=(report_row["file_id"] if report_row else ""), force=force)
                    _row_save(uid, f"daily:{date}:data", date, "data", "daily-data.json", got_data["id"],
                              got_data.get("folder_id", ""), len(payload))
                    _row_save(uid, f"daily:{date}:report", date, "report", "report.xlsx", got_book["id"],
                              got_book.get("folder_id", ""), len(book))
                    conn.setdefault("reported", {})[date] = stamp
                    conn["last_sync"] = time.time()
                    conn["last_error"] = "; ".join(errs)[:300]
                    _write(uid, conn)
            else:
                with _lock:
                    conn["last_sync"] = time.time()
                    conn["last_error"] = "; ".join(errs)[:300]
                    _write(uid, conn)
            ctx.bump(uid)
    except Exception as e:  # noqa: BLE001 - remember why so the dashboard can say it plainly
        with _lock:
            c2 = _read(uid) or {}
            c2["last_error"] = str(e)[:300]
            try:
                _write(uid, c2)
            except OSError:
                pass
        raise
    return {"ok": not errs, "date": date, "uploaded_clips": uploaded, "skipped_clips": skipped,
            "errors": errs, "summary": report["summary"], "drive": public_status(uid)}


def _sync_quiet(uid: str, date: str, force: bool = False):
    try:
        with _lock:
            conn = _conn(uid)
        if not conn:
            return
        sync_day(uid, date, force=force)
    except Exception:  # noqa: BLE001 - one failed day is retried on the next loop
        pass


def sync_due():
    """The background check: save today and recent days only, for every connected account.

    The first sync after connecting saves today and the last RECENT_DAYS days (default 3), never old clips.
    Later syncs save today and any days missed since the last check, at most the last 7 days.
    """
    today = time.strftime("%Y-%m-%d", time.localtime())
    try:
        users = [p.name for p in config.USERS_DIR.iterdir() if p.is_dir() and (p / "drive.json").is_file()]
    except OSError:
        return []
    out = []
    for uid in users:
        try:
            with _lock:
                conn = _conn(uid)
            if not conn or not conn.get("auto", True):
                continue
            last = str(conn.get("last_day") or "")
            if not last:
                days = _recent_dates(today, RECENT_DAYS)        # first sync: today + last few days only
            else:
                days = [today]
                if last != today:
                    try:
                        start = datetime.date.fromisoformat(last) + datetime.timedelta(days=1)
                        end = datetime.date.fromisoformat(today)
                        oldest = end - datetime.timedelta(days=6)   # never look back more than 7 days
                        d = max(start, oldest)
                        while d < end:
                            days.insert(0, d.isoformat())
                            d += datetime.timedelta(days=1)
                    except ValueError:
                        pass
            for day in days:
                _sync_quiet(uid, day, force=(day != today))
            with _lock:
                conn = _conn(uid) or conn
                conn["last_day"] = today
                _write(uid, conn)
            out.append({"user": uid, "days": days})
        except Exception:  # noqa: BLE001
            pass
    return out


# ---------------------------------------------------------------- background work
def on_clip_ready(job: dict, clip: dict):
    """A clip just finished: save it to Drive in the background when it is connected and automatic saving is on."""
    uid = job.get("user") or ctx.uid_or_none()
    if not uid or clip.get("status") != "done":
        return
    with _lock:
        conn = _conn(uid)
    if not conn or not conn.get("auto", True):
        return

    def run():
        with ctx.as_user(uid):
            try:
                with _lock:
                    c = _conn(uid)
                    if not c:
                        return
                    upload_clip(uid, job, clip, conn=c)
                    _write(uid, c)
                ctx.bump(uid)
            except Exception as e:  # noqa: BLE001 - said on the Storage page; the day's sync tries again
                with _lock:
                    c = _read(uid) or {}
                    c["last_error"] = str(e)[:300]
                    try:
                        _write(uid, c)
                    except OSError:
                        pass
    threading.Thread(target=run, daemon=True, name="drive-clip").start()


def start():
    """Save clips when they finish, and sync each day in the background. Called once at startup."""
    global _started
    if _started:
        return
    _started = True
    if on_clip_ready not in jobs.on_clip_ready:
        jobs.on_clip_ready.append(on_clip_ready)
    if not ON:
        return

    def loop():
        time.sleep(5)
        while True:
            try:
                sync_due()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(EVERY)
    threading.Thread(target=loop, daemon=True, name="drive-sync").start()


# ---------------------------------------------------------------- for the dashboard
def public_status(uid: str = None) -> dict:
    """Safe status for the Storage page: never a token or a secret."""
    uid = uid or ctx.uid()
    try:
        conn = _read(uid) if _file(uid).is_file() else {}
    except Exception:  # noqa: BLE001
        conn = {}
    rows = _rows(uid)
    today = time.strftime("%Y-%m-%d", time.localtime())
    return {"connected": bool(conn.get("refresh_token")), "email": conn.get("email", ""),
            "name": conn.get("name", ""), "auto": bool(conn.get("auto", True)), "root": ROOT_NAME,
            "folder": f"{ROOT_NAME}/{today}", "last_sync": conn.get("last_sync") or 0,
            "last_sync_text": _iso(conn.get("last_sync") or 0), "last_error": conn.get("last_error", ""),
            "uploaded": len(rows), "uploaded_today": sum(1 for r in rows if r["date"] == today),
            "ready": ready(), "enabled": ON, "every": EVERY, "recent_days": RECENT_DAYS,
            "scope": SCOPE, "redirect": redirect_uri()}
