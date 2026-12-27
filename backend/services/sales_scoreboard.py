"""The sales numbers for a range of Houston days (2026-12-26). Read-only.

Every rate carries its own numerator and denominator, and what is not known
is None, never 0. These count what the team did and what was paid. They do
not say a call or a text CAUSED a sale: nothing here claims credit from
timing.

The 14 and 30 day close rates are separate groups of customers, each only
counting quotes old enough to have had the whole window.
"""
from __future__ import annotations

from datetime import date as ddate, datetime, time as dtime, timedelta

from sqlalchemy import func

from clock import CENTRAL, now_utc, parse_iso
from services import sales_callbacks as cb
from services import sales_desk as desk

TARGETS = {"callbacks_on_time": 95, "presented": 60, "sent_after_stop": 0}


def _rate(n: int, of: int, target: int | None = None) -> dict:
    return {"n": n, "of": of, "pct": round(100 * n / of, 1) if of else None, "target": target}


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    if not xs:
        return None
    m = len(xs) // 2
    return round(xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2, 1)


def _promises(db, rec, lo: datetime, hi: datetime, now: datetime) -> dict:
    """Every promise whose deadline fell in the range. One that was moved or
    canceled before its deadline was not a missed promise and isn't counted."""
    from database import TaskFollowUp
    tasks = db.query(TaskFollowUp).filter(TaskFollowUp.kind == cb.KIND).all()
    hist = cb.history(db, [t.id for t in tasks])
    got = {"on_time": 0, "late": 0, "missed": 0}
    for t in tasks:
        evs = hist.get(t.id, [])
        moves = [e for e in evs if e["event"] == "rescheduled"]
        made = parse_iso(t.created_at) or lo
        versions, frm = [], made
        for m in moves:
            at = parse_iso(m["at"])
            versions.append((m["detail"]["from"]["due_at"], m["detail"]["from"]["due_end"], frm, at))
            frm = at
        ended = parse_iso(t.completed_at) if t.status == "cancelled" else None
        versions.append((t.due_at, t.due_end, frm, ended))
        tries = [parse_iso(e["at"]) for e in evs if e["event"] in ("attempted", "completed")] + rec.calls_out[t.lead_id]
        for due, end, start, stop in versions:
            last = cb.deadline(due, end)
            if last is None or not lo <= last < hi or last > now or (stop is not None and stop <= last):
                continue
            mine = [x for x in tries if x and x >= start and (stop is None or x <= stop)]
            word = cb.judge(due, end, mine, now)
            if word in got:
                got[word] += 1
    return got


def _reply_waits(rec, staffed, lo, hi, now) -> tuple[list[float], int]:
    """(staffed minutes to a person's answer, still waiting past the limit).
    Several messages in a row are one wait, from the first."""
    limit, waits, open_late = timedelta(minutes=desk.SLA_MINUTES["reply"]), [], 0
    for lid, msgs in list(rec.inbound.items()):
        ours = sorted(rec.person_out[lid] + rec.talks[lid] + rec.calls_in[lid])
        done = None
        for at, words, _ in sorted(msgs):
            if (done is not None and at <= done) or ("?" not in words and desk._ACK.match(words)):
                continue
            answer = next((o for o in ours if o > at), None)
            if lo <= at < hi:
                if answer is not None:
                    waits.append(staffed.between(at, answer).total_seconds() / 60)
                elif staffed.between(at, now) > limit:
                    open_late += 1
            if answer is None:
                break
            done = answer
    return waits, open_late


def _cohort(db, paid_at: dict[str, datetime], now: datetime, days: int) -> dict:
    """Customers first sent a quote in the 30 days that ended `days` ago."""
    from database import Estimate
    hi, lo = now - timedelta(days=days), now - timedelta(days=days + 30)
    first = db.query(Estimate.lead_id, func.min(Estimate.sent_at)).filter(
        Estimate.sent_at.isnot(None), Estimate.sent_at != "").group_by(Estimate.lead_id).all()
    group = {lid: parse_iso(at) for lid, at in first if parse_iso(at) and lo <= parse_iso(at) < hi}
    won = sum(1 for lid, at in group.items() if lid in paid_at and timedelta(0) <= paid_at[lid] - at <= timedelta(days=days))
    return {**_rate(won, len(group)), "days": days, "from": desk._iso(lo), "to": desk._iso(hi)}


def build(db, start: str, end: str, *, money: bool, now: datetime | None = None) -> dict:
    from database import (ContactRestriction, Estimate, EstimatePresentation, FollowUpEvent, FollowUpRun, Lead,
                          SalePayment)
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
    staffed, rec = desk.Staffed(db, max(lo, now - timedelta(days=95))), desk.Record(db, lo - timedelta(days=1))
    i0, i1 = desk._iso(lo), desk._iso(hi)

    # New leads called inside 5 staffed minutes.
    five, waits, due_leads, uncalled = timedelta(minutes=5), [], 0, 0
    for l in db.query(Lead).filter(Lead.pipeline_version != "contact", Lead.oncall_at >= i0, Lead.oncall_at < i1).all():
        came, called = parse_iso(l.oncall_at), parse_iso(l.first_call_at)
        if came is None or (called is None and staffed.between(came, now) <= five):
            continue
        due_leads += 1
        if called is None:
            uncalled += 1
        else:
            waits.append(max(0.0, staffed.between(came, called).total_seconds() / 60))
    replies, replies_open = _reply_waits(rec, staffed, lo, hi, now)

    prom = _promises(db, rec, lo, hi, now)
    kept_of = sum(prom.values())
    calls = sum(1 for v in rec.calls_out.values() for c in v if lo <= c < hi)
    talks = sum(1 for v in rec.talks.values() for c in v if lo <= c < hi)

    sent = {r[0] for r in db.query(Estimate.lead_id).filter(Estimate.sent_at >= i0, Estimate.sent_at < i1).distinct().all()}
    walked = {r[0] for r in db.query(EstimatePresentation.lead_id).filter(EstimatePresentation.status == "presented").distinct().all()}

    stops: dict[str, str] = {}
    for lid, at in db.query(ContactRestriction.lead_id, ContactRestriction.created_at).filter(
            ContactRestriction.kind == "channel_block", ContactRestriction.channels == "all").all():
        if lid and at:
            stops[lid] = min(at, stops.get(lid, at))
    # Stopped customers with no date on record can't be judged; say how many.
    undated = db.query(func.count(Lead.id)).filter(Lead.do_not_contact.is_(True), Lead.id.notin_(stops)).scalar() or 0
    after_stop = 0
    if stops:
        for lid, at in db.query(FollowUpRun.lead_id, FollowUpEvent.created_at).join(
                FollowUpEvent, FollowUpEvent.run_id == FollowUpRun.id).filter(
                FollowUpEvent.outcome == "sent", FollowUpEvent.created_at >= i0, FollowUpEvent.created_at < i1,
                FollowUpRun.lead_id.in_(stops)).all():
            t0, t1 = parse_iso(stops[lid]), parse_iso(at)
            after_stop += bool(t0 and t1 and t1 > t0)

    pays = db.query(SalePayment).filter(SalePayment.status.in_(COUNTED), SalePayment.settled_at != "").all()
    paid_at: dict[str, datetime] = {}
    for p in pays:
        at = parse_iso(p.settled_at)
        if at is not None and p.lead_id and (p.lead_id not in paid_at or at < paid_at[p.lead_id]):
            paid_at[p.lead_id] = at
    live = desk.build(db, {"role": "admin", "sub": ""}, now)
    hours, d = 0.0, a
    while d <= b:
        hours += sum((e - s).total_seconds() / 3600 for s, e in staffed.day(d))
        d += timedelta(days=1)

    out = {
        "start": start, "end": end, "staffed_hours": round(hours, 1), "targets": TARGETS,
        "new_leads": {"within_5": _rate(sum(1 for w in waits if w <= 5), due_leads), "median_minutes": _median(waits),
                      "not_called": uncalled},
        "replies": {"within_15": _rate(sum(1 for w in replies if w <= 15), len(replies) + replies_open),
                    "median_minutes": _median(replies), "not_answered": replies_open},
        "callbacks": {**prom, "on_time_rate": _rate(prom["on_time"], kept_of, TARGETS["callbacks_on_time"])},
        "now": {"overdue": live["late"], "overdue_callbacks": sum(1 for r in live["rows"] if r["type"] == "callback" and r["late"]),
                "unanswered": live["counts"]["reply"], "waiting": len(live["rows"])},
        "calls": {"made": calls, "conversations": _rate(talks, calls)},
        "presented": _rate(len(sent & walked), len(sent), TARGETS["presented"]),
        "sent_after_stop": {"n": after_stop, "target": 0, "stopped_no_date": undated},
        "cohorts": [_cohort(db, paid_at, now, 14), _cohort(db, paid_at, now, 30)],
        "note": "What was done and what was paid. A sale after a call or text does not prove it caused the sale.",
    }
    if money:
        mine = [p for p in pays if (at := parse_iso(p.settled_at)) is not None and lo <= at < hi]
        dep = [p for p in mine if p.kind == "deposit"]
        out["money"] = {"deposits": len({p.lead_id for p in dep}),
                        "collected": round(sum((p.amount_cents or 0) - (p.refunded_cents or 0) for p in mine) / 100, 2)}
    return out
