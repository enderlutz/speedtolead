"""The VA work queue (2026-12-26). See services/sales_desk.py.
Everything answers 404 until sales_desk_on is on, except /status.

    GET  /api/sales-desk/status                    is it on, and the choices the screen offers
    GET  /api/sales-desk                           my ranked list, upcoming, trying later
    POST /api/sales-desk/leads/{id}/claim          I'm on it (10 minutes); 409 = somebody else is
    POST /api/sales-desk/leads/{id}/release
    POST /api/sales-desk/leads/{id}/outcome        how the call ended + what's next
    POST /api/sales-desk/leads/{id}/callback       save a promise the customer agreed to
    POST /api/sales-desk/leads/{id}/reply          what happens after their reply
    GET  /api/sales-desk/callbacks/{id}/history
    POST /api/sales-desk/callbacks/{id}/reschedule | /reassign | /cancel
    GET  /api/sales-desk/scoreboard?start=&end=    money only for admins

Admins and VAs only. A VA reaches her own work, anything nobody owns, and
work whose owner is away or late. Nothing here sends a customer a message.
"""
from __future__ import annotations

from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import require_staff
from database import Lead, TaskFollowUp, User, get_db
from services import sales_callbacks as cb
from services import sales_desk as desk
from services import sales_flags, sales_holds, sales_outcomes
from services.sales_tasks import on_sales_team

router = APIRouter()


def _me(user: dict) -> str:
    return (user.get("sub") or "").strip()


@contextmanager
def _session():
    """One session, the switch checked, and our own errors in plain words."""
    db = get_db()
    try:
        if not sales_flags.is_on(db, sales_flags.SALES_DESK):
            raise HTTPException(404, "The queue isn't switched on yet")
        yield db
    except cb.Conflict as e:
        db.rollback()
        raise HTTPException(409, str(e)) from None
    except sales_outcomes.NotPaid as e:
        db.rollback()
        raise HTTPException(409, str(e)) from None
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None
    finally:
        db.close()


def _lead(db, user: dict, lead_id: str) -> Lead:
    """The customer, if this person may work them now. A VA holding the claim
    keeps it; the row itself may have left the list since."""
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None:
        raise HTTPException(404, "Customer not found")
    if user.get("role") == "admin":
        return lead
    held = desk.holder(db, lead_id)
    if held == _me(user):
        return lead
    if held:
        raise HTTPException(409, f"{desk.People(db, desk.now_utc()).name(held) or 'Somebody'} is working on this customer")
    if not desk.build(db, user, only=lead_id)["rows"]:
        raise HTTPException(403, "This customer isn't on your list")
    return lead


def _task(db, user: dict, task_id: str) -> TaskFollowUp:
    t = db.query(TaskFollowUp).filter(TaskFollowUp.id == task_id, TaskFollowUp.kind == cb.KIND).first()
    if t is None:
        raise HTTPException(404, "Call-back not found")
    late = cb.deadline(t.due_at, t.due_end)
    people, now = desk.People(db, desk.now_utc()), desk.now_utc()
    owner = people.key(t.assigned_to)
    open_ = (late is not None and now > late + desk.OPEN_TO_TEAM_AFTER) \
        or (bool(owner) and people.away(owner, desk.Staffed(db, now).scheduled))
    if not desk.may_work(user, owner, open_to_team=open_):
        raise HTTPException(403, "This call-back belongs to somebody else")
    return t


@router.get("/sales-desk/status")
def status(user: dict = Depends(require_staff)):
    db = get_db()
    try:
        on = sales_flags.is_on(db, sales_flags.SALES_DESK)
        if not on:
            return {"on": False}
        team = [u for u in db.query(User).filter(User.role.in_(("admin", "va"))).all() if not u.disabled]
        people = desk.People(db, desk.now_utc())
        return {"on": True, "me": _me(user), "admin": user.get("role") == "admin", "choices": sales_outcomes.choices(),
                "team": sorted(({"username": u.username, "name": people.name(u.username)} for u in team),
                               key=lambda p: p["name"])}
    finally:
        db.close()


@router.get("/sales-desk")
def queue(user: dict = Depends(require_staff)):
    with _session() as db:
        return desk.build(db, user)


@router.get("/sales-desk/scoreboard")
def scoreboard(start: str = Query(...), end: str = Query(...), user: dict = Depends(require_staff)):
    from services import sales_scoreboard
    with _session() as db:
        return sales_scoreboard.build(db, start, end, money=user.get("role") == "admin")


@router.post("/sales-desk/leads/{lead_id}/claim")
def claim(lead_id: str, user: dict = Depends(require_staff)):
    with _session() as db:
        lead = _lead(db, user, lead_id)
        if why := desk.why_not(db, lead):                  # they may have paid since the list loaded
            raise HTTPException(409, why)
        got, who = desk.claim(db, lead_id, _me(user))
        if not got:
            raise HTTPException(409, f"{desk.People(db, desk.now_utc()).name(who) or 'Somebody'} is already on it")
        return {"ok": True}


@router.post("/sales-desk/leads/{lead_id}/release")
def release(lead_id: str, user: dict = Depends(require_staff)):
    with _session() as db:
        desk.release(db, lead_id, _me(user))
        return {"ok": True}


class PlanIn(BaseModel):
    date: str = ""                          # YYYY-MM-DD, Houston
    time: str = ""                          # HH:MM, Houston; blank = any time that day
    time_end: str = ""
    channel: str = "call"
    owner: str = ""
    confirmed: bool = False


class OutcomeIn(BaseModel):
    outcome: str
    client_key: str = Field(min_length=8, max_length=80)
    objection: str = ""
    note: str = Field("", max_length=1000)
    next_action: str = ""
    callback: PlanIn | None = None
    missing: list[str] = []
    steps: dict[str, str] = {}
    reason: str = ""


@router.post("/sales-desk/leads/{lead_id}/outcome")
def outcome(lead_id: str, body: OutcomeIn, user: dict = Depends(require_staff)):
    from database import SalesCallOutcome
    with _session() as db:
        again = db.query(SalesCallOutcome).filter(SalesCallOutcome.client_key == body.client_key,
                                                  SalesCallOutcome.lead_id == lead_id,
                                                  SalesCallOutcome.actor == _me(user)).first()
        if again is not None:                              # a retry: the first tap already did it
            return sales_outcomes.as_dict(again)
        lead = _lead(db, user, lead_id)
        data = body.model_dump()
        return sales_outcomes.save(db, lead, actor=_me(user), **data)


class CallbackIn(PlanIn):
    reason: str = Field("", max_length=300)


@router.post("/sales-desk/leads/{lead_id}/callback")
def new_callback(lead_id: str, body: CallbackIn, user: dict = Depends(require_staff)):
    with _session() as db:
        lead = _lead(db, user, lead_id)
        if why := desk.why_not(db, lead):
            raise HTTPException(409, why)
        owner = body.owner or _me(user)
        if not on_sales_team(db, owner):
            raise ValueError("Pick somebody on the sales team")
        plan = cb.plan(date=body.date, time=body.time, time_end=body.time_end, channel=body.channel)
        t = cb.create(db, lead, plan, reason=body.reason, owner=owner, actor=_me(user), confirmed=body.confirmed)
        return {"id": t.id, "when": cb.when_words(t.due_at, t.due_end, t.all_day)}


class ReplyIn(BaseModel):
    resolution: str
    note: str = Field("", max_length=500)
    owner: str = ""
    until: str = ""
    channel: str = "call"
    reason: str = ""
    confirmed: bool = False


@router.post("/sales-desk/leads/{lead_id}/reply")
def reply(lead_id: str, body: ReplyIn, user: dict = Depends(require_staff)):
    with _session() as db:
        lead = _lead(db, user, lead_id)
        if body.resolution != "opt_out" and (why := desk.why_not(db, lead)):
            raise HTTPException(409, why)
        if body.owner and not on_sales_team(db, body.owner):
            raise ValueError("Pick somebody on the sales team")
        if body.resolution == "defer" and not body.confirmed:
            raise ValueError("Only pick a day the customer named, then tick that they did")
        out = sales_holds.resolve(db, lead, body.resolution, actor=_me(user), note=body.note, owner=body.owner,
                                  until=body.until, channel=body.channel, reason=body.reason)
        desk.release(db, lead_id, _me(user))
        return out


@router.get("/sales-desk/callbacks/{task_id}/history")
def callback_history(task_id: str, user: dict = Depends(require_staff)):
    with _session() as db:
        t = _task(db, user, task_id)
        return {"history": cb.history(db, [t.id]).get(t.id, []), "when": cb.when_words(t.due_at, t.due_end, t.all_day)}


@router.post("/sales-desk/callbacks/{task_id}/reschedule")
def callback_reschedule(task_id: str, body: CallbackIn, user: dict = Depends(require_staff)):
    with _session() as db:
        t = _task(db, user, task_id)
        if not body.confirmed:
            raise ValueError("Read the new day and time back to the customer, then tick that they agreed")
        cb.reschedule(db, t, cb.plan(date=body.date, time=body.time, time_end=body.time_end, channel=body.channel),
                      reason=body.reason, actor=_me(user))
        return {"when": cb.when_words(t.due_at, t.due_end, t.all_day)}


class HandoverIn(BaseModel):
    owner: str = ""
    reason: str = Field("", max_length=300)


@router.post("/sales-desk/callbacks/{task_id}/reassign")
def callback_reassign(task_id: str, body: HandoverIn, user: dict = Depends(require_staff)):
    with _session() as db:
        cb.reassign(db, _task(db, user, task_id), body.owner, reason=body.reason, actor=_me(user))
        return {"ok": True}


@router.post("/sales-desk/callbacks/{task_id}/cancel")
def callback_cancel(task_id: str, body: HandoverIn, user: dict = Depends(require_staff)):
    with _session() as db:
        cb.cancel(db, _task(db, user, task_id), reason=body.reason, actor=_me(user))
        return {"ok": True}
