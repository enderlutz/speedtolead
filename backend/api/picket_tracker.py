"""Picket counter on a job card (Alan, 2026-12-21, the HOA job).

Two running counts the crew keeps as they go: "Pickets marked" (pickets the
crew marked to be replaced) and "Pickets replaced". The office turns it on
for a job; the crew taps + or - and every tap is written down with who and
when, so the office can see how many are marked and how many are done.

Kept in system_config "picket_tracker" = {"<lead_id>": {"on": true,
"marked": 0, "replaced": 0, "log": [{at, by, what, change}]}} so no table
changes. Counts never go below zero.

Same day, later (Alan): the crew also counts caps (the board along the top),
rot boards (the board along the ground) and posts, each "marked" and
"replaced" like the pickets. Pickets keep their old keys "marked" and
"replaced" so nothing saved or sent before changes; the others are
"caps_marked", "caps_replaced", "rot_boards_marked", "rot_boards_replaced",
"posts_marked", "posts_replaced" in the same per-job dict. Counts only,
never a price: the crew sees this."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.auth import get_current_user
from api.company_cam import _actor, _lead_or_404, _sees_all, crew_guard
from database import SystemConfig, get_db

router = APIRouter()

KEY = "picket_tracker"
# Pickets keep the original keys; caps, rot boards and posts are prefixed.
EXTRA_ITEMS = ("caps", "rot_boards", "posts")
WHAT = ("marked", "replaced") + tuple(f"{i}_{s}" for i in EXTRA_ITEMS for s in ("marked", "replaced"))
LOG_KEEP = 300


def _row(db, lock: bool = False):
    q = db.query(SystemConfig).filter(SystemConfig.key == KEY)
    if lock and db.bind is not None and db.bind.dialect.name == "postgresql":
        q = q.with_for_update()
    return q.first()


def _all(row) -> dict:
    try:
        d = json.loads((row.value if row else "") or "{}")
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _save(db, row, data: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    if row is None:
        db.add(SystemConfig(key=KEY, value=json.dumps(data), updated_at=now))
    else:
        row.value = json.dumps(data)
        row.updated_at = now
    db.commit()


def state(db, lead_id: str) -> dict:
    t = _all(_row(db)).get(lead_id) or {}
    out: dict = {"on": bool(t.get("on"))}
    for w in WHAT:
        out[w] = int(t.get(w) or 0)
    out["log"] = list(reversed((t.get("log") or [])[-30:]))
    return out


class Tap(BaseModel):
    what: str
    change: int


class Switch(BaseModel):
    on: bool


@router.get("/company-cam/{lead_id}/pickets", dependencies=[Depends(crew_guard)])
def get_pickets(lead_id: str, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        return state(db, lead_id)
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/pickets", dependencies=[Depends(crew_guard)])
def tap_pickets(lead_id: str, body: Tap, user: dict = Depends(get_current_user)):
    if body.what not in WHAT:
        raise HTTPException(400, "what must be one of: " + ", ".join(WHAT))
    if body.change == 0 or abs(body.change) > 500:
        raise HTTPException(400, "change must be between -500 and 500, not 0")
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        row = _row(db, lock=True)
        data = _all(row)
        t = data.get(lead_id) or {}
        if not t.get("on"):
            raise HTTPException(409, "The repair counter is off for this job")
        before = int(t.get(body.what) or 0)
        after = max(0, before + body.change)
        if after != before:
            t[body.what] = after
            t["log"] = ((t.get("log") or []) + [{
                "at": datetime.now(timezone.utc).isoformat(), "by": _actor(user),
                "what": body.what, "change": after - before,
            }])[-LOG_KEEP:]
            data[lead_id] = t
            _save(db, row, data)
        return state(db, lead_id)
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/pickets/on", dependencies=[Depends(crew_guard)])
def switch_pickets(lead_id: str, body: Switch, user: dict = Depends(get_current_user)):
    if not _sees_all(user):
        raise HTTPException(403, "Only the office turns the repair counter on or off")
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        row = _row(db, lock=True)
        data = _all(row)
        t = data.get(lead_id) or {}
        t["on"] = bool(body.on)                     # turning it off keeps the counts
        data[lead_id] = t
        _save(db, row, data)
        return state(db, lead_id)
    finally:
        db.close()
