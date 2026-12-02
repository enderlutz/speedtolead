"""Sales tasks and closer routing (sprint 2026-12-01, WS-BE1).

Two equal closers (Alan and Amy) and one follow-up specialist (Gioconda).
Every piece of sales work for a lead is one row in task_follow_ups with a
`kind`:

  new_lead           a fresh lead waiting for its first call (closer)
  closer_handback    "ready to close", handed back by the follow-up side
  promised_callback  a call-back a closer promised on a call
  followup_touch     a scheduled human touch in Sequence A/B (follow-up)

At most ONE pending row per (lead, kind): the partial unique index
uq_task_follow_ups_pending_kind enforces it, create_task() returns the row
that is already there instead of making a second one.

Routing (audit §6.3):
  1. the deal owner if they are Available (closer_handback)
  2. else the Available closer with the fewest open new_lead +
     closer_handback tasks (tie: whoever was handed one longest ago)
  3. else nobody: assigned_to = '' and BOTH closers hear about it; the first
     to Claim gets it.
Never routed to the follow-up specialist.

Everything here is only reached when sales_flags `closer_routing_on` is on,
except the plain helpers (create_task, claim), which are safe on their own.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

KINDS = ("new_lead", "closer_handback", "promised_callback", "followup_touch")
CLOSER_KINDS = ("new_lead", "closer_handback")
AVAILABILITY = ("available", "on_call", "off")
FOLLOWUP_FALLBACK = "Geoconda"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Tasks ────────────────────────────────────────────────────────────────

def pending_task(db, lead_id: str, kind: str):
    from database import TaskFollowUp
    return (db.query(TaskFollowUp)
            .filter(TaskFollowUp.lead_id == lead_id, TaskFollowUp.kind == kind,
                    TaskFollowUp.status == "pending")
            .first())


def create_task(db, lead_id: str, kind: str, *, assigned_to: str = "", due_at: str = "",
                run_id: str = "", step_index=None, note: str = "", created_by: str = "system"):
    """One pending task per (lead, kind). Returns the new task, or the pending
    one that already exists. Flushes inside a savepoint; the caller commits."""
    from database import TaskFollowUp
    if kind not in KINDS:
        raise ValueError(f"unknown task kind {kind!r}")
    existing = pending_task(db, lead_id, kind)
    if existing is not None:
        return existing
    now = _now_iso()
    task = TaskFollowUp(
        id=str(uuid.uuid4()), lead_id=lead_id, due_at=due_at or now, all_day=False,
        action_type="call", note=note or "", status="pending", created_at=now,
        created_by=created_by, kind=kind, assigned_to=assigned_to or "", run_id=run_id or "",
        step_index=step_index, outcome="",
    )
    try:
        with db.begin_nested():
            db.add(task)
            db.flush()
    except IntegrityError:
        # Someone else made it between our check and our insert.
        existing = pending_task(db, lead_id, kind)
        if existing is not None:
            return existing
        raise
    return task


def finish_task(db, task, outcome: str = "done", status: str = "done") -> None:
    """Close a task. The caller commits."""
    task.status = status
    task.outcome = outcome
    task.completed_at = _now_iso()


def finish_pending(db, lead_id: str, kind: str, outcome: str = "done") -> bool:
    t = pending_task(db, lead_id, kind)
    if t is None:
        return False
    finish_task(db, t, outcome)
    return True


# ── People ───────────────────────────────────────────────────────────────

def closers(db) -> list:
    """Every enabled closer, whatever their availability. A follow-up
    specialist is never a closer, even if both boxes got ticked."""
    from database import User
    return [u for u in db.query(User).filter(User.closer.is_(True)).all()
            if not u.disabled and not u.followup_specialist]


def available_closers(db) -> list:
    return [u for u in closers(db) if (u.availability or "off") == "available"]


def availability_in_use(db) -> bool:
    """True once any closer has ever set an availability. Until then routing
    falls back to the on-call shift schedule."""
    return any((u.availability_at or "") for u in closers(db))


def followup_specialist(db) -> str:
    from database import User
    u = (db.query(User).filter(User.followup_specialist.is_(True))
         .order_by(User.username).all())
    u = [x for x in u if not x.disabled]
    return u[0].username if u else FOLLOWUP_FALLBACK


def set_availability(db, username: str, availability: str) -> None:
    """The caller commits."""
    from database import User
    if availability not in AVAILABILITY:
        raise ValueError(f"availability must be one of {AVAILABILITY}")
    u = db.query(User).filter(User.username == username).first()
    if u is None:
        raise ValueError("No such user")
    u.availability = availability
    u.availability_at = _now_iso()


def _open_load(db, username: str) -> int:
    from database import TaskFollowUp
    return (db.query(TaskFollowUp.id)
            .filter(TaskFollowUp.assigned_to == username, TaskFollowUp.status == "pending",
                    TaskFollowUp.kind.in_(CLOSER_KINDS))
            .count())


def _last_given(db, username: str) -> str:
    from sqlalchemy import func
    from database import TaskFollowUp
    got = (db.query(func.max(TaskFollowUp.created_at))
           .filter(TaskFollowUp.assigned_to == username, TaskFollowUp.kind.in_(CLOSER_KINDS))
           .scalar())
    return got or ""


def pick_closer(db, prefer: str = ""):
    """The closer who should get the next piece of closer work, or None when
    nobody is Available (offer to both)."""
    avail = available_closers(db)
    if not avail:
        return None
    if prefer:
        for u in avail:
            if u.username == prefer:
                return u
    return sorted(avail, key=lambda u: (_open_load(db, u.username), _last_given(db, u.username),
                                        u.username.lower()))[0]


# ── Claim ────────────────────────────────────────────────────────────────

def claim(db, lead_id: str, username: str) -> bool:
    """Atomic claim: only the first closer to tap wins. Works on SQLite and
    Postgres (a single conditional UPDATE). Commits."""
    now = _now_iso()
    res = db.execute(
        text("UPDATE leads SET claimed_by = :me, claimed_at = :now, oncall_to = :me "
             "WHERE id = :id AND COALESCE(claimed_by, '') = ''"),
        {"me": username, "now": now, "id": lead_id},
    )
    won = res.rowcount == 1
    if won:
        from database import TaskFollowUp
        # The new-lead / hand-back task follows the claim.
        for t in (db.query(TaskFollowUp)
                  .filter(TaskFollowUp.lead_id == lead_id, TaskFollowUp.status == "pending",
                          TaskFollowUp.kind.in_(CLOSER_KINDS)).all()):
            t.assigned_to = username
    db.commit()
    db.expire_all()
    return won


# ── Hand-back ────────────────────────────────────────────────────────────

def route_to_closer(db, lead, *, reason: str, prefer: str = ""):
    """One pending closer_handback for the lead, routed by the §6.3 rules,
    preferring `prefer` or the deal owner when they are Available. Calling it
    again while one is pending returns that one and alerts nobody. The caller
    commits."""
    existing = pending_task(db, lead.id, "closer_handback")
    if existing is not None:
        return existing
    who = pick_closer(db, prefer=prefer or (lead.deal_owner or ""))
    task = create_task(db, lead.id, "closer_handback", assigned_to=who.username if who else "",
                       note=f"Ready to close: {reason}".strip())
    try:
        from config import get_settings
        from services import on_call as oc
        link = f"{get_settings().frontend_url}/leads/{lead.id}"
        name = lead.contact_name or "A customer"
        if who is not None:
            oc.alert_closers(db, f"🔥 READY TO CLOSE: {name}. {reason}. Call now.\n{link}",
                             only=(who.username,))
            others = [u.username for u in closers(db) if u.username != who.username]
            if others:
                oc.alert_closers(db, f"Ready to close: {name}. It's "
                                     f"{oc.closer_name(who.username, who.display_name)}'s.\n{link}", only=tuple(others))
        else:
            oc.alert_closers(db, f"🔥 READY TO CLOSE: {name}. {reason}. "
                                 f"First to tap Claim gets it.\n{link}")
    except Exception as e:  # noqa: BLE001 - an alert never blocks the hand-back
        logger.warning("sales tasks: hand-back alert failed for %s: %s", lead.id, e)
    return task
