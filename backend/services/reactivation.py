"""Bringing old quotes back into the follow-ups (2026-12-28).

An admin looks at a list, picks how many, and approves that exact list. Then
each customer starts Sequence B at #1 through followup_engine.enroll(), once.
Nothing starts because a queue ran empty, and nothing starts at all until
`historical_recovery_on` is on.

The price that counts is the board's own rule (sales_stage.presented_value,
Alan 2026-12-10): the package they told us they want, Signature when they
never said. Never the highest package just to pass. $1,000 and up.

  below     under $1,000: kept as it is, never listed to call
  review    a person has to look: no price, a fix is waiting, or an old price
  excluded  paid, closed, stopped, already in or been through the follow-ups...
  eligible  the rest

Everything is checked again at approval, and by the engine before each message.
"""
from __future__ import annotations

import json
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from clock import now_utc, parse_iso

MIN_VALUE = 1000.0
MAX_AGE_KEY, MAX_AGE_DAYS = "reactivation_quote_max_days", 180.0
SETTLED = timedelta(days=7)             # a fresh quote isn't an old one
PREVIEW_LASTS = timedelta(hours=24)
MAX_BATCH, GAP = 100, timedelta(minutes=10)
WARNINGS = (
    "Follow-up 1 thanks them for reaching out and says nothing about when, so it still reads right on an old quote.",
    "Follow-up 2 asks if they got their estimate. On an old quote that can sound like we just sent it. "
    "Approve new words for it first.",
    "Make sure GoHighLevel's old follow-up texts are off for these customers, or they could get two sets.",
    "Follow-up 12 leaves out \"one month since your estimate\" for these customers.",
)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _facts(db, only: set[str] | None = None) -> dict:
    """The bulk lookups, so a thousand quotes don't mean ten thousand queries."""
    from database import (Booking, CallIntent, Contact, ContactRestriction, Estimate, FollowUpRun, Lead, Sale,
                          SalesAuditLog, ScheduledJob)
    from services import sale_lifecycle as sl, sales_stage
    q = db.query(Estimate).filter(Estimate.sent_at.isnot(None), Estimate.sent_at != "")
    if only is not None:
        q = q.filter(Estimate.lead_id.in_(only))
    last = {}
    for e in q.order_by(Estimate.sent_at).all():
        last[e.lead_id] = e
    ids = set(last)
    leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(ids)).all()}
    off = {}
    for a in db.query(SalesAuditLog.lead_id, SalesAuditLog.to_value).filter(
            SalesAuditLog.event == sales_stage.FOLLOWUPS_EVENT).order_by(SalesAuditLog.at).all():
        off[a[0]] = a[1] == "off"
    said = {}
    for c in db.query(CallIntent.lead_id, CallIntent.package_wanted).filter(
            CallIntent.package_wanted.isnot(None), CallIntent.package_wanted != "").order_by(
            CallIntent.call_at, CallIntent.created_at).all():
        said[c[0]] = c[1]
    return {"said": said, "limits": {r[0] for r in db.query(ContactRestriction.lead_id).all()},
            "sales": {r[0] for r in db.query(Sale.lead_id).all()}, "quotes": last, "leads": leads, "paid": sl.paid_lead_ids(db), "off": {k for k, v in off.items() if v},
            "ran": {r[0] for r in db.query(FollowUpRun.lead_id).filter(FollowUpRun.family == "B",
                                                                      FollowUpRun.test_mode.isnot(True)).all()},
            "dnd": {c[0] for c in db.query(Contact.ghl_contact_id).filter((Contact.dnd.is_(True)) | (Contact.dnd_sms.is_(True))).all()},
            "booked": {r[0] for r in db.query(Booking.lead_id).filter(Booking.status != "cancelled").all()}
            | {r[0] for r in db.query(ScheduledJob.lead_id).filter(ScheduledJob.status.notin_(("cancelled", "canceled"))).all()}}


def _price(est, package: str) -> float:
    try:
        t = json.loads(est.tiers) if isinstance(est.tiers, str) else (est.tiers or {})
        return float((t or {}).get(package) or 0)
    except (ValueError, TypeError, AttributeError):
        return 0.0


def judge(db, lead, est, f: dict, now: datetime, max_age: float) -> tuple[str, str, float, str]:
    """(eligible | below | review | excluded, why, price, package)."""
    from services import eligibility, sales_desk as desk, sales_stage
    from services import sale_lifecycle as sl
    out = lambda why: ("excluded", why, 0.0, "")  # noqa: E731
    if lead is None or lead.is_test or lead.duplicate_of or lead.pipeline_version == "contact":
        return out("Not a customer of ours, a test, or a copy")
    if (lead.division or "fence") != "fence" or (est.service_type or "fence_staining") != "fence_staining":
        return out("Not a fence staining quote")
    if lead.id in f["paid"] or (lead.id in f["sales"] and sl.has_open_sale(db, lead)) or lead.id in f["booked"]:
        return out("Already bought or booked")
    if lead.do_not_contact or lead.ghl_contact_id in f["dnd"]:
        return out("Asked us to stop")
    if not desk.sellable(lead):
        return out("Closed")
    if lead.id in f["ran"]:
        return out("In the follow-ups, or already went through them")
    if lead.id in f["off"]:
        return out("Somebody turned their follow-ups off")
    if not (lead.contact_phone or "").strip() or not (lead.ghl_contact_id or "").strip():
        return out("No phone or no GoHighLevel contact")
    if lead.id in f["limits"] and any(eligibility.active_restriction(db, lead, ch, now) for ch in ("sms", "call")):
        return out("Asked us not to text or call right now")
    age = now - (parse_iso(est.sent_at) or now)
    if age < SETTLED:
        return out("Quoted in the last 7 days")
    package = f["said"].get(lead.id) or "signature"        # the same rule as presented_value, from what's loaded
    price = _price(est, package)
    if price <= 0:
        price, package = sales_stage.presented_value(db, lead.id)
    if price <= 0:
        return "review", "No price we can trust", 0.0, ""
    if est.correction_pending:
        return "review", "A fix to the estimate is waiting", price, package
    if price < MIN_VALUE:
        return "below", "Under $1,000", price, package
    if age > timedelta(days=max_age):
        return "review", f"Quote is over {int(max_age)} days old, check the price", price, package
    return "eligible", "", price, package


def _max_age(db) -> float:
    from services import sales_flags
    return sales_flags.number(db, MAX_AGE_KEY, MAX_AGE_DAYS)


def starts(n: int, per_day: int, now: datetime) -> list[datetime]:
    """When each one's clock starts: from 10 AM on the next open day, ten
    minutes apart, `per_day` a day, no Sundays or no-send days."""
    from clock import CENTRAL
    from services import no_send_days
    out, d = [], now.astimezone(CENTRAL).date()
    while len(out) < n:
        d += timedelta(days=1)
        at = datetime(d.year, d.month, d.day, 10, tzinfo=CENTRAL)
        if d.weekday() == 6 or d in no_send_days.annual(d.year):
            continue
        out += [at + GAP * i for i in range(min(per_day, n - len(out)))]
    return out


def preview(db, *, size: int, per_day: int, actor: str, min_price: float = MIN_VALUE, max_price: float | None = None,
            now: datetime | None = None) -> dict:
    """The list, saved so that approving means approving exactly this one."""
    from database import ReactivationBatch
    from services import sales_flags
    now = now or now_utc()
    if not 1 <= size <= MAX_BATCH or not 1 <= per_day <= 40:
        raise ValueError(f"Pick 1 to {MAX_BATCH} customers, 1 to 40 a day")
    f, max_age = _facts(db), _max_age(db)
    why: dict[str, Counter] = {"excluded": Counter(), "review": Counter(), "below": Counter()}
    good = []
    for lid, est in f["quotes"].items():
        kind, reason, price, package = judge(db, f["leads"].get(lid), est, f, now, max_age)
        if kind == "eligible" and not (max(MIN_VALUE, min_price) <= price and (max_price is None or price <= max_price)):
            kind, reason = "excluded", "Outside the price range you picked"
            why.setdefault(kind, Counter())
        if kind == "eligible":
            good.append((est.sent_at, lid, price, package))
        else:
            why[kind][reason] += 1
    good.sort(reverse=True)
    picked = good[:size]
    when = starts(len(picked), per_day, now)
    items = [{"lead_id": lid, "name": f["leads"][lid].contact_name or "", "price": round(p, 2), "package": pk,
              "quoted_at": sent, "starts_at": _iso(at)} for (sent, lid, p, pk), at in zip(picked, when)]
    counts = {"quotes": len(f["quotes"]), "eligible": len(good), "picked": len(items), "below": sum(why["below"].values()),
              "review": dict(why["review"]), "excluded": dict(why["excluded"])}
    b = ReactivationBatch(id=str(uuid.uuid4()), created_by=actor, created_at=_iso(now), counts_json=json.dumps(counts),
                          leads_json=json.dumps([{"lead_id": i["lead_id"], "starts_at": i["starts_at"]} for i in items]))
    db.add(b)
    db.commit()
    must = 5 * len(items)
    return {"batch_id": b.id, "counts": counts, "items": items, "warnings": WARNINGS, "min_value": MIN_VALUE,
            "can_approve": sales_flags.is_on(db, sales_flags.HISTORICAL_RECOVERY),
            "work": f"About {must} must-make calls over their first 30 days, plus the good-to-call ones"}


def approve(db, batch_id: str, *, count: int, actor: str, now: datetime | None = None) -> dict:
    """Start them. The same tap twice, or two admins at once, starts each
    customer once: the list flips to "approving" in one update, and enroll()
    allows one open run per customer."""
    from database import ReactivationBatch
    from services import followup_engine, sales_flags, sales_stage
    from services.sales_callbacks import Conflict
    now = now or now_utc()
    b = db.query(ReactivationBatch).filter(ReactivationBatch.id == batch_id).first()
    if b is None:
        raise ValueError("That list isn't there. Make a new one")
    if b.status == "done":
        return json.loads(b.result_json or "{}")
    if not sales_flags.is_on(db, sales_flags.HISTORICAL_RECOVERY):
        raise Conflict("Bringing back old quotes isn't switched on")
    people = json.loads(b.leads_json or "[]")
    if count != len(people) or not people:
        raise ValueError(f"Type {len(people)} to confirm this list")
    if now - parse_iso(b.created_at) > PREVIEW_LASTS:
        raise Conflict("This list is more than a day old. Make a new one")
    got = db.execute(text("UPDATE reactivation_batches SET status = 'approving', approved_by = :a, approved_at = :t "
                          "WHERE id = :id AND status = 'preview'"), {"a": actor, "t": _iso(now), "id": batch_id}).rowcount
    db.commit()
    if not got:
        raise Conflict("Somebody already approved this list")
    f, max_age = _facts(db, {p["lead_id"] for p in people}), _max_age(db)
    started, skipped = [], Counter()
    for p in people:
        lead, est = f["leads"].get(p["lead_id"]), f["quotes"].get(p["lead_id"])
        kind, why, *_ = judge(db, lead, est, f, now, max_age) if est is not None else ("excluded", "The quote is gone")
        run = None
        if kind == "eligible":
            run = followup_engine.enroll(db, lead, "B", classification=2, anchor_at=p["starts_at"], cohort="recovery-1")
            why = "" if run is not None and run.cohort == "recovery-1" else "Couldn't start"
        if why or run is None:
            skipped[why or "Couldn't start"] += 1
            continue
        started.append(lead.id)
        sales_stage.audit(db, lead.id, actor=actor, event="reactivated", to_value=run.id, reason=batch_id)
    out = {"started": len(started), "skipped": dict(skipped), "batch_id": batch_id}
    db.expire(b)
    b.status, b.result_json = "done", json.dumps(out)
    db.commit()
    return out
