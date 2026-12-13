"""Crew stops that aren't a customer's job (Alan, 2026-12-13): "Inventory,
$20" as stop 1 on Chris's day. The office adds them; the worker sees them on
My Schedule in the day's order with their pay, and the pay counts on Crew
hours like a flat job.

  GET    /api/crew-tasks?start=&end=   (office) every task in the range
  POST   /api/crew-tasks               (office) add one
  PATCH  /api/crew-tasks/{id}          (office) change it
  DELETE /api/crew-tasks/{id}          (office) take it off
  POST   /api/crew-tasks/{id}/done     (the worker or the office) mark done / not done
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.auth import get_current_user, require_admin
from crew_task_models import CrewDayTask
from database import User, get_db

router = APIRouter()


def task_row(t: CrewDayTask) -> dict:
    return {"id": t.id, "username": t.username, "date": t.work_date, "order": t.sort_order or 0,
            "title": t.title or "", "note": t.note or "", "pay": round(float(t.pay or 0), 2),
            "done_at": t.done_at or ""}


def tasks_between(db, start: str, end: str, username: str = "") -> list[CrewDayTask]:
    q = db.query(CrewDayTask).filter(CrewDayTask.work_date >= start, CrewDayTask.work_date <= end)
    rows = q.order_by(CrewDayTask.work_date, CrewDayTask.sort_order).all()
    return [t for t in rows if not username or t.username.lower() == username.lower()]


def _day(v: str) -> str:
    try:
        return datetime.strptime((v or "")[:10], "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "Pick a real day")


class TaskIn(BaseModel):
    username: str
    date: str
    title: str
    pay: float = 0.0
    note: str = ""
    order: int = 0


class TaskPatch(BaseModel):
    date: str | None = None
    title: str | None = None
    pay: float | None = None
    note: str | None = None
    order: int | None = None


def _check_pay(p: float) -> float:
    if p < 0 or p > 5000:
        raise HTTPException(400, "Pay has to be between $0 and $5,000")
    return round(float(p), 2)


@router.get("/crew-tasks")
def list_tasks(start: str, end: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        return {"tasks": [task_row(t) for t in tasks_between(db, _day(start), _day(end))]}
    finally:
        db.close()


@router.post("/crew-tasks")
def add_task(body: TaskIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        u = next((x for x in db.query(User).all() if x.username.lower() == body.username.strip().lower()), None)
        if not u:
            raise HTTPException(400, "No crew account with that name")
        if not body.title.strip():
            raise HTTPException(400, "Say what the task is, e.g. Inventory")
        t = CrewDayTask(id=str(uuid.uuid4()), username=u.username, work_date=_day(body.date),
                        sort_order=max(0, int(body.order or 0)), title=body.title.strip()[:80],
                        note=body.note.strip()[:500], pay=_check_pay(body.pay),
                        created_at=datetime.now(timezone.utc).isoformat(),
                        created_by=str(user.get("name") or user.get("sub") or ""))
        db.add(t)
        db.commit()
        return task_row(t)
    finally:
        db.close()


@router.patch("/crew-tasks/{task_id}")
def edit_task(task_id: str, body: TaskPatch, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        t = db.query(CrewDayTask).filter(CrewDayTask.id == task_id).first()
        if not t:
            raise HTTPException(404, "That task is gone")
        if body.date is not None:
            t.work_date = _day(body.date)
        if body.title is not None and body.title.strip():
            t.title = body.title.strip()[:80]
        if body.pay is not None:
            t.pay = _check_pay(body.pay)
        if body.note is not None:
            t.note = body.note.strip()[:500]
        if body.order is not None:
            t.sort_order = max(0, int(body.order))
        db.commit()
        return task_row(t)
    finally:
        db.close()


@router.delete("/crew-tasks/{task_id}")
def remove_task(task_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        t = db.query(CrewDayTask).filter(CrewDayTask.id == task_id).first()
        if t:
            db.delete(t)
            db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.post("/crew-tasks/{task_id}/done")
def task_done(task_id: str, user: dict = Depends(get_current_user)):
    from api.company_cam import _sees_all
    db = get_db()
    try:
        t = db.query(CrewDayTask).filter(CrewDayTask.id == task_id).first()
        if not t:
            raise HTTPException(404, "That task is gone")
        if not _sees_all(user) and (user.get("sub") or "").lower() != t.username.lower():
            raise HTTPException(403, "That isn't your task")
        t.done_at = "" if t.done_at else datetime.now(timezone.utc).isoformat()
        db.commit()
        return task_row(t)
    finally:
        db.close()
