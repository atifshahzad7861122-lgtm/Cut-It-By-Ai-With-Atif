"""Job pipeline: get video -> audio -> transcript -> AI picks -> rendered clips. One heavy task at a time."""
import collections
import contextlib
import json
import os
import math
import queue
import re
import shutil
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import (ai, brain, clean, clipcheck, config, creators, ctx, errors as error_types, events, facecam,
               fetch_model, games, hashtags, idempotency, load, media, quality, render, roman, safe, stamps,
               templates, transcribe, usage, workflow)


class Stopped(Exception):
    """The person pressed Stop. Not a failure: the video is kept, and Retry carries on from what was downloaded."""

class _FairQueue:
    """Whose video is next. Each person has their own line and the lines take turns, so someone who adds ten
    videos does not make everyone else wait behind all ten. Small tasks (re-making one clip) go first."""

    def __init__(self):
        self.cv = threading.Condition()
        self.quick = collections.deque()
        self.lines = {}                       # user -> their waiting videos, oldest first
        self.turn = collections.deque()       # users with something waiting, in the order they will be served
        self.epoch = 0                        # goes up whenever the line moves
        self._pos = (0.0, {})
        self.running = 0                      # videos being worked on right now
        self.last_start = 0.0
        self.held = False                     # videos are waiting only because the machine is near full

    def _room(self) -> bool:
        """May one more video start? One always may. More only while the machine has room, and a few seconds
        after the last one started, so its weight is already showing in the measurements."""
        if self.running == 0:
            return True
        return self.running < config.JOB_WORKERS and time.time() - self.last_start > 6 and not load.busy()

    def done(self, jid=None):
        with self.cv:
            self.running = max(0, self.running - 1)
            self.cv.notify_all()

    def put(self, item, user=None):
        with self.cv:
            if user is None:
                self.quick.append(item)
            else:
                if user not in self.lines:
                    self.lines[user] = collections.deque()
                    self.turn.append(user)
                self.lines[user].append(item)
            self.epoch += 1
            self.cv.notify()

    def get(self, quick_only=False):
        with self.cv:
            while True:
                if self.quick:
                    self.epoch += 1
                    return self.quick.popleft()
                if not quick_only and self.turn:
                    if self._room():
                        break
                    if not self.held:
                        self.held = True
                        self.epoch += 1
                elif self.held:
                    self.held = False
                    self.epoch += 1
                self.cv.wait(1.0)             # looked at again every second: the line moves the moment there is room
            self.epoch += 1
            self.held = False
            self.running += 1
            self.last_start = time.time()
            user = self.turn.popleft()
            item = self.lines[user].popleft()
            if self.lines[user]:
                self.turn.append(user)
            else:
                del self.lines[user]
            return item

    def ahead(self) -> dict:
        """job id -> how many videos will start before it. Worked out at most once a second."""
        with self.cv:
            if time.time() - self._pos[0] < 1:
                return self._pos[1]
            out, lines, order, n = {}, {u: list(q) for u, q in self.lines.items()}, list(self.turn), 0
            depth = 0
            while order:
                nxt = []
                for u in order:
                    if depth < len(lines[u]):
                        out[lines[u][depth][1]] = n
                        n += 1
                        if depth + 1 < len(lines[u]):
                            nxt.append(u)
                order, depth = nxt, depth + 1
            self._pos = (time.time(), out)
            return out


_q = _FairQueue()
_live_q: "queue.Queue" = queue.Queue()   # live clips never wait behind a long video
_jobs: dict = {}
_by_user: dict = {}                       # user -> {job id: job}: listing one person's videos never scans everyone's
_lock = threading.RLock()
on_clip_ready: list = []   # callbacks (job, clip), run once when a clip first finishes

DEFAULTS = {"max_clips": 6, "min_len": 15, "max_len": 60, "style": "bounce", "layout": "blur", "quality": 720,
            "range_start": None, "range_end": None, "watermark": False, "captions": True, "hook_text": "",
            "description_text": "", "lang": "en",        # lang: the language spoken
            "watermark_text": "", "brand_kit": {},       # an approved campaign brand kit, if there is one
            "template": "", "cap_lang": "",              # cap_lang: the captions' language ("" is the language spoken)
            "moments": [], "replayed": False, "clean": False}


LIMITS = {"max_clips": (1, 20), "min_len": (5, 120), "max_len": (10, 180), "quality": (360, 2160)}


def clean_options(options) -> dict:
    """Only known settings, each inside its allowed range. Raises ValueError on nonsense."""
    out = {}
    for k, v in (options if isinstance(options, dict) else {}).items():
        if k in ("captions", "replayed", "clean"):
            if not isinstance(v, bool):
                raise ValueError({"captions": "Captions", "replayed": "Most replayed",
                                  "clean": "Hide swear words"}[k] + " must be on or off.")
            out[k] = v
            continue
        if k == "moments":
            out[k] = stamps.parse_moments(v)
            continue
        if k in ("hook_text", "description_text"):     # kept even when empty: it clears the creator's own text for this video
            out[k] = creators.clean_hook(v) if k == "hook_text" else creators.clean_description(v)
            continue
        if k == "watermark_text":
            out[k] = re.sub(r"[\x00-\x1f\x7f]+", " ", str(v or "")).strip()[:60]
            continue
        if k == "brand_kit":
            if isinstance(v, dict):
                out[k] = {n: v.get(n) for n in ("id", "version", "hash", "rules_version", "rules_hash")
                          if v.get(n) not in (None, "")}
            continue
        if k in ("range_start", "range_end") and isinstance(v, str) and v.strip():
            v = stamps.parse_time(v)                   # "1:05:10" as well as plain seconds
        if k not in DEFAULTS or v in ("", None):
            continue
        if k in LIMITS:
            lo, hi = LIMITS[k]
            v = max(lo, min(hi, int(float(v))))
        elif k == "style":
            v = v if v in render.STYLES else DEFAULTS["style"]
        elif k == "layout":
            v = v if v in render.LAYOUTS else DEFAULTS["layout"]
        elif k == "watermark":
            v = bool(v)
        elif k == "lang":
            v = v if fetch_model.known(v) else DEFAULTS["lang"]
        elif k == "template":
            v = str(v)[:12]                      # checked when the video is created (templates.pick)
        elif k == "cap_lang":                    # the captions' language: "" is the language spoken
            v = v if v in brain.CAP_LANGS else ""
        else:                                    # range_start, range_end: seconds into the video
            v = float(v)
            if not math.isfinite(v) or v < 0:
                raise ValueError("That part of the video isn't valid.")
        out[k] = v
    if out.get("range_end") is not None and out["range_end"] <= out.get("range_start", 0):
        raise ValueError("The end of the chosen part must be after its start.")
    return out


def job_dir(jid) -> Path:
    return Path(_jobs[jid]["dir"])


HIDDEN = ("dir", "user", "source_path", "recover", "live_state")


def public(job) -> dict:
    """What the browser may see: no server paths, no owner id."""
    out = {k: v for k, v in job.items() if k not in HIDDEN}
    out["source"] = {k: v for k, v in job["source"].items() if k != "path"}
    out["clips"] = [{k: v for k, v in c.items() if k not in ("src", "fixed_words", "fixed_for", "heard", "trans_words", "trans_for")}
                    for c in job["clips"] if c.get("status") != "dropped"]
    ai = job.get("ai") or {}
    out["ai"] = {"tokens": ai.get("tokens", 0), "note": ai.get("note", ""), "used": bool(ai.get("model"))}   # never the model, never raw errors
    if job.get("status") == "queued":
        n = _q.ahead().get(job["id"])
        if n:
            out["stage"] = (f"High demand right now: {n} video{'s' if n != 1 else ''} ahead of yours" if _q.held else
                            f"Waiting in line: {n} video{'s' if n != 1 else ''} ahead of yours")
        elif n == 0 and _q.held:
            out["stage"] = "High demand right now: yours is next"
    return out


def save(job):
    ctx.bump(job.get("user"))
    with _lock:
        d = Path(job["dir"])
        for _ in range(5):
            try:
                text = json.dumps(job, indent=1)
                break
            except RuntimeError:  # changed mid-dump by another thread
                time.sleep(0.05)
        else:
            return
        tmp = d / "job.json.tmp"
        tmp.write_text(text, encoding="utf-8")
        _put_in_place(tmp, d / "job.json")


def _put_in_place(tmp: Path, target: Path):
    """Move the freshly written job.json over the old one.

    Windows refuses this ("Access is denied") for a moment whenever anything else has the old file open: a virus
    scanner, the search indexer, or another part of PeakCut reading it. A download saves many times a second, so it
    happens, and it used to stop the whole video. So it is tried again a few times, and if the file is still busy
    it is written in place; as a last resort this save is skipped, because the next one carries the same news."""
    for i in range(8):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            time.sleep(0.05 * (i + 1))
    try:
        target.write_text(tmp.read_text(encoding="utf-8"), encoding="utf-8")
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


class Cancelled(Exception):
    """The owner cancelled this video: its work stops at the next step."""


def _set(job, **kw):
    if job.get("cancel_asked") and "status" not in kw and not kw.get("_final"):
        raise Cancelled()
    kw.pop("_final", None)
    with _lock:
        job.update(kw)
    save(job)


CANCELLED = "Cancelled by you."


def _transcript_meta(job, yt: bool, speech: str) -> tuple:
    """(model name, version/source) for the transcript provenance."""
    if yt:
        return "youtube-captions", "youtube"
    lang = job.get("lang") or speech or fetch_model.DEFAULT
    model = config.ASR_MODEL_NAME
    try:
        if fetch_model.known(lang):
            model = fetch_model.MODELS[lang][1]
    except Exception:  # noqa: BLE001
        model = config.ASR_MODEL_NAME
    return model, "remote" if getattr(transcribe, "REMOTE", "") else "sherpa-onnx"


def cancel(job) -> dict:
    """Stop a video that is waiting or being made. Clips already finished are kept; the rest are dropped."""
    if job.get("kind") == "live" or job.get("status") not in ("queued", "running"):
        raise ValueError("Only a video that is still being made can be cancelled.")
    job["cancel_asked"] = True
    for c in job["clips"]:
        if c.get("status") in ("queued", "rendering"):
            c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
    _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
    return job


def _remap(path, folder: Path):
    """Paths saved before data moved into per-user folders (or on another machine): find the file by name."""
    if path and not Path(path).exists():
        cand = folder / Path(str(path).replace("\\", "/")).name
        if cand.exists():
            return str(cand)
    return path


def _load_file(f: Path, uid: str):
    try:
        job = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    for c in job.get("clips") or []:          # cancelled before this fix: those unfinished clips were left as errors
        if c.get("status") == "error" and c.get("error") == "Cancelled.":
            c.update(status="dropped", error=None)
    job.update(dir=str(f.parent), user=uid)
    job.setdefault("kind", "video")
    job.setdefault("creator", None)
    job.setdefault("options", {}).setdefault("captions", True)
    if job.get("source_path"):
        job["source_path"] = _remap(job["source_path"], f.parent)
    if job.get("source", {}).get("path"):
        job["source"]["path"] = _remap(job["source"]["path"], f.parent)
    if job.get("status") in ("queued", "running") and job.get("kind") != "live":
        # Picked up again as soon as the server is back (jobs.start), from the last finished part of the transcript.
        job.update(status="queued", stage="Picking up where it stopped", error=None, resume=True)
    if job.get("status") == "live":
        from . import capture
        if capture.running(job["id"]):
            job["attach"] = True          # the recorder kept recording through the update: live.start picks it up
        else:
            job.update(status="done", stage="Recording paused by a server update", was_live=True)
    buffered = job.get("kind") == "live" and any((f.parent / "buffer").glob("*.ts"))
    for c in job.get("clips", []):
        c.setdefault("captions", job["options"]["captions"])
        if c.get("src"):
            c["src"] = _remap(c["src"], f.parent / "clips")
        if c.get("status") in ("rendering", "queued"):
            if job.get("attach"):
                c["status"] = "queued"  # the recording is still going: live.attach finishes these
            elif buffered and not c.get("src"):
                c["status"] = "queued"  # the stream is still on disk: live.recover() finishes these
                job["recover"] = True
            elif job.get("resume"):
                c["status"] = "queued"  # the video is being picked up again: this clip is made then
            elif job.get("kind") != "live" and (f.parent / "words.json").is_file():
                c["status"] = "queued"  # a single clip being re-made: jobs.start() makes it again
                job.setdefault("remake", []).append(c["id"])
            else:
                c.update(status="error", error="Interrupted by a restart. Open it and press Save and re-make.")
    _jobs[job["id"]] = job
    _by_user.setdefault(uid, {})[job["id"]] = job


def load_user(uid: str):
    d = config.USERS_DIR / uid
    for f in list((d / "jobs").glob("*/job.json")) + list((d / "creators").glob("*/*/*/job.json")):
        _load_file(f, uid)


def load_all():
    for d in config.USERS_DIR.iterdir():
        if d.is_dir():
            load_user(d.name)


def all_jobs() -> list:
    """Every user's jobs. Only for background work; never send this to a browser."""
    with _lock:
        return list(_jobs.values())


def list_jobs():
    u = ctx.uid()
    with _lock:
        return sorted((dict(j) for j in _by_user.get(u, {}).values()), key=lambda j: -j["created"])


def get(jid):
    """The job, only if it belongs to whoever this code is running for."""
    job = _jobs.get(jid)
    return job if job and job["user"] == ctx.uid() else None


def busy_count() -> int:
    u = ctx.uid()
    return sum(1 for j in list(_by_user.get(u, {}).values()) if j["kind"] == "video" and j["status"] in ("queued", "running"))


def waiting_total() -> int:
    return sum(1 for j in list(_jobs.values()) if j["kind"] == "video" and j["status"] == "queued")


def queue_epoch() -> int:
    return _q.epoch


def running_now() -> int:
    return _q.running


def url_key(url: str) -> str:
    """A stable key for a source link, so the same video is recognised with or without tracking parts."""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
        s = urlsplit(text)
        host = s.netloc.lower().removeprefix("www.").removeprefix("m.")
        keep = [(k, v) for k, v in parse_qsl(s.query, keep_blank_values=False)
                if not k.lower().startswith("utm_") and k.lower() not in ("si", "feature", "pp", "t", "igshid")]
        path = s.path.rstrip("/")
        scheme = "https" if s.scheme in ("http", "https", "") else s.scheme.lower()
        return urlunsplit((scheme, host, path, urlencode(sorted(keep)), ""))
    except Exception:  # noqa: BLE001 - a strange link is compared as plain text
        return text.lower()


def active_url_job(url: str, user: str = None, kind: str = "video"):
    """An unfinished job for the same source link, if one is already queued or running for this user."""
    key = url_key(url)
    if not key:
        return None
    try:
        uid = user or ctx.uid()
        with ctx.as_user(uid):
            rows = list_jobs()
    except Exception:  # noqa: BLE001
        return None
    for j in rows:
        src = j.get("source") if isinstance(j.get("source"), dict) else {}
        if j.get("kind", "video") == kind and src.get("type") == "url" and j.get("status") in ("queued", "running") \
                and url_key(src.get("url")) == key:
            return j
    return None


def create(source: dict, options: dict, enqueue=True, creator=None, kind="video") -> dict:
    jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:10]
    c = creators.get(creator) if creator else None
    asked = creators.campaign(c, (options or {}).get("campaign"))      # a video without a streamer can have one too
    camp = ((options or {}).get("campaign") if asked and asked.get("ready", True) else (c or {}).get("campaign_use", "")) or ""
    if c:
        d = creators.root(c["id"]) / ("live" if kind == "live" else "videos") / jid
        s = creators.settings_for(c, camp)          # a campaign's own result rules win over the creator's
        base = {**DEFAULTS, **{k: s[k] for k in ("max_clips", "min_len", "max_len", "style", "layout", "captions", "lang") if k in s},
                "hook_text": creators.clean_hook(s.get("hook_text")),
                "description_text": creators.clean_description(s.get("description_text"))}
        if s.get("focus"):
            base["focus"] = s["focus"]
    else:
        d, base, creator = config.user_dir(ctx.uid()) / "jobs" / jid, dict(DEFAULTS), None
        if camp and asked:                          # no streamer: the campaign's own result rules
            base.update({k: asked["rules"][k] for k in ("max_clips", "min_len", "max_len", "style", "layout") if k in asked["rules"]})
            if asked["rules"].get("focus"):
                base["focus"] = asked["rules"]["focus"]
    d.mkdir(parents=True)
    if c:                                           # the streamer's caption language, unless the video picks its own
        base.update(cap_lang=c.get("cap_lang") or "")
    picked = clean_options(options)
    opts = {**base, **picked}
    # the look of its clips: the template picked for this video, else the streamer's, else the account's default
    opts["template"], opts["look"] = templates.pick(opts.get("template"), c)
    if picked.get("layout"):                        # an explicit layout chosen for this video wins over the template's
        opts["look"] = {**opts["look"], "layout": picked["layout"]}
    # an owner-approved brand kit for this campaign passes its look, watermark and length to the clipper
    kit = None
    if camp:
        try:
            from . import brand_kits
            kit = brand_kits.active_for_campaign(camp, user=ctx.uid())
        except Exception:  # noqa: BLE001 - a missing kit never stops a video
            kit = None
    if kit and isinstance(kit.get("clip_settings"), dict):
        cs = kit["clip_settings"]
        tpl = templates.get(cs.get("template")) if cs.get("template") else None
        if tpl and not picked.get("template"):
            opts["template"], opts["look"] = tpl["id"], templates.clean_look(tpl["look"])
            if picked.get("layout"):
                opts["look"] = {**opts["look"], "layout": picked["layout"]}
        if "watermark" not in picked:
            opts["watermark"] = bool(cs.get("watermark"))
        if not picked.get("watermark_text"):
            opts["watermark_text"] = str(cs.get("watermark_text") or "")[:60]
        if "min_len" not in picked and "max_len" not in picked and cs.get("min_len") and cs.get("max_len"):
            try:
                from . import campaign_rules
                lo, hi = int(cs["min_len"]), int(cs["max_len"])
                if not campaign_rules.clip_length_problem(lo, hi) and hi >= max(lo + 1, 10):
                    opts["min_len"], opts["max_len"] = lo, hi
            except (TypeError, ValueError):
                pass
        opts["brand_kit"] = {"id": kit["id"], "version": int(kit.get("version") or 1),
                             "hash": kit.get("kit_hash", ""),
                             "rules_version": int((kit.get("campaign") or {}).get("rules_version") or 0),
                             "rules_hash": str((kit.get("campaign") or {}).get("rules_hash") or ""),
                             "assets": {k: {"name": v.get("name", ""), "path": v.get("path", ""),
                                            "sha256": v.get("sha256", ""), "mime": v.get("mime", "")}
                                        for k, v in (cs.get("assets") or {}).items() if isinstance(v, dict)}}
    opts["layout"] = opts["look"]["layout"]
    if "quality" not in picked:                     # worked out from the style: as sharp as what it shows needs
        opts["quality"] = render.needed_height(opts["look"], (c or {}).get("cam"))
    if opts["min_len"] >= opts["max_len"]:
        opts["min_len"] = max(5, opts["max_len"] - 5)
    job = {"id": jid, "user": ctx.uid(), "kind": kind, "creator": creator, "dir": str(d), "created": time.time(), "source": source,
           "options": opts, "status": "queued", "stage": "Waiting", "progress": 0.0,
           "title": source.get("name", ""), "uploader": "", "duration": 0, "clips": [], "error": None, "ai": {},
           # the campaign this video or recording is clipped for: the creator's campaign in use, unless one is named
           "campaign": camp}
    with _lock:
        _jobs[jid] = job
        _by_user.setdefault(job["user"], {})[jid] = job
    save(job)
    workflow.start_job(job)
    if enqueue:
        _q.put(("job", jid, None), user=job["user"])
    return job


def enqueue(job):
    save(job)
    _q.put(("job", job["id"], None), user=job["user"])


def submit(fn):
    """Run any heavy task (a render, a cleanup) on the single worker, in order."""
    _q.put(("fn", ctx.bind(fn), None))


def submit_live(fn):
    """Live-stream renders and cleanups: their own workers (config.LIVE_RENDER_WORKERS), so a long video can never
    hold them up."""
    _live_q.put(ctx.bind(fn))


def _live_worker():
    while True:
        fn = _live_q.get()
        try:
            fn()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def delete(jid):
    with _lock:
        job = _jobs.pop(jid, None)
        if job:
            _by_user.get(job["user"], {}).pop(jid, None)
    if job:
        ctx.bump(job["user"])
        shutil.rmtree(job["dir"], ignore_errors=True)
    return bool(job)


def _tags(v) -> list:
    raw = v if isinstance(v, list) else str(v or "").replace(",", " ").split()
    out = []
    for t in raw:
        t = re.sub(r"[^\w]", "", str(t).lstrip("#"))[:40]
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:30]


def update_text(jid, cid, changes: dict):
    """The post text only (title, description, hashtags): saved straight away, the video is not made again."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    for k, n in (("title", 100), ("description", 2000)):
        if k in changes:
            clip[k] = str(changes[k] or "")[:n]
    if "hashtags" in changes:
        clip["hashtags"] = _tags(changes["hashtags"])
    if "draft" in changes:
        d = changes["draft"] if isinstance(changes["draft"], dict) else {}
        keep = {}
        for k in ("hook", "style", "layout", "template"):
            if k in d:
                keep[k] = str(d[k])[:60 if k == "hook" else 20]
        for k in ("start", "end"):
            if k in d:
                try:
                    v = round(float(d[k]), 2)
                    if math.isfinite(v) and v >= 0:
                        keep[k] = v
                except (TypeError, ValueError):
                    pass
        if keep:
            clip["draft"] = keep
        else:
            clip.pop("draft", None)
    save(job)
    f = Path(job["dir"]) / "clips" / f"{cid}.json"
    if f.parent.is_dir():
        f.write_text(json.dumps({k: clip.get(k) for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}, indent=1), encoding="utf-8")
    return clip


def copy_clip(jid, cid, changes: dict):
    """A new clip from this one, with the changes: the original and where it was posted stay as they are."""
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    n = 2
    while any(c["id"] == f"{cid}-{n}" for c in job["clips"]):
        n += 1
    new = {k: v for k, v in clip.items() if k not in ("posts", "file", "cover", "made_at")}
    new.update(id=f"{cid}-{n}", status="queued", error=None, asked=True)   # its version carries on: no second listen, no auto-post
    job["clips"].insert(job["clips"].index(clip) + 1, new)
    save(job)
    try:
        request_render(jid, new["id"], changes)
    except Exception:
        job["clips"].remove(new)
        save(job)
        raise
    return new["id"]


def restyle():
    """A style was changed, deleted or made the default: videos and recordings still being worked on make their
    clips that haven't been made yet with it as it is now (the clip's own template, else the streamer's or the
    default). Clips already made keep their look."""
    for j in list_jobs():
        if j.get("status") not in ("queued", "running", "live"):
            continue
        job = _jobs.get(j["id"])
        if not job:
            continue
        o = job.get("options") or {}
        c = creators.get(job["creator"]) if job.get("creator") else None
        changed = False
        if o.get("look"):
            tid, look = templates.pick(o.get("template") if templates.get(o.get("template")) else None, c)
            if look != o["look"]:
                o.update(template=tid, look=look, layout=look["layout"])
                changed = True
        for clip in job.get("clips") or []:
            if clip.get("status") != "queued" or not clip.get("look"):
                continue
            tid, look = templates.pick(clip.get("template") if templates.get(clip.get("template")) else None, c)
            if look != clip["look"]:
                clip.update(template=tid, look=look, layout=look["layout"])
                changed = True
        if changed:
            save(job)


def request_render(jid, cid, changes: dict):
    job = _jobs[jid]
    clip = next(c for c in job["clips"] if c["id"] == cid)
    new = dict(clip)
    if "captions" in changes:
        new.update(clean_options({"captions": changes["captions"]}))
    for k in ("start", "end"):
        if k in changes:
            new[k] = round(float(changes[k]), 2)
    if "src_offset" in clip:  # live clip: can only move inside the saved piece of stream
        new["start"] = max(new["start"], clip["src_offset"])
        new["end"] = min(new["end"], clip["src_end"])
    if not (math.isfinite(new["start"]) and math.isfinite(new["end"])) or new["start"] < 0:
        raise ValueError("Those times aren't valid.")
    if "src_offset" in clip and new["end"] - new["start"] < 3 and "start" not in changes and "end" not in changes:
        raise ValueError("This moment was not in the saved part of the stream, so it can't be made again.")
    if not 3 <= new["end"] - new["start"] <= 180:
        raise ValueError("A clip can be 3 to 180 seconds long.")
    for k in ("hook", "title", "description", "style", "layout"):
        if k in changes:
            new[k] = str(changes[k])[:{"hook": 60, "title": 100, "description": 2000}.get(k, 20)]
    if changes.get("template"):                      # made again with another template
        t = templates.get(str(changes["template"])[:12])
        if not t:
            raise ValueError("That style isn't there any more. Pick another one.")
        look = templates.clean_look(t["look"])
        if changes.get("layout") in render.LAYOUTS:
            look["layout"] = changes["layout"]
        new.update(template=t["id"], look=look, layout=look["layout"])
    elif "style" in changes or "layout" in changes:  # the old caption style and layout choices
        new.pop("look", None)
        new["template"] = ""
    if "hashtags" in changes:
        new["hashtags"] = _tags(changes["hashtags"])
    if new.get("style") not in render.STYLES:
        new["style"] = DEFAULTS["style"]
    if new.get("layout") not in render.LAYOUTS:
        new["layout"] = DEFAULTS["layout"]
    if "watermark" in changes:
        new["watermark"] = bool(changes["watermark"])
    new.pop("draft", None)
    if int(clip.get("version") or 0) >= 1:
        old_version = {"version": int(clip.get("version") or 0), "file": str(clip.get("file") or ""),
                       "content_hash": str(clip.get("content_hash") or ""),
                       "made_at": clip.get("made_at") or 0}
        kept = [v for v in (clip.get("previous_versions") or []) if isinstance(v, dict)]
        kept.append(old_version)
        new["previous_versions"] = kept[-10:]
    clip.update(new, status="queued")
    clip.pop("draft", None)
    # A changed clip loses any old approval before it is made again, and needs the owner's new decision.
    try:
        from . import approvals
        approvals.invalidate(jid, cid, user=job.get("user"), reason="The clip was requested to be made again.")
    except Exception:  # noqa: BLE001 - an approval store problem must not stop a re-make
        pass
    save(job)
    _q.put(("clip", jid, cid))


def clean_hashtags(v) -> list:
    """Hashtags typed by a person ("#funny gaming") or sent by the page as a list: plain words, at most 8."""
    if isinstance(v, str):
        v = v.split()
    if not isinstance(v, list):
        raise ValueError("Hashtags must be words separated by spaces.")
    tags = [re.sub(r"\W", "", str(h))[:30] for h in v[:50] if isinstance(h, (str, int))]
    return [t for t in tags if t][:8]


def save_post_text(job, clip, changes: dict):
    """Change a clip's title, description and hashtags without making the clip again. Posting reads them
    from the clip when it uploads, so the next post (or one still waiting in the queue) uses the new text."""
    text = {k: str(changes[k] or "")[:{"title": 100, "description": 2000}[k]] for k in ("title", "description") if k in changes}
    if "hashtags" in changes:
        text["hashtags"] = clean_hashtags(changes["hashtags"])
    if clip.get("hashtags_in_description") and not clip.get("fixed_description") and text:
        # This clip's description ends with its hashtags, and posting does not add them again. So the
        # description is put back together from the Hashtags box: the words, then one line of tags.
        desc = hashtags._TAG_IN_TEXT.sub("", text.get("description", clip.get("description") or "")).strip()
        line = " ".join("#" + t for t in text.get("hashtags", clip.get("hashtags") or []))
        text["description"] = ((desc + "\n\n" + line).strip() if desc else line)[:2000]
    with _lock:
        clip.update(text)
    save(job)
    side = Path(job["dir"]) / "clips" / f"{clip['id']}.json"   # the copy that sits next to the video file
    try:
        if side.is_file():
            side.write_text(json.dumps({**json.loads(side.read_text(encoding="utf-8")), **text}, indent=1), encoding="utf-8")
    except (OSError, ValueError):
        pass


def spoken_in(job, clip) -> str:
    """What is said during a clip, from the video's transcript."""
    try:
        words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return " ".join(str(w.get("w", "")) for w in words
                    if isinstance(w, dict) and clip["start"] - 0.5 <= _f(w.get("s")) <= clip["end"] + 0.5)


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return -1.0


# Seconds of sound the AI hears before and after a decided clip, to find where it really starts and ends. More after:
# what a moment builds up to (the lift, the reveal, the punchline) often comes just after where it was first cut.
HEAR_BEFORE, HEAR_AFTER = 8, 20


def _clip_sound(src: Path, a: float, b: float) -> tuple:
    """This stretch of a file's sound: small and compressed for the AI, and as 16 kHz samples to find quiet moments."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="pc-listen-") as tmp:
        wav, small = Path(tmp) / "a.wav", Path(tmp) / "a.ogg"
        media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, a):.2f}", "-t", f"{b - a:.2f}", "-i", str(src), "-vn",
                   "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        pcm = media.load_audio(wav)
        try:
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(wav), "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(small)])
            return (small.read_bytes(), "audio/ogg"), pcm
        except Exception:  # noqa: BLE001 - no Opus in this ffmpeg: the plain sound, larger but the same to the AI
            return (wav.read_bytes(), "audio/wav"), pcm


def shows(job, clip) -> tuple:
    """(captions, heading): what this clip's style draws on it. Only these are asked of the AI, so a style without
    captions or without a heading costs nothing for them."""
    look = clip.get("look") if isinstance(clip.get("look"), dict) else (job.get("options") or {}).get("look")
    if not isinstance(look, dict):
        return True, True
    return (look.get("cap") or {}).get("show", True) is not False, (look.get("hook") or {}).get("show", True) is not False


def _listen(job, clip, src: Path, off: float, words: list):
    """A decided clip, heard by the AI once: it moves the start and end onto sentence boundaries and writes the
    captions from the sound. Sets clip["heard"] (its words on the video's clock) and the new start and end."""
    lo = clip.get("src_offset", 0.0) if clip.get("src") else 0.0
    hi = clip.get("src_end") or job.get("duration") or clip["end"]
    a, b = max(lo, clip["start"] - HEAR_BEFORE), min(hi, clip["end"] + HEAR_AFTER)
    if b - a < 3 or b - a > 240:
        return
    sound, pcm = _clip_sound(src, a - off, b - off)
    o = job.get("options") or {}
    caps, head = shows(job, clip)
    caps = caps and clip.get("captions", True)      # captions turned off for this clip: no words asked for
    # The words' timing comes from the local model run on this very sound, so it matches the video exactly: the
    # recording's transcript can sit seconds away from the video when its clocks have slipped.
    try:
        local = transcribe.transcribe(pcm, lang=_speech(job))
    except Exception:  # noqa: BLE001 - the transcript the clip was found with
        local = [dict(w, s=w["s"] - a, e=w["e"] - a) for w in words if a <= w["s"] <= b]
    got = brain.listen(sound, pcm, b - a, clip["start"] - a, clip["end"] - a, int(o.get("min_len", 15)), int(o.get("max_len", 60)),
                       local, near=bool(clip.get("asked")), title=job.get("title") or "", why=clip.get("reason") or "",
                       hook=clip.get("hook") or "", retime=(lambda lang: brain.word_times(sound, lang)) if caps else None,
                       spoken=job.get("lang") or "", heading=head)
    if caps:
        try:                             # the last pass: misheard words fixed from what is being talked about
            talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
            got["words"] = brain.fix_heard(got["words"], talk, job.get("title") or "")
        except Exception:  # noqa: BLE001 - the words as heard
            pass
    if got.get("hook") and head and not o.get("hook_text"):   # a heading written for the final cut (never over the person's own)
        clip.update(hook=got["hook"], first_hook=clip.get("hook") or "")
    clip.update(start=round(a + got["start"], 2), end=round(a + got["end"], 2),
                heard={"a": round(a + got["start"], 2), "b": round(a + got["end"], 2), "lang": got["lang"],
                       "words": [dict(w, s=round(w["s"] + a, 2), e=round(w["e"] + a, 2)) for w in got["words"]],
                **({} if caps else {"raw": True})})     # not proofread: done if the captions are turned on later


def can_listen() -> bool:
    """May a decided clip be heard by the AI (studio/brain.listen)? That sends the clip's sound, which only Gemini
    takes, so with any other provider the clip is made with the local speech-to-text words, as they are."""
    try:
        return config.LISTEN and ai.ready() and ai.provider() == "gemini"
    except Exception:  # noqa: BLE001
        return False


def _speech(job) -> str:
    """The language spoken in a video, for the local speech-to-text model: what YouTube says was spoken when its model
    is here, else the language chosen for the video (English unless another was chosen)."""
    said = str(job.get("lang") or "").lower().split("-")[0]
    if fetch_model.known(said) and (said == fetch_model.DEFAULT or fetch_model.ready(said)):
        return said
    lang = str((job.get("options") or {}).get("lang") or "").lower()
    return lang if fetch_model.known(lang) else fetch_model.DEFAULT


def _cam_box(job, who, src):
    """Where the streamer's cam is in this video: the streamer's own (found once, or set by hand), else found in this
    video and kept on it (and on the streamer). None when there's no separate cam to cut out."""
    from . import facecam
    if who and who.get("cam"):
        return who["cam"]
    if "cam_src" in job:
        return job["cam_src"]
    try:
        box = facecam.find([src], 12)
    except Exception:  # noqa: BLE001 - no cam: the clip is made with the style's other parts
        box = None
    job["cam_src"] = box
    if who and box:
        creators.update(who["id"], {"cam": box, "cam_auto": True})
        creators.log(who["id"], "Found the streamer's camera in the stream")
    save(job)
    return box


def sources_of(creator_id, limit=8) -> list:
    """Files of this streamer's newest videos and recordings, to look for their cam in."""
    out = []
    for j in list_jobs():
        if j.get("creator") != creator_id:
            continue
        cands = [j.get("source_path")] + [c.get("src") for c in reversed(j.get("clips") or [])]
        buf = Path(j["dir"]) / "buffer"
        if buf.is_dir():
            cands += [str(p) for p in sorted(buf.glob("*.ts"))[-limit:]]
        out += [p for p in cands if p and Path(p).is_file() and p not in out]
        if len(out) >= limit:
            break
    return out[:limit]


def render_one(job, clip, words):
    d = Path(job["dir"])
    clip["status"] = "rendering"
    save(job)
    try:
        if not clip.get("src") and not job.get("source_path"):
            _piece_again(job, clip)
        off = clip.get("src_offset", 0.0)
        src = Path(clip["src"]) if clip.get("src") else Path(job["source_path"])
        if not src.is_file():
            raise RuntimeError("The original video is no longer kept, so this clip can't be made again. Add the video again to get new clips from it.")
        if not clip.get("src"):
            clip["end"] = min(clip["end"], job["duration"])
        if not clip.get("heard") and not clip.get("version") and not clip.get("listen_error") and can_listen():
            try:                         # the first time only: a clip someone has re-trimmed keeps their cut
                usage.set_context(job.get("creator"), job.get("title") or "")
                _listen(job, clip, src, off, words)
            except brain.NoSpeech as e:
                if not clip.get("asked"):        # a break screen or music: left out (a clip someone asked for is still made)
                    clip.update(status="dropped", error=None)
                    if clip.get("src"):
                        Path(clip["src"]).unlink(missing_ok=True)
                    if job.get("creator"):
                        creators.log(job["creator"], "A clip was left out: nobody talks in it")
                    save(job)
                    return
                clip["listen_error"] = safe.friendly(e, 200)
            except Exception as e:  # noqa: BLE001 - the clip is still made, with the local transcript
                clip["listen_error"] = safe.friendly(e, 200)
        if not clip.get("version") and not (job.get("options") or {}).get("hook_text") and render.split_hook(clip.get("hook") or "")[1]:
            # emoji on about one clip in three of a video or recording; the clips with the best scores keep theirs
            others = [c for c in job["clips"] if c is not clip and c.get("status") != "dropped"]
            allowed = max(1, -(-(len(others) + 1) // 3))
            ahead = [c for c in others if render.split_hook(c.get("hook") or "")[1] and c.get("score", 0) >= clip.get("score", 0)]
            if len(ahead) >= allowed:
                clip["hook"] = render.split_hook(clip["hook"])[0]
        heard = clip.get("heard")
        caps = shows(job, clip)[0] and clip.get("captions", True)     # the style shows captions, and they are not turned off
        local = dict(clip, start=clip["start"] - off, end=clip["end"] - off, hook=roman.to_roman(clip.get("hook") or ""))
        span = [round(clip["start"], 2), round(clip["end"], 2), "en2"]      # "en2": captions made always-English
        if not caps:                           # a style without captions: no words, and no AI call for them
            raw = []
        elif heard and heard["a"] - 0.5 <= clip["start"] and clip["end"] <= heard["b"] + 0.5:
            raw = [w for w in heard["words"] if clip["start"] - 0.3 <= w["s"] < clip["end"]]   # what the AI heard
            if heard.get("raw") and raw:       # heard while the captions were off: proofread now, once
                try:
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    fixed = brain.fix_heard(raw, talk, job.get("title") or "")
                    keep = [w for w in heard["words"] if not (clip["start"] - 0.3 <= w["s"] < clip["end"])]
                    heard.update(words=sorted(keep + fixed, key=lambda w: w["s"]))
                    heard.pop("raw", None)
                    raw = fixed
                except Exception:  # noqa: BLE001 - the words as heard
                    pass
        elif clip.get("fixed_for") == span and clip.get("fixed_words") and not any(
                roman.needs_roman(w.get("w", "")) for w in clip["fixed_words"]):
            raw = clip["fixed_words"]          # already tidied for this exact span: no second AI call
        else:                                  # the AI couldn't listen, or the clip was moved past what it heard
            raw = [w for w in words if clip["start"] - 1 <= w["s"] <= clip["end"] + 1]
            try:
                usage.set_context(job.get("creator"), job.get("title") or "")
                raw = brain.english_captions(raw, job.get("lang") or "", job.get("title") or "",
                                             youtube_english=lambda: _english_part(job, clip))
                try:                       # then read as one passage and proofread, each word on its own moment
                    talk = " ".join(w["w"] for w in words if clip["start"] - 150 <= w["s"] < clip["start"])
                    raw = brain.fix_heard(raw, talk, job.get("title") or "")
                except Exception:  # noqa: BLE001 - the tidied words
                    pass
                clip.update(fixed_words=raw, fixed_for=span)
            except Exception:  # noqa: BLE001 - captions still render with the words as heard
                pass
        # the language picked for the captions (a recording: the streamer's, as it is now): translated by meaning,
        # each line on the moment its original line is said. Done once per span and language.
        who0 = creators.get(job["creator"]) if job.get("creator") else None
        tl = ((who0 or {}).get("cap_lang") if job.get("kind") == "live" else (job.get("options") or {}).get("cap_lang")) or ""
        spoken = ((heard or {}).get("lang") or job.get("lang") or "").split("-")[0]
        # Hindi or Urdu speech already comes out in Roman letters (Hinglish): nothing to do for Hinglish, and the
        # words are written again in their own script for Urdu or Hindi
        if tl and raw and not (tl == "rom" and spoken in ("hi", "ur")) and (spoken != tl or tl in ("hi", "ur")):
            tkey = span + [tl]
            if clip.get("trans_for") == tkey and clip.get("trans_words"):
                raw = clip["trans_words"]
            else:
                try:                              # the captions only: the heading is never translated
                    usage.set_context(job.get("creator"), job.get("title") or "")
                    raw, _hk = brain.translate_captions(raw, tl, job.get("title") or "", "")
                    clip.update(trans_words=raw, trans_for=tkey)
                except Exception:  # noqa: BLE001 - the captions in the language spoken
                    pass
        # the last word on it: whatever was said, nothing is drawn in Hindi or Urdu script
        # (Urdu or Hindi asked for in their own script: drawn in it; any other language: never Hindi or Urdu script)
        script = tl if tl in ("hi", "ur") and raw and clip.get("trans_for") == span + [tl] else ""
        local.update(script=script, cap_lang=tl)
        near = [dict(w, s=w["s"] - off, e=w["e"] - off) for w in (raw if script or not raw else roman.words(raw))]
        who = creators.get(job["creator"]) if job.get("creator") else None
        if who or job.get("campaign"):   # its campaign's hashtags first, the campaign's logo and small text on the video
            clip["hashtags"] = creators.with_tags(who, clip.get("hashtags"), job.get("campaign"))
        extras = creators.clip_extras(who, job.get("campaign")) if (who or job.get("campaign")) else None
        if clip.get("watermark_text") and not (extras or {}).get("note"):
            extras = {**(extras or {}), "watermark_text": str(clip["watermark_text"])[:60]}
        if clip.get("brand_kit"):
            extras = {**(extras or {}), "brand_trace": dict(clip["brand_kit"])}
            bk_assets = (clip.get("brand_kit") or {}).get("assets") or {}
            if isinstance(bk_assets, dict) and bk_assets:
                extras = {**(extras or {}), "brand_assets": {k: str((v or {}).get("sha256") or "")
                                                                 for k, v in bk_assets.items() if isinstance(v, dict)}}
                logo = bk_assets.get("logo.png") if isinstance(bk_assets.get("logo.png"), dict) else None
                if logo and not extras.get("logo") and Path(str(logo.get("path") or "")).is_file():
                    extras["logo"] = {"path": logo["path"], "pos": "tr", "size": "s"}
        if isinstance(clip.get("look"), dict) and clip["look"].get("cam"):       # a style with the streamer's cam
            box = clip["look"].get("cam_src") or _cam_box(job, who, src)          # drawn on the style, else found
            if box:
                extras = {**(extras or {}), "cam": box}
        need, got_h = int((job.get("options") or {}).get("quality") or 1080), int(job.get("height") or 0)
        clip["soft"] = bool(got_h and need > 1080 and got_h < need / 2)     # e.g. a 720p video with a zoomed-in cam
        target_version = int(clip.get("version", 0) or 0) + 1
        render_key = idempotency.make_key("render", job.get("id"), clip.get("id"), target_version,
                                          clip.get("start"), clip.get("end"), clip.get("style"), clip.get("layout"),
                                          clip.get("template"), json.dumps(clip.get("look"), sort_keys=True, default=str),
                                          clip.get("captions"), clip.get("watermark"), clip.get("hook"),
                                          job.get("width"), job.get("height"), (job.get("options") or {}).get("quality"),
                                          json.dumps(near, sort_keys=True, default=str), clip.get("watermark_text"),
                                          json.dumps(clip.get("brand_kit"), sort_keys=True, default=str))
        render_aid = workflow.artifact_id_for(job, {"id": clip.get("id"), "version": target_version})
        claim = idempotency.claim("render", render_key, user_id=job.get("user") or "",
                                  run_id=workflow.run_id_for(job), artifact_id=render_aid, ttl_seconds=300)
        cached_out = None
        if claim.get("state") == "succeeded" and isinstance(claim.get("result"), dict) and claim["result"].get("file"):
            if (d / "clips" / str(claim["result"].get("file"))).is_file():
                cached_out = {"file": claim["result"].get("file"), "cover": claim["result"].get("cover", "")}
        elif claim.get("state") == "in_progress" and not claim.get("claimed"):
            return                      # the same render is already running somewhere else
        if cached_out is None:
            try:
                out = render.render_clip(src, d / "clips", clip["id"], local, near, job["width"], job["height"], extras=extras)
            except Exception as re:  # noqa: BLE001
                idempotency.finish("render", render_key, "failed", result={"error_code": error_types.classify_exception(re)},
                                   attempt_id=claim.get("attempt_id", ""))
                raise
            idempotency.finish("render", render_key, "succeeded", result=out, result_ref=str(out.get("file", "")),
                               attempt_id=claim.get("attempt_id", ""))
        else:
            out = cached_out
        if clip.get("status") == "error":
            return
        # warnings to see before posting: no sound, too quiet or crackling, a black or frozen picture (never fails a clip)
        checks = clipcheck.check(d / "clips" / out["file"], local["end"] - local["start"], src, local["start"]) if CLIP_CHECKS else []
        out_file = d / "clips" / out["file"]
        fmt = clipcheck.format_report(out_file, duration=local["end"] - local["start"])
        seen_codes = {str(c.get("code") or "") for c in checks if isinstance(c, dict)}
        checks = list(checks) + [c for c in fmt.get("problems", []) if c.get("code") not in seen_codes]
        content_hash, _size = workflow.file_sha256(out_file)
        clip.update(out, status="done", version=target_version, error=None, checks=checks,
                    content_hash=content_hash, format=fmt)
        workflow.record_qc(job, clip, checks)
        if clip.get("brand_kit"):
            bk = clip["brand_kit"]
            try:
                workflow.update_provenance(workflow.run_id_for(job), brand_kit_id=bk.get("id", ""),
                                           brand_kit_hash=bk.get("hash", ""), brand_rules_version=bk.get("rules_version", 0),
                                           brand_rules_hash=bk.get("rules_hash", ""))
            except Exception:  # noqa: BLE001 - provenance must never stop a clip
                pass
        post = {k: clip[k] for k in ("title", "description", "hashtags", "hook", "start", "end", "score")}
        if clip.get("brand_kit"):
            post["brand_kit"] = clip["brand_kit"]
            post["template"] = clip.get("template", "")
            post["watermark_text"] = clip.get("watermark_text", "")
        (d / "clips" / f"{clip['id']}.json").write_text(json.dumps(post, indent=1), encoding="utf-8")
        if clip["version"] == 1:
            clip.setdefault("made_at", time.time())
            creators.log(job["creator"], f"Clip ready (score {clip['score']}): {clip['title'] or clip['hook']}")
            save(job)
            for fn in on_clip_ready:
                try:
                    fn(job, clip)
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
    except Exception as e:  # noqa: BLE001
        if clip.get("status") != "error":
            clip.update(status="error", error=safe.friendly(e, 400))
            creators.log(job["creator"], f"Clip failed: {safe.friendly(e, 200)}")
    save(job)


CLIP_MINUTES = float(config.env("PEAKCUT_CLIP_MINUTES", "15"))     # the longest one clip may take to make
CLIP_CHECKS = config.env("PEAKCUT_CLIP_CHECKS", "1").strip() != "0"  # look for silent, quiet, black or frozen clips (0: off)


def _wait_for_clips(job, futures, began, workers):
    """Wait for a video's clips, but not for ever. A clip that hangs (a download that stalls, an encoder that
    freezes) used to keep the whole video "in progress", and no other clip could be re-made. Now it is marked as
    failed after CLIP_MINUTES and the video finishes with the clips that did work."""
    left, given_up = list(futures), 0
    late = "This clip took too long and was stopped. Open it and press Save and re-make to try again."
    while left:
        still = []
        for f, clip in left:
            if f.done():
                with contextlib.suppress(Exception):
                    f.result()
                continue
            t = began.get(clip["id"])
            if (t and time.time() - t > CLIP_MINUTES * 60) or (not t and given_up >= workers):
                given_up += 1
                with contextlib.suppress(Exception):
                    f.cancel()
                clip.update(status="error", error=late)
                creators.log(job["creator"], f"Clip stopped after {CLIP_MINUTES:g} minutes: {clip.get('title') or clip.get('hook') or clip['id']}")
                save(job)
                continue
            still.append((f, clip))
        left = still
        if left:
            time.sleep(1)


def _english_part(job, clip):
    """YouTube's English captions for just this clip, for a video in another language. Fetched once per video."""
    if (job.get("source") or {}).get("type") != "url":
        return None
    f = Path(job["dir"]) / "words_en.json"
    if f.is_file():
        en = json.loads(f.read_text(encoding="utf-8"))
    else:
        try:
            en = media.youtube_english_words(job["source"]["url"]) or []
        except Exception:  # noqa: BLE001 - YouTube often refuses its translations: the AI translates instead
            en = []
        f.write_text(json.dumps(en), encoding="utf-8")       # asked once per video, refused or not
    return [w for w in en if clip["start"] - 0.5 <= w["s"] <= clip["end"] + 0.5]


# ---------------------------------------------------------------- only the clips are kept
def _source_files(job) -> list:
    """The whole video (downloaded or uploaded) in this job's folder, if it is still there."""
    d = Path(job["dir"])
    found = {p for p in d.glob("source.*") if p.is_file()}
    for key in (job.get("source_path"), (job.get("source") or {}).get("path")):
        if key and Path(key).is_file() and Path(key).parent == d:
            found.add(Path(key))
    return [p for p in found if p.suffix.lower() not in (".json", ".txt")]


def tidies_sources() -> bool:
    """May PeakCut tidy people's files by itself? Off unless PEAKCUT_TIDY=1: then whole videos are deleted once their
    clips are made (each clip keeps its own stretch), clip stretches sharper than 1080p are made 1080p after a few
    days, and leftover stream pieces of finished recordings are deleted. Off, nothing is ever deleted or re-encoded."""
    return bool(getattr(config, "TIDY", False))


def slim(job, audio=None) -> int:
    """Delete a finished video's source, keeping what each clip needs: its own stretch of the video with a few
    seconds either side, so it can still be re-trimmed and re-made. Returns the bytes freed.

    A clip's stretch is cut without re-encoding, which lands on a keyframe a little before the asked time; where
    it really starts is found by matching its sound against the whole video's, as for long videos. If any clip's
    stretch cannot be made, the whole video is left alone. Only with PEAKCUT_TIDY=1."""
    if not tidies_sources() or job.get("kind") == "live":
        return 0
    if not job.get("clips") and time.time() - float(job.get("empty_since") or 0) < KEEP_EMPTY_DAYS * 86400:
        return 0                         # nothing was clipped: kept a while, in case they press "Clip anyway"
    if audio is None and job.get("status") in ("queued", "running", "live"):
        return 0                         # still being worked on (the pipeline itself calls with the audio, at its end)
    files = _source_files(job)
    if not files:
        return 0
    d = Path(job["dir"])
    src = Path(job["source_path"]) if job.get("source_path") and Path(job["source_path"]).is_file() else files[0]
    todo = [c for c in job.get("clips", []) if c.get("status") == "done" and not c.get("src")]
    if todo:
        if audio is None:
            wav = d / "slim.wav"
            try:
                media.extract_audio(src, wav)
                audio = media.load_audio(wav)
            finally:
                wav.unlink(missing_ok=True)
        made = []
        try:
            for clip in todo:
                want = max(0.0, clip["start"] - PAD)
                until = min(job.get("duration") or clip["end"] + PAD, clip["end"] + PAD)
                piece = d / "clips" / f"{clip['id']}.src{src.suffix.lower() or '.mp4'}"
                media.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{want:.2f}", "-t", f"{until - want:.2f}", "-i", str(src),
                           "-c", "copy", "-avoid_negative_ts", "make_zero", str(piece)], timeout=900)
                wav = d / "clips" / f"{clip['id']}.slim.wav"
                try:
                    media.extract_audio(piece, wav)
                    part = media.load_audio(wav)
                finally:
                    wav.unlink(missing_ok=True)
                meta = media.probe(piece)
                if meta["duration"] < (clip["end"] - clip["start"]) * 0.9:
                    raise RuntimeError("the kept stretch came out too short")
                off = media.find_offset(audio, part, want)
                made.append((clip, piece, round(off, 2), round(off + meta["duration"], 2)))
        except Exception:
            for _c, piece, _a, _b in made:
                piece.unlink(missing_ok=True)
            raise
        for clip, piece, a, b in made:
            clip.update(src=str(piece), src_offset=a, src_end=b)
        save(job)
    freed = 0
    for f in files:
        try:
            freed += f.stat().st_size
            f.unlink()
        except OSError:
            pass
    for f in list(d.glob("*.part")) + list(d.glob("*.ytdl")):
        f.unlink(missing_ok=True)
    return freed


SHRINK_DAYS = 3


def shrink_stretches(job) -> int:
    """A finished video's clips keep their stretch of the source so they can be re-made. Fetched sharper than 1080p
    for a style that zooms in, after SHRINK_DAYS each is made 1080p (same moments, same timing), so high quality
    rarely stays on the disk for long. Bytes freed. Only with PEAKCUT_TIDY=1."""
    if not tidies_sources():
        return 0
    freed = 0
    for c in job.get("clips") or []:
        src = Path(c.get("src") or "")
        if not src.is_file() or c.get("shrunk"):
            continue
        try:
            if media.probe(src)["height"] <= 1080:
                c["shrunk"] = True
                continue
            tmp = src.with_name(src.stem + ".1080" + src.suffix)
            media.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0", "-vf", "scale=-2:1080", "-c:v", "libx264",
                       "-preset", "veryfast", "-crf", "20", "-c:a", "copy", str(tmp)], timeout=1800)
            before = src.stat().st_size
            tmp.replace(src)
            freed += max(0, before - src.stat().st_size)
            c["shrunk"] = True
        except Exception:  # noqa: BLE001 - left as it is
            pass
    if freed:
        save(job)
    return freed


def housekeep() -> dict:
    """Free the space that finished work no longer needs, for every account: whole videos whose clips are made,
    and the stream pieces left behind by recordings that a restart interrupted. Clips are never touched."""
    from . import live
    out = {"videos": 0, "recordings": 0, "bytes": 0}
    if not tidies_sources():             # off unless PEAKCUT_TIDY=1: nobody's files are touched
        return out
    for job in all_jobs():
        try:
            if job.get("status") in ("queued", "running", "live") or job["id"] in live.SESSIONS or job.get("recover") \
                    or job.get("resume") or job.get("remake"):
                continue
            if any(c.get("status") in ("queued", "rendering") for c in job.get("clips", [])):
                continue
            if job.get("kind") == "live":
                got = 0
                for f in (Path(job["dir"]) / "buffer").glob("*"):
                    try:
                        got += f.stat().st_size
                        f.unlink()
                    except OSError:
                        pass
                if got:
                    out["recordings"] += 1
                    out["bytes"] += got
            if time.time() - float(job.get("created") or 0) > SHRINK_DAYS * 86400:
                out["bytes"] += shrink_stretches(job)
            if job.get("kind") == "live":
                continue
            elif tidies_sources() and _source_files(job):
                token = ctx._uid.set(job["user"])
                try:
                    got = slim(job)
                finally:
                    ctx._uid.reset(token)
                if got:
                    out["videos"] += 1
                    out["bytes"] += got
        except Exception:  # noqa: BLE001 - one video that cannot be tidied is left as it is
            pass
    return out


def _housekeeping_loop():
    time.sleep(120)                      # after start-up has picked up interrupted work
    while True:
        try:
            got = housekeep()
            if got["bytes"]:
                print(f"[PeakCut] housekeeping freed {got['bytes'] / 1e9:.1f} GB: {got['videos']} finished videos, "
                      f"{got['recordings']} old recordings", flush=True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(6 * 3600)


LONG_VIDEO = 40 * 60   # above this, fetch only the pieces that become clips
KEEP_EMPTY_DAYS = 3    # a video with no clips keeps its source this long, for "Clip anyway"
PAD = 8                # seconds kept either side of a fetched piece, so clips can be re-trimmed


def _piece_again(job, clip):
    """Remaking a clip whose own piece of the video was never fetched (its first try failed) and whose whole video
    is not here: fetch the piece now, cut exactly at the asked time, so no sound matching is needed."""
    src = job.get("source") or {}
    if src.get("type") != "url" or not src.get("url"):
        raise RuntimeError("The original video is no longer here, so this clip can't be made again. Add the video again.")
    d = Path(job["dir"])
    want = max(0.0, clip["start"] - PAD)
    until = clip["end"] + PAD if not job.get("duration") else min(job["duration"], clip["end"] + PAD)
    try:
        piece = media.download_section(src["url"], d / "clips", f"{clip['id']}.src", want, until,
                                       int(job["options"]["quality"]), exact=True)
        meta = media.probe(piece)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Could not fetch this part of the video: {safe.friendly(e, 250)}") from e
    clip.update(src=str(piece), src_offset=round(want, 2), src_end=round(want + meta["duration"], 2))
    clip["end"] = min(clip["end"], clip["src_end"])
    job.setdefault("width", meta["width"])
    job.setdefault("height", meta["height"])


PIECE_TRIES = (0, 20, 60)   # seconds waited before each try at a clip's stretch


def _fetch_piece(job, clip, full_audio):
    """Long videos: download just this clip's stretch and pin down exactly where it starts. Tried a few times, a
    little apart (YouTube now and then refuses one stretch, or every download for a few minutes)."""
    for i, wait in enumerate(PIECE_TRIES):
        if wait:
            time.sleep(wait)
            if job.get("cancel_asked"):
                break
        clip.update(status="rendering" if clip.get("status") == "error" else clip.get("status"), error=None)
        _fetch_piece_once(job, clip, full_audio)
        if clip.get("status") != "error":
            return
        if i < len(PIECE_TRIES) - 1:
            media._yt_refused_until = 0.0          # the next try asks YouTube again, every way
            media._ROUTE_REFUSED.clear()


def _fetch_piece_once(job, clip, full_audio):
    d = Path(job["dir"])
    o = job["options"]
    try:
        # enough either side for the AI to hear where the moment really starts and what it builds up to after
        want = max(0.0, clip["start"] - max(PAD, HEAR_BEFORE))
        until = min(job["duration"], clip["end"] + max(PAD, HEAR_AFTER + 2))
        stem = f"{clip['id']}.src"
        for old in (d / "clips").glob(f"{clip['id']}.src*.*"):   # an earlier try's file (often the kept copy itself)
            try:
                old.unlink(missing_ok=True)
            except OSError:                        # still open (being played): this try writes under a new name
                stem = f"{clip['id']}.src{int(time.time())}"
        # with no sound of the whole video to match against (a clip made again later), it is cut at exactly `want`
        exact = len(full_audio) == 0
        piece = media.download_section(job["source"]["url"], d / "clips", stem, want, until, int(o["quality"]), exact=exact)
        part = None
        if not exact:
            wav = d / "clips" / f"{clip['id']}.wav"
            media.extract_audio(piece, wav)
            part = media.load_audio(wav)
            wav.unlink(missing_ok=True)
        meta = media.probe(piece)
        off = want if exact else media.find_offset(full_audio, part, want)
        clip.update(src=str(piece), src_offset=round(off, 2), src_end=round(off + meta["duration"], 2))
        clip["start"], clip["end"] = max(clip["start"], clip["src_offset"]), min(clip["end"], clip["src_end"])
        job.setdefault("width", meta["width"])
        job.setdefault("height", meta["height"])
    except media.YouTubeBlocked:
        clip.update(status="error", error="YouTube didn't send this part of the video just now. Press Try again in a few minutes.")
    except Exception as e:  # noqa: BLE001
        clip.update(status="error", error=f"Could not fetch this part of the video: {safe.friendly(e, 250)}")


BLOCK = 10 * 60         # long videos are transcribed and clipped one block at a time
PROGRESSIVE_FROM = 20 * 60


def _covers(words: list, start: float, end: float) -> bool:
    """Is a borrowed transcript good enough to find clips with? It has to reach the end of the part being clipped
    and have a normal amount of talking in it; otherwise our own model writes the transcript."""
    inside = [w for w in words if start <= w["s"] <= end]
    minutes = max(0.5, (end - start) / 60)
    return len(inside) >= 25 * minutes and inside[-1]["s"] >= start + 0.85 * (end - start)


def _facecam(job) -> list | None:
    """Where the webcam is in the source: once for the whole video, for every clip of it.

    Only a sure answer is used. A box that is a scoreboard drawn over the game would
    put a picture of a scoreboard in the corner of the clip. One frame is also shown to
    the AI, which tells a person from a game character better than any measurement can;
    what it says is measured again on the picture, so it cannot do any harm."""
    path = job.get("source_path")
    if not path or not Path(path).is_file():
        return None
    try:
        box = facecam.detect(path, ask=brain.look_for_facecam)
    except Exception:  # noqa: BLE001 - a missing facecam is not a failure
        return None
    if not box or box.get("conf") != "high":
        return None
    job["facecam"] = [box["x"], box["y"], box["w"], box["h"]]
    return job["facecam"]


class HandedToLive(Exception):
    """A pasted link turned out to be a live stream: it is now being recorded and clipped live instead."""


def _start_live_from_link(job, url, meta) -> str:
    """Start live clipping for a pasted live-stream link, the same as pressing Start recording on a creator."""
    from . import live
    name = (meta.get("uploader") or "").strip() or "Live stream"
    o = job["options"]
    wanted = {k: o[k] for k in ("min_len", "max_len", "max_clips", "style", "layout", "captions", "hook_text", "description_text")
              if o.get(k) not in (None, "")}
    if job.get("game"):
        wanted["game"] = job["game"]
    c = None
    if job.get("creator"):
        c = creators.get(job["creator"])
    if not c:
        c = next((x for x in creators.all_creators() if x["name"].strip().lower() == name.lower()), None)
    if not c:
        c = creators.create({"name": name, "channel": url, **wanted})
        creators.log(c["id"], "Made from a pasted live link")
    else:
        c = creators.update(c["id"], wanted)
    if live.active_for(c["id"]):
        raise RuntimeError(f"{c['name']} is already being recorded and clipped live. Open the creator to watch it.")
    try:
        live.start_session(c, url)
    except ValueError as e:
        raise RuntimeError(f"Could not start live clipping: {e}") from e
    return c["id"]


def _check_stop(job):
    if job.get("stop"):
        raise Stopped()


def stop(id: str) -> bool:
    """Ask a waiting or running video to stop. Clips already finished stay."""
    with _lock:
        job = _jobs.get(id)
        if not job or job.get("kind") == "live" or job.get("status") not in ("queued", "running"):
            return False
        if job["status"] == "queued":
            _set(job, status="stopped", stage="Stopped by you", error=None)
            for c in job["clips"]:
                if c.get("status") in ("queued", "rendering"):
                    c.update(status="error", error="Stopped before this clip was made.")
            creators.log(job["creator"], f"Video stopped: {job.get('title') or ''}")
            return True
        job["stop"] = True
        return True


def retry(id: str) -> bool:
    """Run a stopped or failed video again, carrying on from the partial download."""
    with _lock:
        job = _jobs.get(id)
        if not job or job.get("kind") == "live" or job.get("status") not in ("stopped", "error"):
            return False
        job.pop("stop", None)
        _set(job, status="queued", stage="Waiting", error=None, resume=True)
        for c in job["clips"]:
            if c.get("status") == "error" and c.get("file") is None:
                c.update(status="queued", error=None)
        creators.log(job["creator"], f"Retrying video: {job.get('title') or ''}")
        _q.put(("job", id, None), user=job.get("user"))
        return True


def _moment_windows(job, meta, notes):
    """The stretches of the video to make clips from, when the person chose them or asked for YouTube's Most replayed."""
    o = job["options"]
    dur = float(meta.get("duration") or 0)
    out = []
    if o.get("moments"):
        for m in o["moments"]:
            s = float(m["start"])
            e = float(m["end"]) if m.get("end") is not None else s + float(o["max_len"])
            if dur and s >= dur:
                notes.append(f"{stamps.fmt(s)} is past the end of the video ({stamps.fmt(dur)}), so it was left out.")
                continue
            if dur:
                e = min(e, dur)
            if e - s > 180:
                notes.append(f"The moment at {stamps.fmt(s)} was cut to 3 minutes, the longest a clip can be.")
                e = s + 180
            if e - s < 3:
                notes.append(f"The moment at {stamps.fmt(s)} is shorter than 3 seconds, so it was left out.")
                continue
            out.append({"start": round(s, 2), "end": round(e, 2), "note": m.get("note") or "", "pick": False})
        if not out:
            raise RuntimeError("None of the moments could be used. " + " ".join(notes[-3:]))
        job["notice"] = " ".join(notes[-3:])
        return out
    if o.get("replayed"):
        heat = meta.get("heatmap") or []
        if not heat:
            job["notice"] = ("YouTube has no Most replayed graph for this video (it only shows one once a video has enough "
                             "views), so the moments were found the usual way.")
            return None
        width = max(3.0 * float(o["max_len"]), 150.0)
        picks = media.most_replayed(heat, int(o["max_clips"]), width, dur, float(o["range_start"] or 0),
                                    float(o["range_end"]) if o["range_end"] else None)
        if not picks:
            job["notice"] = "The Most replayed graph had no peak in the chosen part, so the moments were found the usual way."
            return None
        job["notice"] = (f"Clips are taken from the {len(picks)} most replayed part{'s' if len(picks) != 1 else ''} "
                         "of the video, as YouTube's graph shows them.")
        return [{"start": a, "end": b, "note": "", "pick": True, "replayed": round(v, 2)} for a, b, v in picks]
    return None


def _run_moments(job, wins, game, notes, t0):
    """One clip from each chosen stretch. Only those stretches are downloaded, never the whole video."""
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    url = src.get("url") if src["type"] == "url" else None
    words_all, tokens, model, face = [], 0, None, False
    whole = None
    n = len(wins)
    for i, w in enumerate(wins):
        _check_stop(job)
        s, e = w["start"], w["end"]
        label = f"moment {i + 1} of {n}" if n > 1 else "the moment"
        _set(job, stage=f"Getting {label} ({stamps.fmt(s)} to {stamps.fmt(e)})", progress=0.03 + 0.9 * i / n)
        piece = None
        if url:
            pad = 0.0 if w["pick"] else 2.0
            want = max(0.0, s - pad)
            until = e + pad if not job.get("duration") else min(job["duration"], e + pad)
            try:
                piece = media.download_section(url, d / "clips", f"m{i + 1:02d}.src", want, until,
                                               int(o["quality"]), exact=True)
            except Exception as ex:  # noqa: BLE001
                _check_stop(job)
                notes.append(f"Couldn't download {stamps.fmt(s)} to {stamps.fmt(e)}: {safe.friendly(ex, 160)}")
                continue
            pm = media.probe(piece)
            job.setdefault("width", pm["width"])
            job.setdefault("height", pm["height"])
            wav = d / "clips" / f"m{i + 1:02d}.wav"
            media.extract_audio(piece, wav)
            aud, at = media.load_audio(wav), want
            wav.unlink(missing_ok=True)
        else:
            if whole is None:
                wav = d / "audio.wav"
                media.extract_audio(Path(job["source_path"]), wav)
                whole = media.load_audio(wav)
                wav.unlink(missing_ok=True)
            aud, at = whole[int(s * 16000): int(e * 16000)], s
        _check_stop(job)
        _set(job, stage=f"Writing the transcript for {label}")
        heard = [dict(x, s=round(x["s"] + at, 2), e=round(x["e"] + at, 2))
                 for x in transcribe.transcribe(aud, lang=o.get("lang") or "en")]
        words_all += heard
        inside = [x for x in heard if s - 0.5 <= x["s"] <= e]
        _set(job, stage=f"Choosing the clip in {label}" if w["pick"] else f"Writing the hook for {label}")
        clip = None
        if w["pick"]:
            rel = [dict(x, s=round(x["s"] - s, 2), e=round(x["e"] - s, 2)) for x in inside]
            db = media.loudness_per_second(aud[int((s - at) * 16000): int((e - at) * 16000)])
            try:
                found, ai_info = brain.find_clips(rel, db, e - s, job["title"], job["uploader"], 1, int(o["min_len"]),
                                                  int(o["max_len"]), notes.append, game=game, focus=o.get("focus", ""))
                tokens += ai_info.get("tokens", 0)
                model = ai_info.get("model") or model
            except Exception as ex:  # noqa: BLE001
                notes.append(f"The AI could not choose inside {label}: {safe.friendly(ex, 120)}")
                found = []
            if found:
                clip = dict(found[0], start=round(found[0]["start"] + s, 2), end=round(found[0]["end"] + s, 2))
            else:
                mid = (s + e) / 2
                half = float(o["max_len"]) / 2
                clip = {"start": round(max(s, mid - half), 2), "end": round(min(e, mid + half), 2)}
            clip["reason"] = f"Most replayed on YouTube ({round(w['replayed'] * 100)}% of the peak)."
        else:
            clip = {"start": s, "end": e}
        if not clip.get("hook"):
            text = " ".join(x["w"] for x in heard if clip["start"] - 0.5 <= x["s"] <= clip["end"])
            note = w.get("note") or ("The part of the video viewers rewatched the most, as YouTube's Most replayed "
                                     "graph shows. Little or nothing is said in it." if w["pick"] else "")
            about = brain.describe(text, job["title"], job["uploader"], game=game, note=note)
            clip = {**about, **{k: v for k, v in clip.items() if k in ("start", "end", "reason")}}
            if not clip.get("title") and w.get("note"):
                clip["title"] = w["note"][:100]
            if w["pick"] and not clip.get("hook"):
                clip["hook"] = "MOST REPLAYED"
                clip["title"] = clip.get("title") or f"The most replayed moment of {job['title'] or 'this video'}"[:100]
        clip.update(id=f"clip{len(job['clips']) + 1:02d}", style=o["style"], layout=o["layout"],
                    captions=o.get("captions", True), status="queued", version=0, chosen=bool(not w["pick"]))
        if o.get("look"):
            clip.update(look=o["look"], template=o.get("template", ""))
        if o.get("watermark"):
            clip["watermark"] = True
        if o.get("watermark_text"):
            clip["watermark_text"] = o["watermark_text"]
        if o.get("brand_kit"):
            clip["brand_kit"] = dict(o["brand_kit"])
        if o.get("hook_text"):
            clip["hook"] = o["hook_text"]
        if o.get("description_text"):
            clip["description"], clip["fixed_description"] = o["description_text"], True
        else:
            hashtags.apply(clip, heard, job["title"], job["uploader"], game)
        if o.get("clean"):
            if clip.get("hook"):
                clip["hook"] = clean.text(clip["hook"])
            if clip.get("title"):
                clip["title"] = clean.text(clip["title"])
            if clip.get("description"):
                clip["description"] = clean.text(clip["description"])
        if piece:
            clip.update(src=str(piece), src_offset=round(at, 2), src_end=round(at + pm["duration"], 2))
            clip["start"], clip["end"] = max(clip["start"], clip["src_offset"]), min(clip["end"], clip["src_end"])
        if o["layout"] == "gameplay" and face is False:
            try:
                box = facecam.detect(str(piece) if piece else job["source_path"], ask=brain.look_for_facecam)
                face = [box["x"], box["y"], box["w"], box["h"]] if box and box.get("conf") == "high" else None
            except Exception:  # noqa: BLE001
                face = None
        if face:
            clip["facecam"] = face
        job["clips"].append(clip)
        if len(job["clips"]) == 1:
            workflow.advance_job(job, "CLIP_PLAN_READY", message="Clip plan ready")
        save(job)
        _check_stop(job)
        cw = clean.words(words_all) if o.get("clean") else words_all
        render_one(job, clip, cw)
        save(job)
    words_all.sort(key=lambda x: x["s"])
    (d / "words.json").write_text(json.dumps(words_all), encoding="utf-8")
    clips = [c for c in job["clips"] if c.get("status") != "dropped"]
    if notes:
        job["notice"] = " ".join(x for x in [job.get("notice", "")] + [x for x in notes if x.startswith(("Couldn't", "The AI could not"))][-2:] if x)
    job["ai"] = {"model": model, "tokens": tokens, "log": notes[-5:], "note": ""}
    stage = "Done" if clips else "Done, but no clip could be made"
    _set(job, status="done", stage=stage, progress=1.0, took=round(time.time() - t0))
    try:
        from . import notices
        name = job.get("title") or src.get("name") or "your video"
        notices.add(job.get("user"), "clips", f"{len(clips)} clip{'s' if len(clips) != 1 else ''} ready" if clips
                    else "No clip could be made", name,
                    f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos")
    except Exception:  # noqa: BLE001
        pass


def _run_job(job):
    from concurrent.futures import ThreadPoolExecutor
    d = Path(job["dir"])
    o = job["options"]
    src = job["source"]
    # Which game this is: what the creator set, or what the title says. It decides the extra rules the AI
    # reads and the tags every post carries.
    game = job.get("game") or ""
    if not game and job.get("creator"):
        try:
            game = (creators.get(job["creator"]) or {}).get("game") or ""
        except Exception:  # noqa: BLE001
            game = ""
    if not game:
        game = games.detect(job["title"], src.get("name"))[0] or ""
    if game and job.get("game") != game:
        job["game"] = game
    t0 = time.time()
    job.setdefault("started_at", t0)
    notes = []
    face = False       # where the webcam is in the source, found once; False means not looked for yet
    usage.set_context(job["creator"], job["title"] or src.get("name"))
    resuming = bool(job.pop("resume", False)) and (d / "words.json").is_file()
    # "Clip anyway": the transcript is already written; only the moments are picked again, and the AI must return
    # the best there are instead of none
    forcing = bool(o.get("force")) and not resuming and (d / "words.json").is_file()
    if resuming:   # after a restart: keep the transcript parts, clips and AI answers already made, and carry on
        _set(job, status="running", stage="Picking up where it stopped", error=None)
    elif forcing:
        _set(job, status="running", stage="Getting the video again", progress=0.05, error=None, clips=[], done_blocks=0)
    else:
        _set(job, status="running", stage="Getting the audio", progress=0.03, error=None, clips=[], ai={}, done_blocks=0)
    workflow.advance_job(job, "DOWNLOAD_PENDING", message="Preparing the source media")
    speech = o.get("lang") if fetch_model.known(o.get("lang")) else fetch_model.DEFAULT   # the language spoken
    if not forcing:
        if speech == fetch_model.DEFAULT and not transcribe.model_ready() and not transcribe.REMOTE:
            _set(job, stage="Getting the speech model (one time, about 480 MB)")
            fetch_model.ensure()
            _set(job, stage="Getting the audio")
        could_borrow = src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"])
        if speech != fetch_model.DEFAULT and not transcribe.REMOTE and not could_borrow and fetch_model.status(speech) == "missing":
            fetch_model.ensure(speech, start=False)      # says what to do, before any time is spent on the download
    fetch = ThreadPoolExecutor(1)
    video = None
    if src["type"] == "url":
        meta = media.info(src["url"])
        if meta["kind"] != "video":
            raise RuntimeError("That link is a channel or playlist, not a single video. Paste the link of one video.")
        if ((o["range_end"] or meta["duration"]) - (o["range_start"] or 0)) > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That is longer than {config.MAX_VIDEO_HOURS:g} hours. Choose a shorter part of it under Options.")
        if meta["is_live"]:
            raise HandedToLive(_start_live_from_link(job, src["url"], meta))
        _set(job, title=meta["title"], uploader=meta["uploader"], duration=meta["duration"])
        workflow.record_source(job, info={"duration": meta.get("duration") or 0})
        if not job.get("thumb") and media.save_thumb(d, url=src["url"]):
            _set(job, thumb=True)
        wins = _moment_windows(job, meta, notes)
        if wins:
            return _run_moments(job, wins, game, notes, t0)
        usage.set_context(job["creator"], meta["title"])
        span = (o["range_end"] or meta["duration"]) - (o["range_start"] or 0)
        # long videos, and styles that zoom in (they need more than 1080p): only each clip's stretch is fetched,
        # at that quality, never the whole video
        pieces = span > LONG_VIDEO or meta["duration"] <= 0 or int(o["quality"]) > 1080
        if not pieces:  # shorter video: fetch all of it in the background while the audio is worked on
            video = fetch.submit(media.download, src["url"], d, int(o["quality"]))
        seen = [-1.0]

        def got(p):                       # the bar moves in whole percents: no need to save the file a hundred times a second
            if p - seen[0] >= 0.01 or p >= 1:
                seen[0] = p
                _set(job, progress=0.03 + 0.1 * p)

        audio_file = media.download_audio(src["url"], d, got, start=o.get("range_start"), end=o.get("range_end"),
                                          check=lambda: _check_stop(job))
        workflow.record_source(job, info={"duration": job.get("duration") or 0})
        workflow.advance_job(job, "DOWNLOADED", message="Source media downloaded")
    else:
        pieces, audio_file = False, Path(src["path"])
        info = media.probe(audio_file)
        if info["duration"] > config.MAX_VIDEO_HOURS * 3600:
            raise RuntimeError(f"That video is longer than {config.MAX_VIDEO_HOURS:g} hours, which is the limit.")
        _set(job, source_path=str(audio_file), width=info["width"], height=info["height"], duration=info["duration"])
        workflow.record_source(job, info=info, path=audio_file)
        workflow.advance_job(job, "DOWNLOADED", message="Source media checked")
        if not job.get("thumb") and media.save_thumb(d, video=audio_file):
            _set(job, thumb=True)
        wins = _moment_windows(job, info, notes)
        if wins:
            return _run_moments(job, wins, game, notes, t0)
    wav = d / "audio.wav"
    media.extract_audio(audio_file, wav)
    audio = media.load_audio(wav)
    wav.unlink(missing_ok=True)
    if src["type"] == "url":
        audio_file.unlink(missing_ok=True)
    if not job["duration"]:
        job["duration"] = len(audio) / 16000
    lo = int((o["range_start"] or 0) * 16000)
    hi = min(len(audio), int(o["range_end"] * 16000)) if o["range_end"] else len(audio)
    span = (hi - lo) / 16000
    db = media.loudness_per_second(audio[lo:hi])

    vlock, vstate = threading.Lock(), {}

    def whole_video():
        """Wait for the background download once; retry it, or give up and use pieces."""
        with vlock:
            if "path" not in vstate:
                path = None
                try:
                    path = video.result()
                except Exception as e:  # noqa: BLE001 - sites sometimes refuse a download
                    notes.append(f"Video download refused once ({str(e)[-80:]}), retrying")
                    try:
                        path = media.download(src["url"], d, int(o["quality"]))
                    except Exception as e2:  # noqa: BLE001
                        notes.append(f"Whole-video download failed ({str(e2)[-80:]}), fetching clip parts instead")
                if path:
                    info = media.probe(path)
                    job.update(source_path=str(path), width=info["width"], height=info["height"])
                    workflow.record_source(job, info=info, path=path)
                vstate["path"] = path
            return vstate["path"]

    exact = {}      # clip id -> (from, to, words): our own model's words for just that clip

    began = {}      # clip id -> when work on it started

    def make(clip, words_now):
        began[clip["id"]] = time.time()
        if src["type"] == "url" and (pieces or not whole_video()):
            _fetch_piece(job, clip, audio)
        if clip["status"] != "error" and clip.get("captions", True) and yt_model:
            # The clip was found with YouTube's transcript. What is shown on screen comes from our own model,
            # run on just this clip: full punctuation, nothing blanked out, timings to the word.
            a0, b0 = max(lo, int((clip["start"] - 1.5) * 16000)), min(hi, int((clip["end"] + 1.5) * 16000))
            try:
                tw = [dict(w, s=round(w["s"] + a0 / 16000, 2), e=round(w["e"] + a0 / 16000, 2))
                      for w in transcribe.transcribe(audio[a0:b0], lang=yt_model)]
            except Exception:  # noqa: BLE001 - the clip is still made, with YouTube's words
                tw = []
            if len(tw) >= 3:
                exact[clip["id"]] = (a0 / 16000, b0 / 16000, tw)
                words_now = tw
        if clip["status"] != "error":
            render_one(job, clip, words_now)

    cpus = os.cpu_count() or 4
    # clips are made side by side: most of a clip's time is waiting (its piece downloading, the AI listening), not CPU.
    renders = ThreadPoolExecutor(max(2, min(6, cpus // 3)))
    futures = []
    step = BLOCK * 16000 if span > PROGRESSIVE_FROM else hi - lo
    blocks = [(x, min(hi, x + step)) for x in range(lo, hi, step)] or [(lo, hi)]
    words, tokens, model = [], 0, None
    done_blocks = 0
    yt = None
    if src["type"] == "url" and config.YT_TRANSCRIPT and media.is_youtube(src["url"]) and not forcing:
        try:
            yt = media.youtube_words(src["url"])
        except Exception:  # noqa: BLE001 - no transcript to borrow: ours is written as usual
            yt = None
        if yt and not _covers(yt[0], lo / 16000, hi / 16000):
            yt = None
        job["transcript_from"] = "youtube" if yt else "own"
    # The language spoken decides the captions: YouTube's word for it when its transcript is used, else the choice
    # made. ("Clip anyway" keeps what the first run found.)
    if not forcing:
        job["lang"] = yt[1] if yt else speech
    model_name, model_version = _transcript_meta(job, bool(yt), speech)
    job["transcript_model"], job["transcript_version"] = model_name, model_version
    workflow.advance_job(job, "TRANSCRIPTION_PENDING", message="Transcribing the source")
    workflow.note_transcript(job, job.get("transcript_from") or ("youtube" if yt else "own"), model_name, model_version)
    # A clip found with YouTube's transcript gets its on-screen words from our own model, when there is one here
    # for the language YouTube says was spoken (English always; others once they are downloaded).
    yt_code = (yt[1].lower().split("-")[0] if yt else "")
    yt_model = yt_code if fetch_model.known(yt_code) and (yt_code == fetch_model.DEFAULT or fetch_model.ready(yt_code)) else ""
    if not yt and not forcing and speech != fetch_model.DEFAULT and not transcribe.REMOTE and not fetch_model.ready(speech):
        if fetch_model.state[speech]["doing"]:
            _set(job, stage=f"Waiting for the {fetch_model.label(speech)} speech model to finish downloading")
        fetch_model.ensure(speech, start=False)      # waits for a download already running, else says what to do
    if forcing:
        try:
            words = json.loads((d / "words.json").read_text(encoding="utf-8"))
        except ValueError:
            words = []
    if resuming:
        try:
            words = json.loads((d / "words.json").read_text(encoding="utf-8"))
        except ValueError:
            words = []
        done_blocks = min(int(job.get("done_blocks", 0)), len(blocks)) if words else 0
        tokens, model = int((job.get("ai") or {}).get("tokens", 0)), (job.get("ai") or {}).get("model")
        if done_blocks < len(blocks):     # words past the last finished part are transcribed again
            cut = blocks[done_blocks][0] / 16000
            words = [w for w in words if w["s"] < cut]
        for c in job["clips"]:            # clips found before the restart that were not finished yet
            if c.get("status") not in ("done", "error", "dropped"):
                c["status"] = "queued"
                futures.append((renders.submit(ctx.bind(make), c, list(words)), c))
        save(job)
    # The transcript of the next part is written while the AI is still reading this one (the AI is a wait on the
    # network, the transcript is work on this machine), so neither waits for the other.
    ahead = ThreadPoolExecutor(2, thread_name_prefix="ahead")
    heard, now_on = {}, [done_blocks]

    def hear(i):
        if i < len(blocks) and i >= done_blocks and i not in heard:
            a_, b_ = blocks[i]
            last = [0.0]

            def tp(p, i=i, a_=a_, b_=b_):
                if now_on[0] == i and p - last[0] > 0.05:      # only the part being shown moves the bar
                    last[0] = p
                    _set(job, progress=max(job["progress"], 0.14 + 0.78 * ((a_ - lo) + p * (b_ - a_)) / max(1, hi - lo)))
            heard[i] = ahead.submit(ctx.bind(transcribe.transcribe), audio[a_:b_], tp, speech)

    # The ad breaks and static screens of the whole video, found once. It reads the video end to end,
    # so it is done here rather than for each clip, and only when asked for.
    statics = quality.static_ranges(job.get("source_path") or "") if config.SKIP_STATIC else []
    for bi, (a, b) in enumerate(blocks):
        if bi < done_blocks:
            continue                      # transcribed and checked by the AI before the restart
        shift = a / 16000
        where = f" (minute {round((a - lo) / 16000 / 60)} of {round(span / 60)})" if len(blocks) > 1 else ""
        if forcing:
            _set(job, stage="Looking closely for the best moments" + where)
            bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in words if a / 16000 <= w["s"] < b / 16000]
        elif yt:
            _set(job, stage="Reading the transcript" + where)
            bw = [dict(w, s=round(w["s"] - shift, 2), e=round(w["e"] - shift, 2)) for w in yt[0] if a / 16000 <= w["s"] < b / 16000]
        else:
            _set(job, stage="Writing the transcript" + where)
            now_on[0] = bi
            hear(bi)
            hear(bi + 1)
            bw = heard.pop(bi).result()
        _set(job, progress=max(job["progress"], 0.14 + 0.78 * (b - lo) / max(1, hi - lo)))
        if not forcing:
            words += [dict(w, s=round(w["s"] + shift, 2), e=round(w["e"] + shift, 2)) for w in bw]
            (d / "words.json").write_text(json.dumps(words), encoding="utf-8")
        _set(job, stage=("Looking closely for the best moments" if forcing else "Finding the best moments") + where, word_count=len(words))
        left = int(o["max_clips"]) - len(job["clips"])
        if left <= 0 or len(bw) < 8:
            job["done_blocks"] = bi + 1
            save(job)
            continue
        quota = max(1, math.ceil(left / (len(blocks) - bi)))
        s0 = int((a - lo) / 16000)
        try:
            found, ai = brain.find_clips(bw, db[s0: s0 + int((b - a) / 16000) + 1], (b - a) / 16000, job["title"],
                                         job["uploader"], quota, int(o["min_len"]), int(o["max_len"]), notes.append,
                                         game=game, force=bool(o.get("force")), focus=o.get("focus", ""))
        except brain.NoAI as e:
            if not job["clips"]:
                raise RuntimeError(f"No clips were made. {e}") from e
            notes.append("Part of the video was skipped because the AI stopped answering.")
            found, ai = [], {}
        tokens += ai.get("tokens", 0)
        model = ai.get("model") or model
        if ai.get("note"):
            notes.append(ai["note"])
        if found and statics:
            # A commercial or a "be right back" slate is not a clip. Any clip that sits mostly inside one
            # is dropped.
            keep = []
            for c in found:
                a_s, b_s = c["start"] + shift, c["end"] + shift
                inside = quality.static_overlap(a_s, b_s, statics)
                if inside > 0.5 * max(1.0, b_s - a_s):
                    notes.append(f"A clip from {round(a_s)}s was left out: it sat in an ad break or a static screen.")
                else:
                    keep.append(c)
            found = keep
        for c in found:
            c.update(id=f"clip{len(job['clips']) + 1:02d}", start=round(c["start"] + shift, 2),
                     end=round(c["end"] + shift, 2), style=o["style"], layout=o["layout"],
                     captions=o.get("captions", True), status="queued", version=0)
            if o.get("look"):
                c.update(look=o["look"], template=o.get("template", ""))
            if o.get("watermark"):
                c["watermark"] = True
            if o.get("watermark_text"):
                c["watermark_text"] = o["watermark_text"]
            if o.get("brand_kit"):
                c["brand_kit"] = dict(o["brand_kit"])
            if o.get("hook_text"):        # the person's own big text, on every clip, in place of the AI's
                c["hook"] = o["hook_text"]
            if o.get("description_text"):  # ...and their own description, exactly as written
                c["description"], c["fixed_description"] = o["description_text"], True
            else:                          # no description of their own: 3 to 5 fitting hashtags go at the end of the AI's
                hashtags.apply(c, words, job["title"], job["uploader"], game)
            if o.get("clean"):
                if c.get("hook"):
                    c["hook"] = clean.text(c["hook"])
                if c.get("title"):
                    c["title"] = clean.text(c["title"])
                if c.get("description"):
                    c["description"] = clean.text(c["description"])
            # Only the gameplay layout uses a webcam, so it is only looked for then, and only once: a
            # stream with no webcam is not looked for again on every clip of it.
            if o["layout"] == "gameplay" and face is False:
                face = _facecam(job)
            if face:
                c["facecam"] = face
            job["clips"].append(c)
            if len(job["clips"]) == 1:
                workflow.advance_job(job, "CLIP_PLAN_READY", message="Clip plan ready")
            futures.append((renders.submit(ctx.bind(make), c, list(words)), c))
        job["ai"] = {"model": model, "tokens": tokens, "note": "", "log": notes[-5:]}
        job["done_blocks"] = bi + 1       # a restart from here on carries on with the next part
        save(job)
    if futures:
        _set(job, stage="Finishing the clips", progress=max(job["progress"], 0.92))
    _wait_for_clips(job, futures, began, renders._max_workers)
    if exact:           # keep our own words for the clips in the saved transcript, so editing a clip later uses them
        for a_s, b_s, tw in exact.values():
            words = [w for w in words if not a_s <= w["s"] < b_s] + tw
        words.sort(key=lambda w: w["s"])
        (d / "words.json").write_text(json.dumps(words), encoding="utf-8")
    renders.shutdown(wait=False)
    ahead.shutdown(wait=False)
    fetch.shutdown(wait=False)
    o.pop("force", None)
    clips = [c for c in job["clips"] if c.get("status") != "dropped"]
    if not clips:
        job["empty_since"] = time.time()     # its source is kept a few days, for "Clip anyway"
    job["ai"] = {"model": model, "tokens": tokens, "log": notes[-5:], "note": ""}
    stage = "Done" if clips else "Done, but nothing clip-worthy was found"
    if forcing and not clips:
        stage = "Done, but there was no speech to clip"
    _set(job, status="done", stage=stage, progress=1.0, took=round(time.time() - t0))
    try:
        from . import notices
        name = job.get("title") or job["source"].get("name") or "your video"
        notices.add(job.get("user"), "clips", f"{len(clips)} clip{'s' if len(clips) != 1 else ''} ready" if clips else "Nothing clip-worthy found",
                    name, f"/app/creators/{job['creator']}" if job.get("creator") else "/app/videos")
    except Exception:  # noqa: BLE001
        pass
    creators.log(job["creator"], f"Video finished with {len(clips)} clips in {round(time.time() - t0)}s: {job['title']}")
    # Tidying up comes after "ready": the clips are done and announced the moment the last one is made, and only
    # then is the whole video cut down to each clip's own stretch (which can take a while on a long video).
    try:
        slim(job, audio)                 # only the clips are kept from here on (only with PEAKCUT_TIDY=1)
    except Exception:  # noqa: BLE001 - the video is done either way; housekeeping tries again later
        traceback.print_exc()
    del audio


def _worker(quick_only=False):
    while True:
        kind, a, cid = _q.get(quick_only)
        if kind == "fn":
            try:
                a()
            except Exception:  # noqa: BLE001
                traceback.print_exc()
            continue
        job = _jobs.get(a)
        if not job:
            if kind == "job":
                _q.done(a)
            continue
        token = ctx._uid.set(job["user"])  # everything this job does runs as its owner
        try:
            if kind == "job":
                _run_job(job)
            else:
                clip = next(c for c in job["clips"] if c["id"] == cid)
                try:
                    words = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    words = []          # no transcript kept: the clip is made without one
                srcf = clip.get("src") or job.get("source_path") or ""
                if (job.get("source") or {}).get("type") == "url" and not (srcf and Path(srcf).is_file()):
                    # its stretch of the video is not here (its first try failed, or the video was tidied away):
                    # fetched again, cut at exactly the asked time
                    import numpy as np
                    clip.pop("src", None)
                    _fetch_piece(job, clip, np.zeros(0, dtype=np.int16))
                    if clip.get("status") == "error":
                        save(job)
                        continue
                render_one(job, clip, words)
        except Cancelled:
            for c in job["clips"]:
                if c.get("status") in ("queued", "rendering"):
                    c.update(status="dropped", error=None)        # not made: gone, not shown as a failed clip
            _set(job, status="error", error=CANCELLED, stage="Cancelled", _final=True)
        except HandedToLive:
            delete(job["id"])     # the live recording takes its place, so the empty video card goes away
        except Stopped:
            job.pop("stop", None)
            for c in job.get("clips", []):
                if c.get("status") in ("queued", "rendering"):
                    c.update(status="error", error="Stopped before this clip was made.")
            _set(job, status="stopped", stage="Stopped", error=None)
            creators.log(job["creator"], f"Video stopped: {job.get('title') or ''}")
        except Exception as e:  # noqa: BLE001
            (Path(job["dir"]) / "error.log").write_text(traceback.format_exc(), encoding="utf-8")
            code = error_types.classify_exception(e)
            workflow.advance_job(job, "MANUAL_REVIEW", error_code=code,
                                 message=safe.friendly(e, 200), artifact_id="")
            events.emit("workflow_failed", user_id=job.get("user", ""), run_id=workflow.run_id_for(job),
                        error_code=code, detail=safe.friendly(e, 200))
            if kind == "job":
                for c in job["clips"]:
                    if c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error="The video stopped before this clip was made.")
                _set(job, status="error", error=safe.friendly(e), stage="Stopped")
                creators.log(job["creator"], f"Video failed: {safe.friendly(e)[:200]}")
            else:
                for c in job.get("clips", []):
                    if c.get("id") == cid and c.get("status") in ("queued", "rendering"):
                        c.update(status="error", error=safe.friendly(e)[:200])
                save(job)
                ctx.bump()
        finally:
            ctx._uid.reset(token)
            if kind == "job":
                _q.done(a)


def _pick_up_after_restart():
    """Videos and single clips that were being made when the server stopped: queued again, oldest first."""
    waiting = sorted((j for j in all_jobs() if j.get("status") == "queued" and j.get("resume")), key=lambda j: j["created"])
    for j in waiting:
        _q.put(("job", j["id"], None), user=j["user"])
    for j in all_jobs():
        for cid in j.pop("remake", []):
            _q.put(("clip", j["id"], cid))
        if j.get("status") == "done":
            save(j)


def start():
    load.start()
    load_all()
    _pick_up_after_restart()
    for _ in range(max(1, config.JOB_WORKERS)):
        threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_worker, args=(True,), daemon=True).start()   # re-making a single clip never waits behind whole videos
    for _ in range(max(1, config.LIVE_RENDER_WORKERS)):
        threading.Thread(target=_live_worker, daemon=True).start()
    threading.Thread(target=_housekeeping_loop, daemon=True).start()
