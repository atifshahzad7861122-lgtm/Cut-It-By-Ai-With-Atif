"""Revenue intelligence: the four separate money numbers, per campaign, plus evidence-gated statement import.

Estimated, confirmed, paid and actual views stay separate. An import creates confirmed or paid records only from
rows that include a statement/payment reference and date with a positive amount. A duplicate row is skipped, not
added twice. PeakCut never confirms or pays an amount by itself and never derives confirmed money from views.
"""
import csv
import io
import time

from . import ctx, earnings, posting

MAX_IMPORT_ROWS = 500


def _money(v) -> float:
    try:
        return round(float(v or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _campaign_name(cid: str) -> str:
    try:
        from . import whop
        camp = whop.get_campaign(cid)
        if camp and (camp.get("title") or camp.get("name")):
            return str(camp.get("title") or camp.get("name"))[:200]
    except Exception:  # noqa: BLE001 - a missing name never hides the numbers
        pass
    return ""


def summary(user: str = None) -> dict:
    """All money numbers kept apart, with a row per campaign and the evidence behind confirmed/paid records."""
    uid = user or ctx.uid()
    with ctx.as_user(uid):
        money = earnings.summary(uid)
        rows = earnings.records()
        views_by_campaign = posting.views_by_campaign()
        cids = set(views_by_campaign) | {str(r.get("campaign_id") or "") for r in rows if r.get("campaign_id")}
        names = {cid: _campaign_name(cid) for cid in cids}
    camps = {}

    def bucket(cid):
        return camps.setdefault(cid, {
            "campaign_id": cid, "name": names.get(cid, ""), "views": 0, "rate_per_1000": 0.0,
            "estimated_auto": 0.0, "estimated_manual": 0.0, "confirmed": 0.0, "paid": 0.0,
            "records": 0, "currencies": [], "rate_known": False, "rate_source": "no known rate"})

    for cid, views in views_by_campaign.items():
        b = bucket(cid)
        details = earnings.rate_details(cid)
        rate = float(details.get("rate_per_1000") or 0.0)
        b["views"] = int(views or 0)
        b["rate_per_1000"] = rate
        b["rate_known"] = rate > 0
        b["rate_source"] = details.get("source") or "no known rate"
        if rate > 0:
            b["estimated_auto"] = round(b["views"] / 1000.0 * rate, 2)
    for r in rows:
        cid = str(r.get("campaign_id") or "")
        if not cid:
            continue
        b = bucket(cid)
        b["records"] += 1
        cur = str(r.get("currency") or "USD")
        if cur not in b["currencies"]:
            b["currencies"].append(cur)
        state = r.get("state")
        if state == "estimated":
            b["estimated_manual"] += _money(r.get("amount"))
        elif state == "confirmed":
            b["confirmed"] += _money(r.get("amount"))
        elif state == "paid":
            b["paid"] += _money(r.get("amount"))
    out = []
    for b in camps.values():
        b["estimated_rewards"] = round(b["estimated_auto"] + b["estimated_manual"], 2)
        b["currency"] = b["currencies"][0] if b["currencies"] else "USD"
        b["confirmed_rewards"] = round(b["confirmed"], 2)
        b["paid_earnings"] = round(b["paid"], 2)
        for k in ("estimated_manual", "confirmed", "paid"):
            b.pop(k, None)
        out.append(b)
    out.sort(key=lambda r: (-(r["estimated_rewards"]), -(r["paid_earnings"]), r["campaign_id"]))
    warnings = []
    if money.get("confirmed_rewards", 0) > 0:
        warnings.append("Confirmed rewards are waiting for payment evidence before they count as paid.")
    if money.get("unattributed_views", 0) > 0:
        warnings.append("Some reported views are not linked to a campaign, so they are not estimated.")
    no_rate = [b["campaign_id"] for b in out if b["views"] > 0 and not b["rate_known"]]
    if no_rate:
        warnings.append("Views for these campaigns have no known rate, so they are not estimated: "
                        + ", ".join(no_rate[:5]) + ".")
    recent = [{"id": r.get("id"), "state": r.get("state"), "campaign_id": r.get("campaign_id"),
               "amount": r.get("amount"), "currency": r.get("currency") or "USD",
               "note": r.get("note") or "", "created": r.get("created"),
               "evidence": ({"reference": (r.get("evidence") or {}).get("reference") or "",
                             "date": (r.get("evidence") or {}).get("date") or ""}
                            if isinstance(r.get("evidence"), dict) else None),
               "payment_reference": ((r.get("payment") or {}).get("reference") or ""
                                     if isinstance(r.get("payment"), dict) else "")}
              for r in reversed(rows[-100:])]
    return {**money, "campaigns": out, "records": recent,
            "warnings": warnings, "generated_at": time.time(),
            "basis": "views are platform-reported only; estimated rewards use a real campaign's own rate; "
                     "confirmed rewards need a statement reference and date; paid earnings need payment evidence; "
                     "confirmed and paid records are never created from views."}


def _clean_rows(csv_text=None, rows=None) -> list:
    if rows is not None:
        if not isinstance(rows, (list, tuple)):
            raise ValueError("rows must be a list of objects.")
        source = []
        for item in rows:
            if not isinstance(item, dict):
                raise ValueError("Each row must be an object with named columns.")
            source.append({str(k).strip().lower().replace(" ", "_"): v for k, v in item.items()})
    elif csv_text is not None:
        text = str(csv_text or "").strip()
        if not text:
            raise ValueError("Paste a CSV statement with a header row.")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise ValueError("The statement needs a header row.")
        source = [{str(k or "").strip().lower().replace(" ", "_"): (v or "").strip()
                   for k, v in row.items()} for row in reader]
    else:
        raise ValueError("Give a CSV statement or a list of rows to import.")
    if not source:
        raise ValueError("The statement has no rows to import.")
    if len(source) > MAX_IMPORT_ROWS:
        raise ValueError(f"Import at most {MAX_IMPORT_ROWS} rows at once.")
    return source


def _dup_key(state, cid, doc) -> tuple:
    return (state, cid, doc.get("reference") or "", doc.get("date") or "", float(doc.get("amount") or 0),
            str(doc.get("currency") or "USD").upper())


def _existing_keys(rows: list) -> set:
    out = set()
    for r in rows:
        state = r.get("state")
        if state not in ("confirmed", "paid"):
            continue
        doc = r.get("payment") if state == "paid" else r.get("evidence")
        if isinstance(doc, dict):
            out.add(_dup_key(state, str(r.get("campaign_id") or ""), doc))
    return out


def import_statement(csv_text=None, rows=None, user: str = None, preview: bool = False) -> dict:
    """Import confirmed/paid records from an owner-provided statement. Bad rows are reported, never guessed.
    With preview=True it checks every row and shows what would be imported, without saving anything."""
    uid = user or ctx.uid()
    source = _clean_rows(csv_text=csv_text, rows=rows)
    with ctx.as_user(uid):
        seen = _existing_keys(earnings.records())
        imported, errors, skipped, would = [], [], 0, []
        for n, row in enumerate(source, start=2):
            state = str(row.get("state") or "").strip().lower()
            cid = str(row.get("campaign_id") or row.get("campaign") or "").strip()[:80]
            reference = str(row.get("reference") or "").strip()[:200]
            date = str(row.get("date") or "").strip()[:10]
            if state not in ("confirmed", "paid"):
                errors.append({"row": n, "error": "state must be confirmed or paid."})
                continue
            if not cid:
                errors.append({"row": n, "error": "campaign_id is needed."})
                continue
            if not reference or not date:
                errors.append({"row": n, "error": "a statement or payment reference and date are needed."})
                continue
            try:
                doc = earnings.evidence(reference, date, row.get("amount"), row.get("currency") or "USD",
                                        row.get("file") or "")
            except earnings.EarningsError as e:
                errors.append({"row": n, "error": str(e)})
                continue
            key = _dup_key(state, cid, doc)
            if key in seen:
                skipped += 1
                continue
            if preview:
                if earnings.is_demo(cid):
                    errors.append({"row": n, "error": "That is a demo campaign: it can't earn anything."})
                    continue
                seen.add(key)
                would.append({"row": n, "state": state, "campaign_id": cid, "amount": doc["amount"],
                              "currency": doc["currency"], "reference": doc["reference"], "date": doc["date"]})
                continue
            try:
                rec = earnings.add(state, cid, doc["amount"], doc["currency"],
                                   creator_id=str(row.get("creator_id") or "").strip()[:60],
                                   account_id=str(row.get("account_id") or "").strip()[:80],
                                   evidence_doc=doc, note=str(row.get("note") or "").strip()[:300])
            except earnings.EarningsError as e:
                errors.append({"row": n, "error": str(e)})
                continue
            seen.add(key)
            imported.append({"id": rec["id"], "state": rec["state"], "campaign_id": rec["campaign_id"],
                             "amount": rec["amount"], "currency": rec["currency"],
                             "reference": doc["reference"], "date": doc["date"]})
        rows_out = would if preview else imported
        totals = {}
        for r in rows_out:
            totals[r["state"]] = round(totals.get(r["state"], 0.0) + float(r["amount"] or 0), 2)
        result = {"rows": len(source), "preview": bool(preview), "imported": len(imported),
                  "would_import": len(would) if preview else 0,
                  "records": rows_out, "totals": totals,
                  "skipped_duplicates": skipped, "errors": errors}
        if imported and not preview:
            result["summary"] = summary(uid)
    return result
