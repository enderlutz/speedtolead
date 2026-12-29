"""The three-column Sales Command Center (2026-12-28). 404 until sales_board3_on
and sales_desk_on are on, except /status.

    GET  /api/sales-board3/status
    GET  /api/sales-board3                        new leads · specialist call-backs · follow-up calls
    POST /api/sales-board3/calls/{id}/start       the rep's Call button
    POST /api/sales-board3/calls/{id}/hold | /let-go
    POST /api/sales-board3/calls/{id}/tell        "I transferred them" / "they need a call back"
    POST /api/sales-board3/calls/{id}/settle      only when the phone system couldn't say
    POST /api/sales-board3/urgent/{id}/done       a specialist took care of it
    GET  /api/sales-board3/numbers?start=&end=
    POST /api/reactivation/preview | /approve     admins

A rep gets her own column and nothing else, whatever the browser asks for.
Nothing here messages a customer.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from api.auth import require_admin, require_staff
from api.sales_desk import _me, _session
from database import TaskFollowUp, VaCall, get_db
from services import reactivation, sales_callbacks as cb, sales_desk as desk, sales_flags, sales_roles, va_calls

router = APIRouter()
CALLBACK_TYPES = ("callback", "urgent", "missed_call", "reply")


def _on(db, user: dict) -> None:
    if not sales_flags.is_on(db, sales_flags.SALES_BOARD3):
        raise HTTPException(404, "The command center isn't switched on yet")
    if not sales_roles.can_open(db, user):
        raise HTTPException(403, "This is for the fence staining specialists")


@router.get("/sales-board3/status")
def status(user: dict = Depends(require_staff)):
    db = get_db()
    try:
        on = (sales_flags.is_on(db, sales_flags.SALES_DESK) and sales_flags.is_on(db, sales_flags.SALES_BOARD3)
              and sales_roles.can_open(db, user))
        return {"on": on, "specialist": sales_roles.is_specialist(db, user), "admin": user.get("role") == "admin",
                "me": _me(user)} if on else {"on": False}
    finally:
        db.close()


@router.get("/sales-board3")
def board(user: dict = Depends(require_staff)):
    with _session() as db:
        _on(db, user)
        out = {"calls": va_calls.queue(db, _me(user)), "specialist": False}
        if not sales_roles.is_specialist(db, user):
            return out
        d = desk.build(db, {"role": "admin", "sub": _me(user)}, split=True)
        new = sorted((r for r in d["rows"] if r["type"] == "new_lead"), key=lambda r: (r["start_at"], r["lead_id"]))
        backs = [r for r in d["rows"] if r["type"] in CALLBACK_TYPES]
        if not va_calls.is_on(db):
            # Follow-up calls the sequence made (#2, #12) are the specialists'
            # until the third column is on (Alan 2026-12-28). First in the
            # column: with no call in 2 open hours a text goes instead.
            team, seq = sales_roles.specialist_names(db), [r for r in d["rows"] if r["type"] == "sequence"]
            for r in seq:
                if r["owner"].lower() not in team:
                    r["owner"], r["owner_name"], r["owner_away"] = "", "", False
            backs = sorted(seq, key=lambda r: r["due_at"]) + backs
        return {**out, "specialist": True, "new_leads": new, "callbacks": backs,
                "other": [r for r in d["rows"] if r["type"] in ("presentation", "missing_info")],
                "upcoming": d["upcoming"], "later": d["later"], "old": d["old"], "now": d["now"], "open_now": d["open_now"]}


@router.post("/sales-board3/calls/{call_id}/start")
def start(call_id: str, user: dict = Depends(require_staff)):
    with _session() as db:
        _on(db, user)
        return va_calls.start_call(db, call_id, _me(user))


@router.post("/sales-board3/calls/{call_id}/hold")
def hold(call_id: str, user: dict = Depends(require_staff)):
    """Still on the phone: keep the customer another ten minutes."""
    with _session() as db:
        _on(db, user)
        lead_id = _lead_of(db, call_id)
        if desk.holder(db, lead_id) == _me(user):
            desk.claim(db, lead_id, _me(user))
        return {"ok": True}


@router.post("/sales-board3/calls/{call_id}/let-go")
def let_go(call_id: str, user: dict = Depends(require_staff)):
    with _session() as db:
        _on(db, user)
        desk.release(db, _lead_of(db, call_id), _me(user))
        return {"ok": True}


def _lead_of(db, call_id: str) -> str:
    c = db.query(VaCall.lead_id).filter(VaCall.id == call_id).first()
    if c is None:
        raise HTTPException(404, "Not found")
    return c[0]


class TellIn(BaseModel):
    what: str
    note: str = Field("", max_length=300)


@router.post("/sales-board3/calls/{call_id}/tell")
def tell(call_id: str, body: TellIn, user: dict = Depends(require_staff)):
    with _session() as db:
        _on(db, user)
        return va_calls.tell(db, call_id, body.what, body.note, _me(user))


class SettleIn(BaseModel):
    outcome: str


@router.post("/sales-board3/calls/{call_id}/settle")
def settle(call_id: str, body: SettleIn, user: dict = Depends(require_staff)):
    with _session() as db:
        _on(db, user)
        va_calls.settle(db, call_id, body.outcome, _me(user))
        return {"ok": True}


@router.post("/sales-board3/urgent/{task_id}/done")
def urgent_done(task_id: str, user: dict = Depends(require_staff)):
    from services.sales_tasks import finish_task
    with _session() as db:
        _on(db, user)
        if not sales_roles.is_specialist(db, user):
            raise HTTPException(403, "This is for the fence staining specialists")
        t = db.query(TaskFollowUp).filter(TaskFollowUp.id == task_id, TaskFollowUp.kind == "closer_handback").first()
        if t is None:
            raise HTTPException(404, "Not found")
        if t.status == "pending":
            finish_task(db, t, "handled")
            cb.log(db, t, "completed", actor=_me(user), detail={"outcome": "handled", "evidence": "said so"})
            db.commit()
        return {"ok": True}


@router.get("/sales-board3/numbers")
def numbers(start: str = Query(...), end: str = Query(...), user: dict = Depends(require_staff)):
    from services import va_numbers
    with _session() as db:
        _on(db, user)
        boss = sales_roles.is_specialist(db, user)
        return va_numbers.build(db, start, end, money=user.get("role") == "admin", only="" if boss else _me(user))


class PreviewIn(BaseModel):
    size: int = 20
    per_day: int = 10
    min_price: float = reactivation.MIN_VALUE
    max_price: float | None = None


@router.post("/reactivation/preview")
def preview(body: PreviewIn, user: dict = Depends(require_admin)):
    with _session() as db:
        _on(db, user)
        return reactivation.preview(db, actor=_me(user), **body.model_dump())


class ApproveIn(BaseModel):
    batch_id: str
    count: int


@router.post("/reactivation/approve")
def approve(body: ApproveIn, user: dict = Depends(require_admin)):
    with _session() as db:
        _on(db, user)
        return reactivation.approve(db, body.batch_id, count=body.count, actor=_me(user))
