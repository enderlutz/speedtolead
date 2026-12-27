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

# agreed_reconnect: the human call at the end of an explicit no-contact period.
# Its own kind so it never merges into an unrelated pending promised_callback
# (one pending task per (lead, kind)).
# estimate_correction (Phase 2D): staff marked "customer says the scope or
# measurement is wrong"; finishing it needs a new estimate version
# (services/estimate_quality.resolve_correction).
KINDS = ("new_lead", "closer_handback", "promised_callback", "followup_touch", "agreed_reconnect",
         "estimate_correction")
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
    # Phase 2D two-day rule (off unless call_consolidation_on): the call
    # task that survives a merge is returned.
    return consolidate_calls(db, task)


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

def on_sales_team(db, username: str) -> bool:
    from database import User
    u = db.query(User).filter(User.username == username).first()
    return u is not None and not u.disabled and u.role in ("admin", "va")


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


# ── Two-day call consolidation (Phase 2D, OFF pending owner approval) ──────
#
# With sales_flags `call_consolidation_on`, a human call task and an
# automated touch (or two call tasks) for the same lead whose due times fall
# within `call_consolidation_days` (default 2) become ONE task: the human
# one is kept (agreed reconnect > promised callback > ready-to-close >
# sequence call), else the earlier one; the merged one is cancelled with
# outcome "merged_into:<id>" and noted on the kept task. An agreed reconnect
# is never merged away (automated outreach waits on it). The follow-up
# engine also skips an automated text/email that falls inside the window of
# a pending human call task (services/followup_engine, same switch).

CALL_TASK_KINDS = ("agreed_reconnect", "promised_callback", "closer_handback", "followup_touch")
HUMAN_CALL_KINDS = ("agreed_reconnect", "promised_callback", "closer_handback")
_KEEP_RANK = {"agreed_reconnect": 0, "promised_callback": 1, "closer_handback": 2, "followup_touch": 3}


def _parse_due(s: str):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def consolidation_on(db) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, sales_flags.CALL_CONSOLIDATION)


def consolidation_window(db):
    from datetime import timedelta
    from services import sales_flags
    days = sales_flags.number(db, sales_flags.CALL_CONSOLIDATION_DAYS, sales_flags.CALL_CONSOLIDATION_DAYS_DEFAULT)
    return timedelta(days=days)


def _keep_order(t):
    return (_KEEP_RANK.get(t.kind, 9), t.due_at or "", t.created_at or "")


def _merge(db, keep, drop) -> None:
    due = (drop.due_at or "")[:16].replace("T", " ")
    what = f"[Merged {drop.kind.replace('_', ' ')} due {due}]"
    extra = (drop.note or "").strip()[:300]
    keep.note = f"{keep.note or ''}\n{what} {extra}".strip()
    drop.status = "cancelled"
    drop.outcome = f"merged_into:{keep.id}"
    drop.completed_at = _now_iso()
    from services.sales_stage import audit
    audit(db, keep.lead_id, actor="system", event="task_merged", from_value=drop.id, to_value=keep.id,
          reason=f"{drop.kind} -> {keep.kind} (two-day rule)")


def consolidate_calls(db, task):
    """Merge `task` with any other pending call task for its lead inside the
    window. Returns the task that is kept. No-op unless the switch is on."""
    if task is None or task.kind not in CALL_TASK_KINDS or task.status != "pending":
        return task
    try:
        if not consolidation_on(db):
            return task
    except Exception:  # noqa: BLE001 - an unreadable switch means off
        return task
    from database import TaskFollowUp
    window = consolidation_window(db)
    keep = task
    others = (db.query(TaskFollowUp)
              .filter(TaskFollowUp.lead_id == task.lead_id, TaskFollowUp.status == "pending",
                      TaskFollowUp.kind.in_(CALL_TASK_KINDS), TaskFollowUp.id != task.id)
              .all())
    for other in sorted(others, key=lambda t: t.due_at or ""):
        a, b = _parse_due(keep.due_at), _parse_due(other.due_at)
        if a is None or b is None or abs(a - b) > window:
            continue
        winner, loser = sorted((keep, other), key=_keep_order)
        _merge(db, winner, loser)
        keep = winner
    db.flush()
    return keep


def human_call_task_near(db, lead_id: str, when) -> object | None:
    """The pending human call task within the window of `when` (a datetime),
    when the two-day rule is on. None otherwise."""
    try:
        if not consolidation_on(db):
            return None
    except Exception:  # noqa: BLE001
        return None
    from database import TaskFollowUp
    window = consolidation_window(db)
    for t in (db.query(TaskFollowUp)
              .filter(TaskFollowUp.lead_id == lead_id, TaskFollowUp.status == "pending",
                      TaskFollowUp.kind.in_(HUMAN_CALL_KINDS)).all()):
        d = _parse_due(t.due_at)
        if d is not None and abs(d - when) <= window:
            return t
    return None


def note_merged_touch(db, task, *, kind: str, due_iso: str, body: str = "") -> None:
    """Record on the kept call task that an automated touch was folded in."""
    due = (due_iso or "")[:16].replace("T", " ")
    task.note = f"{task.note or ''}\n[Merged automated {kind} due {due}] {(body or '').strip()[:300]}".strip()
