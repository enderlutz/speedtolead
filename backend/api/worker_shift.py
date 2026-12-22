"""
Worker daily check-in / check-out — a general shift clock for the day, distinct
from the per-job start/complete on My Schedule. One open shift per worker per
day; check-in opens it, check-out closes it. Keyed by the worker's employee_id
(from the JWT). Mirrors the estimator clock-in/out flow.
"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException

from database import get_db, WorkerShift
from api.auth import get_current_user

router = APIRouter()
_CENTRAL = ZoneInfo("America/Chicago")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today_central() -> str:
    return datetime.now(_CENTRAL).strftime("%Y-%m-%d")


def _employee_id(user: dict) -> str:
    eid = (user.get("employee_id") or "").strip()
    if not eid:
        raise HTTPException(400, "No employee record is linked to this account, so the day clock is unavailable.")
    return eid


def _open_shift(db, employee_id: str, work_date: str):
    return (
        db.query(WorkerShift)
        .filter(
            WorkerShift.employee_id == employee_id,
            WorkerShift.work_date == work_date,
            WorkerShift.clock_out.is_(None),
        )
        .order_by(WorkerShift.clock_in.desc())
        .first()
    )


@router.get("/worker/shift/today")
def shift_today(user: dict = Depends(get_current_user)):
    """Today's shift for the caller (Central date): the current/last shift, or
    null if they haven't checked in yet."""
    eid = _employee_id(user)
    db = get_db()
    try:
        wd = _today_central()
        row = (
            db.query(WorkerShift)
            .filter(WorkerShift.employee_id == eid, WorkerShift.work_date == wd)
            .order_by(WorkerShift.clock_in.desc())
            .first()
        )
        from database import User
        me = db.query(User).filter(User.username == user.get("sub")).first()
        return {"work_date": wd, "shift": row.to_dict() if row else None,
                # False: this person is paid per job, so no clock-in card.
                "clock_in": not bool(getattr(me, "no_clock_in", False))}
    finally:
        db.close()


@router.post("/worker/shift/check-in")
def check_in(user: dict = Depends(get_current_user)):
    """Start the day. Idempotent — if there's already an open shift today, it's
    returned instead of opening a second one."""
    eid = _employee_id(user)
    db = get_db()
    try:
        wd = _today_central()
        existing = _open_shift(db, eid, wd)
        if existing:
            return {"work_date": wd, "shift": existing.to_dict()}
        now = _now_iso()
        row = WorkerShift(
            id=str(uuid.uuid4()),
            employee_id=eid,
            work_date=wd,
            clock_in=now,
            clock_out=None,
            created_at=now,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return {"work_date": wd, "shift": row.to_dict()}
    finally:
        db.close()


@router.post("/worker/shift/check-out")
def check_out(user: dict = Depends(get_current_user)):
    """End the day — close the open shift. 400 if not currently checked in."""
    eid = _employee_id(user)
    db = get_db()
    try:
        wd = _today_central()
        row = _open_shift(db, eid, wd)
        if not row:
            raise HTTPException(400, "You're not checked in for today.")
        row.clock_out = _now_iso()
        db.commit()
        db.refresh(row)
        return {"work_date": wd, "shift": row.to_dict()}
    finally:
        db.close()


# ── Start my day / End my day at the storage unit (Alan, 2026-12-20) ──────
# For day-rate workers only (users.day_rate > 0). Keyed by login, not the
# old employee record, which the crew accounts don't have.
from pydantic import BaseModel  # noqa: E402

from api.auth import require_staff  # noqa: E402
from services import crew_day  # noqa: E402  (imported here so create_all builds crew_days)


class DayTapBody(BaseModel):
    lat: float | None = None
    lng: float | None = None
    accuracy: float | None = None


@router.get("/crew/day/today")
def crew_day_today(user: dict = Depends(get_current_user)):
    """The caller's storage-unit taps today. on=False: not a day-rate worker,
    so the card doesn't show."""
    db = get_db()
    try:
        sub = str(user.get("sub") or "")
        u = crew_day.user_of(db, sub)
        if not crew_day.is_day_rate(u):
            return {"on": False}
        day = crew_day.houston_day()
        row = (db.query(crew_day.CrewDay)
               .filter(crew_day.func.lower(crew_day.CrewDay.username) == sub.lower(),
                       crew_day.CrewDay.work_date == day).first())
        return {"on": True, "work_date": day, "day_hours": crew_day.hours_of(u),
                "day": crew_day.as_dict(row, crew_day.hours_of(u))}
    finally:
        db.close()


def _tap(user: dict, body: DayTapBody, which: str) -> dict:
    db = get_db()
    try:
        sub = str(user.get("sub") or "")
        u = crew_day.user_of(db, sub)
        # Day-rate workers, and anyone on an HOA / commercial job's crew
        # today (2026-12-22: their storage photo sends this tap).
        from services import hoa_card
        if not crew_day.is_day_rate(u) and not hoa_card.on_crew_today(db, sub, crew_day.houston_day()):
            raise HTTPException(400, "Start my day is only for day-rate workers or an HOA job.")
        try:
            if which == "start":
                row = crew_day.start(db, sub, str(user.get("name") or (u.display_name if u else "") or sub),
                                     body.lat, body.lng, body.accuracy)
            else:
                row = crew_day.end(db, sub, body.lat, body.lng, body.accuracy)
        except ValueError as e:
            raise HTTPException(400, str(e))
        db.commit()
        return {"on": True, "work_date": row.work_date, "day_hours": crew_day.hours_of(u),
                "day": crew_day.as_dict(row, crew_day.hours_of(u))}
    finally:
        db.close()


@router.post("/crew/day/start")
def crew_day_start(body: DayTapBody, user: dict = Depends(get_current_user)):
    return _tap(user, body, "start")


@router.post("/crew/day/end")
def crew_day_end(body: DayTapBody, user: dict = Depends(get_current_user)):
    return _tap(user, body, "end")


@router.get("/crew/days")
def crew_days(start: str, end: str, user: dict = Depends(require_staff)):
    """Office: every day-rate worker's storage taps in a date range, with
    late / early against their hours and where the phone was."""
    del user
    db = get_db()
    try:
        # Everyone with a storage day, not only day-rate workers (HOA crews
        # paid by the hour log one too, 2026-12-22).
        users = {u.username.lower(): u for u in db.query(crew_day.User).all()}
        rows = (db.query(crew_day.CrewDay)
                .filter(crew_day.CrewDay.work_date >= start, crew_day.CrewDay.work_date <= end)
                .order_by(crew_day.CrewDay.work_date, crew_day.CrewDay.username).all())
        out = []
        for r in rows:
            u = users.get(r.username.lower())
            d = crew_day.as_dict(r, crew_day.hours_of(u), office=True)
            d["day_rate"] = float(getattr(u, "day_rate", 0) or 0) if u else 0.0
            out.append(d)
        return {"days": out}
    finally:
        db.close()
