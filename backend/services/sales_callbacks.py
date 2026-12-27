"""Promised call-backs, from the promise to the end (2026-12-26).

One store: a `promised_callback` row in task_follow_ups (one open per
customer, enforced by the database), with its history in sales_task_events.

What was agreed is one of:
  a time      due_at, due_end ""         "call me at 3"
  a window    due_at .. due_end          "between 2 and 4"
  a day       all_day, open to close     "call me Tuesday"
Nothing here turns "sometime next week" into a time: with no day there is no
promise to save.

Where it stands is worked out, never stored: upcoming, due, overdue (stays
overdue until somebody ends it, across midnight), attempted, completed,
rescheduled (in the history), canceled. An attempt is not a conversation: it
leaves the promise open.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import date as ddate, datetime, time as dtime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from clock import CENTRAL, now_utc, parse_iso

logger = logging.getLogger(__name__)

KIND = "promised_callback"
CHANNELS = ("call", "text", "email")
EARLY = timedelta(minutes=10)           # a call this early still keeps an exact time
GRACE = timedelta(minutes=10)           # and this late
CALL_FROM, CALL_TO = dtime(8, 0), dtime(20, 30)


class Conflict(Exception):
    """The customer already has an open call-back, or it was just finished."""


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _local(day: str, hhmm: str) -> datetime:
    try:
        d, t = ddate.fromisoformat(day), dtime.fromisoformat(hhmm)
    except (ValueError, TypeError):
        raise ValueError("Pick a real day and time") from None
    if not CALL_FROM <= t <= CALL_TO:
        raise ValueError("Call-backs are between 8:00 AM and 8:30 PM Houston time")
    at = datetime.combine(d, t, tzinfo=CENTRAL)
    # 2:30 AM on the spring change doesn't exist; our hours never touch it.
    return at


def plan(*, date: str, time: str = "", time_end: str = "", channel: str = "call", now: datetime | None = None) -> dict:
    """{"due_at", "due_end", "all_day", "action_type"} from Houston wall-clock
    input. Raises ValueError with words for the screen."""
    from services import contact_hours
    now = now or now_utc()
    if channel not in CHANNELS:
        raise ValueError("Call, text or email")
    if not date:
        raise ValueError("Ask them which day. With no day agreed there is nothing to promise")
    if time_end and not time:
        raise ValueError("A window needs a start time")
    if not time:
        try:
            d = ddate.fromisoformat(date)
        except ValueError:
            raise ValueError("Pick a real day") from None
        start, end = contact_hours.window(datetime.combine(d, dtime(12), tzinfo=CENTRAL))
        if end <= now:
            raise ValueError("That day is already over")
        return {"due_at": _iso(start), "due_end": _iso(end), "all_day": True, "action_type": channel}
    start = _local(date, time)
    end = _local(date, time_end) if time_end else None
    if end is not None and end <= start:
        raise ValueError("The window has to end after it starts")
    if (end or start) <= now:
        raise ValueError("That time has already passed")
    return {"due_at": _iso(start), "due_end": _iso(end) if end else "", "all_day": False, "action_type": channel}


def log(db, task, event: str, *, actor: str, detail: dict | None = None, key: str | None = None, at: str = "") -> bool:
    """One history line. False when `key` was already written."""
    from database import SalesTaskEvent
    row = SalesTaskEvent(id=str(uuid.uuid4()), task_id=task.id, lead_id=task.lead_id, event=event, actor=actor or "",
                         at=at or _iso(now_utc()), detail_json=json.dumps(detail or {}), idempotency_key=key)
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
        return True
    except IntegrityError:
        return False


def _shape(task) -> dict:
    return {"due_at": task.due_at or "", "due_end": task.due_end or "", "all_day": bool(task.all_day),
            "channel": task.action_type or "call", "owner": task.assigned_to or ""}


def pending(db, lead_id: str):
    from services.sales_tasks import pending_task
    return pending_task(db, lead_id, KIND)


def create(db, lead, plan_: dict, *, reason: str, owner: str, actor: str, confirmed: bool):
    """Save a promise. The same promise twice is the same row; a different one
    while one is open raises Conflict (move it instead). Commits."""
    from services.sales_tasks import create_task
    if not confirmed:
        raise ValueError("Read the day and time back to the customer, then tick that they agreed")
    if not (reason or "").strip():
        raise ValueError("Say what the call is about")
    before = pending(db, lead.id)
    if before is None:
        task = create_task(db, lead.id, KIND, assigned_to=owner, due_at=plan_["due_at"], note=reason.strip()[:300],
                           created_by=actor)
        mine = (task.note or "") == reason.strip()[:300] and task.created_by == actor and task.due_at == plan_["due_at"]
        if mine and not task.due_end and not task.all_day:
            task.due_end, task.all_day, task.action_type = plan_["due_end"], plan_["all_day"], plan_["action_type"]
        log(db, task, "created", actor=actor, detail={**_shape(task), "reason": reason.strip()[:300]},
            key=f"{task.id}:created")
        db.commit()
        before = task
    same = all(getattr(before, k) == plan_[k] for k in ("due_at", "due_end", "action_type")) \
        and bool(before.all_day) == plan_["all_day"]
    if not same:
        raise Conflict("This customer already has a call-back. Move that one instead")
    return before


def _open(task) -> None:
    if task is None or task.kind != KIND:
        raise ValueError("That call-back isn't there any more")
    if task.status != "pending":
        raise Conflict("Somebody already finished this call-back")


def reschedule(db, task, plan_: dict, *, reason: str, actor: str) -> None:
    _open(task)
    if not (reason or "").strip():
        raise ValueError("Say why it moved")
    was = _shape(task)
    task.due_at, task.due_end = plan_["due_at"], plan_["due_end"]
    task.all_day, task.action_type = plan_["all_day"], plan_["action_type"]
    log(db, task, "rescheduled", actor=actor, detail={"from": was, "to": _shape(task), "reason": reason.strip()[:300]})
    db.commit()


def create_or_move(db, lead, plan_: dict, *, reason: str, owner: str, actor: str):
    """The customer just agreed to this on a call: it replaces what was open."""
    task = pending(db, lead.id)
    if task is None:
        return create(db, lead, plan_, reason=reason, owner=owner, actor=actor, confirmed=True)
    if _shape(task) != {**_shape(task), "due_at": plan_["due_at"], "due_end": plan_["due_end"],
                        "all_day": plan_["all_day"], "channel": plan_["action_type"]}:
        reschedule(db, task, plan_, reason=reason, actor=actor)
    if owner and task.assigned_to != owner:
        reassign(db, task, owner, reason="Agreed on the call", actor=actor)
    return task


def reassign(db, task, owner: str, *, reason: str, actor: str) -> None:
    from services.sales_tasks import on_sales_team
    _open(task)
    if not on_sales_team(db, owner):
        raise ValueError("Pick somebody on the sales team")
    if not (reason or "").strip():
        raise ValueError("Say why it changes hands")
    was, task.assigned_to = task.assigned_to or "", owner
    log(db, task, "reassigned", actor=actor, detail={"from": was, "to": owner, "reason": reason.strip()[:300]})
    db.commit()


def cancel(db, task, *, reason: str, actor: str, commit: bool = True) -> None:
    _open(task)
    if not (reason or "").strip():
        raise ValueError("Say why it's canceled")
    from services.sales_tasks import finish_task
    finish_task(db, task, "canceled", status="cancelled")
    log(db, task, "canceled", actor=actor, detail={"reason": reason.strip()[:300]})
    if commit:
        db.commit()


def cancel_all(db, lead_id: str, *, actor: str, reason: str) -> int:
    """Nothing left to sell: every open sales task on the customer ends."""
    from services.sale_lifecycle import _cancel_sales_tasks
    task = pending(db, lead_id)
    if task is not None:
        cancel(db, task, reason=reason, actor=actor, commit=False)
    return _cancel_sales_tasks(db, lead_id, "closed") + (1 if task is not None else 0)


def attempt(db, task, *, actor: str, how: str = "no_answer", evidence: str = "", key: str | None = None) -> None:
    """We tried and didn't reach them. The promise stays open."""
    _open(task)
    log(db, task, "attempted", actor=actor, detail={"how": how, "evidence": evidence, "due_at": task.due_at}, key=key)


def complete(db, task, *, actor: str, outcome: str, evidence: str = "") -> None:
    from services.sales_tasks import finish_task
    _open(task)
    finish_task(db, task, outcome)
    log(db, task, "completed", actor=actor, detail={"outcome": outcome, "evidence": evidence, "due_at": task.due_at})


def history(db, task_ids: list[str]) -> dict[str, list[dict]]:
    from database import SalesTaskEvent
    out: dict[str, list[dict]] = {}
    if task_ids:
        for e in (db.query(SalesTaskEvent).filter(SalesTaskEvent.task_id.in_(task_ids))
                  .order_by(SalesTaskEvent.at).all()):
            out.setdefault(e.task_id, []).append({"event": e.event, "actor": e.actor, "at": e.at,
                                                  "detail": json.loads(e.detail_json or "{}")})
    return out


# ── where it stands ──────────────────────────────────────────────────────

def deadline(due_at: str, due_end: str) -> datetime | None:
    end = parse_iso(due_end)
    if end is not None:
        return end
    start = parse_iso(due_at)
    return start + GRACE if start is not None else None


def judge(due_at: str, due_end: str, attempts: list[datetime], now: datetime) -> str:
    """on_time | late | missed | waiting, for a promise and the calls made."""
    start, last = parse_iso(due_at), deadline(due_at, due_end)
    if start is None or last is None:
        return "waiting"
    tries = sorted(a for a in attempts if a >= start - EARLY)
    if tries:
        return "on_time" if tries[0] <= last else "late"
    return "missed" if now > last else "waiting"


def state(task, attempts: list[datetime], now: datetime | None = None) -> dict:
    now = now or now_utc()
    if task.status == "cancelled":
        return {"state": "canceled", "attempted": bool(attempts), "promise": ""}
    if task.status == "done":
        return {"state": "completed", "attempted": True, "promise": judge(task.due_at, task.due_end, attempts, now)}
    start, last = parse_iso(task.due_at), deadline(task.due_at, task.due_end)
    st = "upcoming" if start is None or now < start - EARLY else ("due" if last is None or now <= last else "overdue")
    return {"state": st, "attempted": bool(attempts), "promise": judge(task.due_at, task.due_end, attempts, now)}


def when_words(due_at: str, due_end: str, all_day: bool) -> str:
    s, e = parse_iso(due_at), parse_iso(due_end)
    if s is None:
        return ""
    s = s.astimezone(CENTRAL)
    day = s.strftime("%a %b %-d")
    if all_day:
        return f"{day}, any time"
    clock_ = lambda d: d.strftime("%-I:%M %p")  # noqa: E731
    return f"{day}, {clock_(s)}" + (f" to {clock_(e.astimezone(CENTRAL))}" if e else "")
