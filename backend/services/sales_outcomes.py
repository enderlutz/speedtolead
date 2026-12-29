"""How a sales call ended, and what happens next (2026-12-26).

One outcome per call. Each needs a next step or a final reason, so no customer
falls between two people. Nothing here takes the VA's word for a payment
(verified_paid checks the payment records), a card number, or a sale's price.

A "presented" estimate is somebody saying they went over it live. Being sent,
or a long call, is not proof.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError

from clock import now_utc, parse_iso
from services import sales_callbacks as cb
from services import sales_desk as desk
from services import sales_holds as holds

OUTCOMES = {
    "no_answer": "No answer", "missing_information": "Missing information",
    "not_presented": "Estimate sent, not walked through", "presented_unsold": "Walked through, not sold yet",
    "callback_requested": "Asked for a call-back", "ready_to_pay": "Ready to schedule or pay",
    "verified_paid": "Paid", "declined": "Definite no", "opt_out": "Stop contacting",
}
OBJECTIONS = {"price": "Price", "spouse": "Spouse", "color": "Color", "timing": "Timing", "other": "Other"}
MISSING = ("address", "sides", "height", "photos", "video", "HOA color", "other")
# The approved first-call order (first-call SOP).
STEPS = (("address", "Name and address"), ("scope", "Which sides"), ("importance", "Why it matters to them"),
         ("condition", "Fence age and condition"), ("process", "How we do it"), ("color_idea", "Color they have in mind"),
         ("packages", "Estimate and packages"), ("package", "Package picked"), ("color", "Color picked"),
         ("date", "Day picked"), ("deposit", "$250 link sent"))
STEP_KEYS = tuple(k for k, _ in STEPS)
# What may follow an outcome that isn't the end.
NEXT = {
    "retry": "Try again at a different time of day",
    "callback": "Call back on the day they said",
    "followups": "Leave it to the automatic follow-ups",
    "waiting_customer": "They owe us something",
    "payment_link": "They have the payment link",
}
ALLOWED_NEXT = {
    "no_answer": ("retry", "followups"),
    "missing_information": ("waiting_customer", "callback"),
    "not_presented": ("retry", "callback"),
    "presented_unsold": ("callback", "followups", "waiting_customer"),
    "callback_requested": ("callback",),
    "ready_to_pay": ("payment_link", "callback"),
}
TALKED = ("missing_information", "presented_unsold", "callback_requested", "ready_to_pay", "verified_paid",
          "declined", "opt_out")
_DISPOSITION = {"no_answer": "no_answer", "callback_requested": "callback", "not_presented": "estimate_sent_follow_up"}
_CARD = re.compile(r"(?:\d[ -]?){13,19}")


class NotPaid(Exception):
    pass


def _clean(note: str) -> str:
    """A card number typed into a note is never saved."""
    return _CARD.sub("[number removed]", (note or "").strip())[:1000]


def _quote(db, lead_id: str):
    from database import Estimate
    return (db.query(Estimate).filter(Estimate.lead_id == lead_id, Estimate.status.in_(("sent", "closed")),
                                      Estimate.sent_at.isnot(None)).order_by(Estimate.sent_at.desc()).first())


def presentation(db, lead, status: str, steps: dict | None, *, actor: str, at: str, outcome_id: str = "") -> object | None:
    """Saved against the quote as it was sent. save() has already checked it."""
    from database import EstimatePresentation
    est = _quote(db, lead.id)
    if est is None:
        return None
    clean = {k: _clean(str(steps[k]))[:120] for k in STEP_KEYS if (steps or {}).get(k)}
    row = EstimatePresentation(id=str(uuid.uuid4()), lead_id=lead.id, estimate_id=est.id, quote_version=est.sent_at or "",
                               status=status, steps_json=json.dumps(clean), actor=actor, at=at, outcome_id=outcome_id)
    db.add(row)
    return row


def save(db, lead, *, actor: str, outcome: str, client_key: str = "", objection: str = "", note: str = "",
         next_action: str = "", callback: dict | None = None, missing: list[str] | None = None,
         steps: dict | None = None, reason: str = "", now: datetime | None = None) -> dict:
    """Everything one tap of "Save" does. ValueError = words for the screen;
    cb.Conflict = somebody got there first; NotPaid = no money on record."""
    from database import CallDisposition, SalesCallOutcome
    from services import followup_engine, on_call, sale_lifecycle as sl, sales_stage
    from services.sales_tasks import on_sales_team
    now = now or now_utc()
    at, note = desk._iso(now), _clean(note)
    if outcome not in OUTCOMES:
        raise ValueError("Pick how the call ended")
    if client_key:
        old = db.query(SalesCallOutcome).filter(SalesCallOutcome.client_key == client_key).first()
        if old is not None:
            if old.lead_id != lead.id:
                raise ValueError("Reload the page and try again")
            return as_dict(old)
    if objection and objection not in OBJECTIONS:
        raise ValueError("Pick one of the objections on the list")
    if outcome in ALLOWED_NEXT and next_action not in ALLOWED_NEXT[outcome]:
        raise ValueError("Pick what happens next")
    if outcome not in ALLOWED_NEXT and next_action:
        raise ValueError("This one has no next step")
    money = sl.has_recorded_money(db, lead)
    if outcome == "verified_paid" and not money:
        raise NotPaid("There is no payment on record yet. Send them the payment link; this turns to Paid by itself")
    if outcome not in ("verified_paid", "opt_out") and (blocked := desk.why_not(db, lead)):
        raise cb.Conflict(blocked)
    if outcome == "declined" and reason not in holds.DECLINE_REASONS:
        raise ValueError("Pick why it's a definite no. If they only need time, set a call-back instead.")
    missing = [m for m in (missing or []) if m in MISSING]
    if outcome == "missing_information" and not missing:
        raise ValueError("Tick what's missing")
    walked = (steps or {}).get("packages") == "done"
    if outcome in ("not_presented", "presented_unsold") and _quote(db, lead.id) is None:
        raise ValueError("No estimate has been sent to this customer yet")
    if outcome == "presented_unsold" and not walked:
        raise ValueError("Walked through means you went over the packages with them. Tick that step, or pick "
                         "'Estimate sent, not walked through'")
    plan = None
    if next_action == "callback":
        c = callback or {}
        if not c.get("confirmed"):
            raise ValueError("Read the day and time back to the customer, then tick that they agreed")
        plan = cb.plan(date=c.get("date") or "", time=c.get("time") or "", time_end=c.get("time_end") or "",
                       channel=c.get("channel") or "call", now=now)
        owner = c.get("owner") or actor
        if not on_sales_team(db, owner):
            raise ValueError("Pick somebody on the sales team for the call-back")

    staffed = desk.Staffed(db, now)
    due = ""
    if next_action == "retry":
        due = desk._iso(desk.next_try(now, staffed))
    elif next_action in ("waiting_customer", "payment_link"):
        due = desk._iso(staffed.add(now + timedelta(days=1), timedelta(0)))
    detail = {k: v for k, v in {"missing": missing, "reason": reason, "callback": plan}.items() if v}
    row = SalesCallOutcome(id=str(uuid.uuid4()), client_key=client_key or None, lead_id=lead.id, outcome=outcome,
                           objection=objection, note=note, next_action=next_action, next_due_at=due,
                           detail_json=json.dumps(detail), actor=actor, at=at)
    disp = CallDisposition(id=str(uuid.uuid4()), lead_id=lead.id, disposed_at=at, disposed_by=actor, disposed_by_sub=actor,
                           outcome=f"objection_{objection}" if objection in ("price", "spouse", "timing")
                           else _DISPOSITION.get(outcome, "other"),
                           notes=" · ".join(x for x in (OUTCOMES[outcome], note) if x),
                           callback_at=plan["due_at"] if plan else None)
    row.disposition_id = disp.id
    try:
        with db.begin_nested():
            db.add(row)
            db.add(disp)
            db.flush()
    except IntegrityError:                                 # the same tap, twice
        return as_dict(db.query(SalesCallOutcome).filter(SalesCallOutcome.client_key == client_key).one())

    if outcome == "opt_out":                               # first, so nothing below can hold it up
        holds.opt_out(db, lead, actor=actor, words=note, source="staff")

    # The promise this call was for: tried, or kept.
    task = cb.pending(db, lead.id)
    if task is not None and (parse_iso(task.due_at) or now) <= now + cb.EARLY:
        if outcome == "no_answer":
            cb.attempt(db, task, actor=actor, evidence=row.id)
        elif outcome != "not_presented" or plan:            # kept; with a plan, a new one was agreed
            cb.complete(db, task, actor=actor, outcome=outcome, evidence=row.id)
            db.flush()
    if outcome == "presented_unsold" or (walked and outcome not in ("no_answer", "not_presented")):
        presentation(db, lead, "presented", steps, actor=actor, at=at, outcome_id=row.id)
    elif outcome in ("no_answer", "not_presented"):
        presentation(db, lead, "attempted", steps, actor=actor, at=at, outcome_id=row.id)
    if outcome in TALKED:                                  # a specialist talked to them: the urgent call-back is done
        from services.sales_tasks import finish_pending
        finish_pending(db, lead.id, "closer_handback", outcome)
    on_call.record_call(db, lead, at, actor)
    if outcome != "no_answer" and outcome not in ("declined", "opt_out"):
        holds._finish(db, lead.id, "answered_on_call", actor, note)
    sales_stage.audit(db, lead.id, actor=actor, event="call_outcome", to_value=outcome, reason=note or reason)
    db.commit()
    close_older(db, lead, actor, tried=outcome == "no_answer")

    if plan:
        cb.create_or_move(db, lead, plan, reason=note or OUTCOMES[outcome], owner=owner, actor=actor)
    if outcome == "missing_information" and (lead.sales_stage or "new_lead") == "new_lead":
        sales_stage.mark_info_needed(db, lead, actor=actor, reason="missing: " + ", ".join(missing))
    elif outcome == "declined":
        holds.close_lost(db, lead, reason, actor=actor, note=note)
        holds._finish(db, lead.id, "declined", actor, note)
        db.commit()
    elif outcome == "opt_out":
        cb.cancel_all(db, lead.id, actor=actor, reason="Asked us to stop")
        db.commit()
    elif outcome == "verified_paid":
        followup_engine.stop_runs(db, lead, "won")
        cb.cancel_all(db, lead.id, actor=actor, reason="Paid")
        db.commit()
    desk.release(db, lead.id, actor)
    db.refresh(row)
    return as_dict(row)


def close_older(db, lead, actor: str, *, tried: bool) -> None:
    """A call-back saved before the queue existed (Stella's, a VA's): done
    once we talk. A try leaves it standing."""
    from services import callbacks_today
    if not tried:
        callbacks_today.mark_done(db, lead, actor)
        at = parse_iso(lead.callback_at)
        if at is not None and at <= now_utc():
            lead.callback_at = ""
            db.commit()


def as_dict(o) -> dict:
    return {"id": o.id, "lead_id": o.lead_id, "outcome": o.outcome, "label": OUTCOMES.get(o.outcome, o.outcome),
            "objection": o.objection or "", "note": o.note or "", "next_action": o.next_action or "",
            "next_due_at": o.next_due_at or "", "detail": json.loads(o.detail_json or "{}"), "actor": o.actor or "",
            "at": o.at or ""}


def choices() -> dict:
    """What the screen offers, so the words live in one place."""
    return {"outcomes": OUTCOMES, "objections": OBJECTIONS, "missing": MISSING, "steps": [list(s) for s in STEPS],
            "next": NEXT, "allowed_next": ALLOWED_NEXT, "decline_reasons": holds.DECLINE_REASONS}
