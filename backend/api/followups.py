"""
Follow-up Engine API — sequences + runs + master toggle.

Admin-only. Phase 2 surfaces just enough to (a) configure routing
numbers, (b) flip the master switch, (c) toggle individual sequences,
(d) edit/delete sequences + steps, and (e) start a manual test run.
The richer workflow editor lands in Phase 4.
"""
from __future__ import annotations
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel

from database import get_db, Lead, SystemConfig, FollowUpSequence, FollowUpStep, FollowUpRun, FollowUpEvent
from api.auth import require_admin, require_staff
from services.followup_engine import (
    CFG_MASTER_ON, CFG_MYCRMSIM_PROVIDER_ID, CFG_TEST_LEAD_ID,
    CFG_IMESSAGE_NUMBER, CFG_SMS_NUMBER,  # legacy, retained for back-compat
    start_run, get_mycrmsim_provider_id, is_master_on, tick as engine_tick,
)

router = APIRouter()
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# -----------------------------------------------------------------------
# Master config — toggles + numbers + test recipient
# -----------------------------------------------------------------------

@router.get("/followups/config")
def get_config(user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        return {
            "master_on": is_master_on(db),
            "mycrmsim_provider_id": get_mycrmsim_provider_id(db),
            # Legacy fields — surfaced so the UI can show them as deprecated
            # and let admin clear out stale values. Not used by the send path.
            "imessage_from_number": SystemConfig.get(db, CFG_IMESSAGE_NUMBER, ""),
            "sms_from_number": SystemConfig.get(db, CFG_SMS_NUMBER, ""),
            "test_lead_id": SystemConfig.get(db, CFG_TEST_LEAD_ID, ""),
        }
    finally:
        db.close()


class ConfigUpdate(BaseModel):
    master_on: Optional[bool] = None
    mycrmsim_provider_id: Optional[str] = None
    # Legacy — accepted but no longer routed through.
    imessage_from_number: Optional[str] = None
    sms_from_number: Optional[str] = None
    test_lead_id: Optional[str] = None


@router.put("/followups/config")
def update_config(body: ConfigUpdate, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        if body.master_on is not None:
            SystemConfig.set(db, CFG_MASTER_ON, "true" if body.master_on else "false")
        if body.mycrmsim_provider_id is not None:
            SystemConfig.set(db, CFG_MYCRMSIM_PROVIDER_ID, body.mycrmsim_provider_id.strip())
        if body.imessage_from_number is not None:
            SystemConfig.set(db, CFG_IMESSAGE_NUMBER, body.imessage_from_number.strip())
        if body.sms_from_number is not None:
            SystemConfig.set(db, CFG_SMS_NUMBER, body.sms_from_number.strip())
        if body.test_lead_id is not None:
            SystemConfig.set(db, CFG_TEST_LEAD_ID, body.test_lead_id.strip())
        return get_config(user={"role": "admin"})  # echo current state
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# -----------------------------------------------------------------------
# Sequences CRUD
# -----------------------------------------------------------------------

@router.get("/followups/sequences")
def list_sequences(family: Optional[str] = None, user: dict = Depends(require_admin)):
    """All sequences. ?family=A|B (sales sprint 2026-12-01) returns only that
    family's sequences, each with its steps (day_offset, kind, text,
    enabled, approved_at) for the approve screen."""
    del user
    db = get_db()
    try:
        q = db.query(FollowUpSequence)
        fam = (family or "").strip().upper()
        if fam:
            q = q.filter(FollowUpSequence.family == fam)
        seqs = q.order_by(FollowUpSequence.created_at.desc()).all()
        if not fam:
            return {"sequences": [s.to_dict() for s in seqs]}
        out = []
        for s in seqs:
            d = s.to_dict()
            steps = (db.query(FollowUpStep).filter(FollowUpStep.sequence_id == s.id)
                     .order_by(FollowUpStep.position).all())
            d["steps"] = [{**st.to_dict(), "text": st.message_template or ""} for st in steps]
            out.append(d)
        return {"sequences": out}
    finally:
        db.close()


@router.get("/followups/sequences/{seq_id}")
def get_sequence(seq_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        steps = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq_id).order_by(FollowUpStep.position).all()
        return {
            "sequence": seq.to_dict(),
            "steps": [s.to_dict() for s in steps],
        }
    finally:
        db.close()


class SequenceBody(BaseModel):
    name: str
    description: str = ""
    trigger_event: str = ""
    pause_on_events: str = "customer_replied"
    # Send window — defaults match Alan's GHL workflow rule (8 AM - 8 PM CT).
    send_window_start_hour: int = 8
    send_window_end_hour: int = 20
    timezone: str = "America/Chicago"


@router.post("/followups/sequences")
def create_sequence(body: SequenceBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=body.name.strip()[:200],
            description=body.description or "",
            trigger_event=(body.trigger_event or "").strip(),
            pause_on_events=(body.pause_on_events or "customer_replied").strip(),
            active=False,
            version=1,
            send_window_start_hour=int(body.send_window_start_hour) if body.send_window_start_hour is not None else 8,
            send_window_end_hour=int(body.send_window_end_hour) if body.send_window_end_hour is not None else 20,
            timezone=(body.timezone or "America/Chicago").strip(),
            created_at=_now(),
            updated_at=_now(),
            created_by=user.get("sub", ""),
        )
        db.add(seq)
        db.commit()
        return seq.to_dict()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.put("/followups/sequences/{seq_id}")
def update_sequence(seq_id: str, body: SequenceBody, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        seq.name = body.name.strip()[:200]
        seq.description = body.description or ""
        seq.trigger_event = (body.trigger_event or "").strip()
        seq.pause_on_events = (body.pause_on_events or "customer_replied").strip()
        if body.send_window_start_hour is not None:
            seq.send_window_start_hour = int(body.send_window_start_hour)
        if body.send_window_end_hour is not None:
            seq.send_window_end_hour = int(body.send_window_end_hour)
        if body.timezone:
            seq.timezone = body.timezone.strip()
        seq.version = (seq.version or 1) + 1
        seq.updated_at = _now()
        db.commit()
        return seq.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/sequences/{seq_id}/toggle")
def toggle_sequence(seq_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")

        will_be_active = not bool(seq.active)
        # When flipping a sequence ON, reject if any send_message step
        # carries a "see image above" marker (`^` at end of body) without
        # an attachment_url. Catches the P0 footgun where admin enables
        # the sequence before pasting the photo URL — the customer would
        # otherwise get a text saying "Btw this is a fence we just
        # finished up nearby ^" with no image attached.
        if will_be_active:
            steps = (
                db.query(FollowUpStep)
                .filter(FollowUpStep.sequence_id == seq_id)
                .order_by(FollowUpStep.position)
                .all()
            )
            missing: list[int] = []
            for s in steps:
                if (s.action_kind or "send_message") != "send_message":
                    continue
                body = (s.message_template or "").rstrip()
                if body.endswith("^") and not (s.attachment_url or "").strip():
                    missing.append(s.position or 0)
            if missing:
                positions = ", ".join(str(p) for p in missing)
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Cannot activate '{seq.name}' — step(s) {positions} "
                        f"end with '^' (image marker) but have no attachment_url. "
                        f"Paste the public image URL into each step's "
                        f"Attachment URL field, then try again."
                    ),
                )

        seq.active = will_be_active
        seq.updated_at = _now()
        db.commit()
        return {"id": seq.id, "active": bool(seq.active)}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.delete("/followups/sequences/{seq_id}")
def delete_sequence(seq_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        # Hard-delete steps. Runs/events stay for audit (orphaned, that's fine — they reference by id).
        db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq_id).delete()
        db.delete(seq)
        db.commit()
        return {"status": "deleted"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# -----------------------------------------------------------------------
# Steps CRUD
# -----------------------------------------------------------------------

class StepBody(BaseModel):
    position: int = 0
    delay_hours: float = 24
    channel: str = "sms"
    message_template: str = ""
    use_ai_personalization: bool = False
    # New fields supporting the GHL-style workflow editor.
    wait_kind: str = "hours"                 # "seconds" | "minutes" | "hours" | "calendar_day"
    window_start_hour: int | None = None
    window_start_minute: int = 0
    window_end_hour: int | None = None
    window_end_minute: int = 0
    action_kind: str = "send_message"        # "send_message" | "add_tag" | "move_column"
    tag_value: str = ""
    column_value: str = ""                    # GHL pipeline stage ID for move_column
    branch_field: str = ""
    variants: dict | None = None             # JSON: {branch_value: body, "_default": fallback}
    attachment_url: str = ""                  # Optional MMS / iMessage image URL


@router.post("/followups/sequences/{seq_id}/steps")
def add_step(seq_id: str, body: StepBody, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        step = FollowUpStep(
            id=str(uuid.uuid4()),
            sequence_id=seq_id,
            position=body.position,
            delay_hours=body.delay_hours,
            channel=body.channel,
            message_template=body.message_template,
            use_ai_personalization=body.use_ai_personalization,
            wait_kind=(body.wait_kind or "hours").strip(),
            window_start_hour=body.window_start_hour,
            window_start_minute=int(body.window_start_minute or 0),
            window_end_hour=body.window_end_hour,
            window_end_minute=int(body.window_end_minute or 0),
            action_kind=(body.action_kind or "send_message").strip(),
            tag_value=(body.tag_value or "").strip(),
            column_value=(body.column_value or "").strip(),
            branch_field=(body.branch_field or "").strip(),
            variants=json.dumps(body.variants) if body.variants else "{}",
            attachment_url=(body.attachment_url or "").strip(),
            created_at=_now(),
            updated_at=_now(),
        )
        db.add(step)
        seq.updated_at = _now()
        db.commit()
        return step.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.put("/followups/steps/{step_id}")
def update_step(step_id: str, body: StepBody, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        step = db.query(FollowUpStep).filter(FollowUpStep.id == step_id).first()
        if not step:
            raise HTTPException(status_code=404, detail="Step not found")
        step.position = body.position
        step.delay_hours = body.delay_hours
        step.channel = body.channel
        step.message_template = body.message_template
        step.use_ai_personalization = body.use_ai_personalization
        if body.wait_kind:
            step.wait_kind = body.wait_kind.strip()
        step.window_start_hour = body.window_start_hour
        step.window_start_minute = int(body.window_start_minute or 0)
        step.window_end_hour = body.window_end_hour
        step.window_end_minute = int(body.window_end_minute or 0)
        if body.action_kind:
            step.action_kind = body.action_kind.strip()
        step.tag_value = (body.tag_value or "").strip()
        step.column_value = (body.column_value or "").strip()
        step.branch_field = (body.branch_field or "").strip()
        if body.variants is not None:
            step.variants = json.dumps(body.variants)
        step.attachment_url = (body.attachment_url or "").strip()
        step.updated_at = _now()
        db.commit()
        return step.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.delete("/followups/steps/{step_id}")
def delete_step(step_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        step = db.query(FollowUpStep).filter(FollowUpStep.id == step_id).first()
        if not step:
            raise HTTPException(status_code=404, detail="Step not found")
        db.delete(step)
        db.commit()
        return {"status": "deleted"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# -----------------------------------------------------------------------
# Runs (per-lead + control)
# -----------------------------------------------------------------------

@router.get("/followups/runs/by-lead/{lead_id}")
def runs_by_lead(lead_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        runs = db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead_id).order_by(FollowUpRun.started_at.desc()).all()
        seq_names: dict[str, str] = {}
        out = []
        for r in runs:
            sname = seq_names.get(r.sequence_id)
            if sname is None:
                seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == r.sequence_id).first()
                sname = seq.name if seq else "(deleted)"
                seq_names[r.sequence_id] = sname
            d = r.to_dict()
            d["sequence_name"] = sname
            out.append(d)
        return {"runs": out}
    finally:
        db.close()


@router.get("/followups/runs/{run_id}/events")
def run_events(run_id: str, user: dict = Depends(require_admin)):
    del user
    db = get_db()
    try:
        events = db.query(FollowUpEvent).filter(FollowUpEvent.run_id == run_id).order_by(FollowUpEvent.created_at.asc()).all()
        return {"events": [e.to_dict() for e in events]}
    finally:
        db.close()


@router.post("/followups/runs/{run_id}/pause")
def pause_run(run_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.status not in ("active",):
            raise HTTPException(status_code=400, detail=f"Cannot pause a {run.status} run")
        run.status = "paused"
        run.paused_reason = "manual"
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()), run_id=run_id, event_type="paused",
            payload=json.dumps({"reason": "manual"}),
            actor=f"admin:{user.get('sub', '')}", created_at=_now(),
        ))
        db.commit()
        return run.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/runs/{run_id}/resume")
def resume_run(run_id: str, user: dict = Depends(require_admin)):
    """Flip a paused run back to active.

    Refuses to resume if the underlying lead is in a state where the
    engine would just immediately re-pause anyway — saves admin from
    accidentally re-firing texts at a declined/closed/opted-out customer
    by mis-clicking through the paused-run list. Hard guards mirrored
    here:
      - lead is do_not_contact (opt-out detected upstream)
      - lead is in a TERMINAL_STAGE_IDS stage (DECLINED, CLOSED, etc.)
      - lead has no ghl_contact_id (engine would pause again on first send)
    Admin can clear the underlying condition (move the lead to a
    non-terminal stage, clear do_not_contact) and try again."""
    from services.terminal_stage_guard import is_terminal_stage
    db = get_db()
    try:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.status != "paused":
            raise HTTPException(status_code=400, detail=f"Cannot resume a {run.status} run")

        lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
        if not lead:
            raise HTTPException(status_code=400, detail="Lead not found — cannot resume orphaned run")
        if lead.do_not_contact:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Lead is marked do_not_contact (opt-out). Clear that flag "
                    "from the lead detail page before resuming this run."
                ),
            )
        if not lead.ghl_contact_id:
            raise HTTPException(
                status_code=409,
                detail="Lead has no ghl_contact_id — engine cannot send. Fix the lead's GHL linkage first.",
            )
        if is_terminal_stage(lead.ghl_pipeline_stage_id or ""):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Lead is in a terminal pipeline stage "
                    f"({lead.ghl_pipeline_stage_id}). Move the lead to a non-terminal "
                    f"stage before resuming, otherwise U02 would immediately re-pause "
                    f"this run on the next stage-change check."
                ),
            )

        run.status = "active"
        run.paused_reason = ""
        if not run.next_due_at:
            run.next_due_at = _now()
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()), run_id=run_id, event_type="resumed",
            payload=json.dumps({}),
            actor=f"admin:{user.get('sub', '')}", created_at=_now(),
        ))
        db.commit()
        return run.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/runs/{run_id}/send-now")
def send_now(run_id: str, user: dict = Depends(require_admin)):
    """Bump next_due_at to now so the next tick fires this step immediately.
    Admin uses this to nudge a sequence forward without waiting for the
    scheduled delay."""
    db = get_db()
    try:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.status != "active":
            raise HTTPException(status_code=400, detail=f"Cannot send-now on a {run.status} run")
        run.next_due_at = _now()
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()), run_id=run_id, event_type="send_now_requested",
            payload=json.dumps({}),
            actor=f"admin:{user.get('sub', '')}", created_at=_now(),
        ))
        db.commit()
        return run.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/runs/{run_id}/skip-step")
def skip_step(run_id: str, user: dict = Depends(require_admin)):
    """Advance to the next step without sending the current one. Engine
    will schedule the new step's send respecting its wait_kind + window."""
    from datetime import datetime as _dt, timezone as _tz
    from services.followup_engine import _compute_next_due_at
    db = get_db()
    try:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        if run.status not in ("active", "paused"):
            raise HTTPException(status_code=400, detail=f"Cannot skip on a {run.status} run")
        prev_step = run.current_step or 0
        run.current_step = prev_step + 1
        # Schedule the new step using the same logic the engine uses when
        # it advances normally — respects wait_kind (seconds/minutes/hours/
        # calendar_day) AND the send window. Previously this used a flat
        # `timedelta(hours=delay_hours)`, which mis-scheduled calendar_day
        # steps (firing 2 hours from now instead of 2 days at window start)
        # and ignored per-step send windows entirely.
        next_step_row = (
            db.query(FollowUpStep)
            .filter(FollowUpStep.sequence_id == run.sequence_id, FollowUpStep.position == run.current_step)
            .first()
        )
        if next_step_row:
            seq = (
                db.query(FollowUpSequence)
                .filter(FollowUpSequence.id == run.sequence_id)
                .first()
            )
            run.next_due_at = _compute_next_due_at(
                _dt.now(_tz.utc), next_step_row, seq,
                ignore_window=bool(run.test_mode),
            )
        else:
            run.next_due_at = _now()
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()), run_id=run_id, event_type="step_skipped",
            payload=json.dumps({"from_step": prev_step, "to_step": run.current_step}),
            actor=f"admin:{user.get('sub', '')}", created_at=_now(),
        ))
        db.commit()
        return run.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/leads/{lead_id}/clear-dnc")
def clear_do_not_contact(lead_id: str, user: dict = Depends(require_admin)):
    """Clear the do_not_contact flag — used when admin reviews an
    AI-flagged opt-out and decides it was a false positive. Existing
    paused runs stay paused (admin resumes them separately if they want)."""
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if not lead.do_not_contact:
            return {"status": "noop", "do_not_contact": False}
        lead.do_not_contact = False
        lead.updated_at = _now()
        db.commit()
        return {"status": "cleared", "do_not_contact": False}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class StartSequenceBody(BaseModel):
    sequence_id: str


@router.post("/followups/leads/{lead_id}/start-sequence")
def start_sequence_on_lead(lead_id: str, body: StartSequenceBody, user: dict = Depends(require_admin)):
    """Start a sequence on a specific lead (admin-initiated). Distinct
    from test-run in that the target lead is explicit + not flagged as
    test_mode. Used from the Lead Detail intervention panel.

    Enforces the no-duplicates rule: if the lead has any prior non-test
    run on this sequence (active, paused, completed, stopped, or failed),
    refuse and direct admin to the restart-sequence endpoint instead.
    Otherwise an Olga-at-11-PM mis-click could re-send the full cadence
    to a customer who already received it."""
    from services.followup_engine import has_ever_been_enrolled
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if not lead.ghl_contact_id:
            raise HTTPException(status_code=400, detail="Lead has no ghl_contact_id — can't send via GHL")
        if lead.do_not_contact:
            raise HTTPException(status_code=400, detail="Lead is marked do_not_contact — clear that first")
        # Idempotency — block double-clicks. If a run on this (lead, sequence)
        # is already active or paused, return the existing run instead of
        # creating a duplicate.
        existing = (
            db.query(FollowUpRun)
            .filter(
                FollowUpRun.lead_id == lead_id,
                FollowUpRun.sequence_id == body.sequence_id,
                FollowUpRun.status.in_(["active", "paused"]),
            )
            .order_by(FollowUpRun.started_at.desc())
            .first()
        )
        if existing:
            return {
                "run_id": existing.id,
                "lead_id": lead_id,
                "status": existing.status,
                "note": (
                    f"A {existing.status} run already exists for this lead+sequence — "
                    f"returning the existing run id (no duplicate created)."
                ),
            }
        # Strict no-duplicates: refuse if any prior non-test run exists
        # (completed, stopped, failed). Admin who genuinely wants to
        # re-enroll the lead must use the explicit restart-sequence
        # endpoint — that path logs `sequence_restarted_by_admin` for
        # audit and makes intent unambiguous.
        if has_ever_been_enrolled(db, lead_id, body.sequence_id):
            raise HTTPException(
                status_code=409,
                detail=(
                    "This lead has already been through this sequence. "
                    "Use /followups/sequences/{seq_id}/restart/{lead_id} "
                    "if you intentionally want to re-send the cadence."
                ),
            )
        run_id = start_run(
            lead_id=lead_id,
            sequence_id=body.sequence_id,
            actor=f"manual:{user.get('sub', '')}",
            test_mode=False,
        )
        if not run_id:
            raise HTTPException(status_code=500, detail="Failed to start run")
        return {"run_id": run_id, "master_on": is_master_on(db)}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/runs/{run_id}/stop")
def stop_run(run_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == run_id).first()
        if not run:
            raise HTTPException(status_code=404, detail="Run not found")
        run.status = "stopped"
        run.completed_at = _now()
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()), run_id=run_id, event_type="stopped",
            payload=json.dumps({}),
            actor=f"admin:{user.get('sub', '')}", created_at=_now(),
        ))
        db.commit()
        return run.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# -----------------------------------------------------------------------
# Test run — admin one-click to start a sequence on the configured test lead
# -----------------------------------------------------------------------

class CompileInstructionBody(BaseModel):
    instruction: str


@router.post("/followups/sequences/{seq_id}/compile")
def compile_sequence_instruction(seq_id: str, body: CompileInstructionBody, user: dict = Depends(require_admin)):
    """Translate a natural-language instruction into a proposed sequence
    plan + diff. Does NOT mutate anything — admin reviews then calls
    apply-plan to persist. Used by the workflow editor."""
    del user
    from services.workflow_compiler import compile_instruction, compute_diff
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        steps = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq_id).order_by(FollowUpStep.position).all()
        # FULL snapshot — every field the compiler/Claude needs to preserve
        # data it's not being asked to change. Stripping fields here is what
        # caused the AI editor to wipe structured workflow data in the past.
        def _step_snapshot(s) -> dict:
            try:
                variants = json.loads(s.variants or "{}") if s.variants else {}
            except Exception:
                variants = {}
            return {
                "position": s.position or 0,
                "delay_hours": float(s.delay_hours or 0),
                "wait_kind": s.wait_kind or "hours",
                "window_start_hour": s.window_start_hour if s.window_start_hour is not None else None,
                "window_start_minute": int(s.window_start_minute or 0),
                "window_end_hour": s.window_end_hour if s.window_end_hour is not None else None,
                "window_end_minute": int(s.window_end_minute or 0),
                "channel": s.channel or "sms",
                "message_template": s.message_template or "",
                "use_ai_personalization": bool(s.use_ai_personalization),
                "action_kind": s.action_kind or "send_message",
                "tag_value": s.tag_value or "",
                "column_value": s.column_value or "",
                "branch_field": s.branch_field or "",
                "variants": variants,
                "attachment_url": s.attachment_url or "",
            }

        current = {
            "sequence_name": seq.name,
            "sequence_description": seq.description or "",
            "trigger_event": seq.trigger_event or "",
            "pause_on_events": seq.pause_on_events or "",
            "send_window_start_hour": int(seq.send_window_start_hour) if seq.send_window_start_hour is not None else 8,
            "send_window_end_hour": int(seq.send_window_end_hour) if seq.send_window_end_hour is not None else 20,
            "timezone": seq.timezone or "America/Chicago",
            "steps": [_step_snapshot(s) for s in steps],
        }
        proposed = compile_instruction(current, body.instruction)
        diff = compute_diff(current, proposed)
        return {"current": current, "proposed": proposed, "diff": diff}
    finally:
        db.close()


class ApplyPlanBody(BaseModel):
    plan: dict


@router.post("/followups/sequences/{seq_id}/apply-plan")
def apply_plan(seq_id: str, body: ApplyPlanBody, user: dict = Depends(require_admin)):
    """Persist a compiled plan. Replaces sequence-level fields + ALL
    steps (delete + re-create) inside a single transaction. The version
    counter bumps so the workflow editor can show 'v3 → v4' history."""
    del user
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        plan = body.plan or {}
        if "sequence_name" in plan and plan["sequence_name"]:
            seq.name = str(plan["sequence_name"])[:200]
        if "sequence_description" in plan:
            seq.description = str(plan.get("sequence_description") or "")
        if "trigger_event" in plan:
            seq.trigger_event = str(plan.get("trigger_event") or "").strip()
        if "pause_on_events" in plan:
            seq.pause_on_events = str(plan.get("pause_on_events") or "customer_replied").strip()
        if "send_window_start_hour" in plan and plan["send_window_start_hour"] is not None:
            seq.send_window_start_hour = int(plan["send_window_start_hour"])
        if "send_window_end_hour" in plan and plan["send_window_end_hour"] is not None:
            seq.send_window_end_hour = int(plan["send_window_end_hour"])
        if "timezone" in plan and plan["timezone"]:
            seq.timezone = str(plan["timezone"]).strip()
        # Replace steps. Drop existing, then re-create from plan. New
        # fields (wait_kind, window_*, action_kind, tag_value, branch_field,
        # variants) round-trip so the editor can save without losing data.
        db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq_id).delete()
        steps_in = plan.get("steps") or []
        for i, s in enumerate(steps_in):
            variants_in = s.get("variants")
            if isinstance(variants_in, dict):
                variants_str = json.dumps(variants_in)
            elif isinstance(variants_in, str) and variants_in.strip():
                variants_str = variants_in
            else:
                variants_str = "{}"
            db.add(FollowUpStep(
                id=str(uuid.uuid4()),
                sequence_id=seq_id,
                position=int(s.get("position", i)),
                delay_hours=float(s.get("delay_hours", 24)),
                channel=str(s.get("channel") or "sms"),
                message_template=str(s.get("message_template") or "")[:1200],
                use_ai_personalization=bool(s.get("use_ai_personalization", False)),
                wait_kind=str(s.get("wait_kind") or "hours"),
                window_start_hour=s.get("window_start_hour") if s.get("window_start_hour") is not None else None,
                window_start_minute=int(s.get("window_start_minute") or 0),
                window_end_hour=s.get("window_end_hour") if s.get("window_end_hour") is not None else None,
                window_end_minute=int(s.get("window_end_minute") or 0),
                action_kind=str(s.get("action_kind") or "send_message"),
                tag_value=str(s.get("tag_value") or ""),
                column_value=str(s.get("column_value") or ""),
                branch_field=str(s.get("branch_field") or ""),
                variants=variants_str,
                attachment_url=str(s.get("attachment_url") or "").strip(),
                created_at=_now(),
                updated_at=_now(),
            ))
        seq.version = (seq.version or 1) + 1
        seq.updated_at = _now()
        db.commit()
        return {"sequence": seq.to_dict(), "step_count": len(steps_in)}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class TestRunBody(BaseModel):
    sequence_id: str
    # Optional override; defaults to SystemConfig CFG_TEST_LEAD_ID, which
    # itself defaults to the first lead whose name contains "Fragne".
    lead_id: Optional[str] = None


@router.post("/followups/test-run")
def start_test_run(body: TestRunBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        # Resolve the test lead. Order of precedence:
        #   1. body.lead_id (explicit override)
        #   2. SystemConfig CFG_TEST_LEAD_ID
        #   3. Lead whose contact_name starts with "Fragne"
        lead_id = (body.lead_id or "").strip() or SystemConfig.get(db, CFG_TEST_LEAD_ID, "")
        if not lead_id:
            fragne = db.query(Lead).filter(Lead.contact_name.ilike("Fragne%")).first()
            if fragne:
                lead_id = fragne.id
                SystemConfig.set(db, CFG_TEST_LEAD_ID, lead_id)
        if not lead_id:
            raise HTTPException(
                status_code=400,
                detail="No test lead configured and no lead named 'Fragne …' found. Set test_lead_id in /followups/config first.",
            )

        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail=f"Test lead {lead_id} not found")
        if not lead.ghl_contact_id:
            raise HTTPException(
                status_code=400,
                detail=f"Test lead {lead.contact_name or lead_id} has no ghl_contact_id — can't send via GHL",
            )

        # Surface common misconfig states in the response — the toast on
        # the frontend reads these and warns admin loudly instead of
        # pretending everything's fine.
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == body.sequence_id).first()
        if not seq:
            raise HTTPException(404, "Sequence not found")
        seq_active = bool(seq.active)
        master_on = is_master_on(db)

        run_id = start_run(
            lead_id=lead_id,
            sequence_id=body.sequence_id,
            actor=f"manual:{user.get('sub', '')}",
            test_mode=True,
        )
        if not run_id:
            raise HTTPException(status_code=500, detail="Failed to start run")

        warnings: list[str] = []
        if not master_on:
            warnings.append("Engine master is OFF — flip Settings → Follow-up Engine → Master to ON to fire.")
        if not seq_active:
            warnings.append("This sequence is INACTIVE — the run will pause itself on the next tick until you enable the sequence.")

        # Force a tick immediately so admin sees the test fire in seconds
        # instead of waiting up to 5 minutes for the background loop. Only
        # done when master+sequence are both on (otherwise the tick has
        # nothing to do and we'd just confuse the response payload).
        tick_summary = None
        if master_on and seq_active:
            try:
                tick_summary = engine_tick()
            except Exception as e:
                logger.warning(f"Auto-tick after test-run failed (non-fatal): {e}")

        return {
            "run_id": run_id,
            "lead_id": lead_id,
            "lead_name": lead.contact_name,
            "next_due_at_immediate": True,
            "master_on": master_on,
            "sequence_active": seq_active,
            "warnings": warnings,
            "tick_summary": tick_summary,
            "hint": " ".join(warnings) if warnings else "All set — engine fired immediately, check your phone.",
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/sequences/{seq_id}/restart/{lead_id}")
def restart_sequence_for_lead(
    seq_id: str, lead_id: str, user: dict = Depends(require_admin),
):
    """Admin override — start a non-test run for a lead on a sequence
    EVEN IF the lead has previously been enrolled in (and completed) it.

    The no-duplicates rule blocks tag/stage triggers from auto-re-enrolling
    a lead who's already been through a sequence — this endpoint is the
    explicit exit hatch when admin needs to send the cadence again (e.g.,
    a returning lead who got an updated estimate and should go through P1
    follow-ups a second time).

    Logs a 'sequence_restarted_by_admin' event on the new run for audit
    so it's clear in the run history this wasn't an accidental duplicate."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, f"Lead {lead_id} not found")
        if not lead.ghl_contact_id:
            raise HTTPException(400, f"Lead {lead.contact_name or lead_id} has no ghl_contact_id — can't send via GHL")
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == seq_id).first()
        if not seq:
            raise HTTPException(404, "Sequence not found")

        # Count prior runs so the audit log captures intent clearly.
        prior_count = db.query(FollowUpRun).filter(
            FollowUpRun.lead_id == lead_id,
            FollowUpRun.sequence_id == seq_id,
        ).count()

        run_id = start_run(
            lead_id=lead_id,
            sequence_id=seq_id,
            actor=f"admin_restart:{user.get('sub', '')}",
            test_mode=False,
        )
        if not run_id:
            raise HTTPException(500, "Failed to start run")

        # Audit trail — make it obvious this was a deliberate re-send.
        db.add(FollowUpEvent(
            id=str(uuid.uuid4()),
            run_id=run_id,
            event_type="sequence_restarted_by_admin",
            payload=json.dumps({
                "prior_run_count": prior_count,
                "lead_name": lead.contact_name or "",
            }),
            actor=f"admin:{user.get('sub', '')}",
            created_at=_now(),
        ))
        db.commit()

        return {
            "run_id": run_id,
            "lead_id": lead_id,
            "sequence_id": seq_id,
            "prior_run_count": prior_count,
            "note": (
                f"Sequence restarted manually. This lead had {prior_count} "
                f"prior run(s) on this sequence. Engine will fire on next tick."
            ),
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"restart_sequence_for_lead failed for lead={lead_id} seq={seq_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/followups/tick")
def run_engine_tick(user: dict = Depends(require_admin)):
    """Force a single engine tick immediately instead of waiting up to 5
    minutes for the background loop. Returns the tick's processed/sent
    summary. Used after start_test_run when admin wants to verify
    end-to-end without watching the clock."""
    del user
    try:
        summary = engine_tick()
        return {"status": "ok", "summary": summary}
    except Exception as e:
        logger.error(f"Manual /followups/tick failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# -----------------------------------------------------------------------
# Both boards (Alan, 2026-10-24): before the follow-ups move off GHL, see
# everyone who has a card on BOTH boards in the Cypress GHL — A&T's ads
# board (FENCE STAINING NEW AUTOMATION FLOW) and Sterling's (STERLING) —
# and whether both cards sit in a column where GHL is texting them. One
# person, two cards, two sets of texts is the thing to never make worse.
# Read only: nothing here moves a card or sends anything.
# -----------------------------------------------------------------------

AT_ADS_PIPELINE_ID = "ZSoj3hqhKJcU2vzMa60H"     # FENCE STAINING NEW AUTOMATION FLOW (Sterling A workflows)
STERLING_PIPELINE_ID = "QSiqDNrxlwExuqcxi5IX"   # STERLING (Sterling B workflows)
# Columns where a GHL workflow is mid-sequence for whoever sits there
# (P01 intro, P03 address texts, P04a/b estimate texts, P06 nurture).
_TEXTING_COLUMNS = ("new lead", "address follow up", "estimate sent", "long term nurture")
_overlap_cache: dict = {"at": 0.0, "data": None}


def _is_texting_column(name: str) -> bool:
    n = (name or "").strip().lower()
    return any(n == c or n.startswith(c) for c in _TEXTING_COLUMNS) and "responded" not in n


def _phone_key(p: str) -> str:
    d = "".join(ch for ch in (p or "") if ch.isdigit())
    return d[-10:] if len(d) >= 10 else ""


@router.get("/followups/board-overlap")
def board_overlap(refresh: bool = False, user: dict = Depends(require_staff)):
    import time as _t
    from config import get_settings
    from services.ghl import get_opportunities, get_pipelines

    if not refresh and _overlap_cache["data"] and _t.time() - _overlap_cache["at"] < 600:
        return _overlap_cache["data"]

    loc = get_settings().ghl_location_id
    stage_names: dict[str, str] = {}
    for p in get_pipelines(loc):
        for s in p.get("stages", []) or []:
            stage_names[s.get("id", "")] = s.get("name", "")

    boards = {"at": AT_ADS_PIPELINE_ID, "sterling": STERLING_PIPELINE_ID}
    cards: dict[str, list[dict]] = {}
    summary: dict[str, dict] = {}
    for key, pid in boards.items():
        opps = get_opportunities(loc, pid)
        rows = []
        by_stage: dict[str, int] = {}
        for o in opps:
            c = o.get("contact") or {}
            stage = stage_names.get(o.get("pipelineStageId", ""), "")
            by_stage[stage] = by_stage.get(stage, 0) + 1
            rows.append({
                "opp_id": o.get("id", ""),
                "contact_id": o.get("contactId") or c.get("id", ""),
                "name": c.get("name") or o.get("name", ""),
                "phone": c.get("phone", ""),
                "stage": stage,
                "status": o.get("status", ""),
                "texting": _is_texting_column(stage) and o.get("status", "open") == "open",
                "updated": o.get("updatedAt") or o.get("lastStageChangeAt") or "",
            })
        cards[key] = rows
        summary[key] = {
            "total": len(rows),
            "texting": sum(1 for r in rows if r["texting"]),
            "by_stage": sorted(
                [{"stage": s, "count": n, "texting": _is_texting_column(s)} for s, n in by_stage.items()],
                key=lambda x: -x["count"],
            ),
        }

    # The same person = the same GHL contact, or the same phone on two contacts.
    def keys(r: dict) -> list[str]:
        ks = [f"c:{r['contact_id']}"] if r["contact_id"] else []
        pk = _phone_key(r["phone"])
        if pk:
            ks.append(f"p:{pk}")
        return ks

    sterling_by_key: dict[str, list[dict]] = {}
    for r in cards["sterling"]:
        for k in keys(r):
            sterling_by_key.setdefault(k, []).append(r)

    both = []
    seen: set[tuple[str, str]] = set()
    for a in cards["at"]:
        for k in keys(a):
            for s in sterling_by_key.get(k, []):
                pair = (a["opp_id"], s["opp_id"])
                if pair in seen:
                    continue
                seen.add(pair)
                both.append({
                    "name": a["name"] or s["name"],
                    "phone": a["phone"] or s["phone"],
                    "same_contact": bool(a["contact_id"]) and a["contact_id"] == s["contact_id"],
                    "at": a,
                    "sterling": s,
                    "risk": "both_texting" if a["texting"] and s["texting"]
                            else "one_texting" if a["texting"] or s["texting"] else "quiet",
                })
    order = {"both_texting": 0, "one_texting": 1, "quiet": 2}
    both.sort(key=lambda b: (order[b["risk"]], (b["name"] or "").lower()))

    data = {
        "generated_at": _now(),
        "boards": summary,
        "both": both,
        "counts": {
            "both": len(both),
            "both_texting": sum(1 for b in both if b["risk"] == "both_texting"),
            "one_texting": sum(1 for b in both if b["risk"] == "one_texting"),
            "two_contacts_one_phone": sum(1 for b in both if not b["same_contact"]),
        },
    }
    _overlap_cache.update(at=_t.time(), data=data)
    return data


# -----------------------------------------------------------------------
# Sales sprint 2026-12-01: Sequence A/B approval, shadow report, switches
# -----------------------------------------------------------------------

@router.post("/followups/steps/{step_id}/approve")
def approve_step(step_id: str, user: dict = Depends(require_admin)):
    """Alan approves a draft step: it may now send (subject to eligibility,
    shadow mode and the master switch)."""
    db = get_db()
    try:
        step = db.query(FollowUpStep).filter(FollowUpStep.id == step_id).first()
        if not step:
            raise HTTPException(status_code=404, detail="Step not found")
        if (step.kind or "").lower() == "mail":
            raise HTTPException(status_code=400, detail="Mail steps are off at launch and can't be approved yet.")
        step.approved_at = _now()
        step.approved_by = user.get("sub", "")
        step.enabled = True
        step.updated_at = _now()
        db.commit()
        return {"step": step.to_dict()}
    finally:
        db.close()


@router.post("/followups/steps/{step_id}/disable")
def disable_step(step_id: str, user: dict = Depends(require_admin)):
    """Turn a step off. Runs that reach it log blocked_unapproved and move on."""
    del user
    db = get_db()
    try:
        step = db.query(FollowUpStep).filter(FollowUpStep.id == step_id).first()
        if not step:
            raise HTTPException(status_code=404, detail="Step not found")
        step.enabled = False
        step.updated_at = _now()
        db.commit()
        return {"step": step.to_dict()}
    finally:
        db.close()


_REPORT_OUTCOMES = ("shadow", "skipped_missed", "blocked_unapproved", "sent", "failed", "task_created")


@router.get("/followups/shadow-report")
def shadow_report(days: int = 30, user: dict = Depends(require_admin)):
    """What the A/B engine did or would have done over the last N days:
    every step decision grouped per Central day, lead and step."""
    del user
    from datetime import timedelta
    from services.eligibility import CENTRAL
    days = max(1, min(int(days or 30), 400))
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    db = get_db()
    try:
        rows = (db.query(FollowUpEvent, FollowUpRun)
                .join(FollowUpRun, FollowUpRun.id == FollowUpEvent.run_id)
                .filter(FollowUpRun.family != "", FollowUpEvent.created_at >= since,
                        FollowUpEvent.outcome != "")
                .order_by(FollowUpEvent.created_at.asc())
                .all())
        lead_ids = {r.lead_id for _, r in rows}
        names = {}
        if lead_ids:
            for lid, nm in db.query(Lead.id, Lead.contact_name).filter(Lead.id.in_(lead_ids)).all():
                names[lid] = nm or ""
        totals: dict[str, int] = {}
        by_day: dict[str, dict[str, int]] = {}
        items = []
        for ev, run in rows:
            outcome = ev.outcome or ""
            if not (outcome in _REPORT_OUTCOMES or outcome.startswith("blocked_ineligible")):
                continue
            try:
                p = json.loads(ev.payload or "{}")
            except Exception:
                p = {}
            try:
                day = datetime.fromisoformat(ev.created_at.replace("Z", "+00:00")).astimezone(CENTRAL).date().isoformat()
            except Exception:
                day = (ev.created_at or "")[:10]
            totals[outcome] = totals.get(outcome, 0) + 1
            by_day.setdefault(day, {})
            by_day[day][outcome] = by_day[day].get(outcome, 0) + 1
            items.append({
                "day": day, "at": ev.created_at, "lead_id": run.lead_id,
                "lead_name": names.get(run.lead_id, ""), "run_id": run.id, "family": run.family,
                "classification": run.classification, "cohort": run.cohort or "", "mode": run.mode or "",
                "step_position": p.get("step_position"), "kind": p.get("kind", ""),
                "outcome": outcome, "reason": p.get("reason", ""),
                "subject": p.get("subject", ""), "body": p.get("body", "") or p.get("note", ""),
            })
        # Duplicate guard for the go/no-go review: two sends to one lead in one day.
        per_lead_day: dict[tuple, int] = {}
        for it in items:
            if it["outcome"] in ("shadow", "sent") and it["kind"] in ("sms", "email"):
                k = (it["lead_id"], it["day"])
                per_lead_day[k] = per_lead_day.get(k, 0) + 1
        doubles = [{"lead_id": k[0], "day": k[1], "count": v} for k, v in per_lead_day.items() if v > 1]
        return {"days": days, "totals": totals,
                "by_day": [{"day": d, **c} for d, c in sorted(by_day.items())],
                "items": items, "same_day_doubles": doubles}
    finally:
        db.close()


@router.get("/sales-flags")
def get_sales_flags(user: dict = Depends(require_admin)):
    del user
    from services import sales_flags
    db = get_db()
    try:
        return {"flags": sales_flags.all_flags(db)}
    finally:
        db.close()


class SalesFlagBody(BaseModel):
    key: str
    on: bool


@router.post("/sales-flags")
def set_sales_flag(body: SalesFlagBody, user: dict = Depends(require_admin)):
    """Flip one sales switch. Only the known keys (services/sales_flags.py)."""
    from services import sales_flags
    if body.key not in sales_flags._DEFAULTS:
        raise HTTPException(status_code=400, detail=f"Unknown switch {body.key!r}")
    db = get_db()
    try:
        SystemConfig.set(db, body.key, "true" if body.on else "false")
        logger.info(f"sales flag {body.key} -> {body.on} by {user.get('sub', '')}")
        return {"flags": sales_flags.all_flags(db)}
    finally:
        db.close()


@router.post("/followups/seed-sterling")
def seed_sterling(user: dict = Depends(require_admin)):
    """Create the draft Sequence A and B (idempotent; never touches existing ones)."""
    del user
    from services.sequence_seed import seed_sterling_sequences
    db = get_db()
    try:
        return {"seeded": seed_sterling_sequences(db)}
    finally:
        db.close()


# ── Sequence B blueprint (handoff 2026-12-05) ──────────────────────────────
# Read-only: the owner's approved post-estimate copy, rendered for three
# made-up customers with and without an offer, the planned timing and the
# blockers. Sends nothing, writes nothing.

_SAMPLE_LEADS = {
    "michael": {"label": "Michael (Cypress, $2,450, 4-year fence, full walkthrough, color explained)",
                "name": "MICHAEL smith", "city": "Cypress", "agent": "Amy", "walkthrough": True,
                "color_explained": "yes", "email_usable": True, "tiers": {"signature": 2450, "legacy": 3050}},
    "john": {"label": "John (Woodlands, $2,100, busy, no walkthrough)",
             "name": "John", "city": "The Woodlands", "agent": "Lilly", "walkthrough": False,
             "color_explained": "unknown", "email_usable": True, "tiers": {"signature": 2100, "legacy": 2600}},
    "james": {"label": "James (Katy, $1,850, missed call, no email, city unknown)",
              "name": "James", "city": "", "agent": "Alan", "walkthrough": False,
              "color_explained": "no", "email_usable": False, "tiers": {"signature": 1850, "legacy": 2300}},
}


def _engine_sequence_b_status(db, bp) -> dict:
    """Does the engine's saved Sequence B match this blueprint? Read-only."""
    from services.sequence_seed import SEQ_B_NAME
    out = {"saved": False, "steps": 0, "matches": False, "enabled": 0, "approved": 0,
           "versions": [], "note": ""}
    try:
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.name == SEQ_B_NAME).first()
        if seq is None:
            out["note"] = ("Not saved in the engine yet. When it is (Follow-ups, seed), its 27 steps are built "
                           "from this blueprint, all switched off.")
            return out
        steps = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq.id).all()
    except Exception as e:  # noqa: BLE001 - table missing locally
        out["note"] = f"Engine tables not readable here ({str(e)[:80]})"
        return out
    from services import followup_engine as fe
    refs = [fe._blueprint_ref(st) for st in steps]
    out.update(saved=True, steps=len(steps),
               enabled=sum(1 for st in steps if st.enabled),
               approved=sum(1 for st in steps if (st.approved_at or "").strip()),
               versions=sorted({f"{r.get('version')} / {r.get('fingerprint')}" for r in refs if r}))
    out["matches"] = (len(steps) == len(bp.SLOTS) and all(r and fe._blueprint_current(r) for r in refs))
    if not out["matches"]:
        out["note"] = ("The engine's saved Sequence B is not this blueprint (older copy). Its stale steps are "
                       "blocked, never sent; it has to be rebuilt from this version before anything goes out.")
    return out


@router.get("/followups/sequence-b-blueprint")
def sequence_b_blueprint(user: dict = Depends(require_staff)):
    from datetime import timedelta
    from services import sequence_b_blueprint as bp
    from services import promotions, contact_hours
    from database import SystemConfig as _SC

    db = get_db()
    try:
        cfg = {k: (_SC.get(db, k, "") or "").strip() for k in ("owner_portrait_url", "business_postal_address",
                                                                "sequence_b_video_url")}
        live_offer = None
        try:
            live_offer = promotions.active(db)
        except Exception:  # noqa: BLE001 - table may not exist yet locally
            live_offer = None
    finally:
        db.close()

    preview_offer = {"clauses": promotions.CHRISTMAS_2026["clauses"], "name": promotions.CHRISTMAS_2026["name"]}
    from services import owner_letter
    from services import sequence_b_live as live
    db2 = get_db()
    try:
        cfg["owner_portrait_url"] = owner_letter.portrait_url(db2)
        assets_ready = live.assets_ready(db2)       # the same check the engine makes at send time
        engine = _engine_sequence_b_status(db2, bp)
    finally:
        db2.close()

    art = bp.ASSETS["article_protect_investment"]      # last recorded link check; no live fetch here

    # #14: the planned inventory upgrade, checked against the real stain
    # shelf (read-only). Photos/committed gallons/profit rule aren't set yet,
    # so this shows exactly why it waits.
    from services import inventory_upgrade as iu
    from database import StainInventoryItem as _Stain
    stock: dict = {}
    db3 = get_db()
    try:
        for r in db3.query(_Stain).all():
            stock[r.id] = {"gallons": r.gallons, "finish_type": r.finish_type, "active": r.active,
                           "last_counted_at": r.last_counted_at or ""}
    except Exception:  # noqa: BLE001 - table may not exist locally
        stock = {}
    finally:
        db3.close()
    upgrade = {k: iu.check(iu.INVENTORY_UPGRADE_2026_12, estimate={"tiers": v["tiers"]}, sqft=900, stock=stock)
               for k, v in _SAMPLE_LEADS.items()}

    def facts(k: str) -> "bp.LeadFacts":
        s = _SAMPLE_LEADS[k]
        return bp.LeadFacts(name=s["name"], city=s["city"], agent=s["agent"], walkthrough=s["walkthrough"],
                            color_explained=s["color_explained"], email_usable=s["email_usable"],
                            assets_ready=assets_ready, video_url=cfg["sequence_b_video_url"],
                            article_url=live.article_url(),
                            upgrade_savings=upgrade[k].values.get("upgrade_savings", ""),
                            upgrade_blocked=upgrade[k].blocked[0] if upgrade[k].blocked else "")

    def touches(n: int, k: str, offer) -> list[dict]:
        return [{"variant": t.variant.key, "when": t.variant.when, "channel": t.send_kind,
                 "subject": t.variant.subject, "text": t.rendered.text, "blocked": t.blocked,
                 "dropped": t.rendered.dropped, "segments": t.rendered.segments,
                 "encoding": t.rendered.encoding, "approved": t.variant.approved}
                for t in bp.preview(n, facts(k), offer)]

    # Example timing: estimate sent Thursday Dec 3, 2026, 4:40 PM Houston, walkthrough ended 4:55 PM.
    anchor = datetime(2026, 12, 3, 22, 40, tzinfo=timezone.utc)
    walk_end = anchor + timedelta(minutes=15)
    timing = {r["number"]: r["due_local"] for r in bp.schedule(anchor, walkthrough_end=walk_end)}

    slots = []
    for s in bp.SLOTS:
        row = {"number": s.number, "day": s.day, "purpose": s.purpose, "kind": s.kind, "status": s.status,
               "notes": s.notes, "example_due": timing.get(s.number, ""),
               "reminder_min": int(s.reminder.total_seconds() // 60) if s.reminder else None,
               "grace_min": int(s.grace.total_seconds() // 60) if s.grace else None,
               "call_day": bool(s.call_day), "assignee": s.assignee,
               "variants": [{"key": v.key, "channel": v.channel, "when": v.when, "subject": v.subject,
                             "body": v.body, "asset": v.asset, "approved": v.approved} for v in s.variants]}
        if s.status != "placeholder":
            row["previews"] = {k: {"offer": touches(s.number, k, preview_offer),
                                   "no_offer": touches(s.number, k, None)} for k in _SAMPLE_LEADS}
        slots.append(row)

    blockers = []
    if not cfg["owner_portrait_url"]:
        blockers.append("#4: owner portrait not reachable over https here (it is served from the public site in production)")
    if not cfg["business_postal_address"]:
        blockers.append("#4: postal address for the email footer not set")
    if not cfg["sequence_b_video_url"]:
        blockers.append("#6: video page built at /difference (not live until pushed + checked on iPhone and Android); then set sequence_b_video_url. The step waits until then")
    for reason in upgrade["michael"].blocked:
        blockers.append(f"#14: {reason}")
    blockers.extend(bp.OPEN_ITEMS)

    return {
        "version": bp.BLUEPRINT_VERSION,
        "fingerprint": bp.fingerprint(),
        "engine": engine,
        "overview": [{"number": s.number, "day": s.day, "purpose": s.purpose, "channel": bp.channel_label(s),
                      "kind": s.kind, "status": s.status} for s in bp.SLOTS],
        "hours": "Weekdays 9 AM-7 PM, Sat-Sun 10 AM-5 PM; routine Sunday follow-ups from 12:05 PM (Houston)",
        "example_anchor": contact_hours.describe(anchor),
        "example_walkthrough_end": contact_hours.describe(walk_end),
        "samples": {k: v["label"] for k, v in _SAMPLE_LEADS.items()},
        "preview_offer": promotions.CHRISTMAS_2026["name"] + " (draft, terms to confirm)",
        "live_offer": (live_offer or {}).get("name", ""),
        "pre_sequence": [{"key": v.key, "channel": v.channel, "when": v.when, "body": v.body,
                          "approved": v.approved} for v in bp.PRE_SEQUENCE],
        "slots": slots,
        "blockers": blockers,
        "assets": bp.ASSETS,
        "owner_portrait_url": cfg["owner_portrait_url"],
        "problems": bp.validate(),
    }
