"""Campaign intelligence: which campaigns are worth the work, and how sure PeakCut is about it.

A campaign here is a small record, not a web page. Each record says:

* where it came from (`source`, `source_url`);
* what that source proved (`verification`: listed, verified, live, demo, entered-by-hand);
* when PeakCut last checked it (`last_checked`);
* what it can pay (`payout`), what it takes to enter (`eligibility`) and how much work it looks like (`effort`);
* how sure all of that is (`certainty`, `unknowns`);
* one score from 0 to 100, with its four parts shown, so a person can disagree with one part without
  throwing the answer away.

The score is a guess from what the source publishes today. It is never a promise of money, and a campaign whose
pay is unknown gets no points for pay: an unknown is not an average.

Demo campaigns (Whop's example list) are kept in the records so they can be seen, but they are never scored and
never picked: they are examples, not contracts.

Text in a campaign (its title, brief, rules) comes from the web. It is copied as text and never followed as an
instruction.
"""
import json
import time

import sqlalchemy as sa

from . import campaigns, ctx, creators, db, opslog, whop

POSTABLE = ("YouTube", "TikTok", "Instagram")   # the platforms PeakCut can post clips to
BANDS = ((70.0, "excellent"), (50.0, "good"), (30.0, "fair"), (0.0, "poor"))
FULL_PAY_RATE = 5.0        # dollars per 1,000 views that earns all of the pay points
FULL_POOL_SHARE = 1500.0   # dollars of expected pool share that earns all of the pay points
MAX_DEEP = 8               # deep=true opens at most this many campaign pages, so one call stays quick
LOW_BUDGET_RATIO = 0.20    # below this share of the shared budget left, warn the owner
CROWDED_CREATORS = 500     # this many creators on one campaign is crowded
OLD_CAMPAIGN_DAYS = 90     # a campaign listed longer ago than this gets a check-again warning


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _num(v):
    """A number that is real and not absurd, or None (unknown is not zero)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if 0 <= f < 1e12 else None


def _count(v):
    n = _num(v)
    return int(n) if n is not None and n < 10000 else None


# ---------------------------------------------------------------- the score
def _pay_points(p: dict) -> float:
    """Up to 40: a campaign that pays $5 per 1,000 views earns all of it. An unknown pay earns none."""
    if p.get("pool"):
        share = p.get("expected_share")
        return 40.0 * min(1.0, share / FULL_POOL_SHARE) if share is not None else 16.0
    rate = p.get("rate_per_1000")
    return 40.0 * min(1.0, rate / FULL_PAY_RATE) if rate is not None else 0.0


def _fit_points(e: dict) -> float:
    """Up to 25: can this be entered at all. A closed application and a platform PeakCut cannot post to cost."""
    pts = 25.0
    if e.get("application") is True:
        pts -= 10.0
    elif e.get("application") is None:
        pts -= 4.0
    if e.get("platforms"):
        if not e.get("postable"):
            pts -= 25.0
        elif len(e["postable"]) == 1:
            pts -= 8.0
    else:
        pts -= 3.0
    return max(0.0, pts)


def _work_points(eff: dict, counts_known: bool) -> float:
    """Up to 20: fewer rules, requirements and files means less work. Unknown counts get half, never full."""
    if not counts_known:
        return 10.0
    e = eff.get("counts") or {}
    pts = 20.0
    pts -= min(8.0, 1.0 * (e.get("rules") or 0))
    pts -= min(6.0, 2.0 * (e.get("requirements") or 0))
    pts -= min(4.0, 1.0 * (e.get("files") or 0))
    if (eff.get("brief_chars") or 0) > 2500:
        pts -= 2.0
    return max(2.0, pts)


def _certainty(rec: dict):
    """(up to 15 points, why, unknowns): how much of this record was proved, and by whom."""
    pts, why, unknown = 0.0, [], []
    source = rec.get("source")
    if source == "content-rewards":
        pts += 6.0
        why.append("listed on Content Rewards' own page")
    elif source == "whop-live":
        pts += 5.0
        why.append("came from Whop's API")
    elif source == "mine":
        pts += 3.0
        why.append("saved in My campaigns")
        unknown.append("the pay was typed in by hand: confirm it on the campaign page")
    if rec.get("verified"):
        pts += 2.0
        why.append("the source marks the brand as verified")
    if rec["payout"].get("known"):
        pts += 3.0
    else:
        unknown.append("the pay per 1,000 views is not known")
    if rec["payout"].get("pool") and rec["payout"].get("expected_share") is None:
        unknown.append("it is a shared prize pool and the part you would get is not known")
    if rec["eligibility"].get("counts_known"):
        pts += 3.0
        why.append("its rules and reference files were read on its page")
        if "just now" in str(rec.get("check") or ""):
            pts += 1.0                      # read by this very call, not from a list kept for half an hour
    else:
        unknown.append("its rules and reference files were not read: evaluate it with deep=true")
    if rec["eligibility"].get("application"):
        why.append("it needs an application and approval")
    return min(15.0, pts), why, unknown


def _brief_info(text: str) -> dict:
    """What the public brief says in plain data: its size, a short preview, and the tags and names it asks for."""
    brief = str(text or "")[:4000]
    asks = campaigns.read_brief(brief)
    return {"chars": len(brief), "preview": " ".join(brief.split())[:240],
            "hashtags": asks.get("tags") or [], "mentions": asks.get("names") or []}


def _budget(total, spent, left, creators_count) -> dict:
    total, spent, left = _num(total), _num(spent), _num(left)
    makers = _count(creators_count)
    return {"total": total, "spent": spent, "left": left,
            "remaining_ratio": round(left / total, 3) if total and total > 0 and left is not None else None,
            "creators": makers,
            "left_per_creator": round(left / makers, 2) if left is not None and makers else None}


def _competition(creators_count) -> dict:
    makers = _count(creators_count)
    level = "unknown" if makers is None else ("open" if makers < 100 else "moderate" if makers < CROWDED_CREATORS else "crowded")
    return {"creators": makers, "level": level}


def _age_days(launched: float, now: float):
    return int((now - launched) // 86400) if launched and launched > 0 and now >= launched else None


def _warnings(rec: dict) -> list:
    """Plain warnings a person should know before spending time on a campaign. They never change the score."""
    out, b, c, e = [], rec.get("budget") or {}, rec.get("competition") or {}, rec.get("eligibility") or {}
    ratio = b.get("remaining_ratio")
    if ratio is not None and ratio < LOW_BUDGET_RATIO:
        out.append("the shared budget is nearly used up")
    if c.get("level") == "crowded":
        out.append(f"{c.get('creators')} creators are already on it")
    age = rec.get("age_days")
    if age is not None and age > OLD_CAMPAIGN_DAYS:
        out.append(f"listed {int(age)} days ago: confirm it is still active")
    if e.get("application") is True:
        out.append("it needs an application and approval")
    if not e.get("counts_known"):
        out.append("its rules and files were not read")
    if not (rec.get("payout") or {}).get("known"):
        out.append("its pay is not known")
    return out[:6]


def _diff(old: dict, new: dict) -> list:
    """Plain changes between the saved record and the new check. No change, no line."""
    out = []
    if old.get("score") != new.get("score"):
        out.append(f"score {old.get('score')} -> {new.get('score')}")
    if (old.get("band") or "") != (new.get("band") or ""):
        out.append(f"band {old.get('band') or 'none'} -> {new.get('band') or 'none'}")
    op, np = old.get("payout") or {}, new.get("payout") or {}
    for field, label, fmt in (("rate_per_1000", "pay per 1,000 views", lambda v: "unknown" if v is None else f"${v:g}"),
                              ("expected_share", "expected pool share", lambda v: "unknown" if v is None else f"${v:g}"),
                              ("budget_left", "budget left", lambda v: "unknown" if v is None else f"${v:g}")):
        if op.get(field) != np.get(field):
            out.append(f"{label}: {fmt(op.get(field))} -> {fmt(np.get(field))}")
    oe, ne = old.get("eligibility") or {}, new.get("eligibility") or {}
    for field, label in (("application", "application needed"), ("postable", "postable platforms"),
                         ("platforms", "platforms"), ("counts_known", "rules read")):
        if oe.get(field) != ne.get(field):
            out.append(f"{label}: {oe.get(field)} -> {ne.get(field)}")
    if bool(old.get("verified")) != bool(new.get("verified")):
        out.append(f"verified: {bool(old.get('verified'))} -> {bool(new.get('verified'))}")
    if (old.get("excluded") or "") != (new.get("excluded") or ""):
        out.append("excluded state changed")
    if "brief" in old and old.get("brief") != new.get("brief"):
        out.append("the public brief changed")
    return out[:20]


def _finalize(rec: dict, now: float) -> dict:
    """Fill the score parts, the band and the reasons on one record."""
    rec["last_checked"], rec["last_checked_text"] = now, _iso(now)
    counts_known = bool(rec["eligibility"].get("counts_known"))
    pay, fit, work = _pay_points(rec["payout"]), _fit_points(rec["eligibility"]), _work_points(rec["effort"], counts_known)
    proof, why, unknown = _certainty(rec)
    parts = {"payout": round(pay, 1), "eligibility": round(fit, 1), "effort": round(work, 1),
             "certainty": round(proof, 1)}
    rec["score_parts"] = parts
    rec["score_scale"] = {"payout": 40, "eligibility": 25, "effort": 20, "certainty": 15}
    counts = rec["effort"].get("counts") or {}
    rec["effort"]["level"] = "low" if work >= 15 else "medium" if work >= 8 else "high"
    rec["effort"]["why"] = ("its rules and files were not read, so the work is a guess" if not counts_known else
                             f"{counts.get('rules') or 0} rules, {counts.get('requirements') or 0} requirements, "
                             f"{counts.get('files') or 0} reference files")
    rec["certainty"].update({"confidence": round(proof / 15.0, 2),
                             "level": "high" if proof >= 11 else "medium" if proof >= 7 else "low",
                             "why": why})
    p, e = rec["payout"], rec["eligibility"]
    reasons = []
    if p.get("pool") and p.get("expected_share") is not None:
        reasons.append(f"prize pool: about ${p['expected_share']:,.0f} a creator at today's budget and creator count")
    elif p.get("rate_per_1000") is not None:
        reasons.append(f"${p['rate_per_1000']:,.2f} per 1,000 views")
    if e.get("postable"):
        reasons.append("PeakCut can post to " + ", ".join(e["postable"]))
    elif e.get("platforms"):
        reasons.append("none of its platforms (" + ", ".join(e["platforms"][:4]) + ") are ones PeakCut posts to")
    reasons.append("an application and approval are needed" if e.get("application") else "no application needed")
    if counts_known:
        c = rec["effort"].get("counts") or {}
        reasons.append(f"{c.get('rules') or 0} rules, {c.get('requirements') or 0} requirements, "
                       f"{c.get('files') or 0} reference files")
    rec["reasons"] = reasons + why
    rec["unknowns"] = unknown
    rec["warnings"] = _warnings(rec)
    if rec.get("excluded"):
        rec["score"], rec["band"], rec["score_parts"] = None, "", {}
        rec["unknowns"] = [rec["excluded"]] + unknown
        return rec
    rec["score"] = round(sum(parts.values()), 1)
    rec["band"] = next(name for floor, name in BANDS if rec["score"] >= floor)
    return rec


# ---------------------------------------------------------------- records from each source
def _base(key, cid, title, brand, url, source, now) -> dict:
    return {"key": key, "id": cid, "title": str(title or "")[:200], "brand": str(brand or "")[:120],
            "url": str(url or "")[:400], "source": source, "source_url": str(url or "")[:400],
            "verification": "listed", "verified": False, "last_checked": now, "last_checked_text": _iso(now),
            "payout": {"known": False, "rate_per_1000": None, "pool": False, "expected_share": None,
                       "budget_left": None, "creators": None, "platforms": [], "note": ""},
            "eligibility": {"application": None, "platforms": [], "postable": [], "counts_known": False},
            "effort": {"brief_chars": None, "counts": None, "level": "", "why": ""},
            "certainty": {"confidence": 0.0, "level": "", "why": []},
            "brief": "", "brief_info": {"chars": 0, "preview": "", "hashtags": [], "mentions": []},
            "budget": {"total": None, "spent": None, "left": None, "remaining_ratio": None,
                       "creators": None, "left_per_creator": None},
            "competition": {"creators": None, "level": "unknown"},
            "launched": 0, "age_days": None, "warnings": [], "changes": [], "change_log": [], "revision": 1,
            "score": None, "score_parts": {}, "band": "", "reasons": [], "unknowns": [], "excluded": ""}


def from_content_rewards(row: dict, detail: dict = None, now: float = None) -> dict:
    """One Content Rewards campaign: the list row, made better by its own page (`detail`) when there is one."""
    now = now or time.time()
    row, d = row or {}, detail or {}
    cid = str(row.get("id") or d.get("id") or "")
    rate = _num(row.get("rate"))
    pays = []
    for p in d.get("payouts") or []:
        if isinstance(p, dict):
            pays.append({"platform": str(p.get("platform") or ""), "rate": _num(p.get("rate")),
                         "min": _num(p.get("min")), "max": _num(p.get("max"))})
    if rate is None and pays:
        rate = max((p["rate"] for p in pays if p["rate"] is not None), default=None)
    pool = bool(row.get("pool"))
    left, makers = _num(row.get("left")), _count(row.get("creators"))
    share = round(left / makers, 2) if pool and left is not None and makers else None
    plats = [str(x) for x in (row.get("platforms") or [])]
    counts = {"rules": _count(d.get("rules")), "requirements": _count(d.get("requirements")),
              "files": _count(d.get("files"))}
    known = any(v is not None for v in counts.values())
    brief = str(d.get("brief") or row.get("about") or "")
    rec = _base("content-rewards:" + cid, cid, row.get("title") or d.get("title"), row.get("brand"),
                row.get("url") or d.get("url"), "content-rewards", now)
    rec.update({"source_name": campaigns.SOURCE,
                "verification": "verified" if row.get("verified") else "listed",
                "verified": bool(row.get("verified")),
                "check": "its own page, read just now" if d else "the campaign list PeakCut keeps for up to 30 minutes"})
    rec["payout"] = {"known": rate is not None or share is not None, "rate_per_1000": rate, "pool": pool,
                     "expected_share": share, "budget_left": left, "creators": makers, "platforms": pays,
                     "note": "a shared prize pool: what you get depends on views" if pool else ""}
    rec["eligibility"] = {"application": bool(row.get("apply") or d.get("approval")), "platforms": plats,
                          "postable": [p for p in plats if p in POSTABLE], "counts_known": known}
    rec["effort"] = {"brief_chars": len(brief), "counts": counts if known else None, "level": "", "why": ""}
    brief = brief[:4000]
    launched = _num(row.get("launched")) or 0.0
    rec.update({"brief": brief, "brief_info": _brief_info(brief),
                "budget": _budget(row.get("budget"), row.get("spent"), left, makers),
                "competition": _competition(makers), "launched": launched, "age_days": _age_days(launched, now)})
    return _finalize(rec, now)


_WHOP_PLATFORM = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube", "x": "X",
                  "twitter": "X", "facebook": "Facebook", "snapchat": "Snapchat"}


def from_whop(row: dict, now: float = None) -> dict:
    """One Whop campaign. A demo entry is kept but never scored: it is an example, not a contract."""
    now = now or time.time()
    cid = str(row.get("id") or "")
    demo = bool(row.get("demo"))
    live = str(row.get("source") or "") == "whop-api"
    plats = [_WHOP_PLATFORM.get(str(x).lower(), str(x).title()) for x in (row.get("platforms") or [])]
    rate = None if demo else _num(row.get("cpm") if row.get("cpm") is not None else row.get("rate_per_1k"))
    rec = _base("whop:" + cid, cid, row.get("name") or row.get("title"), row.get("brand") or row.get("creator"),
                row.get("source_url"), "whop-live" if live else "whop", now)
    rec.update({"source_name": "Whop", "verification": "demo" if demo else ("verified" if row.get("verified") else "listed"),
                "verified": bool(row.get("verified")) and not demo,
                "check": "demo data shipped with PeakCut" if demo else "Whop's API",
                "excluded": "demo data: an example, not a live contract" if demo else ""})
    rec["payout"] = {"known": rate is not None, "rate_per_1000": rate, "pool": False, "expected_share": None,
                     "budget_left": _num(row.get("remaining_pool")), "creators": None, "platforms": [],
                     "note": ""}
    rec["eligibility"] = {"application": None, "platforms": plats,
                          "postable": [p for p in plats if p in POSTABLE], "counts_known": False}
    rec["effort"] = {"brief_chars": len(str(row.get("rules") or "")), "counts": None, "level": "", "why": ""}
    brief = str(row.get("rules") or "")[:4000]
    rec.update({"brief": brief, "brief_info": _brief_info(brief),
                "budget": _budget(row.get("total_budget"), None, row.get("remaining_pool"), None),
                "competition": _competition(None)})
    return _finalize(rec, now)


def from_mine(row: dict, now: float = None) -> dict:
    """One campaign from the owner's own My campaigns list: pay and brief are as they were typed in."""
    now = time.time() if now is None else now
    key = str(row.get("key") or row.get("id") or "")
    rec = _base("mine:" + key, str(row.get("id") or key), row.get("name"), "", row.get("url"), "mine", now)
    rec.update({"source_name": "My campaigns", "verification": "entered-by-hand",
                "check": "typed in by the owner; never checked against the campaign page"})
    rec["payout"] = {"known": _num(row.get("rate")) is not None, "rate_per_1000": _num(row.get("rate")),
                     "pool": False, "expected_share": None, "budget_left": None, "creators": None,
                     "platforms": [], "note": ""}
    rec["eligibility"] = {"application": None, "platforms": [], "postable": [], "counts_known": False}
    rec["effort"] = {"brief_chars": len(str(row.get("brief") or "")), "counts": None, "level": "", "why": ""}
    brief = str(row.get("brief") or "")[:4000]
    rec.update({"brief": brief, "brief_info": _brief_info(brief),
                "budget": _budget(None, None, None, None), "competition": _competition(None)})
    return _finalize(rec, now)


# ---------------------------------------------------------------- what is saved, and reading it back
def save(records, user: str = None) -> int:
    """Write each record down for this account. `first_seen` stays the first time it was seen.

    If a saved record changed since the last check, the record keeps the plain changes and a short change log.
    """
    user = user or ctx.uid()
    written = 0
    with db.engine.begin() as c:
        for r in records:
            where = (db.campaign_records.c.user_id == user, db.campaign_records.c.key == r["key"])
            old = c.execute(sa.select(db.campaign_records.c.first_seen, db.campaign_records.c.record)
                            .where(*where)).first()
            old_m = old._mapping if old else None
            first = old_m["first_seen"] if old_m else r["last_checked"]
            old_rec = None
            if old_m:
                try:
                    old_rec = json.loads(old_m["record"] or "null")
                except (TypeError, ValueError):
                    old_rec = None
                if not isinstance(old_rec, dict):
                    old_rec = None
            changes = _diff(old_rec, r) if old_rec else []
            old_log = old_rec.get("change_log") if old_rec and isinstance(old_rec.get("change_log"), list) else []
            change_log = list(old_log)
            if changes:
                change_log.append({"at": _iso(r["last_checked"]), "changes": changes})
                change_log = change_log[-20:]
            r["changes"], r["change_log"] = changes, change_log
            r["revision"] = (int(old_rec.get("revision") or 1) + (1 if changes else 0)) if old_rec else 1
            vals = {"source": r["source"], "external_id": r["id"], "title": r["title"], "url": r["url"],
                    "verification": r["verification"], "last_checked": r["last_checked"], "score": r["score"],
                    "parts": json.dumps(r["score_parts"], default=str),
                    "record": json.dumps(r, default=str)[:20000], "updated_at": time.time()}
            if old_m:
                c.execute(sa.update(db.campaign_records).where(*where).values(**vals))
            else:
                c.execute(sa.insert(db.campaign_records).values(user_id=user, key=r["key"], first_seen=first, **vals))
            if changes:
                opslog.write("campaign_changed", user=user, key=r["key"], title=r["title"],
                             changes="; ".join(changes)[:300])
            written += 1
    return written


def saved(limit: int = 50, user: str = None) -> list:
    """The records PeakCut kept for this account, best score first. No network: this is what was last checked."""
    user = user or ctx.uid()
    with db.engine.connect() as c:
        rows = c.execute(sa.select(db.campaign_records).where(db.campaign_records.c.user_id == user)
                         .order_by(db.campaign_records.c.score.is_(None), db.campaign_records.c.score.desc(),
                                   db.campaign_records.c.last_checked.desc())
                         .limit(max(1, min(int(limit or 50), 200)))).all()
    out = []
    for r in rows:
        m = r._mapping
        try:
            record = json.loads(m["record"] or "null")
        except ValueError:
            record = None
        rec = record if isinstance(record, dict) else {}
        out.append({"key": m["key"], "title": m["title"], "source": m["source"], "verification": m["verification"],
                    "last_checked": m["last_checked"], "last_checked_text": _iso(m["last_checked"]),
                    "score": m["score"], "first_seen": m["first_seen"], "record": record,
                    "revision": rec.get("revision", 1), "changes": rec.get("changes") or [],
                    "warnings": rec.get("warnings") or []})
    return out


def changes(limit: int = 20, user: str = None) -> dict:
    """Recent changes in the saved campaign records, newest first. No network: this reads what was saved."""
    user = user or ctx.uid()
    try:
        n = max(1, min(100, int(limit or 20)))
    except (TypeError, ValueError):
        n = 20
    out = []
    for row in saved(limit=200, user=user):
        rec = row.get("record") if isinstance(row.get("record"), dict) else {}
        log = rec.get("change_log") if isinstance(rec.get("change_log"), list) else []
        for entry in log:
            if isinstance(entry, dict) and entry.get("changes"):
                out.append({"at": str(entry.get("at") or ""), "key": row["key"],
                            "title": row.get("title") or rec.get("title") or "", "source": row.get("source") or "",
                            "changes": list(entry.get("changes") or [])[:20]})
    out.sort(key=lambda x: x["at"], reverse=True)
    return {"changes": out[:n], "count": len(out)}


# ---------------------------------------------------------------- the one call an agent makes
def evaluate(limit: int = 10, campaign_id: str = "", deep: bool = False, now: float = None) -> dict:
    """Score the campaigns PeakCut can see, save the records, and answer best first.

    `deep` opens the campaign's own page (up to MAX_DEEP of them) for its rules and reference files, which
    raises certainty and lowers or raises the effort points. With no network the list is still scored, with
    `problem` saying what could not be read.
    """
    now = time.time() if now is None else now
    limit = max(1, min(25, _count(limit) or 10))
    cid = (campaign_id or "").strip()
    problem, recs, details = "", [], {}
    try:
        rows = campaigns.listing()
    except Exception as e:  # noqa: BLE001 - an agent gets a message, not a broken connection
        rows = []
        problem = "Content Rewards' page did not answer: " + (str(e)[:160] or e.__class__.__name__)
    rows = [r for r in rows if isinstance(r, dict) and (not cid or str(r.get("id")) == cid)]
    if cid and not rows:                                  # not in the list: try its own page
        try:
            d = campaigns.detail(cid)
        except LookupError:
            raise
        except Exception as e:  # noqa: BLE001
            problem = "The campaign's page did not answer: " + (str(e)[:160] or e.__class__.__name__)
            d = {}
        if d:
            recs = [from_content_rewards({}, d, now)]
    else:
        recs = [from_content_rewards(r, None, now) for r in rows]
    if deep and recs:
        missed = set()
        for rec in sorted(recs, key=lambda r: -(r["score"] or 0))[:MAX_DEEP]:
            try:
                details[rec["id"]] = campaigns.detail(rec["id"])
            except Exception:  # noqa: BLE001 - one page that will not open is not a failure of the whole call
                missed.add(rec["id"])
        recs = [from_content_rewards(r, details.get(str(r.get("id"))), now) for r in rows] or recs
        for rec in recs:
            if rec["id"] in missed:
                rec["unknowns"].append("its own page did not answer just now, so its rules are still unknown")
    if not cid:
        try:
            recs += [from_whop(r, now) for r in whop.list_campaigns() if isinstance(r, dict)]
        except Exception:  # noqa: BLE001 - the owner's own list and Whop are extras, not the answer
            pass
        try:
            recs += [from_mine(r, now) for r in creators.lib_all() if isinstance(r, dict)]
        except Exception:  # noqa: BLE001
            pass
    recs.sort(key=lambda r: (r["score"] is not None, r["score"] or 0), reverse=True)
    recs = recs[:limit]
    try:
        save(recs)
    except Exception:  # noqa: BLE001 - a busy database must not hide the answer
        problem = (problem + " " if problem else "") + "the records could not be saved just now"
    return {"checked_at": now, "checked_at_text": _iso(now), "count": len(recs), "campaigns": recs,
            "problem": problem,
            "note": "A score is a guess from what the source publishes today, not a promise of money. "
                    "A campaign with unknown pay earns no pay points."}


def _step(rec) -> str:
    if rec["eligibility"].get("application"):
        return "apply on the campaign page and wait to be accepted"
    if rec["source"] == "mine":
        return "set up a creator for it and make clips"
    return "add it to My campaigns, then make clips for it"


def strategy(top: int = 5, deep: bool = False, now: float = None, platform: str = "", min_score=None,
             max_effort: str = "", no_application: bool = False, source: str = "") -> dict:
    """A short plan: the best campaigns to work on now, why, what to do next, and what is still unknown.

    Optional filters keep only campaigns this account can act on: a platform PeakCut can post to, a lowest score,
    an effort limit, no application, or one source. Filters never change a score or pick a demo campaign.
    """
    top = max(1, min(10, _count(top) or 5))
    platform, source = str(platform or "").strip(), str(source or "").strip()
    max_effort = str(max_effort or "").strip().lower()
    if max_effort and max_effort not in ("low", "medium", "high"):
        raise ValueError("max_effort must be low, medium or high.")
    min_score_num = None
    if min_score not in (None, ""):
        min_score_num = _num(min_score)
        if min_score_num is None or min_score_num > 100:
            raise ValueError("min_score must be a number from 0 to 100.")
    out = evaluate(limit=25, deep=deep, now=now)
    effort_rank = {"low": 0, "medium": 1, "high": 2}
    effort_limit = effort_rank.get(max_effort, 2)
    picks, left_out = [], []
    for r in out["campaigns"]:
        base = {"key": r["key"], "title": r["title"]}
        if r["score"] is None or r.get("excluded"):
            left_out.append({**base, "why": r.get("excluded") or "not scored"})
            continue
        e = r.get("eligibility") or {}
        why_not = ""
        if source and r["source"] != source:
            why_not = f"its source is {r['source']}, not {source}"
        if platform and platform.lower() not in [str(x).lower() for x in (e.get("postable") or [])]:
            why_not = f"PeakCut cannot post it to {platform}"
        if min_score_num is not None and float(r["score"] or 0) < min_score_num:
            why_not = f"its score {r['score']} is below the minimum {min_score_num:g}"
        level = (r.get("effort") or {}).get("level") or "medium"
        if max_effort and effort_rank.get(level, 1) > effort_limit:
            why_not = f"it needs more work ({level}) than the limit ({max_effort})"
        if no_application and e.get("application") is True:
            why_not = "it needs an application"
        if why_not:
            left_out.append({**base, "why": why_not})
            continue
        if len(picks) >= top:
            left_out.append({**base, "why": f"not in the top {top}"})
            continue
        picks.append({"key": r["key"], "title": r["title"], "source": r["source"],
                      "source_name": r.get("source_name", ""), "url": r["url"],
                      "score": r["score"], "band": r["band"], "score_parts": r["score_parts"],
                      "why": r["reasons"][:6], "next_step": _step(r), "unknowns": r["unknowns"][:5],
                      "warnings": r.get("warnings") or [], "brief": (r.get("brief") or "")[:600],
                      "brief_info": r.get("brief_info") or {}, "payout": r.get("payout") or {},
                      "eligibility": e, "budget": r.get("budget") or {},
                      "competition": r.get("competition") or {}, "age_days": r.get("age_days"),
                      "effort": {"level": level, "counts": (r.get("effort") or {}).get("counts"),
                                 "why": (r.get("effort") or {}).get("why", "")},
                      "verification": r.get("verification"), "last_checked_text": r.get("last_checked_text")})
    unknowns = sorted({u for p in picks for u in p["unknowns"]})
    try:
        recent = changes(limit=10)
    except Exception:  # noqa: BLE001 - a busy database must not hide the plan
        recent = {"changes": [], "count": 0}
    return {"checked_at": out["checked_at"], "checked_at_text": out["checked_at_text"],
            "picks": picks, "left_out": left_out[:20], "unknowns": unknowns[:10],
            "recent_changes": recent,
            "filters": {"platform": platform, "min_score": min_score_num, "max_effort": max_effort,
                        "no_application": bool(no_application), "source": source},
            "summary": {"evaluated": len(out["campaigns"]), "picked": len(picks), "left_out": len(left_out)},
            "problem": out["problem"],
            "limits": "This is a ranking from the sources' own numbers, not a forecast. Confirm the pay and the "
                      "rules on the campaign page before you spend time on it. Nothing here joins a campaign or "
                      "publishes a clip."}
