"""Closers, claims and sales tasks (sprint 2026-12-01, WS-BE1).
See services/sales_tasks.py.

    GET  /api/closers                       the closers with their availability
    POST /api/closers/me/availability       {availability: available|on_call|off}
    POST /api/leads/{id}/claim              first closer to tap gets the lead
    GET  /api/sales-tasks/mine              my pending sales tasks, by due time
    POST /api/sales-tasks/{id}/outcome      {outcome, note, defer_until?, reason?}
    POST /api/leads/{id}/ready-to-close     {reason} -> one closer_handback
                                            reason: wants_to_book | price_or_discount |
                                            choosing_package | financing | color_or_hoa_decided

Closers and the follow-up specialist only see and act on their own tasks
(closers also see closer work offered to both); admins see everything.
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.auth import require_staff
from database import Lead, TaskFollowUp, User, get_db
from services import sales_tasks as st

logger = logging.getLogger(__name__)
router = APIRouter()

OUTCOMES = ("no_answer", "talked_not_now", "ready_to_close", "deferred", "stop", "done")


def _me(db, user: dict) -> User | None:
    return db.query(User).filter(User.username == (user.get("sub") or "")).first()


def _is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


# Ready-to-close reasons (audit §6.5). The key is stored with its words.
REASONS = {
    "wants_to_book": "wants to book",
    "price_or_discount": "price or discount question",
    "choosing_package": "choosing a package",
    "financing": "financing",
    "color_or_hoa_decided": "color or HOA decided",
}


def _reason_text(reason: str | None, note: str = "") -> str:
    key = (reason or "").strip()
    words = REASONS.get(key, key)
    return " - ".join(x for x in (words, (note or "").strip()) if x) or "ready to close"


def _closer_row(db, u: User) -> dict:
    from services.on_call import closer_name
    return {"username": u.username, "name": closer_name(u.username, u.display_name),
            "availability": u.availability or "off", "availability_at": u.availability_at or "",
            "open_tasks": st._open_load(db, u.username)}


def _require_routing(db) -> None:
    """Closer screens stay hidden ("not live") until closer_routing_on is on."""
    from services.sales_flags import CLOSER_ROUTING, is_on
    if not is_on(db, CLOSER_ROUTING):
        raise HTTPException(404, "Closer routing is not on yet")


@router.get("/closers")
def list_closers(user: dict = Depends(require_staff)):
    db = get_db()
    try:
        _require_routing(db)
        return {"closers": [_closer_row(db, u) for u in st.closers(db)],
                "followup_specialist": st.followup_specialist(db)}
    finally:
        db.close()


class AvailabilityIn(BaseModel):
    availability: str


@router.post("/closers/me/availability")
def set_my_availability(body: AvailabilityIn, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        me = _me(db, user)
        if me is None or not me.closer:
            raise HTTPException(403, "Only a closer has an availability")
        try:
            st.set_availability(db, me.username, (body.availability or "").strip().lower())
        except ValueError as e:
            raise HTTPException(400, str(e))
        db.commit()
        db.refresh(me)
        return _closer_row(db, me)
    finally:
        db.close()


@router.post("/leads/{lead_id}/claim")
def claim_lead(lead_id: str, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        me = _me(db, user)
        if me is None or not (me.closer or _is_admin(user)) or me.followup_specialist:
            raise HTTPException(403, "Only a closer can claim a lead")
        if not db.query(Lead.id).filter(Lead.id == lead_id).first():
            raise HTTPException(404, "Lead not found")
        won = st.claim(db, lead_id, me.username)
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        from services.on_call import closer_name
        owner = db.query(User).filter(User.username == (lead.claimed_by or "")).first()
        return {"ok": won, "claimed_by": lead.claimed_by or "", "claimed_at": lead.claimed_at or "",
                "claimed_by_name": closer_name(owner.username, owner.display_name) if owner else ""}
    finally:
        db.close()


def _step_info(db, task: TaskFollowUp) -> dict:
    """The sequence step a follow-up touch belongs to, with its script."""
    if not task.run_id:
        return {}
    try:
        from database import FollowUpRun, FollowUpStep
        run = db.query(FollowUpRun).filter(FollowUpRun.id == task.run_id).first()
        if run is None:
            return {}
        pos = task.step_index if task.step_index is not None else (run.current_step or 0)
        step = (db.query(FollowUpStep)
                .filter(FollowUpStep.sequence_id == run.sequence_id, FollowUpStep.position == pos).first())
        from database import FollowUpSequence
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == run.sequence_id).first()
        return {"family": run.family or "", "sequence_name": (seq.name or "") if seq else "",
                "step_index": pos, "day_offset": step.day_offset if step else None,
                "step_kind": (step.kind or step.channel or "") if step else "",
                "script": (step.message_template or "") if step else ""}
    except Exception as e:  # noqa: BLE001
        logger.warning("sales tasks: step lookup failed for %s: %s", task.id, e)
        return {}


def _last_interaction(db, lead_id: str) -> tuple[str, str]:
    """The newest message or call on the lead, in a few words."""
    try:
        from database import Message
        m = (db.query(Message).filter(Message.lead_id == lead_id)
             .order_by(Message.created_at.desc()).first())
        if m is None:
            return "", ""
        kind = "call" if "CALL" in (m.message_type or "").upper() else "text"
        who = "we" if (m.direction or "") == "outbound" else "they"
        body = " ".join((m.body or "").split())[:120]
        return (f"{who} ({kind})" + (f": {body}" if body else "")), (m.created_at or "")
    except Exception as e:  # noqa: BLE001
        logger.warning("sales tasks: last interaction failed for %s: %s", lead_id, e)
        return "", ""


def _visible(task: TaskFollowUp, me: str, user: dict, closer: bool) -> bool:
    if _is_admin(user):
        return True
    if task.assigned_to == me:
        return True
    # Closer work offered to both closers.
    return closer and not task.assigned_to and task.kind in st.CLOSER_KINDS


@router.get("/sales-tasks/mine")
def my_tasks(user: dict = Depends(require_staff)):
    db = get_db()
    try:
        me = _me(db, user)
        name = me.username if me else (user.get("sub") or "")
        closer = bool(me and me.closer and not me.followup_specialist)
        q = db.query(TaskFollowUp).filter(TaskFollowUp.status == "pending", TaskFollowUp.kind.in_(st.KINDS))
        if not _is_admin(user):
            q = q.filter((TaskFollowUp.assigned_to == name) |
                         ((TaskFollowUp.assigned_to == "") & TaskFollowUp.kind.in_(st.CLOSER_KINDS)))
        tasks = [t for t in q.order_by(TaskFollowUp.due_at).all() if _visible(t, name, user, closer)]
        leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_({t.lead_id for t in tasks})).all()} if tasks else {}
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        out = []
        for t in tasks:
            lead = leads.get(t.lead_id)
            step = _step_info(db, t)
            last = _last_interaction(db, t.lead_id)
            row = t.to_dict()
            row.update({
                "contact_name": (lead.contact_name or "") if lead else "",
                "address": (lead.address or "") if lead else "",
                "phone": (lead.contact_phone or "") if lead else "",
                "claimed_by": (lead.claimed_by or "") if lead else "",
                "sales_stage": (lead.sales_stage or "") if lead else "",
                "family": step.get("family", ""),
                "sequence_name": step.get("sequence_name", ""),
                "day_offset": step.get("day_offset"),
                "script": step.get("script", ""),
                "step": step,
                "last_interaction": last[0],
                "last_interaction_at": last[1],
                "overdue": bool(t.due_at and t.due_at < now),
            })
            out.append(row)
        return {"tasks": out}
    finally:
        db.close()


class OutcomeIn(BaseModel):
    outcome: str
    note: str = ""
    defer_until: str | None = None
    reason: str | None = None       # ready_to_close: a REASONS key


@router.post("/sales-tasks/{task_id}/outcome")
def task_outcome(task_id: str, body: OutcomeIn, user: dict = Depends(require_staff)):
    outcome = (body.outcome or "").strip().lower()
    if outcome not in OUTCOMES:
        raise HTTPException(400, f"outcome must be one of {list(OUTCOMES)}")
    db = get_db()
    try:
        task = db.query(TaskFollowUp).filter(TaskFollowUp.id == task_id).first()
        if task is None or task.kind not in st.KINDS:
            raise HTTPException(404, "Task not found")
        me = _me(db, user)
        name = me.username if me else (user.get("sub") or "")
        closer = bool(me and me.closer and not me.followup_specialist)
        if not _visible(task, name, user, closer):
            raise HTTPException(403, "Not your task")
        if task.status != "pending":
            raise HTTPException(409, "This task is already finished")
        lead = db.query(Lead).filter(Lead.id == task.lead_id).first()
        if lead is None:
            raise HTTPException(404, "Lead not found")
        note = (body.note or "").strip()
        result: dict = {}

        if outcome in ("no_answer", "talked_not_now") and task.kind == "new_lead":
            from services import on_call as oc
            oc.record_call(db, lead, oc._iso(oc.now_utc()), name)
        restrict_until = ""
        if outcome == "deferred":
            # "Customer asked to wait" = an EXPLICIT no-contact request.
            # Phase 2B (brief v2 §9): recorded as a send-level restriction
            # (touches inside it are skipped and logged, the campaign calendar
            # never moves, no catch-up burst) plus the agreed human reconnect
            # as the first touch after it. The run is no longer paused or
            # deferred. An ordinary callback never comes through here.
            restrict_until = (body.defer_until or "").strip()
            if not restrict_until:
                raise HTTPException(400, "defer_until is required to defer")
            note = f"{note} (no contact until {restrict_until})".strip()
        if outcome == "stop":
            lead.do_not_contact = True
            try:
                from services import followup_engine as fe
                if hasattr(fe, "stop_runs"):
                    fe.stop_runs(db, lead, "opted_out")
            except Exception as e:  # noqa: BLE001
                logger.warning("sales tasks: stop_runs failed for %s: %s", lead.id, e)

        if task.kind == "estimate_correction" and outcome == "done":
            # Phase 2D: a correction is done only once a new estimate
            # version is on record (services/estimate_quality).
            from services import estimate_quality as eq
            try:
                v = eq.resolve_correction(db, task, actor=name, note=note, commit=False)
            except eq.CorrectionError as e:
                raise HTTPException(409, str(e)) from e
            db.commit()
            db.refresh(task)
            return {"task": task.to_dict(), "version_id": v.id}
        if note:
            task.note = f"{task.note or ''}\n{note}".strip()
        if not task.assigned_to:
            task.assigned_to = name
        st.finish_task(db, task, outcome)
        db.flush()
        if restrict_until:
            try:
                from services import contact_restrictions as cr
                r = cr.record_no_contact_until(db, lead, restrict_until, actor=name,
                                               reason=note or "customer asked to wait",
                                               source="task_outcome:deferred", commit=False)
                result["restriction_id"] = r.id
                result["reconnect_task_id"] = r.reconnect_task_id
            except ValueError as e:
                raise HTTPException(400, f"defer_until is not a date: {e}") from e
            result["engine_deferred"] = False
        if outcome == "ready_to_close":
            ho = st.route_to_closer(db, lead, reason=_reason_text(body.reason, (body.note or "")))
            result["handback"] = ho.to_dict()
        db.commit()
        db.refresh(task)
        return {"task": task.to_dict(), **result}
    finally:
        db.close()


class ReadyIn(BaseModel):
    reason: str = ""


@router.post("/leads/{lead_id}/ready-to-close")
def ready_to_close(lead_id: str, body: ReadyIn, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        _require_routing(db)
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None:
            raise HTTPException(404, "Lead not found")
        existed = st.pending_task(db, lead_id, "closer_handback") is not None
        task = st.route_to_closer(db, lead, reason=_reason_text(body.reason))
        db.commit()
        db.refresh(task)
        return {"task": task.to_dict(), "already_open": existed}
    finally:
        db.close()
