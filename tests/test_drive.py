"""Google Drive storage: connect, save clips and daily reports into date folders, the Excel report, and fetching a
clip back from Drive when the local file is gone. The Drive API is a small stand-in here, so nothing leaves this
machine."""
import datetime
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-drive-")
os.environ.update(DATABASE_URL="", PEAKCUT_ACCOUNTS="0", PEAKCUT_PUBLIC_URL="http://127.0.0.1:8765",
                  PEAKCUT_AI_KEY="", PEAKCUT_AI_MODELS="", PEAKCUT_AI_KEY_FILE="", PEAKCUT_AI_BASE_URL="",
                  PEAKCUT_AI_PROVIDER="", PEAKCUT_AGENT_ACCESS="0", PEAKCUT_FETCH_MODEL="0", PEAKCUT_UPDATE_CHECK="0",
                  PEAKCUT_CAMPAIGN_REFRESH="0", PEAKCUT_DRIVE_SYNC="0",
                  GOOGLE_CLIENT_ID="test-client-id.apps.googleusercontent.com", GOOGLE_CLIENT_SECRET="test-secret")
sys.path.insert(0, ".")
import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from studio import accounts, approvals, auth, campaign_intel as ci, config, creators, crypto, ctx, db, drive, jobs, posting, server  # noqa: E402

db.init()
fails = []


def check(name, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}"))
    ok or fails.append(name)


USER = auth.local_user().id
NOW = time.time()
TODAY = time.strftime("%Y-%m-%d", time.localtime(NOW))


class FakeDrive:
    """Just enough of Google's sign-in and Drive API: folders, resumable uploads, updates and downloads."""

    def __init__(self):
        self.folders = {}
        self.files = {}
        self.sessions = {}
        self.n = 0

    def _new_id(self, prefix):
        self.n += 1
        return f"{prefix}{self.n}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        return self.handle(request)

    def handle(self, request):
        path, method = request.url.path, request.method
        if path == "/token":
            form = parse_qs(request.content.decode("utf-8", "replace"))
            if form.get("grant_type") == ["authorization_code"]:
                return httpx.Response(200, json={"access_token": "access-1", "refresh_token": "refresh-1",
                                                 "expires_in": 3600, "scope": drive.SCOPE})
            return httpx.Response(200, json={"access_token": "access-2", "expires_in": 3600})
        if path == "/drive/v3/about":
            return httpx.Response(200, json={"user": {"emailAddress": "owner@example.com", "displayName": "Owner"}})
        if path == "/drive/v3/files" and method == "GET":
            q = request.url.params.get("q", "")
            m = re.search(r"name='([^']*)'", q)
            name = m.group(1) if m else ""
            pm = re.search(r"'([^']+)' in parents", q)
            parent = pm.group(1) if pm else None
            if "mimeType='application/vnd.google-apps.folder'" in q:
                rows = [{"id": fid, "name": f["name"]} for fid, f in self.folders.items()
                        if f["name"] == name and (parent is None or parent in f["parents"])]
            else:
                rows = [{"id": fid, "name": f["name"]} for fid, f in self.files.items()
                        if f["name"] == name and (parent is None or parent in f["parents"])]
            return httpx.Response(200, json={"files": rows})
        if path == "/drive/v3/files" and method == "POST":
            meta = json.loads(request.content or b"{}")
            fid = self._new_id("f")
            self.folders[fid] = {"name": meta.get("name", ""), "parents": meta.get("parents") or []}
            return httpx.Response(200, json={"id": fid})
        if path == "/upload/drive/v3/files" and method == "POST":
            meta = json.loads(request.content or b"{}")
            sid = self._new_id("s")
            self.sessions[sid] = {"name": meta.get("name", ""), "parents": meta.get("parents") or [],
                                  "mime": request.headers.get("x-upload-content-type", "application/octet-stream")}
            return httpx.Response(200, headers={"Location": f"https://upload.example/session/{sid}"}, json={})
        if path.startswith("/session/") and method == "PUT":
            sid = path.rsplit("/", 1)[-1]
            meta = self.sessions[sid]
            data = request.read()
            fid = self._new_id("d")
            self.files[fid] = {**meta, "content": data}
            return httpx.Response(200, json={"id": fid, "size": len(data)})
        if path.startswith("/upload/drive/v3/files/") and method == "PATCH":
            fid = path.rsplit("/", 1)[-1]
            data = request.read()
            self.files[fid]["content"] = data
            return httpx.Response(200, json={"id": fid, "size": len(data)})
        if path.startswith("/drive/v3/files/") and method == "GET":
            fid = path.rsplit("/", 1)[-1]
            if fid not in self.files:
                return httpx.Response(404, json={"error": {"message": "File not found"}})
            f = self.files[fid]
            return httpx.Response(200, content=f["content"], headers={"Content-Type": f["mime"]})
        return httpx.Response(404, json={"error": {"message": "not found"}})


fake = FakeDrive()
drive._transport = httpx.MockTransport(fake)
BASE = "http://127.0.0.1:8765"
cl = TestClient(server.app, base_url=BASE, follow_redirects=False)

# ---- before connecting
with ctx.as_user(USER):
    st = drive.public_status()
check("before connecting: not connected, Google app ready", (st["connected"], st["ready"], st["auto"]), (False, True, True))
with ctx.as_user(USER):
    try:
        drive.sync_day(force=True)
        refused = False
    except ValueError as e:
        refused = "Connect Google Drive first" in str(e)
check("saving without a connection asks to connect first", refused, True)

# ---- connecting: sign-in address asks only for drive.file
with ctx.as_user(USER):
    url = drive.connect_url()
q = parse_qs(urlparse(url).query)
check("the connect address is Google's sign-in with the drive.file permission only",
      ("accounts.google.com" in url, q["scope"], q["redirect_uri"], q["access_type"], q["prompt"]),
      (True, [drive.SCOPE], [f"{BASE}/oauth/drive/callback"], ["offline"], ["consent"]))
with ctx.as_user(USER):
    st = drive.connect_finish("code-1", q["state"][0])
check("connecting saves the account and says it is connected", (st["connected"], st["email"], st["ready"]), (True, "owner@example.com", True))
raw = json.loads((config.user_dir(USER) / "drive.json").read_text(encoding="utf-8"))
check("sign-in tokens are encrypted on disk, never plain text",
      (crypto.is_encrypted(raw["refresh_token"]), crypto.is_encrypted(raw["access_token"]),
       "refresh-1" not in (config.user_dir(USER) / "drive.json").read_text(encoding="utf-8")), (True, True, True))

# ---- the API routes
r = cl.get("/api/drive")
body = r.json()
check("the dashboard gets the Drive status without any token", (r.status_code, body["connected"], body["email"],
                                                                 "refresh-1" not in r.text and "access-1" not in r.text), (200, True, "owner@example.com", True))
r = cl.put("/api/drive", json={"auto": False}, headers={"Origin": BASE})
check("automatic saving can be turned off and on", (r.status_code, r.json()["auto"]), (200, False))
cl.put("/api/drive", json={"auto": True}, headers={"Origin": BASE})
r = cl.get("/oauth/drive/start")
check("the Connect button sends the browser to Google", (r.status_code, "accounts.google.com" in r.headers.get("location", ""),
                                                         "drive.file" in r.headers.get("location", "")), (303, True, True))

# ---- a day's data: one creator, one followed campaign, one clip, one post, one account
with ctx.as_user(USER):
    cr = creators.create({"name": "Tester"})
    creators.lib_add({"name": "Brand deal", "rate": 2.0, "brief": "Use #ad"})
    ci.save([ci.from_content_rewards({"id": "11111111-1111-1111-1111-111111111111", "title": "Big brand",
                                      "brand": "Big", "rate": 4.0, "platforms": ["TikTok"], "verified": True,
                                      "url": "https://example.invalid/c/1", "about": "Cut it."}, now=NOW)])

job_id = "job12345678"
job_dir = Path(os.environ["PEAKCUT_DATA"]) / "jobs" / job_id
(job_dir / "clips").mkdir(parents=True, exist_ok=True)
clip_bytes = b"fake-mp4-data-for-drive-test"
cover_bytes = b"fake-jpg-cover-for-drive-test"
(job_dir / "clips" / "clip1.mp4").write_bytes(clip_bytes)
(job_dir / "clips" / "clip1.jpg").write_bytes(cover_bytes)
(job_dir / "words.json").write_text(json.dumps([{"w": "Big", "s": 1.0, "e": 1.4}, {"w": "play", "s": 2.0, "e": 2.4}]), encoding="utf-8")
BK_ID = "bk-0123456789ab"
asset_bytes = b"fake-png-preview-for-drive-test"
asset_dir = Path(os.environ["PEAKCUT_DATA"]) / "brand_assets" / BK_ID
asset_dir.mkdir(parents=True, exist_ok=True)
asset_path = asset_dir / "avatar.png"
asset_path.write_bytes(asset_bytes)
job = {"id": job_id, "user": USER, "kind": "url", "creator": cr["id"], "dir": str(job_dir), "created": NOW,
       "title": "Test video", "width": 1080, "height": 1920,
       "clips": [{"id": "clip1", "status": "done", "file": "clip1.mp4", "cover": "clip1.jpg",
                  "title": "Big play", "score": 88, "made_at": NOW, "hook": "Big play", "description": "Nice",
                  "hashtags": ["ad"], "start": 0, "end": 20,
                  "brand_kit": {"id": BK_ID, "version": 1, "hash": "abc", "rules_version": 1, "rules_hash": "def",
                                "assets": {"avatar.png": {"name": "avatar.png", "path": str(asset_path),
                                                              "sha256": hashlib.sha256(asset_bytes).hexdigest(),
                                                              "mime": "image/png"}}}}]}
post_rows = [
    {"id": "p1", "title": "Big play", "creator_name": "Tester", "account_name": "My Channel", "platform": "youtube",
     "status": "posted", "posted_at": NOW, "due_at": NOW, "url": "https://youtu.be/x", "error": "", "creator": cr["id"]},
    {"id": "p2", "title": "Next one", "creator_name": "Tester", "account_name": "My Channel", "platform": "youtube",
     "status": "scheduled", "posted_at": 0, "due_at": NOW + 3600, "url": "", "error": "", "creator": cr["id"]},
]
real_jobs, real_accs = jobs.list_jobs, accounts.list_accounts
real_queue, real_overview = posting.queue, posting.overview
jobs.list_jobs = lambda: [job]
accounts.list_accounts = lambda: [{"id": "yt_1", "platform": "youtube", "label": "YouTube", "name": "My Channel",
                                   "added": NOW, "detail": ""}]
posting.queue = lambda limit=200: post_rows
posting.overview = lambda: {"daily": [{"day": TODAY, "clips": 1, "posted": 1, "views": 25}]}

# the public list: no network, a small stand-in
import studio.campaigns as camps  # noqa: E402
real_listing, real_status = camps.listing, camps.status
camps.listing = lambda: [{"id": "11111111-1111-1111-1111-111111111111", "title": "Big brand"}]
camps.status = lambda: {"last_checked_text": "2026-12-16T10:00:00Z", "count": 1}

with ctx.as_user(USER):
    res = drive.sync_day(date=TODAY, force=True)
s = res["summary"]
check("the day's sync saves the clip, the data and the Excel report", (res["ok"], res["uploaded_clips"], res["skipped_clips"]),
      (True, 1, 0))
check("the report counts campaigns, creators, clips, posts and accounts",
      (s["campaigns_found"], s["campaigns_new"], s["campaigns_followed_today"], s["creators_found_today"],
       s["clips_generated"], s["clips_uploaded"], s["clips_posted_today"], s["clips_waiting"], s["accounts_created_today"]),
      (1, 1, 1, 1, 1, 1, 1, 1, 1))

# folders and files in the stand-in Drive
by_name = {f["name"]: fid for fid, f in fake.folders.items()}
check("one folder for each date, inside PeakCut, with a clips folder", ("PeakCut" in by_name, TODAY in by_name, "clips" in by_name), (True, True, True))
root_id = by_name["PeakCut"]
day_id = next(fid for fid, f in fake.folders.items() if f["name"] == TODAY)
clips_id = next(fid for fid, f in fake.folders.items() if f["name"] == "clips")
check("the date folder sits inside PeakCut and clips inside the date", (fake.folders[day_id]["parents"], fake.folders[clips_id]["parents"]),
      ([root_id], [day_id]))
fnames = {f["name"]: f for f in fake.files.values()}
clip_file = fnames.get(f"{job_id}-clip1.mp4")
check("the clip is saved in that date's clips folder", (clip_file is not None, clip_file and clip_file["parents"], clip_file and clip_file["content"]),
      (True, [clips_id], clip_bytes))
cover_file = fnames.get(f"{job_id}-clip1.jpg")
cap_file = fnames.get(f"{job_id}-clip1.txt")
srt_file = fnames.get(f"{job_id}-clip1.srt")
cap_text = cap_file["content"].decode("utf-8") if cap_file else ""
srt_text = srt_file["content"].decode("utf-8") if srt_file else ""
check("the clip's cover image is saved in the same date's clips folder",
      (cover_file is not None, cover_file and cover_file["parents"], cover_file and cover_file["content"],
       cover_file and cover_file["mime"]), (True, [clips_id], cover_bytes, "image/jpeg"))
check("the clip's caption file holds its title, caption and hashtags",
      (cap_file is not None, cap_file and cap_file["parents"], "Title: Big play" in cap_text, "Caption:" in cap_text,
       "Nice" in cap_text, "Hashtags: #ad" in cap_text), (True, [clips_id], True, True, True, True))
check("the clip's subtitle captions are saved as an .srt file",
      (srt_file is not None, srt_file and srt_file["parents"], "00:00:01,000 --> 00:00:01,400" in srt_text, "Big" in srt_text),
      (True, [clips_id], True, True))
check("cover and caption files are recorded for the clip in the database",
      (drive.file_for(USER, f"cover:{job_id}:clip1")["name"], drive.file_for(USER, f"caption:{job_id}:clip1")["name"],
       drive.file_for(USER, f"srt:{job_id}:clip1")["name"]),
      (f"{job_id}-clip1.jpg", f"{job_id}-clip1.txt", f"{job_id}-clip1.srt"))
data_file = fnames.get("daily-data.json")
book_file = fnames.get("report.xlsx")
check("the day's data and Excel report are in the date folder", (data_file is not None, book_file is not None,
                                                                 data_file and data_file["parents"], book_file and book_file["parents"]),
      (True, True, [day_id], [day_id]))
report_json = json.loads(data_file["content"].decode("utf-8"))
check("the saved data has the counts and lists", (report_json["summary"]["clips_generated"], len(report_json["clips"]),
                                                  len(report_json["posts"]), len(report_json["creators"]),
                                                  report_json["summary"]["clip_covers_uploaded"],
                                                  report_json["summary"]["clip_captions_uploaded"]), (1, 1, 2, 1, 1, 1))
z = zipfile.ZipFile(io.BytesIO(book_file["content"]))
wb = z.read("xl/workbook.xml").decode("utf-8")
summary_xml = z.read("xl/worksheets/sheet1.xml").decode("utf-8")
check("the Excel workbook opens as a zip with all its sheets", z.testzip() is None and all(
    n in wb for n in ("Summary", "Campaigns", "My campaigns", "Creators", "Clips", "Posts", "Accounts", "Last 14 days")), True)
check("the Summary sheet has the day's counts in words", all(x in summary_xml for x in (
    "Campaigns found", "Clips posted today", "Creators added today", "Clips saved to Google Drive", TODAY)), True)
asset_file = fnames.get(f"brand-{BK_ID}-avatar.png")
check("owner-approved brand-kit preview is saved in the date's clips folder",
      (asset_file is not None, asset_file and asset_file["parents"], asset_file and asset_file["content"],
       asset_file and asset_file["mime"]), (True, [clips_id], asset_bytes, "image/png"))
check("brand-kit preview file is recorded by kit and name",
      (drive.file_for(USER, f"brandasset:{BK_ID}:avatar.png")["name"],
       drive.file_for(USER, f"brandasset:{BK_ID}:avatar.png")["kind"]),
      (f"brand-{BK_ID}-avatar.png", "brand_asset"))
check("files are recorded in the database", (drive.file_for(USER, f"clip:{job_id}:clip1")["name"],
                                              drive.file_for(USER, f"daily:{TODAY}:report")["name"]),
      (f"{job_id}-clip1.mp4", "report.xlsx"))

# ---- running again does not upload the same clip or report twice
before = len(fake.files)
with ctx.as_user(USER):
    res2 = drive.sync_day(date=TODAY, force=False)
check("a second sync skips files already saved", (res2["ok"], res2["uploaded_clips"], res2["skipped_clips"], len(fake.files)),
      (True, 0, 1, before))

# ---- a missing local clip comes back from Drive
with ctx.as_user(USER):
    got = drive.ensure_local(USER, job_id, "clip1", "clip1.mp4", str(job_dir))
check("a clip that is gone locally is fetched from Drive", (got is not None, Path(got).is_file() if got else False,
                                                              Path(got).read_bytes() if got else b""), (True, True, clip_bytes))

# ---- posting uses the Drive copy when the local file is gone
Path(job_dir / "clips" / "clip1.mp4").unlink()
seen = {}
real_get_job, real_get_acc = posting.jobs.get, posting.accounts.get
real_save, real_mirror = posting._save, posting._mirror
real_can, real_upload = approvals.can_publish, accounts.youtube_upload
real_creators_get = posting.creators.get
posting.jobs.get = lambda jid: job if jid == job_id else None
posting.accounts.get = lambda aid: {"id": "yt_1", "platform": "youtube", "name": "My Channel", "refresh_token": "x",
                                    "access_token": "y", "expires": time.time() + 3600}
posting._save = lambda: None
posting._mirror = lambda p: None
approvals.can_publish = lambda *a, **k: (True, "ok")
posting.creators.get = lambda cid: {**creators.DEFAULTS, "id": cr["id"], "name": "Tester"}


def fake_upload(acc, path, title, description, tags, privacy):
    seen["path"], seen["data"], seen["title"] = Path(path), Path(path).read_bytes(), title
    return "rid1", "https://youtu.be/rid1"


accounts.youtube_upload = fake_upload
p = {"id": "p1", "user": USER, "job": job_id, "clip": "clip1", "creator": cr["id"], "account": "yt_1",
     "account_name": "My Channel", "platform": "youtube", "status": "scheduled", "due_at": NOW, "tries": 0,
     "waited": 0, "title": "Big play", "campaign": "", "job_title": "Test video"}
with ctx.as_user(USER):
    posting._post(p)
check("a post downloads the clip from Drive when it is missing locally",
      (p["status"], p.get("remote_id"), seen.get("data"), seen.get("title")), ("posting", "rid1", clip_bytes, "Big play"))
posting.jobs.get, posting.accounts.get = real_get_job, real_get_acc
posting._save, posting._mirror = real_save, real_mirror
approvals.can_publish, accounts.youtube_upload = real_can, real_upload
posting.creators.get = real_creators_get

# ---- first sync saves today and the last few days only, never old clips
def _day_ts(days_ago):
    d = datetime.date.today() - datetime.timedelta(days=days_ago)
    return time.mktime((d.year, d.month, d.day, 12, 0, 0, 0, 0, -1))


def _mk(days_ago, name):
    ts = _day_ts(days_ago)
    jd = Path(os.environ["PEAKCUT_DATA"]) / "jobs" / f"jobday{days_ago}"
    (jd / "clips").mkdir(parents=True, exist_ok=True)
    (jd / "clips" / f"{name}.mp4").write_bytes(b"mp4-" + name.encode())
    (jd / "clips" / f"{name}.jpg").write_bytes(b"jpg-" + name.encode())
    return {"id": f"jobday{days_ago}", "user": USER, "kind": "url", "creator": cr["id"], "dir": str(jd),
            "created": ts, "title": f"Video {name}", "width": 1080, "height": 1920,
            "clips": [{"id": f"clip-{name}", "status": "done", "file": f"{name}.mp4", "cover": f"{name}.jpg",
                       "title": f"Title {name}", "description": f"Caption {name}", "hashtags": [name],
                       "score": 80, "made_at": ts, "hook": f"Hook {name}", "start": 0, "end": 20}]}


recent_jobs = [job, _mk(1, "yday"), _mk(2, "two"), _mk(10, "old")]
jobs.list_jobs = lambda: recent_jobs
with ctx.as_user(USER):
    res_first = drive.sync_due()
days_first = next((x["days"] for x in res_first if x["user"] == USER), [])
want_days = [datetime.date.today() - datetime.timedelta(days=i) for i in range(drive.RECENT_DAYS - 1, -1, -1)]
check("the first sync saves today and the last few days, oldest first", days_first, [d.isoformat() for d in want_days])
after = {f["name"]: f for f in fake.files.values()}
old_day = (datetime.date.today() - datetime.timedelta(days=10)).isoformat()
yday_day = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
check("the first sync uploads recent clips with their cover and caption files",
      ("jobday1-yday.mp4" in after, "jobday1-yday.jpg" in after, "jobday1-yday.txt" in after,
       "jobday2-two.mp4" in after, "jobday2-two.jpg" in after, "jobday2-two.txt" in after),
      (True, True, True, True, True, True))
check("recent clips sit in their own date folders, and old clips are left out",
      (yday_day in [f["name"] for f in fake.folders.values()],
       "jobday10-old.mp4" in after, "jobday10-old.jpg" in after,
       old_day in [f["name"] for f in fake.folders.values()]), (True, False, False, False))
with ctx.as_user(USER):
    last_day = drive._read(USER).get("last_day", "")
check("the first sync remembers the day it checked", last_day, TODAY)
with ctx.as_user(USER):
    res_next = drive.sync_due()
check("a later sync checks today only and still leaves old clips out",
      (next((x["days"] for x in res_next if x["user"] == USER), []),
       "jobday10-old.mp4" in {f["name"] for f in fake.files.values()}), ([TODAY], False))

# ---- Sync now and Disconnect through the API
with ctx.as_user(USER):
    pass
r = cl.post("/api/drive/sync", json={"force": True}, headers={"Origin": BASE})
check("Sync now answers with the saved counts", (r.status_code, r.json()["ok"], r.json()["date"]), (200, True, TODAY))
r = cl.post("/api/drive/disconnect", json={}, headers={"Origin": BASE})
check("disconnecting removes the connection and its file list", (r.status_code, r.json()["connected"],
                                                                  (config.user_dir(USER) / "drive.json").exists(),
                                                                  len(drive._rows(USER))), (200, False, False, 0))
r = cl.post("/api/drive/sync", json={}, headers={"Origin": BASE})
check("Sync now without a connection asks to connect first", (r.status_code, "Connect Google Drive first" in r.text), (400, True))

# restore stand-ins before the rest of the test runner reaches other modules
jobs.list_jobs, accounts.list_accounts = real_jobs, real_accs
posting.queue, posting.overview = real_queue, real_overview
camps.listing, camps.status = real_listing, real_status

print("ALL PASSED" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
