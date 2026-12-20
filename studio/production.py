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
import time

import sqlalchemy as sa

from . import ai, branding, campaign_rules, creators, ctx, db, jobs, load, media, tools, video_intel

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
    video_unknowns = []
    if key and not camp:
        video_unknowns.append("The campaign this video was made for is not in My campaigns any more, so its "
                              "length and hashtag rules cannot be checked.")
    rows = []
    for cr in v["clips"]["records"]:
        # Each problem is its reason and the one thing to do about it. The first problem gives the fix, so the
        # advice comes from the same fact as the reason, never from reading the reason's words back.
        problems, b_issues = [], []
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
                for why in campaign_rules.check_clip(job, raw_by_id.get(str(cr["id"])) or {},
                                                     campaign_key=key, skip=("duration", "hashtags")):
                    problems.append((why, "fix the clip or confirm the campaign rules"))
            b_issues = branding.issues_for_clip(job, raw_by_id.get(str(cr["id"])) or {}, brand)
            problems += b_issues
            if not (cr["title"] or cr["heading"]):
                problems.append(("It has no heading or title.", "give it a title"))
            if cr["score"] is not None and cr["score"] < 60:
                problems.append((f"Its readiness score is {cr['score']:g}, below 60.", "watch it once before posting"))
        decision = "fail" if cr["status"] == "error" else "needs a look" if problems else "pass"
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
                     "last_checked": now, "last_checked_text": _iso(now)})
    counts = {d: sum(1 for r in rows if r["decision"] == d) for d in DECISIONS}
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
