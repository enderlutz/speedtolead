"""How the follow-up calls went, for a range of Houston days (2026-12-28).
Read-only, from real call and payment records. Each customer and each payment
counts once. A sale after a call does not prove the call caused it."""
from __future__ import annotations

from collections import Counter
from datetime import date as ddate, datetime, time as dtime, timedelta

from clock import CENTRAL, now_utc, parse_iso
from services import sales_desk as desk


def build(db, start: str, end: str, *, money: bool, only: str = "", now: datetime | None = None) -> dict:
    from database import SalePayment, SalesTaskEvent, TaskFollowUp, VaCall
    from services.sale_lifecycle import COUNTED
    now = now or now_utc()
    try:
        a, b = ddate.fromisoformat(start), ddate.fromisoformat(end)
    except ValueError:
        raise ValueError("Pick real days") from None
    if b < a or (b - a).days > 92:
        raise ValueError("Pick up to three months, start before end")
    lo = datetime.combine(a, dtime(0), tzinfo=CENTRAL)
    hi = datetime.combine(b + timedelta(days=1), dtime(0), tzinfo=CENTRAL)
    i0, i1 = desk._iso(lo), desk._iso(hi)
    people = desk.People(db, now)

    must = db.query(VaCall).filter(VaCall.mandatory.is_(True), VaCall.touched_at >= i0, VaCall.touched_at < i1).all()
    word = Counter("called" if c.status == "done" else "missed" if c.status == "missed" else "covered" if c.status in
                   ("superseded", "canceled") else "open" for c in must)
    made = [c for c in db.query(VaCall).filter(VaCall.dial_id != "", VaCall.called_at >= i0, VaCall.called_at < i1).all()
            if not only or c.called_by == only]
    calls = {c.dial_id: c for c in sorted(made, key=lambda c: c.status == "done")}     # one phone call counts once
    how = Counter(c.outcome if c.status == "done" else "not_known" for c in calls.values())
    out = {"start": start, "end": end,
           "must": {"due": len(must) - word["covered"], "called": word["called"], "missed": word["missed"], "open": word["open"]},
           "calls": {"made": len(calls), "answered": how["answered"], "voicemail": how["voicemail"],
                     "no_answer": how["no_answer"], "not_known": how["not_known"] + how["unknown"],
                     "ai_waiting": sum(c.ai_state == "waiting" for c in calls.values()),
                     "ai_never": sum(c.ai_state == "none" for c in calls.values())},
           "transfers": len({c.lead_id for c in made if c.transfer == "rep_said_yes"}),
           "by_person": [{"name": people.name(k) or "Not known", "calls": n} for k, n in
                         Counter(c.called_by for c in calls.values()).most_common()],
           "note": "Transfers are what the rep told us; GoHighLevel doesn't show them. A sale after a call doesn't prove "
                   "the call caused it."}

    evs = db.query(SalesTaskEvent, TaskFollowUp).join(TaskFollowUp, TaskFollowUp.id == SalesTaskEvent.task_id).filter(
        SalesTaskEvent.event == "created", TaskFollowUp.kind == "closer_handback", SalesTaskEvent.at >= i0,
        SalesTaskEvent.at < i1).all()
    staffed = desk.Staffed(db, now)
    late = timedelta(minutes=desk.SLA_MINUTES["urgent"])
    out["urgent"] = {"asked": len(evs), "done": sum(t.status == "done" for _, t in evs),
                     "late_now": sum(t.status == "pending" and staffed.between(parse_iso(t.created_at) or now, now) > late
                                     for _, t in evs)}
    talked = {}
    for c in db.query(VaCall).filter(VaCall.status == "done", VaCall.outcome == "answered", VaCall.called_at != "").all():
        if not only or c.called_by == only:
            talked[c.lead_id] = min(c.called_at, talked.get(c.lead_id, c.called_at))
    pays = [p for p in db.query(SalePayment).filter(SalePayment.status.in_(COUNTED), SalePayment.settled_at != "").all()]
    first: dict[str, datetime] = {}
    for p in pays:
        at = parse_iso(p.settled_at)
        if p.lead_id and at and (p.lead_id not in first or at < first[p.lead_id]):
            first[p.lead_id] = at
    # Bought for the first time in the range, after a follow-up call they answered.
    won = {l for l, at in first.items() if lo <= at < hi and l in talked and parse_iso(talked[l]) < at}
    out["bought_after"] = {"customers": len(won)}
    if money:
        mine = [p for p in pays if p.lead_id in won and lo <= parse_iso(p.settled_at) < hi]
        cents = lambda ps: round(sum((p.amount_cents or 0) - (p.refunded_cents or 0) for p in ps) / 100, 2)  # noqa: E731
        out["bought_after"].update(deposits=cents([p for p in mine if p.kind == "deposit"]), collected=cents(mine))
        out["bought_after"]["payments_with_no_customer"] = sum(1 for p in pays if not p.lead_id and lo <= parse_iso(p.settled_at) < hi)
    return out
