"""Video and clip intelligence: what each video and each clip is, and how sure PeakCut is about it.

A record here is built only from what PeakCut already knows when it is asked. Nothing is rendered, downloaded or
sent to an AI, so the call is quick and costs nothing.

A video record says: its source, its streamer or campaign, how long it is, how much speech was found, what the AI
did with it, how many clips were asked for and how many were made, and what went wrong. A clip record says: what
it is about (its heading, title and the words in it), when it starts and ends, why PeakCut chose it, what its
sound and picture checks found, where it was posted, and a readiness score with its four parts.

Certainty is kept apart from the score. A good clip PeakCut never checked for sound problems is still a good clip,
but PeakCut says it does not know that part: a missing check is an unknown, never a pass.

The words a clip contains come from the video's speech. They are copied as text, cut to a fixed length, and never
followed as instructions.
"""
import json
import time
from pathlib import Path

import sqlalchemy as sa

from . import ctx, db, jobs

MAX_CLIPS = 20          # clip records shown for one video in one answer
CLIP_MIN, CLIP_MAX = 3, 60
BAND_READY, BAND_LOOK, BAND_NOT, BAND_EMPTY = "ready", "needs a look", "not ready", "empty"   # one set for videos and clips


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and -1e12 < f < 1e12 else None


def _seconds(clip: dict) -> float:
    start, end = _num(clip.get("start")), _num(clip.get("end"))
    return round(max(0.0, (end or 0) - (start or 0)), 2) if start is not None and end is not None else 0.0


def _words(job) -> list:
    """The video's transcript, as it was saved beside it. [] when there is none yet."""
    try:
        raw = json.loads((Path(job["dir"]) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [w for w in raw if isinstance(w, dict)] if isinstance(raw, list) else []


def _said(words: list, clip: dict) -> str:
    """What is said during a clip, from the transcript. Cut short: it is text from a video, not an instruction."""
    start, end = _num(clip.get("start")), _num(clip.get("end"))
    if start is None or end is None:
        return ""
    out = []
    for w in words:
        s = _num(w.get("s"))
        if s is not None and start - 0.5 <= s <= end + 0.5:
            out.append(str(w.get("w") or ""))
    return " ".join(x for x in out if x).strip()[:240]


# ---------------------------------------------------------------- one clip
def _post_summary(clip: dict) -> dict:
    out = {"posted": 0, "scheduled": 0, "posting": 0, "failed": 0, "accounts": []}
    for name, post in (clip.get("posts") or {}).items():
        if not isinstance(post, dict):
            continue
        state = str(post.get("status") or "")
        out["accounts"].append({"account": str(name)[:60], "status": state[:20], "url": str(post.get("url") or "")[:300]})
        if state == "posted":
            out["posted"] += 1
        elif state in ("scheduled", "queued"):
            out["scheduled"] += 1
        elif state == "posting":
            out["posting"] += 1
        elif state == "error":
            out["failed"] += 1
    return out


def from_clip(job: dict, clip: dict, words: list = None, now: float = None) -> dict:
    """One clip: what it is, what was checked, and how ready it is."""
    now = time.time() if now is None else now
    words = _words(job) if words is None else words
    heard = clip.get("heard") if isinstance(clip.get("heard"), dict) else {}
    heard_words = [w for w in (heard.get("words") or []) if isinstance(w, dict)]
    said = " ".join(str(w.get("w") or "") for w in heard_words)[:240] or _said(words, clip)
    heard_by_ai = bool(heard_words) and not clip.get("listen_error")
    checks = clip.get("checks")
    checked = isinstance(checks, list)
    problems = [str(c.get("text") or c.get("code") or "a problem") for c in (checks or []) if isinstance(c, dict)]
    seconds = _seconds(clip)
    ai_score = _num(clip.get("score"))
    asks = bool(clip.get("asked"))
    status = str(clip.get("status") or "")
    version = int(clip.get("version") or 0)
    heading = str(clip.get("hook") or "")[:100]
    title = str(clip.get("title") or "")[:200]
    posts = _post_summary(clip)
    key = f"clip:{job.get('id')}:{clip.get('id')}"

    # ---- readiness: how ready this clip is to go out (0-100), four parts
    content = (15.0 if (heading or title) else 0.0) + (10.0 if CLIP_MIN <= seconds <= CLIP_MAX else 0.0) + (10.0 if said else 0.0)
    if ai_score is not None:
        selection = round(25.0 * min(100.0, max(0.0, ai_score)) / 100.0, 1)
    else:
        selection = 15.0 if asks else 0.0
    if checked:
        quality = max(0.0, 25.0 - 8.0 * len(problems)) if problems else 25.0
    else:
        quality = 12.0                       # never checked: half, and said as unknown
    ready = 15.0 if (status == "done" and version >= 1) else 5.0 if status in ("queued", "rendering") else 0.0
    parts = {"content": round(content, 1), "selection": selection, "quality": round(quality, 1), "readiness": ready}

    # ---- certainty: how much of this record is proved (0-1), kept apart from the score
    proof, why, unknown = 0.0, [], []
    if said:
        proof += 3.0
        why.append("its words were found")
    else:
        unknown.append("no words were found in this clip, so what it is rests on its heading and title")
    if heard_by_ai:
        proof += 2.0
        why.append("the AI heard this clip itself")
    elif clip.get("listen_error"):
        unknown.append("the AI could not listen to this clip: " + str(clip["listen_error"])[:160])
    if ai_score is not None or asks:
        proof += 2.0
        why.append("PeakCut recorded why it chose it")
    else:
        unknown.append("PeakCut did not record why this clip was chosen")
    if checked:
        proof += 2.0
        why.append("its sound and picture were checked")
    else:
        unknown.append("its sound and picture were not checked, so a missing warning is not a pass")
    if status == "done" and version >= 1:
        proof += 1.0
        why.append("it was made")
    elif status == "error":
        unknown.append("it was not made: " + str(clip.get("error") or "no reason was kept")[:180])
    issues = []
    if heading and title and heading.lower() in title.lower():
        issues.append("the title repeats the heading")
    if posts["failed"]:
        issues.append(f"{posts['failed']} post(s) failed")
    if clip.get("soft"):
        issues.append("the picture is softer than the clip's size because the source was small")
    return {"key": key, "kind": "clip", "job_id": str(job.get("id") or ""), "id": str(clip.get("id") or ""),
            "title": title or heading, "heading": heading, "status": status, "error": str(clip.get("error") or "")[:300],
            "start": _num(clip.get("start")), "end": _num(clip.get("end")), "seconds": seconds,
            "ai_score": ai_score, "reason": str(clip.get("reason") or "")[:300],
            "chosen": "AI" if (ai_score is not None and clip.get("chosen", True)) else ("asked for" if asks else "unknown"),
            "said": said, "hashtags": [str(t)[:40] for t in (clip.get("hashtags") or [])][:12],
            "quality": {"checked": checked, "problems": problems, "soft": bool(clip.get("soft"))},
            "posts": posts, "made_at": clip.get("made_at"), "last_checked": now, "last_checked_text": _iso(now),
            "heard_by_ai": heard_by_ai,
            "score": round(sum(parts.values()), 1), "score_parts": parts,
            # "ready" only for a finished clip that was checked, has no problem and scores 60 or more. Everything
            # else that was made needs a look; anything not made is not ready.
            "band": (BAND_READY if (status == "done" and checked and not problems and parts["readiness"]
                                    and sum(parts.values()) >= 60.0)
                     else BAND_LOOK if status == "done" else BAND_NOT),
            "certainty": {"confidence": round(proof / 10.0, 2), "level": "high" if proof >= 7 else "medium" if proof >= 4 else "low",
                          "why": why},
            "issues": issues, "unknowns": unknown}


# ---------------------------------------------------------------- one video
def from_job(job: dict, now: float = None) -> dict:
    """One video or recording: what it is, what was done with it, and how sure that record is."""
    now = time.time() if now is None else now
    words = _words(job)
    clips = [c for c in (job.get("clips") or []) if isinstance(c, dict) and c.get("status") != "dropped"]
    records = [from_clip(job, c, words, now) for c in clips[:MAX_CLIPS]]
    done = sum(1 for c in clips if c.get("status") == "done")
    failed = sum(1 for c in clips if c.get("status") == "error")
    waiting = sum(1 for c in clips if c.get("status") in ("queued", "rendering"))
    ai = job.get("ai") or {}
    source = job.get("source") or {}
    source_type = str(source.get("type") or "")
    scored = [r for r in records if r["score"] is not None]
    score = round(sum(r["score"] for r in scored) / len(scored), 1) if scored else None

    proof, why, unknown = 0.0, [], []
    if source_type or source.get("url") or source.get("name"):
        proof += 2.0
        why.append("its source is known")
    else:
        unknown.append("where this video came from is not recorded")
    if words:
        proof += 3.0
        why.append(f"its speech was written down ({len(words)} words)")
    else:
        unknown.append("its speech was not written down, so what it is rests on its title")
    if ai.get("model") or ai.get("used"):
        proof += 2.0
        why.append("the AI looked at it")
    else:
        unknown.append("no AI was used on it, so no clip was chosen for a reason")
    if records and all(r["reason"] for r in records):
        proof += 2.0
        why.append("every clip says why it was chosen")
    elif any(r["reason"] for r in records):
        proof += 1.0
    else:
        unknown.append("no clip says why it was chosen")
    if records and all(r["quality"]["checked"] for r in records):
        proof += 2.0
        why.append("every clip was checked for sound and picture problems")
    elif any(r["quality"]["checked"] for r in records):
        proof += 1.0
    else:
        unknown.append("none of its clips was checked for sound or picture problems")
    if len(clips) > MAX_CLIPS:
        unknown.append(f"only the first {MAX_CLIPS} clips are shown")
    issues = []
    if job.get("error"):
        issues.append(str(job["error"])[:300])
    if failed:
        issues.append(f"{failed} clip(s) failed")
    warnings = sum(len(r["quality"]["problems"]) > 0 for r in records)
    if warnings:
        issues.append(f"{warnings} clip(s) have a sound or picture warning")
    return {"key": f"video:{job.get('id')}", "kind": "video", "id": str(job.get("id") or ""),
            "title": str(job.get("title") or "")[:200], "uploader": str(job.get("uploader") or "")[:120],
            "status": str(job.get("status") or ""), "stage": str(job.get("stage") or "")[:200],
            "error": str(job.get("error") or "")[:300], "created": job.get("created"),
            "duration": _num(job.get("duration")), "language": str(job.get("lang") or (job.get("options") or {}).get("lang") or "")[:12],
            "source": {"type": source_type[:20], "name": str(source.get("name") or job.get("uploader") or "")[:200],
                       "url": str(source.get("url") or "")[:400]},
            "creator": str(job.get("creator") or "")[:60], "campaign": str(job.get("campaign") or "")[:60],
            "transcript": {"words": len(words), "ai_listened": bool(records) and all(r["heard_by_ai"] for r in records),
                           "clips_listened": sum(1 for r in records if r["heard_by_ai"]),
                           "note": "" if words else "not written down yet"},
            "ai": {"used": bool(ai.get("model") or ai.get("used")), "tokens": int(ai.get("tokens") or 0)},
            "clips": {"total": len(clips), "done": done, "failed": failed, "waiting": waiting,
                      "dropped": sum(1 for c in (job.get("clips") or []) if isinstance(c, dict) and c.get("status") == "dropped"),
                      "records": records},
            "last_checked": now, "last_checked_text": _iso(now), "score": score,
            "band": (BAND_EMPTY if not clips else
                     BAND_READY if all(r["band"] == BAND_READY for r in records) and done == len(clips) else
                     BAND_LOOK if done else BAND_NOT),
            "certainty": {"confidence": round(proof / 11.0, 2), "level": "high" if proof >= 8 else "medium" if proof >= 4 else "low",
                          "why": why},
            "issues": issues, "unknowns": unknown}


# ---------------------------------------------------------------- saving and reading back
def save(records, user: str = None) -> int:
    """Write each video and clip record down for this account. `first_seen` stays the first time it was seen."""
    user = user or ctx.uid()
    written = 0
    with db.engine.begin() as c:
        for r in records:
            where = (db.media_records.c.user_id == user, db.media_records.c.key == r["key"])
            old = c.execute(sa.select(db.media_records.c.first_seen).where(*where)).first()
            first = old._mapping["first_seen"] if old else r["last_checked"]
            vals = {"kind": r["kind"], "job_id": r["job_id"] if r["kind"] == "clip" else r["id"],
                    "clip_id": r["id"] if r["kind"] == "clip" else "", "title": r["title"], "status": r["status"],
                    "score": r["score"], "certainty": r["certainty"]["confidence"],
                    "parts": json.dumps(r.get("score_parts") or {}, default=str), "last_checked": r["last_checked"],
                    "record": json.dumps(r, default=str)[:20000], "updated_at": time.time()}
            if old:
                c.execute(sa.update(db.media_records).where(*where).values(**vals))
            else:
                c.execute(sa.insert(db.media_records).values(user_id=user, key=r["key"], first_seen=first, **vals))
            written += 1
    return written


def saved(limit: int = 50, user: str = None) -> list:
    """The video and clip records PeakCut kept for this account, best first. No work is done again."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.media_records).where(db.media_records.c.user_id == user)
                         .order_by(db.media_records.c.score.is_(None), db.media_records.c.score.desc(),
                                   db.media_records.c.updated_at.desc())
                         .limit(max(1, min(int(limit or 50), 200)))).all()
    out = []
    for r in rows:
        m = r._mapping
        try:
            record = json.loads(m["record"] or "null")
        except ValueError:
            record = None
        out.append({"key": m["key"], "kind": m["kind"], "job_id": m["job_id"], "clip_id": m["clip_id"],
                    "title": m["title"], "status": m["status"], "score": m["score"], "first_seen": m["first_seen"],
                    "last_checked": m["last_checked"], "record": record})
    return out


# ---------------------------------------------------------------- the calls an agent makes
def evaluate(job_id: str = "", limit: int = 10, now: float = None) -> dict:
    """Write down what every video is and what each of its clips is, newest video first."""
    now = time.time() if now is None else now
    limit = max(1, min(25, int(_num(limit) or 10)))
    jid = (job_id or "").strip()
    if jid:
        job = jobs.get(jid)
        if not job:
            raise LookupError(jid)
        chosen = [job]
    else:
        chosen = sorted(jobs.list_jobs(), key=lambda j: -(_num(j.get("created")) or 0))[:limit]
    videos = [from_job(j, now) for j in chosen]
    problem = ""
    try:
        save([v for v in videos] + [c for v in videos for c in v["clips"]["records"]])
    except Exception:  # noqa: BLE001 - a busy database must not hide the answer
        problem = "the records could not be saved just now"
    return {"checked_at": now, "checked_at_text": _iso(now), "count": len(videos), "videos": videos,
            "problem": problem,
            "note": "A record is built from what PeakCut already knows: nothing is made, downloaded or sent to an AI. "
                    "A check that was never made is an unknown, not a pass."}


def _flat(videos) -> list:
    out = []
    for v in videos:
        for c in v["clips"]["records"]:
            out.append({**c, "video_title": v["title"]})
    return out


def _todo(clip) -> str:
    if clip["status"] == "error":
        return "make it again, or delete it"
    if clip["posts"]["failed"]:
        return "read the posting error and post it again"
    if clip["status"] in ("queued", "rendering"):
        return "wait: it is still being made"
    if clip["quality"]["problems"]:
        return "listen to it: " + clip["quality"]["problems"][0]
    if not clip["quality"]["checked"]:
        return "check its sound and picture before posting"
    if not (clip["title"] or clip["heading"]):
        return "give it a title"
    if not clip["said"]:
        return "listen to it: no words were found in it"
    return "post it"


def strategy(top: int = 5, job_id: str = "", now: float = None) -> dict:
    """Which clips to post now, which need a look first, and which failed."""
    top = max(1, min(10, int(_num(top) or 5)))
    out = evaluate(job_id=job_id, limit=25, now=now)
    clips = _flat(out["videos"])
    ready = sorted((c for c in clips if c["status"] == "done" and c["score"] is not None and c["score"] >= 60
                    and not c["quality"]["problems"] and c["quality"]["checked"]),
                   key=lambda c: -c["score"])[:top]
    look = [c for c in clips if c["status"] == "done" and c not in ready][:5]
    failed = [c for c in clips if c["status"] == "error"][:5]
    waiting = [c for c in clips if c["status"] in ("queued", "rendering")]
    unknowns = sorted({u for c in ready for u in c["unknowns"]})[:10]

    def pick(c):
        return {"key": c["key"], "job_id": c["job_id"], "clip_id": c["id"], "video": c["video_title"][:120],
                "title": c["title"][:120], "score": c["score"], "band": c["band"], "said": c["said"][:160],
                "what_to_do": _todo(c), "unknowns": c["unknowns"][:4]}

    return {"checked_at": out["checked_at"], "checked_at_text": out["checked_at_text"],
            "ready": [pick(c) for c in ready], "needs_a_look": [pick(c) for c in look],
            "failed": [pick(c) for c in failed], "waiting": len(waiting), "unknowns": unknowns,
            "problem": out["problem"],
            "limits": "This is a shortlist from what PeakCut already knows, not a guarantee that a clip is good. "
                      "It does not listen to a clip again, and a check that was never made is an unknown, not a pass. "
                      "Nothing here posts, deletes or changes a clip."}
