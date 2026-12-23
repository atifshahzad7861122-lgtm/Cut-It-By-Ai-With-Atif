"""What a clip really earned, kept in four separate numbers.

- **Actual views**: views reported by the platform for posts that belong to a campaign. Nothing is guessed.
- **Estimated rewards**: views × the campaign's own rate, only for campaigns that are real (not the demo directory).
  This is a guess and is labelled as one.
- **Confirmed rewards**: money a network has confirmed, with a statement or transaction reference behind it.
- **Paid earnings**: money that actually arrived, with payment evidence behind it.

A record moves estimated → confirmed → paid, and each step needs evidence. Nothing is ever inferred from views:
views only ever feed the estimate. Demo campaigns can never be estimated, confirmed or paid.
"""
import json
import math
import threading
import time
from pathlib import Path

from . import config, ctx

STATES = ("estimated", "confirmed", "paid")
MAX_RECORDS = 5000
_lock = threading.RLock()


class EarningsError(ValueError):
    pass


def _file() -> Path:
    return config.user_dir(ctx.uid()) / "earnings.json"


def _read() -> list:
    f = _file()
    if not f.is_file():
        return []
    try:
        rows = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("state") in STATES]


def _write(rows: list) -> None:
    f = _file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(rows[-MAX_RECORDS:], indent=1), encoding="utf-8")
    tmp.replace(f)
    ctx.bump()


def _money(value, what="amount") -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise EarningsError(f"Give the {what} as a number.") from None
    if not math.isfinite(n) or n <= 0:
        raise EarningsError(f"The {what} must be more than zero.")
    return round(n, 2)


def _currency(value) -> str:
    code = str(value or "USD").strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise EarningsError("Use a three-letter currency, like USD.")
    return code


def _date(value) -> str:
    text = str(value or "").strip()[:10]
    try:
        time.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise EarningsError("Give the evidence date as YYYY-MM-DD.") from None
    return text


def evidence(reference, date, amount, currency="USD", file="") -> dict:
    """What a network's statement says. The reference is what makes a confirmed amount checkable."""
    ref = str(reference or "").strip()[:200]
    if not ref:
        raise EarningsError("Paste the statement or transaction reference.")
    return {"reference": ref, "date": _date(date), "amount": _money(amount), "currency": _currency(currency),
            "file": str(file or "").strip()[:300]}


def is_demo(campaign_id: str) -> bool:
    """Demo campaigns (the 23 static Whop examples) never earn anything, in any state."""
    try:
        from . import whop
        camp = whop.get_campaign(campaign_id)
    except Exception:  # noqa: BLE001 - a campaign that cannot be looked up is not treated as real
        return False
    return bool(camp and camp.get("demo"))


def rate_details(campaign_id: str) -> dict:
    """Where a campaign's pay per 1,000 views comes from, or 0 when no known rate is linked.

    The mapping is explicit: a live Whop/custom campaign's own cpm, the streamer's selected campaign pay, a saved
    My campaigns entry, or a saved scored campaign record. Demo campaigns always return 0. Nothing is guessed."""
    cid = str(campaign_id or "").strip()
    none = {"campaign_id": cid, "rate_per_1000": 0.0, "source": "no known rate"}
    if not cid or is_demo(cid):
        return {**none, "source": "demo campaign" if cid else "no known rate"}
    try:
        from . import whop
        camp = whop.get_campaign(cid)
    except Exception:  # noqa: BLE001
        camp = None
    if camp:
        try:
            rate = max(0.0, float(camp.get("cpm") or 0))
        except (TypeError, ValueError):
            rate = 0.0
        if rate > 0:
            return {"campaign_id": cid, "rate_per_1000": rate, "source": "whop or custom campaign"}
    try:
        from . import creators
        for c in creators.all_creators():
            if c.get("campaign_use") == cid:
                rate = max(0.0, float(c.get("rate_per_1k") or 0))
                if rate > 0:
                    return {"campaign_id": cid, "rate_per_1000": rate, "source": "streamer campaign pay"}
        for e in creators.lib_all():
            if cid in (str(e.get("key") or ""), str(e.get("id") or "")):
                rate = max(0.0, float(e.get("rate") or 0))
                if rate > 0:
                    return {"campaign_id": cid, "rate_per_1000": rate, "source": "My campaigns pay"}
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import campaign_intel
        for row in campaign_intel.saved(limit=200):
            rec = row.get("record") if isinstance(row.get("record"), dict) else {}
            key = str(row.get("key") or "")
            rid = str(rec.get("id") or "")
            if cid in (key, rid) or key.endswith(":" + cid):
                rate = float(((rec.get("payout") or {}).get("rate_per_1000")) or 0)
                if rate > 0:
                    return {"campaign_id": cid, "rate_per_1000": rate, "source": "saved campaign record"}
    except Exception:  # noqa: BLE001
        pass
    return none


def rate_for(campaign_id: str) -> float:
    """The campaign's own pay per 1,000 views, or 0 when it has none. Demo campaigns always return 0."""
    return float(rate_details(campaign_id).get("rate_per_1000") or 0.0)


def views_by_campaign() -> dict:
    """Views the platforms reported, per campaign. Only posts that are attributed to a campaign count."""
    from . import posting
    return posting.views_by_campaign()


def add(state, campaign_id, amount, currency="USD", creator_id="", account_id="", evidence_doc=None, note="") -> dict:
    """A manual record: an estimate for a campaign without a rate, or an amount already confirmed or paid."""
    if state not in STATES:
        raise EarningsError("Choose estimated, confirmed or paid.")
    cid = str(campaign_id or "").strip()[:80]
    if not cid:
        raise EarningsError("Attach the earning to a campaign.")
    if is_demo(cid):
        raise EarningsError("That is a demo campaign: it can't earn anything.")
    if state == "estimated" and rate_for(cid) > 0:
        raise EarningsError("This campaign's estimate is worked out from its rate and views; no manual estimate is needed.")
    rec = {"id": "e_" + str(int(time.time() * 1000)) + "_" + str(len(_read())),
           "state": state, "campaign_id": cid, "creator_id": str(creator_id or "")[:60],
           "account_id": str(account_id or "")[:80], "amount": _money(amount),
           "currency": _currency(currency), "note": str(note or "")[:300], "created": time.time(),
           "evidence": evidence_doc or None}
    if state in ("confirmed", "paid") and not evidence_doc:
        raise EarningsError("An amount that is confirmed or paid needs a statement or payment reference.")
    with _lock:
        rows = _read()
        rows.append(rec)
        _write(rows)
    return rec


def confirm(rec_id, reference, date, amount=None, currency=None, file="") -> dict:
    """Move an estimate to confirmed, with the network's own statement behind it."""
    doc = evidence(reference, date, amount if amount is not None else 0, currency or "USD", file)
    with _lock:
        rows = _read()
        rec = next((r for r in rows if r["id"] == rec_id), None)
        if not rec:
            raise EarningsError("That earning is not there any more.")
        if rec["state"] != "estimated":
            raise EarningsError("Only an estimated amount can be confirmed.")
        if not rec.get("campaign_id"):
            raise EarningsError("Attach the earning to a campaign before confirming it.")
        if doc["amount"] <= 0:
            raise EarningsError("Give the confirmed amount.")
        rec.update(state="confirmed", confirmed_at=time.time(), evidence=doc, amount=doc["amount"],
                   currency=doc["currency"])
        _write(rows)
    return rec


def pay(rec_id, reference, date, amount=None, currency=None, file="") -> dict:
    """Mark a confirmed amount as actually paid, with the payment's own reference."""
    with _lock:
        rows = _read()
        rec = next((r for r in rows if r["id"] == rec_id), None)
        if not rec:
            raise EarningsError("That earning is not there any more.")
        if rec["state"] != "confirmed":
            raise EarningsError("Only a confirmed amount can be marked paid.")
        doc = evidence(reference, date, amount if amount is not None else rec["amount"], currency or rec["currency"], file)
        rec.update(state="paid", paid_at=time.time(), payment=doc)
        _write(rows)
    return rec


def records() -> list:
    return _read()


def summary(user: str = None) -> dict:
    """The four numbers, and what they are based on. Never a single mixed 'earnings' figure."""
    from . import ctx as _ctx
    uid = user or _ctx.uid()
    with _ctx.as_user(uid):
        views = views_by_campaign()
        rows = _read()
        manual_estimated = sum(float(r.get("amount") or 0) for r in rows if r["state"] == "estimated")
        confirmed = sum(float(r.get("amount") or 0) for r in rows if r["state"] == "confirmed")
        paid = sum(float(r.get("amount") or 0) for r in rows if r["state"] == "paid")
        auto = 0.0
        for cid, v in views.items():
            rate = rate_for(cid)
            if rate > 0:
                auto += v / 1000.0 * rate
        from . import posting
        all_views = sum(int(p.get("views") or 0) for p in posting._mine() if p.get("status") == "posted")
        attributed = sum(views.values())
        currency = next((r.get("currency") for r in reversed(rows) if r.get("currency")), "USD")
        return {"actual_views": all_views,
                "attributed_views": attributed,
                "unattributed_views": max(0, all_views - attributed),
                "estimated_rewards": round(auto + manual_estimated, 2),
                "confirmed_rewards": round(confirmed, 2),
                "paid_earnings": round(paid, 2),
                "active_campaigns": len([c for c in views if not is_demo(c)]),
                "currency": currency,
                "basis": "estimated = attributed views x the campaign's own rate (real campaigns only); "
                         "confirmed and paid come from evidence you recorded"}