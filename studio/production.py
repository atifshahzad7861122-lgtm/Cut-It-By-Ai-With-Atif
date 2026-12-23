"""Clip production and quality control: what will be made, and whether a made clip may go out.

Two questions, answered from what PeakCut already knows:

* **A plan** says what a video will become: how many clips at most, how long they may be, which look and captions,
  which campaign hashtags, and which programme or setting each answer came from. It names what stops a start, such
  as no working AI key, a full drive or ffmpeg missing. It starts nothing.
* **A review** decides, clip by clip, whether a finished clip may be posted: `pass`, `needs a look` or `fail`, with
  the reasons in plain words and one thing to do about it. It checks the clip against the campaign's own rules
  (length and hashtags) as well as PeakCut's sound and picture checks. A check that was never made is a "needs a
  look", never a pass.

The words a clip contains come from a video. They are copied as text, cut short and never followed as an
instruction. Nothing here posts, deletes, renders or changes a clip.
"""
import json
import threading
import time
from pathlib import Path

import sqlalchemy as sa

from . import ai, branding, campaign_rules, clipcheck, config, creators, ctx, db, jobs, load, media, tools, video_intel, workflow

DECISIONS = ("pass", "needs a look", "fail")


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _creator(cid: str):
    if not cid:
        return None
    c = creators.get(cid)
    if not c:
        raise LookupError(cid)
    return c


def _campaign(key: str):
    if not key:
        return None
    for e in creators.lib_all():
        if e["key"] == key:
            return e
    raise LookupError(key)


def _settings(c: dict, camp: dict) -> dict:
    """The settings a video made for this streamer and campaign would use: the campaign's rules on top."""
    if c:
        return creators.settings_for(c, camp["key"] if camp else "")
    return {**creators.DEFAULTS, **((camp or {}).get("rules") or {})}


def _rules(s: dict, camp: dict) -> dict:
    """The rules that shape the clips, as numbers a person can read."""
    return {"max_clips": int(s.get("max_clips") or creators.DEFAULTS["max_clips"]),
            "min_len": int(s.get("min_len") or creators.DEFAULTS["min_len"]),
            "max_len": int(s.get("max_len") or creators.DEFAULTS["max_len"]),
            "style": str(s.get("style") or creators.DEFAULTS["style"]),
            "layout": str(s.get("layout") or creators.DEFAULTS["layout"]),
            "captions": bool(s.get("captions", True)),
            "focus": str(s.get("focus") or "")[:300],
            "hashtags": [str(t)[:40] for t in ((camp or {}).get("hashtags") or [])][:12],
            "rate_per_1000": float((camp or {}).get("rate") or 0.0)}


def _source_of(camp: dict, c: dict) -> str:
    if camp and camp.get("rules"):
        return "the campaign's own rules"
    if c:
        return "the streamer's settings"
    return "PeakCut's defaults"


# ---------------------------------------------------------------- the plan
def plan(creator_id: str = "", campaign_key: str = "", job_id: str = "", url: str = "",
         now: float = None) -> dict:
    """What a video would become, and what stops it. Nothing is started."""
    now = time.time() if now is None else now
    job = None
    if job_id:
        job = jobs.get(job_id)
        if not job:
            raise LookupError(job_id)
        creator_id = job.get("creator") or ""
        campaign_key = job.get("campaign") or campaign_key
    c = _creator(creator_id)
    camp = _campaign(campaign_key)
    s = _settings(c, camp)
    rules = _rules(s, camp)
    brand = branding.effective(campaign_key=camp["key"] if camp else "", creator_id=c["id"] if c else "")
    blockers, warnings, unknowns = [], [], []
    length_problem = campaign_rules.clip_length_problem(rules["min_len"], rules["max_len"])
    if length_problem:
        blockers.append("The clip length rules do not fit PeakCut's clipper: " + length_problem)
    if not ai.ready():
        blockers.append("PeakCut has no working AI key, so no video can start.")
    if load.disk_full():
        blockers.append("The drive PeakCut saves to is almost full.")
    if tools.missing():
        blockers.append("ffmpeg is missing, so clips cannot be made.")
    if camp and not camp.get("ready", True):
        blockers.append("That campaign is not set up yet.")
    if url and not media.site_allowed(url):
        blockers.append("That link is not a YouTube, Twitch or Kick link.")
    if not camp:
        warnings.append("No campaign is set: its clips carry no campaign hashtags or small text.")
        unknowns.append("The pay is not known because no campaign is set.")
    elif not rules["hashtags"]:
        warnings.append("This campaign asks for no hashtags.")
    if not c:
        warnings.append("No streamer is set: its clips use the account's default look.")
    if brand:
        if brand.get("template") and brand["template"] != s.get("template"):
            warnings.append("Your branding profile uses the style '" + (brand.get("template_name") or brand["template"])
                            + "', but this video would use '" + branding.style_name(s.get("template")) + "'.")
        if brand.get("hashtags"):
            have = [str(t).lower() for t in rules["hashtags"]]
            missing = [t for t in brand["hashtags"] if str(t).lower() not in have]
            if missing:
                warnings.append("Your branding profile asks for " + ", ".join("#" + str(t) for t in missing[:5])
                                + ", but this campaign's hashtags do not include them.")
    if camp and rules["rate_per_1000"] <= 0:
        unknowns.append("The campaign's pay is not filled in, so what a clip can earn is not known.")
    unknowns.append("PeakCut cannot promise how many good moments a video has until it has watched it.")
    unknowns.append("The campaign's page is not opened here: its hashtags and rules are the ones saved in "
                    "My campaigns.")
    if job:
        unknowns.append("This plan is for the video as it is saved; changing its campaign means starting a new video.")
    record = {"key": "plan:job:" + str(job.get("id")) if job else
                   f"plan:creator:{c['id'] + ':' if c else ''}{camp['key'] if camp else 'account'}",
              "kind": "plan", "job_id": str(job.get("id")) if job else "",
              "title": (job or {}).get("title") or (camp or {}).get("name") or (c or {}).get("name") or "PeakCut",
              "decision": "can start" if not blockers else "blocked",
              "creator": {"id": c["id"], "name": c["name"]} if c else None,
              "campaign": {"key": camp["key"], "name": camp["name"], "rate_per_1000": camp["rate"],
                           "hashtags": [str(t)[:40] for t in camp["hashtags"][:12]]} if camp else None,
              "what": rules, "source_of_rules": _source_of(camp, c),
              "can_start": not blockers, "blockers": blockers, "warnings": warnings, "unknowns": unknowns,
              "job": {"id": job.get("id"), "title": job.get("title"), "status": job.get("status"),
                      "clips": len(job.get("clips") or []),
                      "options": {k: (job.get("options") or {}).get(k) for k in
                                  ("max_clips", "min_len", "max_len", "style", "captions")}}
                     if job else None,
              "branding": ({"saved": True, "scope": brand["scope"], "key": brand["key"], "label": brand["label"],
                            "display_name": brand["display_name"], "template": brand["template"],
                            "template_name": brand["template_name"], "hashtags": brand["hashtags"],
                            "ready": brand["ready"], "missing": brand["missing"]} if brand else
                           {"saved": False, "note": "No branding profile is saved for this video yet. Save one in "
                                                    "Agents > Campaigns to add branding checks."}),
              "last_checked": now, "last_checked_text": _iso(now), "problem": ""}
    try:
        save([record])
    except Exception:  # noqa: BLE001 - a busy database must not hide the plan
        record["problem"] = "the plan could not be saved just now"
    return record


_FP_LOCK = threading.RLock()


def _fp_file(uid: str) -> Path:
    return config.user_dir(uid) / "clip_fingerprints.json"


def _load_fps(uid: str) -> dict:
    try:
        raw = json.loads(_fp_file(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save_fps(uid: str, data: dict) -> None:
    with _FP_LOCK:
        f = _fp_file(uid)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        tmp.replace(f)


def _brand_kit_issues(job: dict, clip: dict, camp: dict) -> list:
    """Brand-kit consistency for one clip: trace hash, rules version, style, watermark and hashtags."""
    if not isinstance(clip, dict):
        return []
    try:
        from . import brand_kits
    except Exception:  # noqa: BLE001 - a missing module never hides the clip check
        return []
    trace = clip.get("brand_kit") if isinstance(clip.get("brand_kit"), dict) else {}
    kit = None
    if trace.get("id"):
        try:
            kit = brand_kits.get(str(trace["id"]))
        except Exception:  # noqa: BLE001
            kit = None
        if not kit:
            return [("The brand kit used for this clip is no longer available.",
                     "make it again with an approved brand kit, or review it by hand")]
    elif camp:
        try:
            kit = brand_kits.active_for_campaign(camp, user=job.get("user") or ctx.uid())
        except Exception:  # noqa: BLE001
            kit = None
        if not kit:
            return []
    else:
        return []
    if not isinstance(kit, dict):
        return []
    out = []
    if trace.get("id"):
        if kit.get("status") not in ("approved", "ready_to_apply", "manual_setup_required"):
            out.append(("The brand kit used for this clip is no longer approved.",
                        "use the current approved brand kit"))
        if str(kit.get("kit_hash") or "") != str(trace.get("hash") or ""):
            out.append(("The brand kit changed after this clip was made.",
                        "make it again with the current approved brand kit"))
        ck = kit.get("campaign") or {}
        if int(ck.get("rules_version") or 0) != int(trace.get("rules_version") or 0) or \
                str(ck.get("rules_hash") or "") != str(trace.get("rules_hash") or ""):
            out.append(("The campaign rules for this brand kit changed.",
                        "review the rules and make the clip again"))
    else:
        out.append(("This campaign has an approved brand kit, but this clip was not made with it.",
                    "make it again with the approved brand kit"))
    fields = kit.get("fields") or {}

    def kit_value(name):
        f = fields.get(name) or {}
        return f.get("value") if isinstance(f, dict) else f

    want_template = str(kit_value("template") or "")
    have_template = str(clip.get("template") or (job.get("options") or {}).get("template") or "")
    if want_template and have_template != want_template:
        out.append((f"Its style is not the brand kit's style '{want_template}'.",
                    "make it again with the approved brand kit"))
    want_wm = str(kit_value("watermark_text") or "").strip()
    look = clip.get("look") if isinstance(clip.get("look"), dict) else {}
    have_wm = " ".join(str(x or "") for x in (clip.get("watermark"), clip.get("watermark_text"),
                                              look.get("watermark"), clip.get("overlay_text"))).strip()
    if want_wm and (not have_wm or want_wm.lower() not in have_wm.lower()):
        out.append((f"It is missing the brand kit watermark: \"{want_wm[:60]}\".",
                    "make it again with the approved brand kit"))
    want_tags = [str(t) for t in (kit_value("hashtags") or []) if str(t).strip()]
    have_tags = [str(t).lstrip("#").lower() for t in (clip.get("hashtags") or [])]
    missing = [t for t in want_tags if str(t).lstrip("#").lower() not in have_tags]
    if missing:
        out.append(("It is missing the brand kit's hashtags: " + ", ".join("#" + t.lstrip("#") for t in missing[:5]) + ".",
                    "add the brand kit hashtags before posting"))
    return out


# ---------------------------------------------------------------- the review
def review(job_id: str = "", now: float = None) -> dict:
    """Decide, clip by clip, whether a finished clip may be posted. Nothing is changed."""
    now = time.time() if now is None else now
    if job_id:
        job = jobs.get(job_id)
        if not job:
            raise LookupError(job_id)
    else:
        newest = jobs.list_jobs()
        if not newest:
            raise LookupError("no videos")
        job = newest[0]
    v = video_intel.from_job(job, now)
    cid, key = job.get("creator") or "", job.get("campaign") or ""
    c = creators.get(cid) if cid else None
    camp = next((e for e in creators.lib_all() if e["key"] == key), None) if key else None
    s = _settings(c, camp)
    rules = _rules(s, camp)
    brand = branding.effective(campaign_key=key, creator_id=cid)
    raw_by_id = {str(x.get("id")): x for x in (job.get("clips") or []) if isinstance(x, dict)}
    uid = job.get("user") or ctx.uid()
    fps = _load_fps(uid)
    fps_changed = False
    seen_hashes = {}
    video_unknowns = []
    if key and not camp:
        video_unknowns.append("The campaign this video was made for is not in My campaigns any more, so its "
                              "length and hashtag rules cannot be checked.")
    rows = []
    for cr in v["clips"]["records"]:
        # Each problem is its reason and the one thing to do about it. The first problem gives the fix, so the
        # advice comes from the same fact as the reason, never from reading the reason's words back.
        problems, b_issues, kit_issues = [], [], []
        raw_clip = raw_by_id.get(str(cr["id"])) or {}
        clip_file = ((Path(job["dir"]) / "clips" / str(raw_clip.get("file")))
                     if raw_clip.get("file") and job.get("dir") else None)
        content_hash = str(raw_clip.get("content_hash") or "")
        if not content_hash and clip_file and clip_file.is_file():
            content_hash, _size = workflow.file_sha256(clip_file)
        matches = []
        if content_hash:
            for old in (fps.get(content_hash) or []):
                if isinstance(old, dict) and not (str(old.get("job_id")) == str(job.get("id"))
                                                  and str(old.get("clip_id")) == str(cr["id"])):
                    matches.append({"job_id": old.get("job_id") or "", "clip_id": old.get("clip_id") or "",
                                    "title": old.get("title") or "", "campaign": old.get("campaign") or ""})
            for old in (seen_hashes.get(content_hash) or []):
                if not any(m["job_id"] == old["job_id"] and m["clip_id"] == old["clip_id"] for m in matches):
                    matches.append({"job_id": old["job_id"], "clip_id": old["clip_id"], "title": old["title"],
                                    "campaign": old.get("campaign") or ""})
        duplicate = {"checked": bool(content_hash), "is_duplicate": bool(matches), "matches": matches[:5],
                     "reason": ("This clip is the same video file as "
                                + ", ".join(f"clip {m['clip_id']} in video {m['job_id']}" for m in matches[:3])
                                + ". Make a different clip or delete one copy.") if matches else ""}
        fmt = raw_clip.get("format") if isinstance(raw_clip.get("format"), dict) else {}
        if cr["status"] == "error":
            problems.append(("It was not made: " + (cr["error"] or "no reason was kept")[:200],
                             "make it again, or delete it"))
        elif cr["status"] != "done":
            problems.append(("It is still being made.", "wait: it is still being made"))
        else:
            if not cr["quality"]["checked"]:
                problems.append(("Its sound and picture were not checked.",
                                 "check its sound and picture before posting"))
            problems += [(p, "listen to it and fix or replace it") for p in cr["quality"]["problems"]]
            if key and not camp:
                problems.append(("The campaign's rules are not known, so it cannot be checked against them.",
                                 "add the campaign to My campaigns again, or review it by hand"))
            else:
                if cr["seconds"] < rules["min_len"] or cr["seconds"] > rules["max_len"]:
                    problems.append((f"It is {cr['seconds']:g} seconds; the rules ask for {rules['min_len']} to "
                                     f"{rules['max_len']} seconds.",
                                     "trim it to the campaign's length, or pick another moment"))
                have = [str(t).lower() for t in cr["hashtags"]]
                missing = [t for t in rules["hashtags"] if t.lower() not in have]
                if missing:
                    problems.append(("It does not carry the campaign's hashtags: "
                                     + ", ".join("#" + t for t in missing[:5]) + ".",
                                     "add the campaign's hashtags before posting"))
                # Structured campaign rules: required but unconfirmed rules block, and known rules must fit.
                # Length and hashtags were checked just above with the older plain wording.
                for why in campaign_rules.check_clip(job, raw_clip,
                                                     campaign_key=key, skip=("duration", "hashtags")):
                    problems.append((why, "fix the clip or confirm the campaign rules"))
            b_issues = branding.issues_for_clip(job, raw_clip, brand)
            kit_issues = _brand_kit_issues(job, raw_clip, camp) if camp else []
            problems += b_issues + kit_issues
            if duplicate["is_duplicate"]:
                problems.append((duplicate["reason"], "delete one copy or make a different clip"))
            if not fmt.get("checked") and clip_file and clip_file.is_file():
                fmt = clipcheck.format_report(clip_file, duration=cr.get("seconds"))
            for fp in (fmt.get("problems") or []):
                text_problem = str(fp.get("text") or fp.get("code") or "a format problem")
                if text_problem not in [r for r, _fix in problems]:
                    problems.append((text_problem, "make the clip again with the right size, shape and length"))
            if not (cr["title"] or cr["heading"]):
                problems.append(("It has no heading or title.", "give it a title"))
            if cr["score"] is not None and cr["score"] < 60:
                problems.append((f"Its readiness score is {cr['score']:g}, below 60.", "watch it once before posting"))
        decision = "fail" if cr["status"] == "error" else "needs a look" if problems else "pass"
        if content_hash:
            entry = {"job_id": str(job.get("id")), "clip_id": str(cr["id"]),
                     "title": str(cr["title"] or cr["heading"] or "")[:200],
                     "campaign": key, "version": int(raw_clip.get("version") or 0), "checked_at": now}
            seen_hashes.setdefault(content_hash, []).append(entry)
            existing = [x for x in (fps.get(content_hash) or []) if isinstance(x, dict)
                        and not (str(x.get("job_id")) == str(job.get("id")) and str(x.get("clip_id")) == str(cr["id"]))]
            fps[content_hash] = (existing + [entry])[-20:]
            fps_changed = True
        rows.append({"key": "qc:" + str(job.get("id")) + ":" + cr["id"], "kind": "qc", "job_id": str(job.get("id")),
                     "clip_id": cr["id"], "title": cr["title"] or cr["heading"],
                     "decision": decision, "can_post": decision == "pass", "status": cr["status"],
                     "score": cr["score"], "band": cr["band"],
                     "reasons": [r for r, _fix in problems][:6] or
                                ["Nothing is wrong with it: its sound, picture, length and text fit."],
                     "fix": problems[0][1] if problems else "post it",
                     "unknowns": cr["unknowns"][:4],
                     "branding": {"checked": bool(brand), "matched": (not b_issues) if brand else None,
                                  "issues": [r for r, _fix in b_issues]},
                     "brand_kit": {"issues": [r for r, _fix in kit_issues],
                                   "matched": (not kit_issues) if (kit_issues or raw_clip.get("brand_kit")) else None},
                     "content_hash": content_hash, "duplicate": duplicate,
                     "format": fmt or {"checked": False, "error": "The clip file is not available to check."},
                     "checks": [c for c in (raw_clip.get("checks") or []) if isinstance(c, dict)][:20],
                     "compliance": {"text_checked": True, "visual_checked": False, "audio_checked": False,
                                    "note": "Text is checked against campaign rule words and simple character swaps. "
                                            "Picture and sound are not scanned for prohibited content, so the owner "
                                            "must review those."},
                     "last_checked": now, "last_checked_text": _iso(now)})
    counts = {d: sum(1 for r in rows if r["decision"] == d) for d in DECISIONS}
    if fps_changed:
        try:
            _save_fps(uid, fps)
        except Exception:  # noqa: BLE001 - a fingerprint file problem must not hide the decisions
            pass
    problem = ""
    try:
        save(rows)
    except Exception:  # noqa: BLE001 - a busy database must not hide the decisions
        problem = "the decisions could not be saved just now"
    return {"checked_at": now, "checked_at_text": _iso(now),
            "video": {"id": job.get("id"), "title": str(job.get("title") or "")[:200],
                      "status": job.get("status"), "campaign": key, "creator": cid,
                      "clips": {"total": len(rows), **counts}},
            "campaign": {"key": camp["key"], "name": camp["name"], "rate_per_1000": camp["rate"]} if camp else None,
            "branding": ({k: brand[k] for k in ("scope", "key", "label", "display_name", "template",
                                                   "template_name", "hashtags", "ready", "missing")}
                          if brand else None),
            "rules": rules, "clips": rows, "counts": counts, "unknowns": video_unknowns,
            "problem": problem,
            "limits": "This review uses what PeakCut already wrote down. It does not watch the clip again and it "
                      "does not post it. A check that was never made is a \"needs a look\", never a pass."}


def correction(job_id: str, clip_id: str, changes: dict, note: str = "", now: float = None) -> dict:
    """Ask for a safe correction of one clip. Keeps earlier version details, expires old approvals, and the new
    clip must pass review and get a new owner approval before it can be posted."""
    now = time.time() if now is None else now
    job = jobs.get(str(job_id or ""))
    if not job:
        raise LookupError(job_id)
    clip = next((c for c in (job.get("clips") or []) if c.get("id") == clip_id), None)
    if not clip:
        raise LookupError(clip_id)
    if clip.get("status") in ("queued", "rendering"):
        raise ValueError("That clip is already being made.")
    if not isinstance(changes, dict) or not changes:
        raise ValueError("Say what to change: start, end, title, captions or another clip setting.")
    try:
        from . import approvals
        invalidated = approvals.invalidate(str(job_id), str(clip_id), user=job.get("user") or ctx.uid(),
                                          now=now, reason="A correction was requested; the clip needs a new approval.")
    except Exception:  # noqa: BLE001
        invalidated = 0
    jobs.request_render(str(job_id), str(clip_id), changes)
    record = {"key": "correction:" + str(job_id) + ":" + str(clip_id), "kind": "qc", "job_id": str(job_id),
              "clip_id": str(clip_id), "title": str(clip.get("title") or clip.get("hook") or "")[:200],
              "decision": "correction", "previous_versions": list(clip.get("previous_versions") or [])[-10:],
              "changes": sorted(str(k) for k in changes), "note": str(note or "")[:300],
              "approvals_invalidated": invalidated, "last_checked": now, "last_checked_text": _iso(now),
              "next": "Wait for the new clip, review it, then ask the owner to approve it again."}
    try:
        save([record])
    except Exception:  # noqa: BLE001
        pass
    return record


def start(url: str, creator_id: str = "", campaign_key: str = "", style: str = "") -> dict:
    """Start a video for a streamer and campaign, with the campaign's rules. PeakCut's own checks and limits apply."""
    from . import server
    if not media.site_allowed(str(url or "")):
        raise ValueError("That is not a YouTube, Twitch or Kick link.")
    options = {}
    if campaign_key:
        camp = _campaign(campaign_key)
        if not camp.get("ready", True):
            raise ValueError("That campaign is not set up yet.")
        options["campaign"] = campaign_key
    if style:
        options["style"] = style
    body = {"url": url, "options": options}
    if creator_id:
        _creator(creator_id)
        body["creator"] = creator_id
    return server.create_from_link(body=body)


# ---------------------------------------------------------------- saving and reading back
def save(records, user: str = None) -> int:
    """Write each plan or review decision down for this account. `first_seen` stays the first time it was seen."""
    user = user or ctx.uid()
    written = 0
    with db.engine.begin() as c:
        for r in records:
            where = (db.production_records.c.user_id == user, db.production_records.c.key == r["key"])
            old = c.execute(sa.select(db.production_records.c.first_seen).where(*where)).first()
            first = old._mapping["first_seen"] if old else r["last_checked"]
            vals = {"kind": r["kind"], "job_id": r.get("job_id") or "", "clip_id": r.get("clip_id") or "",
                    "title": str(r.get("title") or "")[:200], "decision": str(r.get("decision") or "")[:20],
                    "record": json.dumps(r, default=str)[:20000], "last_checked": r["last_checked"],
                    "updated_at": time.time()}
            if old:
                c.execute(sa.update(db.production_records).where(*where).values(**vals))
            else:
                c.execute(sa.insert(db.production_records).values(user_id=user, key=r["key"], first_seen=first, **vals))
            written += 1
    return written


def saved(limit: int = 50, user: str = None) -> list:
    """The plans and decisions PeakCut kept for this account, newest first."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.production_records).where(db.production_records.c.user_id == user)
                         .order_by(db.production_records.c.updated_at.desc())
                         .limit(max(1, min(int(limit or 50), 200)))).all()
    out = []
    for r in rows:
        m = r._mapping
        try:
            record = json.loads(m["record"] or "null")
        except ValueError:
            record = None
        out.append({"key": m["key"], "kind": m["kind"], "job_id": m["job_id"], "clip_id": m["clip_id"],
                    "title": m["title"], "decision": m["decision"], "last_checked": m["last_checked"],
                    "first_seen": m["first_seen"], "record": record})
    return out
