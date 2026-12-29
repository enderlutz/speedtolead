"""
Follow-up Engine — the tick loop that runs cadences.

Lifecycle:
  1. tick() called every 5 min from main.py lifespan.
  2. Master toggle check (SystemConfig "followup_master_on"). If false, exit fast.
  3. Find active runs whose next_due_at <= now.
  4. For each: load lead + sequence + current step, send via routed
     channel (iMessage first if delivery_method=unknown, else whatever
     worked last). On success, advance to next step or complete.
  5. On send failure with method=imessage, fall back to SMS immediately
     (no waiting for next tick). Flip lead.delivery_method='sms'.
  6. Log every action to FollowUpEvent + publish a thought on the Operator
     AI feed.

Hard guards (engine refuses to send):
  - lead.do_not_contact = true
  - sequence.active = false
  - run.status != "active"
  - master toggle off

GHL delivery-status webhooks come in via `on_delivery_status` (called
from api/webhooks.py) to handle the async iMessage failure case where
GHL accepts the message at send-time but it bounces later.
"""
from __future__ import annotations
import json
import logging
import re
import uuid
from datetime import datetime, timezone, timedelta, time as _time
from typing import Optional

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover — Python <3.9 fallback
    ZoneInfo = None  # type: ignore

from sqlalchemy import or_

from database import get_db, Lead, SystemConfig, FollowUpSequence, FollowUpStep, FollowUpRun, FollowUpEvent, Estimate
from services.ghl import send_via_provider, send_sms, add_contact_tag, update_opportunity_stage
from services.notifications import OLGA_NEW_LEADS_ONLY
from services.followup_ai import personalize, render_template, _build_vars
from services.ai_thought_bus import publish as publish_thought

logger = logging.getLogger(__name__)


# Config keys used by this module — single source of truth.
CFG_MASTER_ON = "followup_master_on"
CFG_MYCRMSIM_PROVIDER_ID = "followup_mycrmsim_provider_id"
CFG_TEST_LEAD_ID = "followup_test_lead_id"
# Legacy keys, kept for back-compat with older Settings rows. Not used
# by the send path anymore — MyCRMSim picks iMessage vs SMS internally.
CFG_IMESSAGE_NUMBER = "followup_imessage_from_number"
CFG_SMS_NUMBER = "followup_sms_from_number"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


# -----------------------------------------------------------------------
# Send window + wait-kind scheduling
# -----------------------------------------------------------------------
# The engine respects two layers of send windows:
#   1. Sequence-level (FollowUpSequence.send_window_*) — applies to every
#      step unless the step overrides.
#   2. Step-level (FollowUpStep.window_*) — overrides for a specific step
#      (e.g. P1 Text 3 must fire between 1:45-2:30 PM CT).
# All hours are interpreted in `sequence.timezone` (default America/Chicago).
# Sends scheduled outside the window are deferred to the next day's window
# start. This is enforced both at scheduling time (computing next_due_at)
# and at send time (defer-and-skip if engine ticks outside the window).

def _seq_tz(seq: FollowUpSequence):
    tz_name = (seq.timezone or "America/Chicago") if seq else "America/Chicago"
    if ZoneInfo is None:
        return timezone.utc
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("America/Chicago")


def _effective_window(step: FollowUpStep, seq: FollowUpSequence) -> tuple[int, int, int, int]:
    """Return (start_hour, start_minute, end_hour, end_minute) for this step.
    Step-level overrides sequence-level. Defaults to 8:00-20:00."""
    if step.window_start_hour is not None:
        ws_h = int(step.window_start_hour)
        ws_m = int(step.window_start_minute or 0)
    else:
        ws_h = int(seq.send_window_start_hour) if seq.send_window_start_hour is not None else 8
        ws_m = 0
    if step.window_end_hour is not None:
        we_h = int(step.window_end_hour)
        we_m = int(step.window_end_minute or 0)
    else:
        we_h = int(seq.send_window_end_hour) if seq.send_window_end_hour is not None else 20
        we_m = 0
    return (ws_h, ws_m, we_h, we_m)


def _compute_next_due_at(
    now_utc: datetime,
    step: FollowUpStep,
    seq: FollowUpSequence,
    *,
    ignore_window: bool = False,
) -> str:
    """Compute the ISO timestamp at which `step` should next fire, honoring
    wait_kind + send window. Returns UTC ISO. Used when advancing to the
    next step or scheduling the first step on start_run.

    `ignore_window=True` skips the window snap entirely — used by test_mode
    runs so admin can fire a sequence at 11 PM for verification without
    waiting until the 8 AM window opens.
    """
    tz = _seq_tz(seq)
    ws_h, ws_m, we_h, we_m = _effective_window(step, seq)

    wait_kind = (step.wait_kind or "hours").lower()
    if wait_kind == "calendar_day":
        # Calendar-day waits — advance N days in the sequence timezone, then
        # snap to window start. delay_hours doubles as the day count here:
        # 0 or 1 = next day, 2 = +2 days, etc. Matches the user's spec
        # ("wait 2 days, text on the 2nd day at 6:30 PM").
        days = max(1, int(float(step.delay_hours or 0)) or 1)
        now_local = now_utc.astimezone(tz)
        target_date = (now_local + timedelta(days=days)).date()
        candidate_local = datetime.combine(target_date, _time(ws_h, ws_m), tzinfo=tz)
    elif wait_kind == "seconds":
        # Sub-minute waits for psychological pacing — e.g. P0 Sterling
        # Intake's 15-second gap between the Amy intro SMS and the photo
        # MMS. delay_hours doubles as seconds count.
        delay_s = float(step.delay_hours or 0)
        candidate_local = (now_utc + timedelta(seconds=delay_s)).astimezone(tz)
    elif wait_kind == "minutes":
        delay_min = float(step.delay_hours or 0)
        candidate_local = (now_utc + timedelta(minutes=delay_min)).astimezone(tz)
    else:  # "hours" (default)
        delay_h = float(step.delay_hours or 0)
        candidate_local = (now_utc + timedelta(hours=delay_h)).astimezone(tz)

    # Snap into the window on the candidate's local date. Test-mode runs
    # skip this entirely so admin can verify a sequence outside business
    # hours (e.g. running a test at 11 PM).
    if not ignore_window:
        win_start_local = candidate_local.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
        win_end_local = candidate_local.replace(hour=we_h, minute=we_m, second=0, microsecond=0)
        if candidate_local < win_start_local:
            candidate_local = win_start_local
        elif candidate_local > win_end_local:
            next_day = candidate_local + timedelta(days=1)
            candidate_local = next_day.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)

    return candidate_local.astimezone(timezone.utc).isoformat()


def _in_window_now(now_utc: datetime, step: FollowUpStep, seq: FollowUpSequence) -> bool:
    """Send-time guard: even if next_due_at has passed, refuse to fire if
    we're currently outside the step's effective window. The engine
    reschedules to the next valid window slot instead. Protects against
    Railway downtime that pushes a 1:45 PM send into the 3 PM tick."""
    tz = _seq_tz(seq)
    now_local = now_utc.astimezone(tz)
    ws_h, ws_m, we_h, we_m = _effective_window(step, seq)
    win_start_local = now_local.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
    win_end_local = now_local.replace(hour=we_h, minute=we_m, second=0, microsecond=0)
    return win_start_local <= now_local <= win_end_local


def _next_window_slot(now_utc: datetime, step: FollowUpStep, seq: FollowUpSequence) -> str:
    """Return the next valid window-start in UTC ISO. Used when the engine
    finds itself outside the window mid-run and needs to defer."""
    tz = _seq_tz(seq)
    now_local = now_utc.astimezone(tz)
    ws_h, ws_m, we_h, we_m = _effective_window(step, seq)
    today_start_local = now_local.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
    today_end_local = now_local.replace(hour=we_h, minute=we_m, second=0, microsecond=0)
    if now_local < today_start_local:
        target_local = today_start_local
    else:
        # Past today's window — push to tomorrow's start.
        target_local = (now_local + timedelta(days=1)).replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
        del today_end_local  # unused, kept for symmetry/clarity
    return target_local.astimezone(timezone.utc).isoformat()


# -----------------------------------------------------------------------
# Variant resolution (fence_age branching)
# -----------------------------------------------------------------------

def _normalize_branch_key(value: str) -> str:
    """Normalize a free-form lead field value into something stable for
    variant lookup. Lowercase, strip punctuation, collapse whitespace.
    'NEW < 6 mo' → 'new < 6 mo' → 'new_6_mo' after key matching."""
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _resolve_variant(step: FollowUpStep, lead: Lead) -> str:
    """Pick the right message body for a branching step. Returns the
    variant body, falling back to '_default' or message_template.
    Matching is forgiving — does substring match against normalized keys."""
    branch_field = (step.branch_field or "").strip()
    if not branch_field:
        return step.message_template or ""
    try:
        variants = json.loads(step.variants or "{}")
    except Exception:
        variants = {}
    if not isinstance(variants, dict) or not variants:
        return step.message_template or ""

    # Pull the value from lead.form_data first (fence_age et al. live there),
    # then fall back to direct attribute on Lead (e.g. service_type).
    raw_value = ""
    try:
        fd = json.loads(lead.form_data or "{}") if isinstance(lead.form_data, str) else (lead.form_data or {})
        raw_value = str(fd.get(branch_field) or "")
    except Exception:
        raw_value = ""
    if not raw_value:
        raw_value = str(getattr(lead, branch_field, "") or "")

    needle = _normalize_branch_key(raw_value)
    if needle:
        # Exact key match first.
        for key, body in variants.items():
            if key == "_default":
                continue
            if _normalize_branch_key(key) == needle:
                return body
        # Substring either direction (handles "1-6 years" vs "1-6_years").
        for key, body in variants.items():
            if key == "_default":
                continue
            k = _normalize_branch_key(key)
            if k and (k in needle or needle in k):
                return body

    # Fall back to explicit default, then to message_template.
    return variants.get("_default") or step.message_template or ""


def _log_event(db, run_id: str, event_type: str, payload: dict, actor: str = "ai") -> None:
    """Append an immutable audit row. Caller commits."""
    db.add(FollowUpEvent(
        id=str(uuid.uuid4()),
        run_id=run_id,
        event_type=event_type,
        payload=json.dumps(payload),
        actor=actor,
        created_at=_now(),
    ))


def is_master_on(db) -> bool:
    return SystemConfig.get(db, CFG_MASTER_ON, "false").lower() == "true"


def get_mycrmsim_provider_id(db) -> str:
    """Returns the MyCRMSim conversationProviderId for sending iMessages
    through GHL's Custom Channel mechanism. Empty string means MyCRMSim
    isn't configured — engine falls back to plain GHL SMS."""
    return SystemConfig.get(db, CFG_MYCRMSIM_PROVIDER_ID, "")


# -----------------------------------------------------------------------
# Send routing
# -----------------------------------------------------------------------

def _send_step(db, run: FollowUpRun, step: FollowUpStep, lead: Lead) -> tuple[bool, str, str]:
    """Renders + sends the message. Returns (ok, ghl_message_id, error).

    Routing logic:
      1. If MyCRMSim provider ID is configured AND lead.delivery_method
         isn't explicitly 'sms' (a prior MyCRMSim failure pinned it),
         send through the MyCRMSim provider — MyCRMSim itself picks
         iMessage for Apple users and falls back to SMS for Android
         internally. Single call, no synchronous fallback needed.
      2. If MyCRMSim send fails OR provider isn't configured OR the lead
         is pinned to 'sms', send through GHL's default SMS line.
      3. If both paths fail, the run is marked failed.
    """
    # Pull latest estimate for personalization context (best-effort).
    estimate = None
    try:
        estimate = (
            db.query(Estimate)
            .filter(Estimate.lead_id == lead.id)
            .order_by(Estimate.created_at.desc())
            .first()
        )
    except Exception:
        estimate = None

    raw_template = _resolve_variant(step, lead)
    if step.use_ai_personalization:
        body = personalize(raw_template, lead, estimate)
    else:
        body = render_template(raw_template, _build_vars(lead, estimate))

    provider_id = get_mycrmsim_provider_id(db)
    lead_pinned_sms = (lead.delivery_method or "unknown").lower() == "sms"

    used_method = ""
    msg_id = ""
    err = ""
    ok = False

    # Optional MMS / iMessage attachment for this step. Only the provider
    # path supports attachments today — the GHL default SMS fallback drops
    # them silently (GHL's basic SMS API doesn't take an attachments array).
    attachment_url = (step.attachment_url or "").strip()
    attachments_list = [attachment_url] if attachment_url else None

    # Path 1: MyCRMSim provider (preferred — iMessage when possible)
    if provider_id and not lead_pinned_sms:
        ok, msg_id, err = send_via_provider(
            contact_id=lead.ghl_contact_id or "",
            message=body,
            conversation_provider_id=provider_id,
            location_id=lead.ghl_location_id or None,
            attachments=attachments_list,
        )
        used_method = "mycrmsim"

    # Path 2: GHL default SMS (fallback or no provider configured)
    if not ok:
        prior_err = err
        ghl_ok = send_sms(
            lead.ghl_contact_id or "",
            body,
            location_id=lead.ghl_location_id or None,
        )
        if ghl_ok:
            ok = True
            err = ""
            # send_sms returns a bool; the id GHL gave is kept on the module
            # so delivery-status webhooks can still be matched to this send.
            try:
                from services import ghl as _ghl_mod
                msg_id = _ghl_mod.last_message_id() or ""
            except Exception:
                msg_id = ""
            used_method = "ghl_sms"
            # If we just fell back from MyCRMSim, pin the lead to sms so we
            # don't keep retrying the failed channel.
            if provider_id and not lead_pinned_sms:
                lead.delivery_method = "sms"
                _log_event(db, run.id, "mycrmsim_fallback", {
                    "step_position": step.position,
                    "failure_reason": prior_err,
                    "fell_back_to": "ghl_sms",
                })
        else:
            err = prior_err or "GHL SMS send failed"

    if ok:
        # Mark delivery_method on first successful send so we lock in the channel.
        if (lead.delivery_method or "unknown") == "unknown":
            lead.delivery_method = used_method
    else:
        lead.last_send_failure = err[:240]

    _log_event(db, run.id, "step_sent" if ok else "step_failed", {
        "step_position": step.position,
        "method": used_method or "none",
        "ghl_message_id": msg_id if ok else "",
        "body": body,
        "error": err if not ok else "",
    })
    return (ok, msg_id, err)


# -----------------------------------------------------------------------
# Run advancement
# -----------------------------------------------------------------------

def _advance_run(db, run: FollowUpRun) -> None:
    """Move a single run forward by one step (if due)."""
    if (getattr(run, "family", "") or "").strip():
        # Sequence A / B runs (sales sprint 2026-12-01) have their own
        # day-offset scheduler, eligibility gate and idempotent sends.
        _advance_family_run(db, run)
        return
    if run.status != "active":
        return

    seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == run.sequence_id).first()
    if not seq or not seq.active:
        run.status = "paused"
        run.paused_reason = "sequence_inactive"
        _log_event(db, run.id, "paused", {"reason": "sequence_inactive"})
        return

    lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
    if not lead:
        run.status = "stopped"
        _log_event(db, run.id, "stopped", {"reason": "lead_not_found"})
        return

    # Hard guards.
    if lead.do_not_contact:
        run.status = "paused"
        run.paused_reason = "do_not_contact"
        _log_event(db, run.id, "paused", {"reason": "do_not_contact"})
        return
    if not lead.ghl_contact_id:
        run.status = "paused"
        run.paused_reason = "no_ghl_contact"
        _log_event(db, run.id, "paused", {"reason": "no_ghl_contact"})
        return

    # Fetch the step at current position.
    step = (
        db.query(FollowUpStep)
        .filter(FollowUpStep.sequence_id == seq.id, FollowUpStep.position == run.current_step)
        .first()
    )
    if not step:
        # Off the end of the sequence — mark completed.
        run.status = "completed"
        run.completed_at = _now()
        _log_event(db, run.id, "completed", {"final_step": run.current_step})
        publish_thought(
            source="followup",
            source_ref_id=run.id,
            severity="low",
            category="Follow-ups",
            title=f"Sequence completed for {lead.contact_name or lead.id}",
            summary=f"All {run.current_step} steps sent.",
            proposed_action_text="No action needed",
            proposed_action_payload={"kind": "noop"},
            confidence_pct=100,
            supersede_kind="run_completed",
        )
        return

    # Send-time window guard. Even if next_due_at has passed, refuse to
    # fire outside the step's effective window — defer to the next slot.
    # add_tag and move_column steps are window-exempt (they're internal,
    # not customer-facing). Test-mode runs also skip the window check so
    # admin can verify a sequence after hours.
    now_utc = _now_dt()
    action_kind = (step.action_kind or "send_message").lower()
    test_mode_run = bool(run.test_mode)
    if action_kind not in ("add_tag", "move_column", "notify_internal") and not test_mode_run and not _in_window_now(now_utc, step, seq):
        deferred_to = _next_window_slot(now_utc, step, seq)
        run.next_due_at = deferred_to
        _log_event(db, run.id, "window_deferred", {
            "step_position": step.position,
            "deferred_to": deferred_to,
        })
        return

    # Dispatch by action kind.
    if action_kind == "add_tag":
        tag = (step.tag_value or "").strip()
        if not tag:
            _log_event(db, run.id, "step_skipped", {
                "step_position": step.position,
                "reason": "add_tag step has empty tag_value",
            })
        elif not lead.ghl_contact_id:
            _log_event(db, run.id, "step_skipped", {
                "step_position": step.position,
                "reason": "no_ghl_contact_for_tag_add",
            })
        else:
            tag_ok = add_contact_tag(lead.ghl_contact_id, tag, location_id=lead.ghl_location_id or None)
            _log_event(db, run.id, "tag_added" if tag_ok else "tag_add_failed", {
                "step_position": step.position,
                "tag": tag,
            })
    elif action_kind == "move_column":
        # Move the lead to a different GHL pipeline stage + mirror locally.
        # column_value is the GHL stage ID (e.g. d836628c-… for Long Term
        # Nurture). Used at the end of P1/P2 to bucket cold leads.
        stage_id = (step.column_value or "").strip()
        if not stage_id:
            _log_event(db, run.id, "step_skipped", {
                "step_position": step.position,
                "reason": "move_column step has empty column_value",
            })
        else:
            previous_stage = lead.ghl_pipeline_stage_id or ""
            lead.ghl_pipeline_stage_id = stage_id
            ghl_ok = False
            if lead.ghl_opportunity_id:
                try:
                    ghl_ok = update_opportunity_stage(
                        lead.ghl_opportunity_id,
                        stage_id,
                        lead.ghl_location_id or None,
                    )
                except Exception as e:
                    logger.warning(f"move_column GHL push failed: {e}")
            _log_event(db, run.id, "column_moved" if ghl_ok or not lead.ghl_opportunity_id else "column_move_partial", {
                "step_position": step.position,
                "from_stage_id": previous_stage,
                "to_stage_id": stage_id,
                "ghl_synced": ghl_ok,
            })
            # Two stage-change hooks fire after every move_column:
            #   (a) on_stage_entered — starts any new sequence whose
            #       trigger_event matches the destination stage (P06 LTN
            #       sequence is the current consumer).
            #   (b) on_pipeline_stage_changed (U02) — pauses OTHER active
            #       runs if we just moved into a terminal stage. Current
            #       run is excluded so it advances normally.
            try:
                on_stage_entered(lead.id, stage_id)
            except Exception as e:
                logger.warning(f"on_stage_entered after move_column failed: {e}")
            try:
                from services.terminal_stage_guard import on_pipeline_stage_changed
                on_pipeline_stage_changed(lead.id, stage_id, exclude_run_id=run.id)
            except Exception as e:
                logger.warning(f"U02 terminal-stage guard after move_column failed: {e}")
    elif action_kind == "notify_internal":
        # End-of-flow team ping — send a message to Alan (SMS) + Olga
        # (WhatsApp) only. Body uses the same template renderer as
        # send_message so {{contact.name}} etc. resolve against the lead.
        # Window-exempt because admins want to see these regardless of
        # business hours. Fragne is intentionally NOT included — these
        # are operator-facing notifications, not system-monitoring pings.
        try:
            from services.ghl import send_whatsapp
            from config import get_settings
            from services.followup_ai import render_template as _render, _build_vars as _vars
            estimate = None
            try:
                estimate = (
                    db.query(Estimate)
                    .filter(Estimate.lead_id == lead.id)
                    .order_by(Estimate.created_at.desc())
                    .first()
                )
            except Exception:
                estimate = None
            body = _render(step.message_template or "", _vars(lead, estimate))
            settings = get_settings()
            pinged: list[str] = []
            if settings.owner_ghl_contact_id:
                try:
                    if send_sms(settings.owner_ghl_contact_id, body):
                        pinged.append("alan")
                except Exception as e:
                    logger.warning(f"notify_internal Alan SMS failed: {e}")
            if settings.olga_ghl_contact_id and not OLGA_NEW_LEADS_ONLY:
                try:
                    if send_whatsapp(settings.olga_ghl_contact_id, body):
                        pinged.append("olga")
                except Exception as e:
                    logger.warning(f"notify_internal Olga WhatsApp failed: {e}")
            _log_event(db, run.id, "internal_notified", {
                "step_position": step.position,
                "recipients": pinged,
                "body": body[:240],
            })
        except Exception as e:
            logger.error(f"notify_internal step raised: {e}")
            _log_event(db, run.id, "step_failed", {
                "step_position": step.position,
                "error": str(e)[:240],
            })
    else:
        ok, msg_id, err = _send_step(db, run, step, lead)
        if not ok:
            run.status = "failed"
            run.paused_reason = f"send_failed: {err[:120]}"
            publish_thought(
                source="followup",
                source_ref_id=run.id,
                severity="high",
                category="Follow-ups",
                title=f"Send failed for {lead.contact_name or lead.id}",
                summary=f"Step {step.position} on '{getattr(seq, 'name', '?')}' failed: {err[:240]}. Run marked failed.",
                proposed_action_text="Open the lead and check the contact's GHL conversation",
                proposed_action_payload={"kind": "open_lead", "lead_id": lead.id},
                confidence_pct=80,
                supersede_kind="send_failed",
            )
            return

    # Advance pointer + schedule next.
    run.current_step = (run.current_step or 0) + 1
    run.last_sent_at = _now()
    next_step = (
        db.query(FollowUpStep)
        .filter(FollowUpStep.sequence_id == seq.id, FollowUpStep.position == run.current_step)
        .first()
    )
    if next_step:
        run.next_due_at = _compute_next_due_at(
            _now_dt(), next_step, seq, ignore_window=test_mode_run,
        )
    else:
        # End of sequence on next tick.
        run.next_due_at = _now()


# -----------------------------------------------------------------------
# Sequence A / B runs (sales sprint 2026-12-01)
# -----------------------------------------------------------------------
# A run with run.family set ('A' info needed, 'B' estimate) works by day
# offsets from run.anchor_at rather than delay-from-previous-step:
#   - each step is due at anchor + day_offset days, snapped into its window
#     (step window, else sequence window; Sundays 9-5);
#   - a step processed more than 24 h after it was due, or due before a
#     deferral ended, is logged 'skipped_missed' and never sent (no bursts);
#   - a disabled/unapproved step, and every mail step, is 'blocked_unapproved';
#   - every touch passes services.eligibility.can_send first;
#   - every step decision is written to followup_events with idempotency_key
#     "<run_id>:<position>" BEFORE any send, so a step can only ever be acted
#     on once, even with two workers; the same key goes to GHL;
#   - mode 'shadow' (or the followup_shadow switch) logs outcome 'shadow'
#     with the rendered text and sends nothing;
#   - at most one send per run per tick.
# Legacy runs (family '') never reach this code.

FAMILY_MISSED_AFTER = timedelta(hours=24)
REPLY_HOLD_RECHECK = timedelta(minutes=15)
# A Sequence B step whose saved wording is older than the code waits this long and looks again.
BLUEPRINT_HOLD = timedelta(minutes=10)
# Blueprint slot -> how long after the customer's call ends it may go
# (services/call_live.py). #1 thank-you: 5 minutes after the call.
# #2 help call: only once the call is over.
CALL_HOLD_AFTER = {1: timedelta(minutes=5), 2: timedelta(0)}
FAMILY_OPEN_STATUSES = ("active", "deferred")
FAMILY_STOP_REASONS = ("paid", "won", "closed", "dnc", "dnd", "completed")
# Send-level suppressions (brief v2 §9): the touch is recorded as blocked and
# skipped; the run's anchor and every later step stay exactly where they are.
# ('restricted' / 'awaiting_reconnect' fall through to the skip branch.)
SMS_OPT_OUT_FOOTER = "Reply STOP to opt out"
EMAIL_OPT_OUT_FOOTER = "If you'd rather not get these emails, reply UNSUBSCRIBE and we will stop."
_RESCHEDULED_PREFIX = "rescheduled:"
# A held touch moved to a day's opening goes up to this many minutes after it,
# fixed per run, so a morning's catch-up touches don't all go on the same minute.
OPENING_SPREAD_MIN = 60


def _opening_spread(run) -> timedelta:
    import hashlib
    h = hashlib.sha256(str(getattr(run, "id", "") or "").encode()).hexdigest()
    return timedelta(minutes=int(h[:8], 16) % OPENING_SPREAD_MIN)


def _approved_slot(run, when: datetime) -> datetime:
    """The next moment a held A/B touch may go: `when` itself if the approved
    contact hours (services/contact_hours.py: weekdays 8-7:30, Saturday 10-6,
    Sunday 11-5, Houston) are open then, else the next opening plus this run's
    spread. UTC. The broader legal window in eligibility.py still gates every
    send on top of this (Alan, 2026-12-19: held texts went at 8 AM Saturday)."""
    from services import contact_hours
    slot = contact_hours.next_open(when)
    opening, _ = contact_hours.window(slot)
    if slot <= opening:
        slot = contact_hours.next_open(slot + _opening_spread(run))
    return slot.astimezone(timezone.utc)


# Run ids that already sent (or created a call task) in the current tick.
_SENT_THIS_TICK: set[str] = set()


def _is_family_run(run) -> bool:
    return bool((getattr(run, "family", "") or "").strip())


def _family_shadow(db, run) -> bool:
    if (run.mode or "").strip().lower() == "shadow":
        return True
    try:
        from services import sales_flags
        return sales_flags.is_on(db, sales_flags.FOLLOWUP_SHADOW)
    except Exception:  # noqa: BLE001 - unreadable switch = the safe side
        return True


def _step_kind(step: FollowUpStep) -> str:
    k = (getattr(step, "kind", "") or "").strip().lower()
    if k:
        return k
    return "email" if (step.channel or "").lower() == "email" else "sms"


def _family_steps(db, seq_id: str) -> list[FollowUpStep]:
    return (db.query(FollowUpStep)
            .filter(FollowUpStep.sequence_id == seq_id)
            .order_by(FollowUpStep.position.asc())
            .all())


def _family_window(step: FollowUpStep, seq: FollowUpSequence, local_dt: datetime) -> tuple[int, int, int, int]:
    if step.window_start_hour is not None or step.window_end_hour is not None:
        return _effective_window(step, seq)
    if local_dt.weekday() == 6:  # Sunday
        return (9, 0, 17, 0)
    ws = int(seq.send_window_start_hour) if seq.send_window_start_hour is not None else 8
    we = int(seq.send_window_end_hour) if seq.send_window_end_hour is not None else 20
    return (ws, 0, we, 0)


def _blueprint_ref(step: FollowUpStep) -> Optional[dict]:
    """The Sequence B blueprint slot a saved step points to ({"version",
    "fingerprint", "slot"}), or None for a plain text step."""
    try:
        v = json.loads(step.variants or "{}")
    except Exception:  # noqa: BLE001
        return None
    ref = v.get("_blueprint") if isinstance(v, dict) else None
    return ref if isinstance(ref, dict) and ref.get("slot") else None


def _blueprint_current(ref: dict) -> bool:
    from services import sequence_b_blueprint as bp
    return ref.get("version") == bp.BLUEPRINT_VERSION and ref.get("fingerprint") == bp.fingerprint()


def _family_due(run: FollowUpRun, step: FollowUpStep, seq: FollowUpSequence) -> datetime:
    """When this step is due: anchor + day_offset days, snapped forward into
    the step's send window. UTC. A blueprint step is timed by the blueprint
    itself (approved hours, Day-N-at-10-AM, whole-day calls), exactly as the
    Follow-ups preview shows it."""
    tz = _seq_tz(seq)
    anchor = _parse_iso(run.anchor_at) or _parse_iso(run.started_at) or _now_dt()
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    ref = _blueprint_ref(step)
    if ref is not None:
        from services import sequence_b_blueprint as bp
        try:
            d = bp.due_at(int(ref["slot"]), anchor, actual=_actual_sends(run, int(ref["slot"])))
        except Exception:  # noqa: BLE001 - unknown slot: fall back to the saved offset
            d = None
        if d is not None:
            return d
    if step.day_offset is not None:
        offset_days = float(step.day_offset)
    else:
        offset_days = float(step.delay_hours or 0) / 24.0
    cand = (anchor + timedelta(days=offset_days)).astimezone(tz)
    for _ in range(9):
        ws_h, ws_m, we_h, we_m = _family_window(step, seq, cand)
        start = cand.replace(hour=ws_h, minute=ws_m, second=0, microsecond=0)
        end = cand.replace(hour=we_h, minute=we_m, second=0, microsecond=0)
        if cand < start:
            return start.astimezone(timezone.utc)
        if cand < end:
            return cand.astimezone(timezone.utc)
        cand = (cand + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return cand.astimezone(timezone.utc)  # pragma: no cover


def _slot_sent_at(run: FollowUpRun, n: int) -> Optional[datetime]:
    """When this run's blueprint slot n really went out (sent, or shadow-sent),
    its backup text included. None when it never did."""
    from sqlalchemy.orm import object_session
    db = object_session(run)
    if db is None:
        return None
    step = None
    for st in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == run.sequence_id).all():
        r = _blueprint_ref(st)
        if r is not None and int(r.get("slot") or 0) == n:
            step = st
            break
    if step is None:
        return None
    keys = [f"{run.id}:{step.position}", f"{run.id}:{step.position}:backup"]
    evs = db.query(FollowUpEvent).filter(FollowUpEvent.idempotency_key.in_(keys),
                                         FollowUpEvent.outcome.in_(("sent", "shadow"))).all()
    times = [t for t in (_parse_iso(e.created_at) for e in evs) if t is not None]
    if not times:
        return None
    return max(t if t.tzinfo else t.replace(tzinfo=timezone.utc) for t in times)


def _was_yesterday(sent_at: datetime, now: datetime) -> bool:
    """True when sent_at fell on the Houston calendar day before now's (#7 says
    "the video we sent you yesterday" only when it's true)."""
    tz = ZoneInfo("America/Chicago") if ZoneInfo else timezone.utc
    return (now.astimezone(tz).date() - sent_at.astimezone(tz).date()).days == 1


def _actual_sends(run: FollowUpRun, n: int) -> Optional[dict]:
    """{earlier slot: when it actually went out} for a slot timed from an
    earlier slot's real send (#5 = 3 hours after #4 really went out, owner
    2026-12-10). None when the earlier slot hasn't gone out: its planned time."""
    from services import sequence_b_blueprint as bp
    try:
        prev_n = bp.slot(n).after_slot
    except Exception:  # noqa: BLE001
        return None
    if prev_n is None:
        # #6 goes at 10 AM but trails #5's real send (owner 2026-12-28).
        trail = getattr(bp, "AFTER_PREVIOUS", {}).get(n)
        if trail is None:
            return None
        prev_n = trail[0]
    last = _slot_sent_at(run, prev_n)
    return {prev_n: last} if last is not None else None


def family_schedule(run: FollowUpRun, steps: list[FollowUpStep], seq: FollowUpSequence) -> list[dict]:
    """The planned due time of every step on a run (used by tests, the
    shadow simulation and the API)."""
    return [{"position": s.position, "kind": _step_kind(s), "day_offset": s.day_offset,
             "due_at": _family_due(run, s, seq).isoformat()} for s in steps]


def _reschedule_target(run: FollowUpRun, position: int) -> Optional[datetime]:
    pr = run.paused_reason or ""
    if not pr.startswith(_RESCHEDULED_PREFIX):
        return None
    try:
        _, pos_s, iso = pr.split(":", 2)
        if int(pos_s) != int(position):
            return None
        return _parse_iso(iso)
    except Exception:
        return None


def _family_event(db, run: FollowUpRun, event_type: str, payload: dict, outcome: str = "",
                  key: Optional[str] = None) -> FollowUpEvent:
    ev = FollowUpEvent(
        id=str(uuid.uuid4()),
        run_id=run.id,
        event_type=event_type,
        payload=json.dumps(payload),
        actor="ai",
        created_at=_now(),
        idempotency_key=key,
        outcome=outcome,
    )
    db.add(ev)
    return ev


def _claim_step(db, run: FollowUpRun, step: FollowUpStep, event_type: str, payload: dict,
                outcome: str, suffix: str = "") -> Optional[FollowUpEvent]:
    """Write the step's one-and-only decision row (idempotency_key
    "<run_id>:<position>") and commit it. None = another tick/worker already
    acted on this step; the session is rolled back and the caller stops."""
    from sqlalchemy.exc import IntegrityError
    key = f"{run.id}:{step.position}{suffix}"   # suffix: a second one-time act on the step (":backup")
    run_id = run.id
    try:
        db.commit()  # what this tick decided so far (earlier skipped steps)
        ev = _family_event(db, run, event_type, payload, outcome=outcome, key=key)
        db.commit()
        return ev
    except IntegrityError:
        db.rollback()
        logger.info(f"Follow-up: step {key} already handled elsewhere; skipping run {run_id}")
        return None


# Reasons that pass by themselves: the touch is let go and tried again later.
_PASSING_REASONS = ("reply_hold", "holiday", "quiet_hours", "deferred", "restricted", "awaiting_reconnect")


def _last_look(db, run: FollowUpRun, lead: Lead, channel: str) -> str:
    """The last check before a message leaves (2026-12-26). Building a touch
    takes a moment, and in that moment the customer can pay, say STOP, write
    back, or a person can pause the run. Reads everything fresh. Returns ""
    to go ahead, else why not. The day's cap isn't asked again: the caller
    already passed it, or is allowed past it."""
    from services import eligibility
    db.refresh(run)
    db.refresh(lead)
    if run.status != "active":
        return "run_" + (run.status or "stopped")
    ok, reason = eligibility.can_send(db, lead, channel, now=_now_dt())
    return "" if ok or reason == "daily_cap" else reason


def _family_advance(run: FollowUpRun, step: FollowUpStep, positions: list[int]) -> None:
    later = [p for p in positions if p > step.position]
    run.current_step = later[0] if later else step.position + 1
    if (run.paused_reason or "").startswith(_RESCHEDULED_PREFIX):
        run.paused_reason = ""


def _family_stop(db, run: FollowUpRun, reason: str) -> None:
    run.status = "stopped"
    run.paused_reason = reason
    run.completed_at = _now()
    run.next_due_at = ""
    _family_event(db, run, "stopped", {"reason": reason})


def _run_anchor(run: FollowUpRun) -> datetime:
    a = _parse_iso(run.anchor_at) or _parse_iso(run.started_at) or _now_dt()
    return a if a.tzinfo else a.replace(tzinfo=timezone.utc)


def _call_owner(db, lead: Lead, run: FollowUpRun, ref: dict, due: datetime) -> tuple[str, str]:
    """(dashboard username, the name the customer hears) for a blueprint call.

    The timed help call (#2) goes to whoever walked the customer through the
    packages; nobody did: whoever sent the estimate; we can't tell who: the
    follow-up specialist (Lilly). Owner 2026-12-09. Other calls keep the follow-up specialist;
    a slot the blueprint gives to Alan is spoken as Alan."""
    from services import sales_tasks
    from services import sequence_b_blueprint as bp
    from services import walkthrough as wt
    user = ""
    try:
        n = int(ref["slot"])
        if bp.backup_text_at(n, due) is not None:
            user = ((wt.find(db, lead.id, _run_anchor(run)) or {}).get("by", "")
                    or wt.estimate_sender(db, lead.id, _run_anchor(run)))
        if bp.slot(n).assignee == "alan":
            return (user or sales_tasks.followup_specialist(db)), "Alan"
    except Exception as e:  # noqa: BLE001 - the lookup failing never blocks the task
        logger.warning(f"Follow-up: call owner lookup failed for lead {lead.id}: {e}")
    user = user or sales_tasks.followup_specialist(db)
    return user, (wt.spoken_name(db, user) or "Lilly")


def _blueprint_render(db, lead: Lead, step: FollowUpStep, ref: dict, kind: str,
                      anchor: Optional[datetime] = None, agent: str = "",
                      email_failed: bool = False, run_id: str = "") -> tuple[str, Optional[tuple]]:
    """(blocked_reason, (subject, body, picture URLs, extra)). `extra` may hold
    "send_kind" (the touch goes out as a text although the step is an email:
    #4's text version) and "html" (#4's letter). Renders a Sequence B blueprint slot
    for this lead with services.sequence_b_live facts, the same path as the
    preview screen. A call task's note is the call script, voicemail and
    backup text one after another."""
    if not _blueprint_current(ref):
        return "blueprint_changed", None
    if kind == "mms" and int(ref.get("slot") or 0) not in (5, 7, 8, 9):
        return "picture_text_not_wired", None     # #5, #8, #9 (2026-12-10) and #7 (2026-12-14) are wired
    from services import sequence_b_blueprint as bp
    from services import sequence_b_live as live
    try:
        facts = live.lead_facts(db, lead, anchor=anchor, agent=agent, now=_now_dt())
        if email_failed:
            facts.email_failed = True          # a CONFIRMED email failure: #4's text version
        if run_id and (db.query(FollowUpRun.cohort).filter(FollowUpRun.id == run_id).scalar() or "").startswith("recovery"):
            # An old quote brought back: its clock started when it was approved, not when
            # the estimate went out, so #12 makes no "one month ago" claim (2026-12-28).
            facts.days_since_estimate = None
        if int(ref.get("slot") or 0) == 6 and facts.video_url:
            # #6 (Alan 2026-12-14): every send carries this customer's own code
            # (/difference?v=...) so the page can record whether THEY opened and
            # watched it. Kenneth Johnson's 12/14 text went out as the bare page,
            # so nobody could tell. A failed code = the step waits, never the bare link.
            from api import video_page
            coded = video_page.make_link(db, facts.video_url, lead_id=lead.id,
                                         run_id=run_id or "", slot=6)
            if not coded:
                return "blueprint:video_link_not_coded", None
            facts.video_url = coded
        touches = bp.preview(int(ref["slot"]), facts, live.offer_snapshot(db))
    except Exception as e:  # noqa: BLE001
        return f"blueprint_render_failed:{str(e)[:120]}", None
    if not touches:
        return "blueprint_no_wording", None
    first = touches[0]
    if first.blocked:
        return f"blueprint:{first.blocked}"[:240], None
    if kind == "call_task":
        note = "\n\n".join(f"{t.variant.when}:\n{t.rendered.text}" for t in touches if not t.blocked)
        return "", ("", note, [], {})
    if first.send_kind == "mms" and first.variant.key in bp.GREAT_IDEA_KEYS:
        # #3: the picture comes from the approved job the wording names.
        photos = list((facts.project_match or {}).get("photos") or [])
        if not photos:
            return "blueprint:matched_project_without_picture", None
        return "", (first.variant.subject, first.rendered.text, photos, {})
    if first.send_kind == "mms" and first.variant.key in ("testimonial", "inspector", "samples", "klarna"):
        # #5: Majdi's review graphic. #8: Alan's fence-inspector photo. #9: Alan with the stain
        # samples. #7: the Klarna brush picture. All served by the public site, words + picture
        # in ONE message.
        from services import project_examples
        asset = first.variant.asset
        base = project_examples._public_base()
        path = bp.ASSETS[asset].get("path") or ""
        if not (base and path):
            return f"blueprint:{asset}_not_hosted", None
        return "", (first.variant.subject, first.rendered.text, [base + path], {})
    if first.variant.key == "email" and int(ref.get("slot") or 0) == 4:
        # #4: the owner's letter, portrait above the signature, address footer.
        from database import SystemConfig
        from services import owner_letter
        letter = owner_letter.build(first.rendered.text, first.variant.subject,
                                    portrait_url=owner_letter.portrait_url(db),
                                    postal_address=(SystemConfig.get(db, "business_postal_address", "") or "").strip())
        if letter.blocked:
            return f"blueprint:owner_letter:{letter.blocked}", None
        return "", (letter.subject, letter.text, [], {"html": letter.html})
    if first.variant.key == "video_email" and int(ref.get("slot") or 0) == 11:
        # #11 video version: clickable thumbnail of Alan + "Watch my quick video message." link,
        # both to this send's verified /owner-message link. Only chosen once the video is ready and on.
        from database import SystemConfig
        from services import owner_letter
        letter = owner_letter.build_video(first.rendered.text, first.variant.subject,
                                          video_url=facts.owner_video_url,
                                          thumbnail_url=owner_letter.video_thumbnail_url(),
                                          postal_address=(SystemConfig.get(db, "business_postal_address", "") or "").strip())
        if letter.blocked:
            return f"blueprint:owner_video:{letter.blocked}", None
        return "", (letter.subject, letter.text, [], {"html": letter.html})
    if first.variant.key == "text_backup":
        # #4 as a text: no usable email, or the email CONFIRMED failed.
        if first.send_kind == "mms":
            from services import owner_letter
            pic = owner_letter.portrait_url(db)
            if not pic:
                return "blueprint:owner_portrait_not_hosted", None
            return "", ("", first.rendered.text, [pic], {"send_kind": "sms"})
        return "", ("", first.rendered.text, [], {"send_kind": "sms"})
    if first.send_kind not in ("sms", "email", "backup_sms"):
        return f"blueprint_channel_not_wired:{first.send_kind}", None
    return "", (first.variant.subject, first.rendered.text, [], {})


def _family_render(db, lead: Lead, step: FollowUpStep, now: datetime,
                   extra: Optional[dict] = None) -> tuple[str, str]:
    """(subject, body). Email steps keep their subject on a first line
    "Subject: ..."; {{greeting}} renders services.greeting.greet().
    `extra` adds resolved variables (Phase 2D: {{project_example}})."""
    estimate = None
    try:
        estimate = (db.query(Estimate).filter(Estimate.lead_id == lead.id)
                    .order_by(Estimate.created_at.desc()).first())
    except Exception:
        estimate = None
    vars_ = _build_vars(lead, estimate)
    vars_["brand"] = "Sterling Fence Staining"
    try:
        from services.sequence_b_live import estimate_sent_at
        sent = estimate_sent_at(db, lead)
    except Exception:  # noqa: BLE001 - unknown = a new estimate's deal
        sent = ""
    vars_["current_offer"] = current_offer(now, sent)
    try:
        from services.greeting import greet
        vars_["greeting"] = greet(lead, now)
    except Exception:  # noqa: BLE001
        vars_["greeting"] = "Hi"
    vars_.update(extra or {})
    text_ = render_template(_resolve_variant(step, lead), vars_)
    text_ = "\n".join(re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in text_.splitlines()).strip()
    subject = ""
    lines = text_.splitlines()
    if lines and lines[0].lower().startswith("subject:"):
        subject = lines[0].split(":", 1)[1].strip()
        text_ = "\n".join(lines[1:]).strip()
    return subject, text_


# The offer the A/B texts may mention through {{current_offer}}. It renders
# empty after the last day (Central), so no step ever quotes a dead offer.
# Estimates sent from Dec 21 read New Year's; older ones keep Christmas
# through Dec 25 (services/second_coat.py, Alan 2026-12-21).
CURRENT_OFFER_TEXT = "Through Christmas we include a free second coat when you book by Friday, December 25."


def current_offer(now: Optional[datetime] = None, sent=None) -> str:
    from services import second_coat
    now = now or _now_dt()
    if second_coat.deal(now, sent) is None:
        return ""
    return second_coat.localize(CURRENT_OFFER_TEXT, now, sent)


def _with_footer(kind: str, body: str) -> str:
    # Texts go out as written, no "Reply STOP" line (Alan, 2026-12-10).
    # STOP replies are still honored: the carrier/GHL opt-out and the
    # engine's own stop-word check both still work.
    if kind in ("sms", "mms"):
        return body
    if kind == "email":
        return f"{body}\n\n{EMAIL_OPT_OUT_FOOTER}"
    return body


def _family_send(db, run: FollowUpRun, step: FollowUpStep, lead: Lead, kind: str,
                 subject: str, body: str, key: str, pictures: Optional[list] = None,
                 html: str = "") -> tuple[bool, str, str, str]:
    """Send one sms/email touch with the step's idempotency key. `pictures`
    (public image URLs) make a text a picture text.
    Returns (ok, message_id, method, error)."""
    pictures = [u for u in (pictures or []) if u] or None
    from services import ghl as _ghl
    if kind == "email" and html:
        # A built letter (#4): the tracked route never re-posts after GHL may
        # have it, so a timeout is "unknown" (counted as sent, no text after it).
        res = _ghl.send_email_tracked(lead.ghl_contact_id or "", subject or "A personal note from Sterling", html,
                                      text_body=body, location_id=lead.ghl_location_id or None,
                                      idempotency_key=key)
        outcome = res.get("outcome")
        if outcome == "failed":
            return (False, "", "ghl_email", "email_failed_confirmed: " + (res.get("error") or ""))
        return (True, res.get("message_id") or "", "ghl_email" if outcome == "accepted" else "ghl_email_unknown",
                res.get("error") or "")
    if kind == "email":
        import html as _html
        html_body = _html.escape(body).replace("\n", "<br>")
        ok = _ghl.send_email(lead.ghl_contact_id or "", subject or "Your fence estimate", html_body,
                             location_id=lead.ghl_location_id or None, idempotency_key=key)
        err = "" if ok else "GHL email send failed"
        return (bool(ok), "", "ghl_email", err)

    provider_id = get_mycrmsim_provider_id(db)
    lead_pinned_sms = (lead.delivery_method or "unknown").lower() == "sms"
    ok, msg_id, err, method = False, "", "", ""
    if provider_id and not lead_pinned_sms:
        ok, msg_id, err = _ghl.send_via_provider(
            contact_id=lead.ghl_contact_id or "", message=body,
            conversation_provider_id=provider_id,
            location_id=lead.ghl_location_id or None, idempotency_key=key,
            **({"attachments": pictures} if pictures else {}))
        method = "mycrmsim"
    if not ok:
        prior_err = err
        sms_key = f"{key}:sms" if method == "mycrmsim" else key
        if _ghl.send_sms(lead.ghl_contact_id or "", body, location_id=lead.ghl_location_id or None,
                         idempotency_key=sms_key, **({"attachments": pictures} if pictures else {})):
            ok, err, method = True, "", "ghl_sms"
            # Keep the provider's message id so delivery webhooks match.
            msg_id = _ghl.last_message_id() or ""
            if provider_id and not lead_pinned_sms:
                lead.delivery_method = "sms"
        else:
            err = prior_err or "GHL SMS send failed"
            method = method or "ghl_sms"
    if ok and (lead.delivery_method or "unknown") == "unknown":
        lead.delivery_method = method
    return (ok, msg_id, method, err)


def _advance_family_run(db, run: FollowUpRun) -> None:
    if run.id in _SENT_THIS_TICK:
        return
    now = _now_dt()
    if run.status == "deferred":
        du = _parse_iso(run.deferred_until)
        if du and du > now:
            run.next_due_at = du.astimezone(timezone.utc).isoformat()
            return
        run.status = "active"
        _family_event(db, run, "resumed", {"reason": "deferral_ended",
                                           "deferred_until": run.deferred_until or ""})
    if run.status != "active":
        return

    seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == run.sequence_id).first()
    if not seq or not seq.active:
        run.status = "paused"
        run.paused_reason = "sequence_inactive"
        _family_event(db, run, "paused", {"reason": "sequence_inactive"})
        return
    lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
    if not lead:
        _family_stop(db, run, "lead_not_found")
        return

    from services import eligibility
    shadow = _family_shadow(db, run)
    steps = _family_steps(db, seq.id)
    by_pos = {s.position: s for s in steps}
    positions = sorted(by_pos)
    deferral_end = _parse_iso(run.deferred_until)
    run_id = run.id

    for _ in range(len(positions) + 2):
        step = by_pos.get(run.current_step)
        if step is None:
            later = [p for p in positions if p > (run.current_step or 0)]
            if later:
                run.current_step = later[0]
                continue
            run.status = "completed"
            run.completed_at = _now()
            run.next_due_at = ""
            _family_event(db, run, "completed", {"final_step": run.current_step})
            # Phase 2B: the 365-day campaign ended without a sale -> Campaign
            # Completed (live runs only; a shadow run changes no stage).
            if not shadow and not run.test_mode:
                try:
                    from services.sales_stage import mark_campaign_completed
                    mark_campaign_completed(db, lead, family=run.family or "", actor="followup_engine")
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"Follow-up: campaign_completed stage failed for lead {lead.id}: {e}")
            return

        due = _family_due(run, step, seq)
        if due > now:
            run.next_due_at = due.isoformat()
            return

        # 0. Never while we're on the phone with them (Alan, 2026-12-10:
        # Patrick Cullen's thank-you came due mid-call). #1 goes 5 minutes
        # after the call ends; #2 waits until the call is over.
        hold_slot = int((_blueprint_ref(step) or {}).get("slot") or 0)
        if hold_slot in CALL_HOLD_AFTER:
            from services import call_live
            hold = call_live.hold_until(lead, now, after_call=CALL_HOLD_AFTER[hold_slot])
            if hold is not None and hold > now:
                run.next_due_at = hold.isoformat()
                return

        pos = step.position
        kind = _step_kind(step)
        base = {"step_position": pos, "kind": kind, "due_at": due.isoformat(),
                "mode": "shadow" if shadow else "live"}

        # 1. Missed: due before a deferral ended, or more than 24 h late.
        ref = due
        target = _reschedule_target(run, pos)
        if target and target > ref:
            ref = target
        missed_reason = ""
        if deferral_end and due < deferral_end:
            missed_reason = "before_deferral_end"
        elif now - ref > FAMILY_MISSED_AFTER:
            missed_reason = "more_than_24h_late"
        if missed_reason:
            if _claim_step(db, run, step, "step_skipped", {**base, "reason": missed_reason},
                           "skipped_missed") is None:
                return
            _family_advance(run, step, positions)
            continue

        # 2. Script gate: disabled, unapproved and mail steps never send.
        enabled = True if step.enabled is None else bool(step.enabled)
        if kind == "mail" or not enabled or not (step.approved_at or "").strip():
            why = "mail_disabled" if kind == "mail" else ("disabled" if not enabled else "unapproved")
            if _claim_step(db, run, step, "step_blocked", {**base, "reason": why},
                           "blocked_unapproved") is None:
                return
            _family_advance(run, step, positions)
            continue

        # 2b. Blueprint steps (Sequence B): the words come from the blueprint
        # at send time, the same render the Follow-ups preview shows. A saved
        # step from an older blueprint, a touch the blueprint says isn't
        # ready, and picture texts (not wired yet) are blocked, never sent.
        bp_ref = _blueprint_ref(step)
        bp_out: Optional[tuple] = None
        if bp_ref is not None:
            if kind == "call_task":
                try:
                    caller, agent = _call_owner(db, lead, run, bp_ref, due)
                except ImportError:
                    caller, agent = "", ""
            else:
                caller, agent = "", ""
            # #7 no longer depends on #6 (2026-12-14: the Klarna picture text replaced the video call).
            why, bp_out = _blueprint_render(db, lead, step, bp_ref, kind, anchor=_run_anchor(run), agent=agent,
                                             run_id=str(getattr(run, "id", "") or ""))
            if why == "blueprint_changed":
                # The saved steps are from an older blueprint (the minutes between a deploy and
                # the steps' rebuild). Hold the step and look again shortly, never skip it:
                # skipping would lose that follow-up for good. Nothing is claimed, so it goes
                # once, a few minutes late, after the rebuild (2026-12-13).
                hold_to = (now + BLUEPRINT_HOLD).astimezone(timezone.utc).isoformat()
                run.next_due_at = hold_to
                run.paused_reason = f"{_RESCHEDULED_PREFIX}{pos}:{hold_to}"
                _family_event(db, run, "rescheduled", {**base, "reason": why, "to": hold_to},
                              outcome="held:blueprint_changed")
                return
            if why:
                if _claim_step(db, run, step, "step_blocked", {**base, "reason": why},
                               "blocked_unapproved") is None:
                    return
                if int(bp_ref.get("slot") or 0) == 7:
                    _flag_for_review(lead, step, why)
                _family_advance(run, step, positions)
                continue

        # 3. Eligibility.
        channel = {"sms": "sms", "email": "email", "call_task": "call"}.get(kind, "sms")
        if bp_out is not None and len(bp_out) > 3 and (bp_out[3] or {}).get("send_kind") == "sms":
            channel = "sms"                       # #4 going out as its text version
        allowed, reason = eligibility.can_send(db, lead, channel, now=now, count_shadow=shadow)
        if not allowed:
            outcome = f"blocked_ineligible:{reason}"
            if reason == "reply_hold":
                # They wrote back: look again soon, claim nothing. The calendar
                # keeps moving, so a touch more than a day late is skipped when
                # the hold ends, never sent in a burst.
                run.next_due_at = (now + REPLY_HOLD_RECHECK).isoformat()
                return
            if reason in ("quiet_hours", "daily_cap", "holiday"):
                if reason == "holiday":
                    from services import no_send_days
                    slot = _approved_slot(run, no_send_days.next_send_day(db, now))
                elif reason == "quiet_hours":
                    slot = _approved_slot(run, now)
                else:
                    _, day_end = eligibility.central_day_bounds(now)
                    slot = _approved_slot(run, _parse_iso(day_end))
                slot_iso = slot.astimezone(timezone.utc).isoformat()
                run.next_due_at = slot_iso
                run.paused_reason = f"{_RESCHEDULED_PREFIX}{pos}:{slot_iso}"
                _family_event(db, run, "rescheduled", {**base, "reason": reason, "to": slot_iso},
                              outcome=outcome)
                return
            if reason == "deferred":
                until = eligibility.deferred_until(db, lead, now) or (now + timedelta(hours=1)).isoformat()
                run.next_due_at = until
                _family_event(db, run, "rescheduled", {**base, "reason": reason, "to": until},
                              outcome=outcome)
                return
            if _claim_step(db, run, step, "step_blocked", {**base, "reason": reason}, outcome) is None:
                return
            if reason in FAMILY_STOP_REASONS:
                _family_stop(db, run, reason)
                return
            _family_advance(run, step, positions)  # e.g. no_email: skip this touch only
            continue

        # 3a. Approved contact hours (narrower than the legal window above): a
        # customer touch that comes due while we're closed (a catch-up at 8 AM
        # Saturday, say) waits for the next opening plus this run's spread.
        # Call tasks keep their own paused-clock timing.
        if kind != "call_task":
            from services import contact_hours
            if not contact_hours.is_open(now):
                slot_iso = _approved_slot(run, now).isoformat()
                run.next_due_at = slot_iso
                run.paused_reason = f"{_RESCHEDULED_PREFIX}{pos}:{slot_iso}"
                _family_event(db, run, "rescheduled",
                              {**base, "reason": "outside_contact_hours", "to": slot_iso},
                              outcome="blocked_ineligible:outside_contact_hours")
                return

        if kind in ("sms", "email") and not lead.ghl_contact_id and not shadow:
            if _claim_step(db, run, step, "step_blocked", {**base, "reason": "no_ghl_contact"},
                           "blocked_ineligible:no_ghl_contact") is None:
                return
            _family_advance(run, step, positions)
            continue

        # 3b. Two-day rule (Phase 2D; only with call_consolidation_on): an
        # automated text/email due within the window of a pending human call
        # task is folded into that call instead of sent.
        if kind in ("sms", "email"):
            near = None
            try:
                from services import sales_tasks as _st
                near = _st.human_call_task_near(db, lead.id, due)
            except Exception as e:  # noqa: BLE001 - the rule failing never blocks the step
                logger.warning(f"Follow-up: consolidation check failed for lead {lead.id}: {e}")
            if near is not None:
                if _claim_step(db, run, step, "step_skipped",
                               {**base, "reason": "consolidated_into_call_task", "task_id": near.id},
                               "skipped_consolidated") is None:
                    return
                if not shadow:
                    _st.note_merged_touch(db, near, kind=kind, due_iso=due.isoformat(),
                                          body=step.message_template or "")
                _family_advance(run, step, positions)
                continue

        # 3c. {{project_example}} (Phase 2D): an APPROVED public example, or
        # the step is skipped. Never sent with an empty or invented example.
        extra_vars: dict = {}
        if kind in ("sms", "email") and "project_example" in (_resolve_variant(step, lead) or ""):
            example = ""
            try:
                from services import project_examples as _pe
                example = _pe.example_text_for_lead(db, lead)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Follow-up: project example lookup failed for lead {lead.id}: {e}")
            if not example:
                if _claim_step(db, run, step, "step_skipped", {**base, "reason": "no_approved_project_example"},
                               "skipped_no_example") is None:
                    return
                _family_advance(run, step, positions)
                continue
            extra_vars["project_example"] = example

        # 4. Act on the step (one touch per run per tick).
        if kind == "call_task":
            script = bp_out[1] if bp_out is not None else (step.message_template or "").strip()
            # A customer who said not to call (at work, away, "just text me")
            # gets only the text, at the hour mark. A call-back set for later
            # changes nothing here. Owner 2026-12-09.
            no_call = ""
            if bp_ref is not None:
                try:
                    from services import sequence_b_blueprint as _bp, walkthrough as _wt
                    if _bp.backup_text_at(int(bp_ref["slot"]), due) is not None:
                        no_call = _wt.no_call_reason(db, lead, _run_anchor(run), due)
                except Exception as e:  # noqa: BLE001 - the check failing means the call goes ahead
                    logger.warning(f"Follow-up: no-call check failed for lead {lead.id}: {e}")
            if no_call:
                if _claim_step(db, run, step, "call_skipped_text_only", {**base, "reason": no_call},
                               "text_only") is None:
                    return
                _send_call_backup(db, run, step, lead, bp_ref, due_at=due, why="customer_asked_no_call")
            elif shadow:
                if _claim_step(db, run, step, "call_task_shadow", {**base, "body": script}, "shadow") is None:
                    return
            else:
                try:
                    from services import sales_tasks
                except ImportError:
                    run.next_due_at = (now + timedelta(hours=1)).isoformat()
                    _family_event(db, run, "rescheduled", {**base, "reason": "sales_tasks_unavailable"})
                    return
                ev = _claim_step(db, run, step, "call_task_created", {**base, "note": script}, "sending")
                if ev is None:
                    return
                try:
                    task = sales_tasks.create_task(
                        db, lead.id, "followup_touch",
                        assigned_to=(caller if bp_ref is not None else "") or sales_tasks.followup_specialist(db),
                        due_at=due.isoformat(), run_id=run_id, step_index=pos, note=script)
                    ev.outcome = "task_created"
                    ev.payload = json.dumps({**base, "note": script,
                                             "task_id": str(getattr(task, "id", "") or "")})
                    # The timed call (#2): its caller gets one text now.
                    try:
                        from database import User
                        from services import sequence_b_blueprint as _bp, walkthrough as _wt
                        text_at = _bp.backup_text_at(int(bp_ref["slot"]), due) if bp_ref is not None else None
                        if text_at is not None:
                            # the caller, plus whoever sent the estimate when that is someone else
                            names = [getattr(task, "assigned_to", "") or "",
                                     _wt.estimate_sender(db, lead.id, _run_anchor(run))]
                            who = [u for u in (db.query(User).filter(User.username == x).first()
                                               for x in dict.fromkeys(n for n in names if n))
                                   if u is not None and not u.disabled]
                            when = text_at.astimezone(ZoneInfo("America/Chicago")).strftime("%-I:%M %p")
                            if who:
                                _tell_callers(db, run, step, who,
                                              f"📞 FOLLOW-UP 2: call {lead.contact_name or 'this customer'} now.\n"
                                              f"Quick check-in: ask {_first_name(lead)} if there is anything else we "
                                              f"can explain about the estimate.\n"
                                              f"No call by {when} and a text goes to them instead.",
                                              ":notify", {"step_position": pos, "kind": "call_reminder_caller"})
                    except Exception as e:  # noqa: BLE001 - the team text never blocks the task
                        logger.warning(f"Follow-up: caller text failed for lead {lead.id}: {e}")
                except Exception as e:  # noqa: BLE001
                    ev.outcome = "failed"
                    ev.payload = json.dumps({**base, "note": script, "error": str(e)[:240]})
            _family_advance(run, step, positions)
            _SENT_THIS_TICK.add(run_id)
            return

        pictures: list = []
        html_body = ""
        if bp_out is not None:
            subject, body, pictures, bp_extra = bp_out
            kind = bp_extra.get("send_kind") or kind
            html_body = bp_extra.get("html") or ""
        else:
            subject, body = _family_render(db, lead, step, now, extra_vars)
        if pictures:
            base = {**base, "pictures": pictures}
        if not html_body:                         # the letter carries its own footer
            body = _with_footer(kind, body)
        if shadow:
            if _claim_step(db, run, step, "step_shadow",
                           {**base, "subject": subject, "body": body}, "shadow") is None:
                return
            _family_advance(run, step, positions)
            run.last_sent_at = _now()
            _SENT_THIS_TICK.add(run_id)
            return

        ev = _claim_step(db, run, step, "step_sent", {**base, "subject": subject, "body": body}, "sending")
        if ev is None:
            return
        key = ev.idempotency_key
        stop_why = _last_look(db, run, lead, "email" if kind == "email" else "sms")
        if stop_why:
            if stop_why in _PASSING_REASONS or stop_why.startswith("run_"):
                db.delete(ev)                      # nothing went out: the touch is still to come
                if run.status == "active":
                    run.next_due_at = (_now_dt() + REPLY_HOLD_RECHECK).isoformat()
                return
            ev.event_type, ev.outcome = "step_blocked", f"blocked_ineligible:{stop_why}"
            ev.payload = json.dumps({**base, "reason": stop_why, "at": "last_look"})
            if stop_why in FAMILY_STOP_REASONS:
                _family_stop(db, run, stop_why)
            else:
                _family_advance(run, step, positions)
            return
        ok, msg_id, method, err = _family_send(db, run, step, lead, kind, subject, body, key, pictures=pictures,
                                               html=html_body)
        ev.outcome = "sent" if ok else "failed"
        ev.event_type = "step_sent" if ok else "step_failed"
        ev.payload = json.dumps({**base, "subject": subject, "body": body, "method": method,
                                 "ghl_message_id": msg_id, "error": err})
        if ok:
            run.last_sent_at = _now()
        else:
            # One failed touch doesn't end a year-long sequence; it's logged
            # (lead.last_send_failure + the event) and the run moves on.
            lead.last_send_failure = (err or "send failed")[:240]
            if html_body and bp_ref is not None and err.startswith("email_failed_confirmed"):
                _send_letter_text(db, run, step, lead, bp_ref, base)   # #4: only on a CONFIRMED failure
        _family_advance(run, step, positions)
        _SENT_THIS_TICK.add(run_id)
        return


def _flag_for_review(lead: Lead, step: FollowUpStep, why: str) -> None:
    """#7 skipped (no live free second coat, or no sendable estimate link): put
    it on the customer's timeline so the team sees why. Later follow-ups carry on."""
    try:
        from services.activity_log import log_event
        log_event(lead.id, "followup_7_skipped",
                  f"Follow-up 7 (Klarna + free second coat) skipped, needs a look: {why.replace('blueprint:', '')}"[:480])
    except Exception as e:  # noqa: BLE001 - the flag never blocks the sequence
        logger.warning(f"Follow-up: #7 review flag failed for lead {getattr(lead, 'id', '')}: {e}")


def _send_letter_text(db, run: FollowUpRun, step: FollowUpStep, lead: Lead, ref: dict, base: dict) -> None:
    """#4's text version, once, after GHL refused the email outright. Never
    after a timeout or an unknown answer (that email may have gone out)."""
    why, out = _blueprint_render(db, lead, step, ref, "email", anchor=_run_anchor(run), email_failed=True,
                                 run_id=str(getattr(run, "id", "") or ""))
    if why or out is None:
        _family_event(db, run, "step_blocked", {**base, "reason": f"letter_text:{why or 'no_wording'}"},
                      outcome="blocked_unapproved", key=f"{run.id}:{step.position}:backup_blocked")
        return
    _, text, pictures, _extra = out
    body = _with_footer("sms", text)
    ev = _claim_step(db, run, step, "step_sent", {**base, "body": body, "pictures": pictures,
                                                  "why": "email_failed_confirmed"}, "sending", suffix=":backup")
    if ev is None:
        return
    ok, msg_id, method, err = _family_send(db, run, step, lead, "sms", "", body, ev.idempotency_key,
                                           pictures=pictures)
    ev.outcome = "sent" if ok else "failed"
    ev.event_type = "step_sent" if ok else "step_failed"
    ev.payload = json.dumps({**base, "body": body, "pictures": pictures, "method": method,
                             "ghl_message_id": msg_id, "error": err, "why": "email_failed_confirmed"})
    if ok:
        run.last_sent_at = _now()


def _first_name(lead: Lead) -> str:
    return ((lead.contact_name or "").split() or ["the customer"])[0]


def _tell_callers(db, run: FollowUpRun, step: FollowUpStep, users: list, text: str, suffix: str, payload: dict) -> int:
    """Text team members about a call, once per step (`suffix` keys it).
    These go to the person on purpose (owner 2026-12-09), so the usual
    alert mutes don't hold them back. Returns how many got it."""
    if _claim_step(db, run, step, "call_team_text", {**payload, "to": [u.username for u in users], "text": text},
                   "notified", suffix=suffix) is None:
        return 0
    from services import on_call
    n = 0
    for u in users:
        try:
            n += 1 if on_call.message_person(db, u, text, force=True) else 0
        except Exception as e:  # noqa: BLE001 - a failed team text never blocks the follow-up
            logger.warning(f"Follow-up: call text to {u.username} failed: {e}")
    return n


def _called_since(db, lead_id: str, opens: datetime) -> bool:
    """Any recorded call with the customer since the call window opened."""
    from database import CallRecording
    for (c,) in db.query(CallRecording.created_at).filter(CallRecording.lead_id == lead_id).all():
        at = _parse_iso(c or "")
        if at is not None and (at if at.tzinfo else at.replace(tzinfo=timezone.utc)) >= opens:
            return True
    return False


def _send_call_backup(db, run: FollowUpRun, step: FollowUpStep, lead: Lead, ref: dict, *,
                      due_at: datetime, why: str, task=None) -> str:
    """Send the timed call's backup text to the customer, once per step
    ("<run>:<position>:backup"). Returns sent | shadow | blocked | retry | done."""
    from services import eligibility, sales_tasks
    from services import sequence_b_blueprint as bp
    from services import sequence_b_live as live
    now = _now_dt()
    key = f"{run.id}:{step.position}:backup"
    if db.query(FollowUpEvent.id).filter(FollowUpEvent.idempotency_key == key).first():
        return "done"
    shadow = _family_shadow(db, run)
    touches = bp.preview(int(ref["slot"]), live.lead_facts(db, lead, anchor=_run_anchor(run), agent="Lilly",
                                                             now=now),
                         live.offer_snapshot(db))                        # the backup text names nobody
    backup = next((t for t in touches if t.variant.channel == "backup_sms" and not t.blocked), None)
    base = {"step_position": step.position, "kind": "call_backup_sms", "due_at": due_at.isoformat(),
            "mode": "shadow" if shadow else "live", "why": why, "task_id": getattr(task, "id", "") or ""}

    def block(reason: str, outcome: str) -> str:
        _claim_step(db, run, step, "call_backup_blocked", {**base, "reason": reason}, outcome, suffix=":backup")
        return "blocked"

    if backup is None:
        return block("no_backup_wording", "blocked_unapproved")
    allowed, reason = eligibility.can_send(db, lead, "sms", now=now, count_shadow=shadow)
    # The one-automated-touch-a-day cap does not hold this text back: it
    # stands in for the call, and on Day 0 the thank-you text (#1) has
    # already used the day's one touch. It is the last check in can_send, so
    # every other rule has passed when it is the reason.
    if not allowed and reason != "daily_cap":
        if reason in ("quiet_hours", "deferred", "reply_hold", "holiday"):
            return "retry"                                  # a later tick tries again
        return block(reason, f"blocked_ineligible:{reason}")
    body = _with_footer("sms", backup.rendered.text)
    if shadow:
        _claim_step(db, run, step, "call_backup_shadow", {**base, "body": body}, "shadow", suffix=":backup")
        return "shadow"
    if not lead.ghl_contact_id:
        return block("no_ghl_contact", "blocked_ineligible:no_ghl_contact")
    ev = _claim_step(db, run, step, "call_backup_sent", {**base, "body": body}, "sending", suffix=":backup")
    if ev is None:
        return "done"
    stop_why = _last_look(db, run, lead, "sms")
    if stop_why:
        if stop_why in _PASSING_REASONS or stop_why.startswith("run_"):
            db.delete(ev)
            db.commit()
            return "retry"
        ev.event_type, ev.outcome = "call_backup_blocked", f"blocked_ineligible:{stop_why}"
        ev.payload = json.dumps({**base, "reason": stop_why, "at": "last_look"})
        db.commit()
        return "blocked"
    ok, msg_id, method, err = _family_send(db, run, step, lead, "sms", "", body, key)
    ev.outcome = "sent" if ok else "failed"
    ev.event_type = "call_backup_sent" if ok else "call_backup_failed"
    ev.payload = json.dumps({**base, "body": body, "method": method, "ghl_message_id": msg_id, "error": err})
    if ok:
        run.last_sent_at = _now()
        if task is not None:
            sales_tasks.finish_task(db, task, outcome="missed_backup_text_sent")
    else:
        lead.last_send_failure = (err or "send failed")[:240]
    db.commit()
    return "sent" if ok else "blocked"


def _tick_call_backups(db, limit: int = 50) -> int:
    """The timed help call (#2, owner 2026-12-09), after its window opened:

      30 open minutes in, nobody called -> everyone who makes calls gets one
        text: anyone can make it.
      2 open hours in, nobody called    -> the backup text goes to the
        customer by itself and the call task closes as missed.
      text-only customers ("don't call me") whose text had to wait (quiet
        hours) -> sent here.

    Any recorded call with the customer since the window opened counts as
    the call being made. Returns how many customer texts went out."""
    from database import TaskFollowUp
    from services import sequence_b_blueprint as bp
    from services import walkthrough as wt
    now = _now_dt()
    sent = 0
    tasks = (db.query(TaskFollowUp)
             .filter(TaskFollowUp.kind == "followup_touch", TaskFollowUp.status == "pending",
                     TaskFollowUp.run_id != "", TaskFollowUp.due_at <= now.isoformat())
             .order_by(TaskFollowUp.due_at.asc()).limit(limit).all())
    for task in tasks:
        try:
            opens = _parse_iso(task.due_at)
            run = db.query(FollowUpRun).filter(FollowUpRun.id == task.run_id).first()
            if opens is None or run is None or not _is_family_run(run) or run.status != "active":
                continue
            if opens.tzinfo is None:
                opens = opens.replace(tzinfo=timezone.utc)
            step = (db.query(FollowUpStep)
                    .filter(FollowUpStep.sequence_id == run.sequence_id,
                            FollowUpStep.position == task.step_index).first())
            ref = _blueprint_ref(step) if step is not None else None
            if ref is None or not _blueprint_current(ref):
                continue
            n = int(ref["slot"])
            text_at = bp.backup_text_at(n, opens)
            if text_at is None or now - text_at > FAMILY_MISSED_AFTER:
                continue                                    # not a timed call, or too stale to act on
            lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
            if lead is None or _called_since(db, lead.id, opens):
                continue                                    # somebody called: the person closes the task
            if now >= text_at:
                if _send_call_backup(db, run, step, lead, ref, due_at=text_at, why="nobody_called", task=task) == "sent":
                    sent += 1
                continue
            remind_at = bp.call_reminder_at(n, opens)
            if remind_at is not None and now >= remind_at:
                when = text_at.astimezone(ZoneInfo("America/Chicago")).strftime("%-I:%M %p")
                _tell_callers(db, run, step, wt.callers(db),
                              f"📞 FOLLOW-UP 2 not done by {wt.staff_name(db, task.assigned_to) or 'anyone'}: "
                              f"{lead.contact_name or 'a customer'}.\n"
                              f"Anyone can make this call. Quick check-in: ask {_first_name(lead)} if there is "
                              f"anything else we can explain about the estimate.\n"
                              f"No call by {when} and a text goes to them instead.",
                              ":remind", {"step_position": step.position, "kind": "call_reminder_everyone",
                                          "task_id": task.id})
                db.commit()
        except Exception as e:  # noqa: BLE001 - one bad task never stops the sweep
            db.rollback()
            logger.error(f"Follow-up: call backup failed for task {getattr(task, 'id', '')}: {e}")

    # Text-only customers whose text was held back at the hour mark.
    for ev in (db.query(FollowUpEvent)
               .filter(FollowUpEvent.event_type == "call_skipped_text_only",
                       FollowUpEvent.created_at >= (now - FAMILY_MISSED_AFTER).isoformat())
               .limit(limit).all()):
        try:
            run = db.query(FollowUpRun).filter(FollowUpRun.id == ev.run_id).first()
            if run is None or run.status != "active":
                continue
            pos = json.loads(ev.payload or "{}").get("step_position")
            step = (db.query(FollowUpStep).filter(FollowUpStep.sequence_id == run.sequence_id,
                                                  FollowUpStep.position == pos).first())
            ref = _blueprint_ref(step) if step is not None else None
            lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
            if ref is None or lead is None or not _blueprint_current(ref):
                continue
            if _send_call_backup(db, run, step, lead, ref, due_at=now, why="customer_asked_no_call") == "sent":
                sent += 1
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.error(f"Follow-up: text-only backup failed for run {getattr(ev, 'run_id', '')}: {e}")
    return sent


# -----------------------------------------------------------------------
# Enrollment contract (sprint-contracts.md): enroll / stop_runs / defer /
# on_inbound_message
# -----------------------------------------------------------------------

def _open_family_run(db, lead_id: str, family: str) -> Optional[FollowUpRun]:
    return (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id == lead_id, FollowUpRun.family == family,
                    FollowUpRun.status.in_(FAMILY_OPEN_STATUSES))
            .first())


def family_sequence(db, family: str) -> Optional[FollowUpSequence]:
    """The active sequence for a family (newest version wins)."""
    return (db.query(FollowUpSequence)
            .filter(FollowUpSequence.family == family, FollowUpSequence.active.is_(True))
            .order_by(FollowUpSequence.version.desc(), FollowUpSequence.created_at.desc())
            .first())


def enroll(db, lead, family: str, *, classification: int, anchor_at: str,
           cohort: str = "new", mode: Optional[str] = None) -> Optional[FollowUpRun]:
    """Start Sequence A or B for a lead, clock anchored at `anchor_at`
    (A: lead created, B: estimate delivered). One open run per
    (lead, family): a second call returns the existing run. Classes 2 and
    3 get the same sequence. Steps already past are skipped_missed by the
    engine, never sent in a burst. Returns None when it can't enroll."""
    from sqlalchemy.exc import IntegrityError
    family = (family or "").strip().upper()
    if family not in ("A", "B") or lead is None:
        return None
    existing = _open_family_run(db, lead.id, family)
    if existing:
        return existing
    if getattr(lead, "do_not_contact", False):
        return None
    if (getattr(lead, "sales_stage", "") or "").lower() in ("won", "closed"):
        return None
    seq = family_sequence(db, family)
    if not seq:
        logger.warning(f"enroll: no active sequence for family {family}")
        return None
    if mode is None:
        from services import sales_flags
        mode = "shadow" if sales_flags.is_on(db, sales_flags.FOLLOWUP_SHADOW) else "live"
    anchor = _parse_iso(anchor_at) or _now_dt()
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    steps = _family_steps(db, seq.id)
    run = FollowUpRun(
        id=str(uuid.uuid4()), lead_id=lead.id, sequence_id=seq.id,
        current_step=steps[0].position if steps else 0, status="active",
        paused_reason="", next_due_at="", last_sent_at="", started_at=_now(),
        started_by=f"enroll:{family}:{cohort}", test_mode=False,
        family=family, anchor_at=anchor.astimezone(timezone.utc).isoformat(),
        classification=int(classification) if classification is not None else None,
        deferred_until="", deferral_reason="", cohort=cohort or "new", mode=mode,
    )
    run.next_due_at = _family_due(run, steps[0], seq).isoformat() if steps else _now()
    try:
        db.add(run)
        db.flush()
        _family_event(db, run, "started", {"sequence_id": seq.id, "version": seq.version or 1,
                                           "family": family, "classification": classification,
                                           "cohort": run.cohort, "mode": mode,
                                           "anchor_at": run.anchor_at})
        db.commit()
    except IntegrityError:
        db.rollback()
        return _open_family_run(db, lead.id, family)
    return run


def stop_runs(db, lead, reason: str, *, families=("A", "B")) -> int:
    """End the lead's open A/B runs. reasons: won, closed, opted_out, moved_to_B."""
    if lead is None:
        return 0
    runs = (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id == lead.id,
                    FollowUpRun.family.in_(tuple(families)),
                    FollowUpRun.status.in_(FAMILY_OPEN_STATUSES))
            .all())
    for r in runs:
        _family_stop(db, r, reason)
    db.commit()
    return len(runs)


def defer(db, lead, until_iso: str, reason: str) -> int:
    """Hold the lead's open A/B runs until `until_iso` (customer asked
    "after Jan 5"). Steps due before then are skipped_missed, not sent late."""
    if lead is None:
        return 0
    until = _parse_iso(until_iso)
    if until is None:
        raise ValueError(f"defer: bad date {until_iso!r}")
    if until.tzinfo is None:
        until = until.replace(tzinfo=timezone.utc)
    until_s = until.astimezone(timezone.utc).isoformat()
    runs = (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family != "",
                    FollowUpRun.status.in_(FAMILY_OPEN_STATUSES))
            .all())
    for r in runs:
        r.status = "deferred"
        r.deferred_until = until_s
        r.deferral_reason = (reason or "")[:240]
        r.next_due_at = until_s
        _family_event(db, r, "deferred", {"until": until_s, "reason": reason or ""})
    db.commit()
    return len(runs)


_BUY_INTENT = re.compile(
    r"\b(book|booking|schedule|scheduled|deposit|price|pricing|discount|ready|"
    r"let'?s do it|go ahead|sign me up|when can you|available|date|start)\b",
    re.IGNORECASE,
)


def on_inbound_message(db, lead, body: str, *, message_id: str = "") -> dict:
    """Every inbound customer message (webhook, poller, fast_sync).

    A STOP-list reply marks do_not_contact and stops the A/B runs. Any
    other reply NEVER pauses or ends a sequence: it becomes a task, for a
    closer on buy-intent words, else for the follow-up specialist."""
    if lead is None:
        return {"action": "none"}
    from services.followup_ai import is_stop_keyword, _keyword_opt_out
    text_ = (body or "").strip()
    dashboard_owned = (getattr(lead, "sales_owner", "") or "").strip().lower() == "dashboard"
    if is_stop_keyword(text_):
        lead.do_not_contact = True
        lead.updated_at = _now()
        stopped = stop_runs(db, lead, "opted_out")
        for r in (db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id,
                                               FollowUpRun.family == "",
                                               FollowUpRun.status == "active").all()):
            r.status = "paused"
            r.paused_reason = "opt_out_detected"
            _log_event(db, r.id, "paused", {"reason": "opt_out_detected", "trigger_message": text_[:200]})
        db.commit()
        try:                                   # Alan 2026-12-13: a STOP also moves them to Closed lost
            from services import auto_lost
            auto_lost.on_stop_keyword(db, lead, text_)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning(f"auto_lost on STOP failed for {lead.id}: {e}")
        logger.info(f"on_inbound_message: STOP from lead {lead.id}; {stopped} run(s) stopped")
        return {"action": "opted_out", "runs_stopped": stopped}

    if not dashboard_owned:
        # GHL still owns this lead's follow-up: only the STOP opt-out above
        # applies here; GHL's own reply handling stays in charge.
        return {"action": "none", "reason": "ghl_owned"}

    for r in (db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family != "",
                                           FollowUpRun.status.in_(FAMILY_OPEN_STATUSES)).all()):
        _family_event(db, r, "customer_replied", {"message_id": message_id, "body": text_[:200]})
    db.commit()

    # 2026-12-26 (reply_hold_on): the reply also pauses the automatic messages
    # until a person says what happens next. The hold IS the task, so no reply
    # note is made: a pending note took the slot the #2 call needs (one
    # followup_touch per customer), and that call and its backup never happened.
    from services import sales_holds
    held = sales_holds.open_hold(db, lead, channel="sms", message_ref=message_id)

    from services import sales_tasks  # BE1
    if _BUY_INTENT.search(text_):
        task = sales_tasks.route_to_closer(db, lead, reason="buy_intent")
        return {"action": "closer_handback", "task_id": str(getattr(task, "id", "") or "")}
    if held is not None:
        return {"action": "held", "hold_id": held.id}
    note = f"Customer replied: {text_[:240]}"
    if _keyword_opt_out(text_):
        note = "Possible opt-out, read it before calling. " + note
    task = sales_tasks.create_task(db, lead.id, "followup_touch",
                                   assigned_to=sales_tasks.followup_specialist(db), note=note)
    return {"action": "followup_touch", "task_id": str(getattr(task, "id", "") or "")}


def _tick_shadow_family_runs(db, limit: int = 200) -> int:
    """Master switch off: advance only A/B runs that are in shadow mode."""
    from services import sales_flags
    now_iso = _now()
    q = (db.query(FollowUpRun)
         .filter(FollowUpRun.family != "",
                 FollowUpRun.status.in_(("active", "deferred")),
                 FollowUpRun.next_due_at != "",
                 FollowUpRun.next_due_at <= now_iso))
    if not sales_flags.is_on(db, sales_flags.FOLLOWUP_SHADOW):
        q = q.filter(FollowUpRun.mode == "shadow")
    done = 0
    for run in q.order_by(FollowUpRun.next_due_at.asc()).limit(limit).all():
        try:
            _advance_family_run(db, run)
            db.commit()
            done += 1
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.error(f"Follow-up shadow: failed advancing run {getattr(run, 'id', '?')}: {e}")
    return done


def tick() -> dict:
    """Single pass through due runs. Called by the background loop.

    Always logs a "Follow-up tick:" line at INFO level so Railway logs
    show the engine is alive — even when there's nothing to do. Makes
    remote debugging tractable.

    Multi-worker note: we currently run a single uvicorn worker on
    Railway, so concurrent ticks across workers aren't possible. If we
    ever scale to multiple workers, this loop will need row-level
    locking (SELECT ... FOR UPDATE SKIP LOCKED) on the runs query so
    different workers grab disjoint subsets of due runs. Session-scoped
    advisory locks now work since we're on the SESSION-mode Supabase
    pooler (port 5432), but SKIP LOCKED on a per-row basis is the more
    idiomatic Postgres pattern for this and doesn't require holding a
    sticky session."""
    summary = {"processed": 0, "sent": 0, "failed": 0, "skipped_master_off": 0,
               "due": 0, "total_active": 0}
    _SENT_THIS_TICK.clear()
    db = get_db()
    try:
        try:                                   # follow-up 3's phone test, when one is asked for
            from services import fu3_phone_test
            fu3_phone_test.run_if_requested(db)
        except Exception as e:  # noqa: BLE001 - the test never stops the tick
            db.rollback()
            logger.warning(f"FU3 phone test failed: {e}")
        master_on = is_master_on(db)
        # Always log so we know the loop is alive.
        if not master_on:
            total_active = db.query(FollowUpRun).filter(FollowUpRun.status == "active").count()
            summary["skipped_master_off"] = 1
            summary["total_active"] = total_active
            # Shadow A/B runs send nothing, so they keep logging what they
            # would send even with the master switch off.
            summary["shadow_processed"] = _tick_shadow_family_runs(db)
            logger.info(f"Follow-up tick: master_on=False, {total_active} active runs sitting idle")
            return summary

        now_iso = _now()
        # Order oldest-due first so under load the longest-waiting runs
        # fire before fresh ones (FIFO). Limit bumped to 100 to handle
        # higher ad-spend lead volume without backlog.
        runs = (
            db.query(FollowUpRun)
            .filter(
                # 'deferred' only ever appears on A/B runs (sprint 2026-12-01).
                FollowUpRun.status.in_(("active", "deferred")),
                FollowUpRun.next_due_at != "",
                FollowUpRun.next_due_at <= now_iso,
            )
            .order_by(FollowUpRun.next_due_at.asc())
            .limit(100)
            .all()
        )
        total_active = db.query(FollowUpRun).filter(FollowUpRun.status == "active").count()
        summary["due"] = len(runs)
        summary["total_active"] = total_active

        import time as _t

        def _process_batch(due_runs):
            for run in due_runs:
                summary["processed"] += 1
                try:
                    pre_status = run.status
                    pre_step = run.current_step
                    _advance_run(db, run)
                    db.commit()
                    if run.status == "active" and pre_status == "active" and run.current_step != pre_step:
                        summary["sent"] += 1
                    elif run.status == "failed":
                        summary["failed"] += 1
                    logger.info(f"Follow-up: advanced run {run.id} pre_status={pre_status} post_status={run.status} step {pre_step}->{run.current_step}")
                except Exception as e:
                    db.rollback()
                    logger.error(f"Follow-up engine: failed advancing run {run.id}: {e}")
                # T1.4: 200ms inter-run pause as defense-in-depth on top of
                # the global GHL token bucket. The bucket already serializes
                # all sends across the process, but spacing them here also
                # gives async tasks (SSE, customer-facing requests) breathing
                # room between bursts of advances. Trivial cost: 200ms × 50
                # runs = 10s added to a worst-case batch.
                _t.sleep(0.2)

        _process_batch(runs)
        summary["call_backups_sent"] = _tick_call_backups(db)

        # Burst loop — after the initial pass, some runs may have been
        # advanced to a next_due_at within the next ~90s (typical for
        # `wait_kind="seconds"` pacing like P0 Sterling Intake's 15-second
        # gap between intro SMS and photo MMS). Without this, those steps
        # would wait up to a full 5 minutes for the next background tick,
        # destroying the psychological pacing. Cap at 3 iterations (was 5)
        # so a misconfigured sub-minute loop can't dominate the tick. With
        # the T1.2 global token bucket in front of every GHL call, the old
        # rate-limit risk is gone — this cap is now purely about bounding
        # DB session churn during the tick.
        #
        # Connection discipline: the per-iteration sleep can be up to 90s.
        # Holding the DB session through that sleep monopolizes one of
        # Supabase's pooler backend slots, starving every other request
        # while we wait. We close the session before sleeping and reopen
        # after, then re-query the batch (a) so the ORM objects are
        # attached to the live session and (b) to honor any state changes
        # that happened during the sleep (e.g. admin paused a run).
        burst_window_s = 90
        for _ in range(3):
            now_dt = _now_dt()
            horizon_iso = (now_dt + timedelta(seconds=burst_window_s)).isoformat()
            soon_runs = (
                db.query(FollowUpRun)
                .filter(
                    FollowUpRun.status == "active",
                    FollowUpRun.next_due_at != "",
                    FollowUpRun.next_due_at <= horizon_iso,
                )
                .order_by(FollowUpRun.next_due_at.asc())
                .limit(50)
                .all()
            )
            if not soon_runs:
                break
            # Sleep until the earliest one is due (capped at burst_window_s).
            earliest = _parse_iso(soon_runs[0].next_due_at)
            if earliest:
                wait_s = max(0.0, (earliest - _now_dt()).total_seconds())
                wait_s = min(wait_s, float(burst_window_s))
                if wait_s > 0:
                    db.close()
                    _t.sleep(wait_s)
                    db = get_db()
                    # Re-query — original soon_runs is now detached + may
                    # be stale after a 90s sleep.
                    soon_runs = (
                        db.query(FollowUpRun)
                        .filter(
                            FollowUpRun.status == "active",
                            FollowUpRun.next_due_at != "",
                            FollowUpRun.next_due_at <= _now(),
                        )
                        .order_by(FollowUpRun.next_due_at.asc())
                        .limit(50)
                        .all()
                    )
                    if not soon_runs:
                        break
            _process_batch(soon_runs)

        logger.info(f"Follow-up tick: master_on=True {summary}")
        return summary
    finally:
        db.close()


# -----------------------------------------------------------------------
# External events — opt-out + delivery status
# -----------------------------------------------------------------------

def on_opt_out_detected(lead_id: str, body: str, reason: str = "") -> None:
    """Called from the inbound message webhook when the AI flags an
    opt-out. Sets the hard-stop flag + pauses all active runs for this
    lead + drops a thought for admin visibility."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return
        # Sales sprint 2026-12-01: an AI guess never stops a Sequence A/B
        # lead. Only the fixed STOP list does (on_inbound_message); a guess
        # on such a lead is flagged for a person and changes nothing.
        from services.followup_ai import is_stop_keyword
        has_family = db.query(FollowUpRun.id).filter(
            FollowUpRun.lead_id == lead_id, FollowUpRun.family != "",
            FollowUpRun.status.in_(FAMILY_OPEN_STATUSES)).first() is not None
        if has_family and not is_stop_keyword(body):
            publish_thought(
                source="followup", source_ref_id=lead_id, severity="medium", category="Compliance",
                title=f"Possible opt-out from {lead.contact_name or 'lead'} (not acted on)",
                summary=f"Customer message: \"{body[:200]}\"\nAI: {reason or 'classification'}. "
                        "Not a STOP keyword, so the sequence keeps running. Read it and mark do-not-contact if they meant it.",
                proposed_action_text="Open the lead and read the reply",
                proposed_action_payload={"kind": "open_lead", "lead_id": lead_id},
                confidence_pct=50, supersede_kind="opt_out_flag",
            )
            return
        if has_family:
            stop_runs(db, lead, "opted_out")
        lead.do_not_contact = True
        lead.updated_at = _now()
        paused: list[str] = []
        runs = db.query(FollowUpRun).filter(
            FollowUpRun.lead_id == lead_id,
            FollowUpRun.status == "active",
        ).all()
        for r in runs:
            r.status = "paused"
            r.paused_reason = "opt_out_detected"
            _log_event(db, r.id, "paused", {"reason": "opt_out_detected", "trigger_message": body[:200]})
            paused.append(r.id)
        db.commit()

        publish_thought(
            source="followup",
            source_ref_id=lead_id,
            severity="high",
            category="Compliance",
            title=f"Opt-out detected from {lead.contact_name or 'lead'}",
            summary=(
                f"Customer message: \"{body[:200]}\"\n"
                f"Detection reason: {reason or 'AI classification'}\n"
                f"Paused {len(paused)} active run(s). Lead marked do_not_contact."
            ),
            proposed_action_text="Review the message — if it's a false positive, clear do_not_contact on the lead detail page.",
            proposed_action_payload={"kind": "open_lead", "lead_id": lead_id},
            confidence_pct=85,
            supersede_kind="opt_out",
        )
        logger.info(f"Follow-up engine: opt-out flagged for lead {lead_id}, paused {len(paused)} runs")
    except Exception as e:
        db.rollback()
        logger.error(f"on_opt_out_detected failed for {lead_id}: {e}")
    finally:
        db.close()


def on_delivery_status(ghl_message_id: str, status: str, error: str = "") -> None:
    """Called from the GHL message-status webhook.

    With MyCRMSim doing iMessage→SMS routing internally, the synchronous
    `_send_step` already chose the channel that succeeded — there's no
    second-tier fallback to perform here. We just record the failure
    against the originating run for audit + surface a thought on the
    Operator AI feed so admin can investigate.
    """
    if not ghl_message_id or not status:
        return
    if status.lower() not in ("failed", "undelivered", "rejected"):
        return

    db = get_db()
    try:
        # Find the FollowUpEvent that owns this message: by idempotency key
        # or provider message id first (sprint 2026-12-01), then the old scan.
        match = None
        direct = db.query(FollowUpEvent).filter(
            or_(FollowUpEvent.idempotency_key == ghl_message_id,
                FollowUpEvent.payload.like(f'%"ghl_message_id": "{ghl_message_id}"%')),
        ).order_by(FollowUpEvent.created_at.desc()).first()
        if direct is not None:
            try:
                match = (direct, json.loads(direct.payload or "{}"))
            except Exception:
                match = None
        events = [] if match else db.query(FollowUpEvent).filter(
            FollowUpEvent.event_type == "step_sent",
        ).order_by(FollowUpEvent.created_at.desc()).limit(200).all()
        for ev in events:
            try:
                p = json.loads(ev.payload or "{}")
            except Exception:
                continue
            if p.get("ghl_message_id") == ghl_message_id:
                match = (ev, p)
                break
        if not match:
            return
        ev, payload = match

        run = db.query(FollowUpRun).filter(FollowUpRun.id == ev.run_id).first()
        if not run:
            return
        lead = db.query(Lead).filter(Lead.id == run.lead_id).first()
        if not lead:
            return

        _log_event(db, run.id, "delivery_failed", {
            "step_position": payload.get("step_position"),
            "ghl_message_id": ghl_message_id,
            "failure_reason": error,
            "method": payload.get("method"),
            "idempotency_key": getattr(ev, "idempotency_key", None) or "",
        })
        lead.last_send_failure = f"Async delivery failure on {payload.get('method')}: {error[:120]}"
        db.commit()
        try:                                   # a number that can't take texts -> Closed lost (Alan 2026-12-13)
            from services import auto_lost
            auto_lost.on_send_failure(db, lead, error)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning(f"auto_lost on delivery failure failed for {lead.id}: {e}")

        publish_thought(
            source="followup",
            source_ref_id=lead.id,
            severity="medium",
            category="Follow-ups",
            title=f"Delivery failed (async) for {lead.contact_name or lead.id}",
            summary=(
                f"GHL reported a delivery failure for an earlier send.\n"
                f"Method: {payload.get('method')}\n"
                f"Error: {error}\n"
                f"With MyCRMSim handling iMessage/SMS fallback internally, this means BOTH channels failed."
            ),
            proposed_action_text="Open the lead and check the GHL conversation thread + outbound logs.",
            proposed_action_payload={"kind": "open_lead", "lead_id": lead.id},
            confidence_pct=75,
            supersede_kind="delivery_failed",
        )
    except Exception as e:
        db.rollback()
        logger.error(f"on_delivery_status failed: {e}")
    finally:
        db.close()


# -----------------------------------------------------------------------
# Pause-on-reply
# -----------------------------------------------------------------------

def backfill_stage_triggered_sequences() -> dict:
    """Periodic safety net: scan for leads currently sitting in a
    pipeline stage that triggers an active sequence, but with no run on
    that sequence ever started. Auto-enroll them.

    Why this exists: the primary enrollment path is real-time (engine's
    move_column action + poller stage-sync hook). But that misses leads
    who entered the stage BEFORE the sequence was activated, or during
    a deploy gap when the engine wasn't running. Without a backfill,
    those leads sit stranded.

    Scope is intentionally narrow:
      - Only `stage_entered:<id>` triggered sequences (P06 today)
      - Only leads where NO run on that seq has ever been created
        (active, paused, completed, or failed). One nurture per lead,
        per sequence — re-enrollment requires admin action.
      - Skips test leads and do_not_contact leads.

    Runs every ~4 weeks from the background loop. Returns a summary
    dict the loop logs."""
    summary = {
        "checked_sequences": 0,
        "leads_scanned": 0,
        "enrolled": 0,
        "skipped_already_enrolled": 0,
    }
    db = get_db()
    try:
        sequences = db.query(FollowUpSequence).filter(
            FollowUpSequence.active.is_(True),
            FollowUpSequence.trigger_event.like("stage_entered:%"),
        ).all()
        summary["checked_sequences"] = len(sequences)
        if not sequences:
            logger.info(f"Backfill tick: no stage-triggered sequences active; nothing to do")
            return summary

        for seq in sequences:
            stage_id = (seq.trigger_event or "")[len("stage_entered:"):].strip()
            if not stage_id:
                continue

            leads_in_stage = db.query(Lead).filter(
                Lead.ghl_pipeline_stage_id == stage_id,
                Lead.is_test.is_(False),
                Lead.do_not_contact.is_(False),
            ).all()
            summary["leads_scanned"] += len(leads_in_stage)

            for lead in leads_in_stage:
                # Strict "ever enrolled" check — no non-test run history
                # at all. Test runs are excluded (see has_ever_been_enrolled
                # for rationale).
                existing = db.query(FollowUpRun).filter(
                    FollowUpRun.lead_id == lead.id,
                    FollowUpRun.sequence_id == seq.id,
                    FollowUpRun.test_mode.is_(False),
                ).first()
                if existing:
                    summary["skipped_already_enrolled"] += 1
                    continue

                run_id = start_run(
                    lead.id, seq.id,
                    actor=f"backfill:stage_entered:{stage_id[:8]}",
                )
                if run_id:
                    summary["enrolled"] += 1
                    logger.info(
                        f"Backfill: enrolled lead {lead.id} ({lead.contact_name}) "
                        f"in '{seq.name}'"
                    )

        logger.info(f"Backfill tick complete: {summary}")
        return summary
    except Exception as e:
        logger.error(f"backfill_stage_triggered_sequences failed: {e}")
        return summary
    finally:
        db.close()


def has_ever_been_enrolled(db, lead_id: str, sequence_id: str) -> bool:
    """True if the lead has ANY non-test run history on this sequence —
    active, paused, completed, stopped, or failed. Once this returns True,
    no trigger (tag_added, stage_entered, lead_created) will start a new
    run for this (lead, sequence) combo. Admin can still manually
    re-enroll via /followups/sequences/{id}/restart/{lead_id}.

    Test-mode runs (started via Settings → Send test sequence) are
    explicitly excluded — admin firing a test against Fragne's lead
    must NOT block that lead from ever being auto-enrolled by a real
    trigger later. Otherwise testing the workflow against a real lead
    permanently breaks automation for that lead.

    This is the strongest possible safeguard against duplicate
    sequences — guarantees that no automated path can re-send the
    same cadence to the same customer. Trade-off is that legitimate
    re-engagement (returning leads) requires explicit admin action.
    The trade is worthwhile: customer-side duplicates are a much worse
    failure mode than "Olga clicks one extra button for a returning
    lead."

    Backfill paths for sequences activated AFTER leads were already in
    a matching state:
      - `stage_entered:*` sequences — covered by `backfill_stage_
        triggered_sequences` (4-week cadence loop, see main.py).
      - `tag_added:*` sequences — covered opportunistically by the GHL
        lead-poller at `services/poller.py:312` (60s cadence) when it
        re-scans tags on each known contact. Leads that aren't in any
        active GHL pipeline the poller iterates won't be caught — that
        edge is acceptable since dormant pipelines (DECLINED, CLOSED)
        are terminal anyway and U02 would have blocked enrollment."""
    return db.query(FollowUpRun).filter(
        FollowUpRun.lead_id == lead_id,
        FollowUpRun.sequence_id == sequence_id,
        FollowUpRun.test_mode.is_(False),
    ).first() is not None


def on_stage_entered(lead_id: str, new_stage_id: str) -> int:
    """Start every active sequence whose trigger_event is
    `stage_entered:<new_stage_id>` for this lead. Used for P06 Long Term
    Nurture (triggered by entry into the LTN stage) and any future
    stage-driven sequence.

    Idempotent — if a run on the same lead+sequence is already active
    or paused, the new one isn't started. Returns the count of new
    runs created.

    Wired into the engine's move_column action (catches our own
    end-of-flow moves) and the poller's stage-sync path (catches manual
    moves in GHL within 5 min). Paired with U02's stage-change guard
    which pauses runs for terminal stages."""
    if not new_stage_id:
        return 0
    db = get_db()
    started = 0
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return 0
        trigger = f"stage_entered:{new_stage_id}"
        sequences = (
            db.query(FollowUpSequence)
            .filter(
                FollowUpSequence.active.is_(True),
                FollowUpSequence.trigger_event == trigger,
            )
            .all()
        )
        for seq in sequences:
            if has_ever_been_enrolled(db, lead.id, seq.id):
                continue
            run_id = start_run(
                lead.id, seq.id,
                actor=f"trigger:stage_entered:{new_stage_id[:8]}",
            )
            if run_id:
                started += 1
        return started
    except Exception as e:
        db.rollback()
        logger.error(f"on_stage_entered failed for {lead_id} stage={new_stage_id}: {e}")
        return 0
    finally:
        db.close()


def on_lead_created(lead_id: str, brand: str = "") -> int:
    """Start every active sequence whose trigger_event matches the
    lead-created event. Two trigger forms are accepted:
      - `lead_created`           — every brand
      - `lead_created:<brand>`   — brand-specific (e.g. `lead_created:sterling`
                                   only fires for Sterling-pipeline leads)

    Called from the webhook intake path. Idempotent: if a run on the same
    sequence is already active or paused for this lead, it's skipped.

    Returns the count of sequences actually started."""
    brand_key = (brand or "").strip().lower()
    db = get_db()
    started = 0
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return 0
        sequences = (
            db.query(FollowUpSequence)
            .filter(FollowUpSequence.active.is_(True))
            .all()
        )
        # Sales sprint 2026-12-01: a dashboard-owned lead is followed up by
        # Sequence A/B (enroll()), never by the legacy P0/P01-style
        # lead_created sequences.
        dashboard_owned = (getattr(lead, "sales_owner", "") or "").strip().lower() == "dashboard"
        for seq in sequences:
            te = (seq.trigger_event or "").strip().lower()
            if not te.startswith("lead_created"):
                continue
            if dashboard_owned and not (seq.family or "").strip():
                continue
            # Accept "lead_created" (brand-agnostic) and "lead_created:<brand>".
            if te == "lead_created" or te == f"lead_created:{brand_key}":
                pass
            else:
                continue
            if has_ever_been_enrolled(db, lead.id, seq.id):
                continue
            actor = f"trigger:lead_created:{brand_key}" if brand_key else "trigger:lead_created"
            run_id = start_run(lead.id, seq.id, actor=actor)
            if run_id:
                started += 1
        return started
    except Exception as e:
        db.rollback()
        logger.error(f"on_lead_created failed for {lead_id} (brand={brand_key}): {e}")
        return 0
    finally:
        db.close()


def on_customer_reply(lead_id: str) -> None:
    """Pause all active runs for this lead when the customer replies
    (and it isn't an opt-out — opt-out is handled by on_opt_out_detected
    upstream, before this is called)."""
    db = get_db()
    try:
        # Sequence A / B runs (family set) never pause on a reply (sales
        # sprint 2026-12-01); see on_inbound_message. Legacy runs still do.
        runs = db.query(FollowUpRun).filter(
            FollowUpRun.lead_id == lead_id,
            FollowUpRun.status == "active",
            or_(FollowUpRun.family == "", FollowUpRun.family.is_(None)),
        ).all()
        if not runs:
            return
        for r in runs:
            r.status = "paused"
            r.paused_reason = "customer_replied"
            _log_event(db, r.id, "paused", {"reason": "customer_replied"})
        db.commit()
        logger.info(f"Follow-up engine: paused {len(runs)} run(s) for lead {lead_id} (customer replied)")
    except Exception as e:
        db.rollback()
        logger.error(f"on_customer_reply failed for {lead_id}: {e}")
    finally:
        db.close()


# -----------------------------------------------------------------------
# Manual operations (called from api/followups.py)
# -----------------------------------------------------------------------

# Long Term Nurture GHL stage ID — sourced from LeadsV2.tsx V2_STAGES.
# Used at the end of P1's Part 2 to bucket cold leads who never replied.
LONG_TERM_NURTURE_STAGE_ID = "d836628c-3094-4a63-b95a-8a5358d251d0"
# Estimate Sent GHL stage ID — set on P1 enrollment so the lead's GHL
# pipeline reflects reality even if Olga forgot to move them first.
ESTIMATE_SENT_STAGE_ID = "dc3600f2-009b-4075-95fa-786823131416"


def _p1_step_definitions() -> list[dict]:
    """Canonical step list for P1 — Part 1 (4 steps) + Part 2 (6 steps).
    Returned as plain dicts so the same definitions back both initial-seed
    and migrate-existing paths."""
    text1 = (
        "Hey {{customer_first_name}}, your estimate is in the link above! "
        "How soon are you looking to have the work done?"
    )
    text2 = (
        "Hey {{customer_first_name}}, Quick question- when you reviewed "
        "the estimate, were you leaning more toward the Signature Finish "
        "or the Legacy Finish?"
    )
    text3_variants = {
        "new": (
            "Hey {{customer_first_name}}, Amy here. Since your fence is still "
            "pretty new and has that golden glow, the Signature Finish is what "
            "most folks go with — it soaks into the grain and protects the wood "
            "from Houston humidity before the sun starts graying it out. Were "
            "you leaning that way, or thinking the Essential Seal?"
        ),
        "1-6 years": (
            "Hey {{customer_first_name}}, Amy here. Fences in the 1-6 year range "
            "are right in the sweet spot for staining. Wait too long and boards "
            "start warping or rotting — that's when repairs get expensive. The "
            "Signature Finish is what most folks in your spot go with since it "
            "seals the wood and locks in color. Are you leaning towards the "
            "Signature or Legacy?"
        ),
        "6-15 years": (
            "Hey {{customer_first_name}}, Amy here. Older fences don't have to "
            "mean replacement. We swap broken pickets and posts if needed, stain "
            "it, add 5-7 years of life — way cheaper than a $10-15k new fence. "
            "Legacy Finish covers the gray completely; Signature keeps some wood "
            "character. Want me to walk you through which fits?"
        ),
        "15+ years": (
            "Hey {{customer_first_name}}, Amy here. Older fences don't have to "
            "mean replacement. We swap broken posts & pickets, stain it, add 2-4 "
            "years of life — way cheaper than a $10-15k new fence. Legacy Finish "
            "covers the gray completely; Signature keeps some wood character. "
            "Want me to walk you through which fits?"
        ),
        "i don't know": (
            "Hey {{customer_first_name}}, Amy here. Just checking in — any thoughts "
            "on the estimate? Happy to walk through which package fits your fence best."
        ),
        "_default": (
            "Hey {{customer_first_name}}, Amy here. Just checking in — any thoughts "
            "on the estimate? Happy to walk through which package fits your fence best."
        ),
    }
    # Part 2 — kicks in after the "estimate-followup-continue" tag at the
    # end of Part 1. Stop-on-reply pauses the run anywhere it hits.
    text4 = (
        "Hey {{customer_first_name}}, I wanted to make sure your estimate "
        "didn't get lost in the shuffle. We have a few openings left this "
        "month if you'd like to get on the schedule!"
    )
    text5 = (
        "Hey {{customer_first_name}}, Amy here. Quick note — Houston humidity "
        "is brutal on untreated fence wood. Most pickets that go unstained "
        "start cupping or rotting within 2 summers, and replacement runs "
        "$10-15k. Staining is the cheap side of that math. Happy to walk "
        "through what's involved if you want."
    )
    text6 = (
        "{{customer_first_name}}, just wanted to share! here's a fence we "
        "just finished nearby. If you're still thinking about it, happy to "
        "answer any questions."
    )
    text7 = (
        "Hey {{customer_first_name}}, we're wrapping up our schedule for this "
        "month. After this I'll just check in once a month in case the timing "
        "works out better later. Want me to hold one of our last spots for you?"
    )

    return [
        # ── Part 1 ────────────────────────────────────────────────────
        # Step 0 — Move to ESTIMATE SENT stage on enrollment. Olga usually
        # moves the lead manually before tagging `estimate sent`, but this
        # makes the workflow self-correcting if she forgets.
        {
            "position": 0, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": ESTIMATE_SENT_STAGE_ID,
        },
        # Step 1 — Text 1, immediate (respects sequence 8AM-8PM window)
        {
            "position": 1, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "send_message", "message_template": text1,
        },
        # Step 2 — Text 2, wait 30 min
        {
            "position": 2, "delay_hours": 30, "wait_kind": "minutes",
            "action_kind": "send_message", "message_template": text2,
        },
        # Step 3 — Text 3, wait 1 calendar day, send 1:45-2:30 PM CT,
        # branched on fence_age
        {
            "position": 3, "delay_hours": 1, "wait_kind": "calendar_day",
            "window_start_hour": 13, "window_start_minute": 45,
            "window_end_hour": 14, "window_end_minute": 30,
            "action_kind": "send_message",
            "branch_field": "fence_age", "variants": text3_variants,
            "message_template": text3_variants["_default"],
        },
        # Step 4 — tag "estimate-followup-continue" (end of Part 1)
        {
            "position": 4, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "add_tag", "tag_value": "estimate-followup-continue",
        },
        # ── Part 2 ────────────────────────────────────────────────────
        # Step 5 — Text 4, wait 2 calendar days, send 6:30-7:00 PM CT
        {
            "position": 5, "delay_hours": 2, "wait_kind": "calendar_day",
            "window_start_hour": 18, "window_start_minute": 30,
            "window_end_hour": 19, "window_end_minute": 0,
            "action_kind": "send_message", "message_template": text4,
        },
        # Step 6 — Text 5, wait 3 calendar days, send 8:00-8:30 AM CT
        {
            "position": 6, "delay_hours": 3, "wait_kind": "calendar_day",
            "window_start_hour": 8, "window_start_minute": 0,
            "window_end_hour": 8, "window_end_minute": 30,
            "action_kind": "send_message", "message_template": text5,
        },
        # Step 7 — Text 6, wait 4 calendar days, send 3:30-4:00 PM CT
        {
            "position": 7, "delay_hours": 4, "wait_kind": "calendar_day",
            "window_start_hour": 15, "window_start_minute": 30,
            "window_end_hour": 16, "window_end_minute": 0,
            "action_kind": "send_message", "message_template": text6,
        },
        # Step 8 — Text 7, wait 4 calendar days, send 11:30 AM-12:00 PM CT
        {
            "position": 8, "delay_hours": 4, "wait_kind": "calendar_day",
            "window_start_hour": 11, "window_start_minute": 30,
            "window_end_hour": 12, "window_end_minute": 0,
            "action_kind": "send_message", "message_template": text7,
        },
        # Step 9 — tag "cold lead" (no reply across the full sequence)
        {
            "position": 9, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "add_tag", "tag_value": "cold lead",
        },
        # Step 10 — move to "Long Term Nurture" pipeline stage
        {
            "position": 10, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": LONG_TERM_NURTURE_STAGE_ID,
        },
    ]


def _build_step_row(seq_id: str, defn: dict) -> FollowUpStep:
    """Materialize a step definition dict into a FollowUpStep model row."""
    variants_dict = defn.get("variants") or {}
    return FollowUpStep(
        id=str(uuid.uuid4()),
        sequence_id=seq_id,
        position=int(defn["position"]),
        delay_hours=float(defn.get("delay_hours", 0)),
        wait_kind=str(defn.get("wait_kind", "hours")),
        window_start_hour=defn.get("window_start_hour"),
        window_start_minute=int(defn.get("window_start_minute", 0)),
        window_end_hour=defn.get("window_end_hour"),
        window_end_minute=int(defn.get("window_end_minute", 0)),
        channel="sms",
        action_kind=str(defn.get("action_kind", "send_message")),
        tag_value=str(defn.get("tag_value", "")),
        column_value=str(defn.get("column_value", "")),
        branch_field=str(defn.get("branch_field", "")),
        variants=json.dumps(variants_dict) if variants_dict else "{}",
        message_template=str(defn.get("message_template", "")),
        attachment_url=str(defn.get("attachment_url", "")),
        use_ai_personalization=False,
        created_at=_now(),
        updated_at=_now(),
    )


def seed_p1_sterling_estimate_sent() -> None:
    """Recreates Alan's GHL workflow 'P1: Sterling Estimate Sent' inside
    our engine. Migrates older seeded shapes forward as Alan's spec
    evolves. Customized sequences (created_by != system) are left alone.

    Current shape — 11 steps (Part 1 + Part 2):
      Step 0  — move to ESTIMATE SENT stage
      Part 1: Text 1 → wait 30 min → Text 2 → wait 1 day, 1:45-2:30 PM →
              Text 3 (branched on fence_age) → tag estimate-followup-continue
      Part 2: wait 2 days, 6:30-7:00 PM → Text 4 →
              wait 3 days, 8:00-8:30 AM → Text 5 →
              wait 4 days, 3:30-4:00 PM → Text 6 →
              wait 4 days, 11:30 AM-12:00 PM → Text 7 →
              tag "cold lead" → move to Long Term Nurture → END

    Stop conditions are global to the engine: customer reply → run pauses;
    do_not_contact → run pauses. Both already handled by on_customer_reply
    and the do_not_contact guard in _advance_run."""
    db = get_db()
    try:
        seq_name = "P1: Sterling Estimate Sent"
        defs = _p1_step_definitions()
        existing = db.query(FollowUpSequence).filter(FollowUpSequence.name == seq_name).first()

        if existing:
            current_steps = (
                db.query(FollowUpStep)
                .filter(FollowUpStep.sequence_id == existing.id)
                .order_by(FollowUpStep.position)
                .all()
            )
            is_seed_managed = (existing.created_by or "").startswith("system:")
            current_count = len(current_steps)
            already_has_move = (
                current_count > 0
                and (current_steps[0].action_kind or "") == "move_column"
                and (current_steps[0].column_value or "") == ESTIMATE_SENT_STAGE_ID
            )

            if not is_seed_managed:
                logger.info(
                    f"P1 sequence is admin-customized "
                    f"(created_by={existing.created_by or '?'}); skipping all migrations."
                )
                return
            if current_count == len(defs) and already_has_move:
                return  # already on the current shape
            if current_count in (4, 10) and not already_has_move:
                # Legacy shapes — Part 1 only (4 steps) OR Part 1 + Part 2
                # without the leading move_column (10 steps). Rebuild to
                # the current 11-step layout. Pause any active runs first
                # so their current_step pointers don't end up off-by-one.
                paused = 0
                for run in db.query(FollowUpRun).filter(
                    FollowUpRun.sequence_id == existing.id,
                    FollowUpRun.status == "active",
                ).all():
                    run.status = "paused"
                    run.paused_reason = "schema_migration"
                    _log_event(db, run.id, "paused", {"reason": "schema_migration"})
                    paused += 1
                db.query(FollowUpStep).filter(FollowUpStep.sequence_id == existing.id).delete()
                for defn in defs:
                    db.add(_build_step_row(existing.id, defn))
                existing.version = (existing.version or 1) + 1
                existing.updated_at = _now()
                db.commit()
                logger.info(
                    f"Migration: rebuilt P1 sequence {existing.id} "
                    f"({current_count} -> {len(defs)} steps; {paused} active runs paused)"
                )
                return
            logger.info(
                f"P1 sequence has unexpected shape "
                f"({current_count} steps, has_move_step={already_has_move}); "
                f"skipping migration to avoid clobbering."
            )
            return

        # Fresh install — create the whole sequence with all 11 steps.
        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=seq_name,
            description=(
                "Estimate-sent follow-up sequence — recreated from Alan's GHL "
                "workflows P04a + P04b. Triggered when the GHL contact gets the "
                "'estimate sent' tag. Opens by moving the lead to the ESTIMATE "
                "SENT stage (no-op if Olga already moved them), then 7 text "
                "touches across ~13 days, branched on fence age for Text 3. "
                "Ends by tagging cold leads and moving them to Long Term "
                "Nurture. Stop-on-reply pauses the run anywhere it hits."
            ),
            trigger_event="tag_added:estimate sent",
            pause_on_events="customer_replied",
            active=False,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:seed",
        )
        db.add(seq)
        for defn in defs:
            db.add(_build_step_row(seq_id, defn))

        db.commit()
        logger.info(f"Seeded P1 Sterling Estimate Sent sequence: {seq_id} ({len(defs)} steps, inactive — admin must enable)")
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed P1 sequence (non-fatal): {e}")
    finally:
        db.close()


# Cold-leads GHL stage ID (for the P0 timeout step).
COLD_LEADS_STAGE_ID = "0ca2e2a6-2990-4a5b-8ace-608393e39b5a"
# Address Follow Up stage — set on enrollment in P03 Address Confirmation.
ADDRESS_FOLLOW_UP_STAGE_ID = "86fd0197-38ee-4999-bd26-4cf175aeba6b"


def _p0_step_definitions() -> list[dict]:
    """Canonical step list for P0 Sterling Intake. 3 steps:
      0. Amy intro SMS (immediate, respects 8-8 window)
      1. Photo MMS, 15 seconds later (attachment_url initially empty —
         admin pastes the photo URL in the workflow editor before activation)
      2. 1-day timeout: if no reply, move to Cold Leads. Reply pauses the
         run via on_customer_reply, so this step only fires on no-response.
    """
    text1 = (
        "Hey {{customer_first_name}}, this is Amy with A&T's Pressure Washing & "
        "Fence Restoration — thanks for reaching out about your fence! I'll have "
        "your estimate ready shortly. To make sure I'm pulling the right property, "
        "can you confirm the full address (with city + ZIP)? Once I've got that, "
        "I'll send over pricing on Essential, Signature, and Legacy finishes so "
        "you can pick what fits."
    )
    text2 = "Btw this is a fence we just finished up nearby ^"

    return [
        # Step 0 — Amy intro SMS, immediate (window-guarded)
        {
            "position": 0, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "send_message", "message_template": text1,
        },
        # Step 1 — Photo MMS, 15 seconds after Step 0. Attachment URL is
        # empty by default; admin uploads the "fence we just finished
        # nearby" photo and pastes the URL in the workflow editor before
        # activating the sequence.
        {
            "position": 1, "delay_hours": 15, "wait_kind": "seconds",
            "action_kind": "send_message", "message_template": text2,
            "attachment_url": "",
        },
        # Step 2 — 24-hour no-reply timeout: bucket to Cold Leads. Reply
        # pauses the run via on_customer_reply, so this only fires when
        # the customer ignored both touches.
        {
            "position": 2, "delay_hours": 24, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": COLD_LEADS_STAGE_ID,
        },
    ]


def _p03_address_confirmation_step_definitions() -> list[dict]:
    """Canonical step list for P03 Address Confirmation. Triggered when
    Olga manually tags a lead `asking-for-address` (the tag-added webhook
    starts the sequence).

    Five customer-facing SMSes spaced over ~16 days, each with its own
    narrow send window (10-10:30 AM or 3-3:30 PM CT). If the customer
    never replies, ends by tagging `cold lead`, moving to Long Term
    Nurture, and pinging Alan + Olga. Customer reply pauses the run via
    on_customer_reply, so the later steps only fire on no-response."""
    sms1 = (
        "Hey {{customer_first_name}}! To get your free estimate put together, "
        "we measure your fence through Google Earth. We just need your home "
        "address and ZIP code. What's the best address for you?"
    )
    sms2 = (
        "Hey {{customer_first_name}}, just bumping this up — what's the best "
        "address for your fence staining estimate? Or if you'd rather, send "
        "me the linear footage of your fence and I can put together a "
        "general estimate that way."
    )
    sms3 = (
        "Hey {{customer_first_name}}, no rush — and if you're not comfortable "
        "sharing your address, just send me the linear footage of your fence "
        "and I can put together a general estimate that way."
    )
    sms4 = (
        "Hey {{customer_first_name}}, last try for this week — what's the "
        "address? Happy to circle back later if the timing's off, just want "
        "to make sure your estimate doesn't get stuck on my end."
    )
    sms5 = (
        "Hey {{customer_first_name}}, since I haven't heard back, I'll close "
        "out your estimate request for now. If you'd like to revisit, just "
        "shoot me your address anytime and I'll get the quote done. Take care!"
    )
    notify_body = (
        "Hey guys, {{customer_name}} never responded with their address. "
        "Give them a call — they're getting moved over to cold lead."
    )
    return [
        # Step 0 — Move to Address Follow Up stage immediately on enrollment
        {
            "position": 0, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": ADDRESS_FOLLOW_UP_STAGE_ID,
        },
        # Step 1 — SMS 1, immediate (within sequence default 8AM-8PM window)
        {
            "position": 1, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "send_message", "message_template": sms1,
        },
        # Step 2 — SMS 2, +2 calendar days, send between 10:00-10:30 AM CT
        {
            "position": 2, "delay_hours": 2, "wait_kind": "calendar_day",
            "window_start_hour": 10, "window_start_minute": 0,
            "window_end_hour": 10, "window_end_minute": 30,
            "action_kind": "send_message", "message_template": sms2,
        },
        # Step 3 — SMS 3, +2 calendar days, send between 3:00-3:30 PM CT
        {
            "position": 3, "delay_hours": 2, "wait_kind": "calendar_day",
            "window_start_hour": 15, "window_start_minute": 0,
            "window_end_hour": 15, "window_end_minute": 30,
            "action_kind": "send_message", "message_template": sms3,
        },
        # Step 4 — SMS 4, +3 calendar days, send between 10:00-10:30 AM CT
        {
            "position": 4, "delay_hours": 3, "wait_kind": "calendar_day",
            "window_start_hour": 10, "window_start_minute": 0,
            "window_end_hour": 10, "window_end_minute": 30,
            "action_kind": "send_message", "message_template": sms4,
        },
        # Step 5 — SMS 5 (graceful exit), +7 calendar days, 10:00-10:30 AM CT
        {
            "position": 5, "delay_hours": 7, "wait_kind": "calendar_day",
            "window_start_hour": 10, "window_start_minute": 0,
            "window_end_hour": 10, "window_end_minute": 30,
            "action_kind": "send_message", "message_template": sms5,
        },
        # Step 6 — Tag cold lead
        {
            "position": 6, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "add_tag", "tag_value": "cold lead",
        },
        # Step 7 — Move to Long Term Nurture stage
        {
            "position": 7, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": LONG_TERM_NURTURE_STAGE_ID,
        },
        # Step 8 — Internal notification to Alan + Olga
        {
            "position": 8, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "notify_internal", "message_template": notify_body,
        },
    ]


def seed_p03_address_confirmation() -> None:
    """Recreates Alan's GHL workflow 'P03: Address Confirmation' inside
    our engine. Triggered when Olga manually adds the `asking-for-address`
    tag to a lead in GHL.

    Idempotent — only seeds on first boot. Inactive by default; admin
    flips it on after reviewing the message bodies and confirming with
    Alan.

    Flow:
      Step 0 — move to Address Follow Up stage
      Step 1 — SMS 1 (Address Ask), immediate
      Step 2 — SMS 2 (Friendly bump), +2d @ 10:00-10:30 AM
      Step 3 — SMS 3 (Linear footage alt), +2d @ 3:00-3:30 PM
      Step 4 — SMS 4 (Last try this week), +3d @ 10:00-10:30 AM
      Step 5 — SMS 5 (Graceful exit), +7d @ 10:00-10:30 AM
      Step 6 — tag `cold lead`
      Step 7 — move to Long Term Nurture stage
      Step 8 — notify Alan + Olga

    Reply branching is handled by services/reply_handlers.py P03-REPLY
    (already shipped). Customer reply pauses this run via on_customer_reply
    so the later no-response steps don't fire."""
    db = get_db()
    try:
        seq_name = "P03: Address Confirmation"
        existing = db.query(FollowUpSequence).filter(FollowUpSequence.name == seq_name).first()
        if existing:
            return

        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=seq_name,
            description=(
                "Address-confirmation sequence — recreated from Alan's GHL "
                "workflow 'P03: Address Confirmation'. Triggered when Olga "
                "tags a lead `asking-for-address` in GHL. Five SMSes spaced "
                "across ~16 days, each in its own narrow send window. Ends "
                "by tagging cold lead, moving to Long Term Nurture, and "
                "pinging Alan + Olga. Customer reply pauses the run via "
                "the existing reply-paused hook; P03-REPLY (in "
                "services/reply_handlers.py) handles the per-state side "
                "effects."
            ),
            trigger_event="tag_added:asking-for-address",
            pause_on_events="customer_replied",
            active=False,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:seed",
        )
        db.add(seq)
        for defn in _p03_address_confirmation_step_definitions():
            db.add(_build_step_row(seq_id, defn))

        db.commit()
        logger.info(
            f"Seeded P03 Address Confirmation sequence: {seq_id} "
            f"(9 steps, inactive — admin must enable after review)"
        )
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed P03 sequence (non-fatal): {e}")
    finally:
        db.close()


def _p06_long_term_nurture_step_definitions() -> list[dict]:
    """Canonical 8-step layout for P06 Long Term Nurture. ~349-day
    nurture cadence with calendar_day waits — first message is 28 days
    after entry to LTN, last team-ping is ~year+ out.

    All sends use the sequence-default 8 AM-8 PM CT window. calendar_day
    snapping fires every message at 8:00 AM local on its target date;
    admin can narrow per-step windows in the editor if a specific time
    of day is preferred (Alan's GHL spec doesn't specify any).
    """
    sms1 = (
        "Hey! This is Amy with A&T's Fence Staining 👋 Just wanted to "
        "reach out again, fence staining is usually something people "
        "circle back to when the timing feels right. If you ever want "
        "to talk it through, I'm here."
    )
    sms2 = (
        "Hey {{customer_first_name}} hope you're well. Just wanted to "
        "mention we're currently offering 20% off fence staining for a "
        "limited time. If that helps make the timing work, feel free "
        "to text me back anytime 👍"
    )
    sms3 = (
        "Hey {{customer_first_name}}! Quick tip! untreated fences "
        "typically need full replacement after 10-12 years, but staining "
        "and replacing a few boards (if needed) can extend the life 15+ "
        "years. If you want a quick updated estimate, just shoot me a text!"
    )
    sms4 = (
        "Hey {{customer_first_name}}, just finished a fence staining job "
        "near your area and the homeowner loved the results. If you'd "
        "like to see before/after photos or get an updated quote, just "
        "text me back!"
    )
    sms5 = (
        "Hey {{customer_first_name}}, just checking — is fence staining "
        "still on your radar, or have you gone a different direction? "
        "Either way, no worries at all!"
    )
    sms6 = (
        "Hey {{customer_first_name}}, it's Amy with A&T's Fence Staining! "
        "Just wanted to check in — we've been booking up fast this "
        "season. If you want to get on the schedule before things fill "
        "up, just text me back and I'll get you a fresh quote!"
    )
    sms7 = (
        "Hey {{customer_first_name}}, it's been a while! If your fence "
        "is still untreated, it's not too late — we'd love to help you "
        "protect it before more weather damage sets in. Want me to send "
        "over an updated estimate?"
    )
    notify_body = (
        "CALL LEAD! they never responded to COLD LEAD\n\n{{customer_name}}"
    )
    return [
        # Step 0 — SMS 1, +28d
        {
            "position": 0, "delay_hours": 28, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms1,
        },
        # Step 1 — SMS 2 (20% off), +7d
        {
            "position": 1, "delay_hours": 7, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms2,
        },
        # Step 2 — SMS 3 (untreated fence tip), +14d
        {
            "position": 2, "delay_hours": 14, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms3,
        },
        # Step 3 — SMS 4 (recent nearby job), +30d
        {
            "position": 3, "delay_hours": 30, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms4,
        },
        # Step 4 — SMS 5 (still on radar?), +30d
        {
            "position": 4, "delay_hours": 30, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms5,
        },
        # Step 5 — SMS 6 (booking up), +60d
        {
            "position": 5, "delay_hours": 60, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms6,
        },
        # Step 6 — SMS 7 (weather damage), +90d
        {
            "position": 6, "delay_hours": 90, "wait_kind": "calendar_day",
            "action_kind": "send_message", "message_template": sms7,
        },
        # Step 7 — internal notify (final, +90d after SMS 7)
        {
            "position": 7, "delay_hours": 90, "wait_kind": "calendar_day",
            "action_kind": "notify_internal", "message_template": notify_body,
        },
    ]


def seed_p06_long_term_nurture() -> None:
    """Recreates Alan's GHL workflow 'P06: Long Term Nurture' inside our
    engine. Triggered when a lead enters the LONG TERM NURTURE pipeline
    stage (via U01, P1 end, P03 end, or a manual move in GHL).

    Idempotent — only seeds on first boot. Inactive by default; admin
    flips it on after reviewing the message bodies.

    Flow (8 steps, ~349 days total):
      Step 0 — SMS 1 (general check-in),       +28d
      Step 1 — SMS 2 (20% off promo),          +7d
      Step 2 — SMS 3 (untreated fence tip),   +14d
      Step 3 — SMS 4 (recent nearby job),     +30d
      Step 4 — SMS 5 (still on radar?),       +30d
      Step 5 — SMS 6 (booking up fast),       +60d
      Step 6 — SMS 7 (weather damage),        +90d
      Step 7 — internal team ping ("CALL LEAD"), +90d

    Customer reply pauses the run via on_customer_reply. The first step
    of LTN coming in 28 days after entry means most replies happen
    elsewhere first (P03-REPLY, P04-REPLY) — by the time P06's first
    SMS fires, the lead has been cold for nearly a month."""
    db = get_db()
    try:
        seq_name = "P06: Long Term Nurture"
        existing = db.query(FollowUpSequence).filter(FollowUpSequence.name == seq_name).first()
        if existing:
            return

        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=seq_name,
            description=(
                "Long-term nurture cadence — recreated from Alan's GHL "
                "workflow 'P06: Long Term Nurture'. Triggered when a lead "
                "enters the LONG TERM NURTURE pipeline stage. 7 SMS touches "
                "spread across ~349 days, ending with an internal team "
                "ping to call the lead manually if they never responded.\n\n"
                "Stop-on-reply pauses the run anywhere it hits — customer "
                "engagement triggers the existing reply-handler flow."
            ),
            trigger_event=f"stage_entered:{LONG_TERM_NURTURE_STAGE_ID}",
            pause_on_events="customer_replied",
            active=False,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:seed",
        )
        db.add(seq)
        for defn in _p06_long_term_nurture_step_definitions():
            db.add(_build_step_row(seq_id, defn))

        db.commit()
        logger.info(
            f"Seeded P06 Long Term Nurture sequence: {seq_id} "
            f"(8 steps, inactive — admin must review + enable)"
        )
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed P06 sequence (non-fatal): {e}")
    finally:
        db.close()


def seed_u01_manual_move_to_ltn() -> None:
    """Recreates Alan's GHL workflow 'U01: Manual Move to LTN'. A 1-step
    utility — when any source adds the `cold lead` tag to a contact,
    the lead is moved to the LONG TERM NURTURE pipeline stage.

    Trigger sources (any of these fires U01):
      - Olga manually tags a stuck lead `cold lead` in GHL
      - P1 Sterling Estimate Sent end-of-flow tag
      - P03 Address Confirmation end-of-flow tag
      - Any future workflow that ends with a cold-lead tag

    Strict no-duplicate rule (Option C): U01 fires AT MOST ONCE per lead.
    Once a lead has any non-test U01 run on record (active, paused,
    completed, stopped, or failed), re-tagging `cold lead` is a no-op.
    Re-engagement requires admin to call the restart-sequence endpoint
    explicitly. This protects against re-tag loops (e.g. P1 step 9 tags
    `cold lead`, the GHL tag webhook fires U01, then P1 step 10 also
    moves to LTN — only one of those should fire; the second is silently
    blocked).

    Active by default — Olga relies on this to bucket leads without
    having to manually move them in GHL. Toggle off via the editor if
    Alan wants to staff a different cold-lead handoff."""
    db = get_db()
    try:
        seq_name = "U01: Manual Move to LTN"
        existing = db.query(FollowUpSequence).filter(FollowUpSequence.name == seq_name).first()
        if existing:
            return

        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=seq_name,
            description=(
                "Single-step utility — moves the lead to the LONG TERM "
                "NURTURE pipeline stage when the `cold lead` tag is added "
                "to the GHL contact.\n\n"
                "Fires from any source: Olga tagging a stuck lead manually, "
                "P1 Sterling Estimate Sent's end tag, P03 Address "
                "Confirmation's end tag, or any future workflow that ends "
                "with a cold-lead tag.\n\n"
                "Strict no-duplicate rule: U01 fires at most once per lead. "
                "Re-tagging `cold lead` after the first run is a no-op "
                "(protects against tag re-fire loops between sibling "
                "workflows). Admin can manually re-enroll via the "
                "restart-sequence endpoint if needed.\n\n"
                "Active by default. Toggle off if Alan wants a different "
                "cold-lead handoff."
            ),
            trigger_event="tag_added:cold lead",
            pause_on_events="",  # no customer-reply pause — internal-only step
            active=True,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:seed",
        )
        db.add(seq)
        # Step 0 — move to LONG TERM NURTURE. Window-exempt (action_kind
        # move_column already skips the send-window guard).
        db.add(_build_step_row(seq_id, {
            "position": 0, "delay_hours": 0, "wait_kind": "hours",
            "action_kind": "move_column", "column_value": LONG_TERM_NURTURE_STAGE_ID,
        }))

        db.commit()
        logger.info(f"Seeded U01 Manual Move to LTN sequence: {seq_id} (1 step, ACTIVE)")
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed U01 sequence (non-fatal): {e}")
    finally:
        db.close()


def seed_p0_sterling_intake() -> None:
    """Recreates Alan's GHL workflow 'P01 New Lead Intake' inside our
    engine. Idempotent — only seeds on first boot. Inactive by default;
    admin must (a) upload the fence photo to Supabase Storage and paste
    the URL into Step 1's attachment_url field, then (b) toggle the
    sequence active in the workflow editor.

    Flow (3 steps):
      Step 0 — Amy intro SMS (immediate, 8AM-8PM window)
      Step 1 — Photo MMS, +15 seconds
      Step 2 — +24 hours, no reply → move to Cold Leads

    Reply branching is handled outside this sequence by the reply-handler
    dispatcher (services/reply_handlers.py): on customer reply, the run
    pauses and the dispatcher moves the lead to HOT LEAD_SEND ESTIMATE.

    Trigger: `lead_created:sterling` — fires for every new lead in the
    Sterling sub-brand (Cypress + Woodlands locations)."""
    db = get_db()
    try:
        seq_name = "P0: Sterling Intake"
        existing = db.query(FollowUpSequence).filter(FollowUpSequence.name == seq_name).first()
        if existing:
            return

        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name=seq_name,
            description=(
                "New-lead intake sequence — recreated from Alan's GHL "
                "workflow 'P01 New Lead Intake (FB Form)'. Triggered on "
                "new Sterling lead creation. Two-touch open with a 15-second "
                "gap (psychological pacing), then a 24-hour timeout that "
                "buckets unresponsive leads to Cold Leads. Reply branching "
                "lives in services/reply_handlers.py — customer reply → "
                "HOT LEAD_SEND ESTIMATE + notify Olga/Alan.\n\n"
                "Before activating: upload the 'fence we just finished up "
                "nearby' photo to Supabase Storage, then paste the public "
                "URL into Step 1's attachment_url in the workflow editor."
            ),
            trigger_event="lead_created:sterling",
            pause_on_events="customer_replied",
            active=False,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:seed",
        )
        db.add(seq)
        for defn in _p0_step_definitions():
            db.add(_build_step_row(seq_id, defn))

        db.commit()
        logger.info(
            f"Seeded P0 Sterling Intake sequence: {seq_id} (3 steps, inactive "
            f"— admin must paste the photo URL into Step 1 and flip active before it runs)"
        )
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed P0 sequence (non-fatal): {e}")
    finally:
        db.close()


# ---------------------------------------------------------------------------
# External-workflow shells
# ---------------------------------------------------------------------------
# Some migrated GHL workflows don't fit the FollowUpStep model — they're
# synchronous one-shot handlers running off webhook hooks (P02a-d ad
# attribution, P03-REPLY address-reply catcher). We seed read-only shell
# sequences for them so admin sees the full inventory in the workflow
# editor — same visibility as in GHL — and the `active` flag on the shell
# acts as a kill-switch the handler queries before firing.
#
# These shells have no FollowUpStep rows. Editing them in the workflow
# editor changes only the name/description/active. The actual logic
# lives in services/ad_attribution.py and services/reply_handlers.py.

EXTERNAL_WORKFLOW_P02_NAMES = {
    'ad from "see this grey"': "P02a Ad Tag — See This Grey",
    'ad from "walk outside"':  "P02b Ad Tag — Walk Outside",
    "ad from premium 1":       "P02c Ad Tag — Premium 1",
    "ad from premium 2":       "P02d Ad Tag — Premium 2",
}
EXTERNAL_WORKFLOW_P03_REPLY_NAME = "P03-REPLY Address Reply Catcher"
EXTERNAL_WORKFLOW_P04_REPLY_NAME = "P04-REPLY Estimate Reply Catcher"
EXTERNAL_WORKFLOW_P06_REPLY_NAME = "P06-REPLY LTN Reply Catcher"
EXTERNAL_WORKFLOW_U02_NAME = "U02 Stop Workflows in Terminal Stages"

# Canonical name → trigger_event map. The trigger_event is the IMMUTABLE
# lookup key for shell rows — admin can rename a shell in the workflow
# editor without breaking the kill-switch query. Keep this map in sync
# with the seed calls below.
EXTERNAL_WORKFLOW_TRIGGERS: dict[str, str] = {
    "P02a Ad Tag — See This Grey":    "external:form_submitted:see_this_grey",
    "P02b Ad Tag — Walk Outside":     "external:form_submitted:walk_outside",
    "P02c Ad Tag — Premium 1":        "external:form_submitted:premium_1",
    "P02d Ad Tag — Premium 2":        "external:form_submitted:premium_2",
    EXTERNAL_WORKFLOW_P03_REPLY_NAME: "external:customer_replied_with_tag:asking-for-address",
    EXTERNAL_WORKFLOW_P04_REPLY_NAME: "external:customer_replied_with_tag:estimate sent",
    EXTERNAL_WORKFLOW_P06_REPLY_NAME: "external:customer_replied_with_tag:cold lead",
    EXTERNAL_WORKFLOW_U02_NAME:       "external:pipeline_stage_changed:terminal",
}


def is_external_workflow_active(name: str) -> bool:
    """Kill-switch query used by external handlers (ad_attribution,
    reply_handlers). Returns True if the shell whose trigger_event
    matches `name`'s canonical entry is active, OR if no row exists yet
    (fail-open during first deploy before seeding has happened). Returns
    False only when admin has explicitly toggled the shell off.

    Looks up by trigger_event (immutable) instead of by name (mutable) —
    if admin renames the shell to 'U02 (disabled)' in the editor to try
    to disable it, the kill-switch still finds the row by trigger_event
    and correctly reports its `active` flag. The intuitive "rename to
    disable" UX move no longer silently bypasses the guard."""
    trigger = EXTERNAL_WORKFLOW_TRIGGERS.get(name)
    if not trigger:
        # Unknown shell name (not in our map) — fail-open so handler runs.
        # Caller passed a name we don't recognize; nothing to disable.
        return True
    db = get_db()
    try:
        seq = db.query(FollowUpSequence).filter(
            FollowUpSequence.trigger_event == trigger
        ).first()
        if seq is None:
            return True  # not seeded yet — fail-open
        return bool(seq.active)
    except Exception as e:
        logger.warning(f"is_external_workflow_active({name!r}) failed: {e}")
        return True
    finally:
        db.close()


def _seed_external_workflow_shell(
    name: str, description: str, trigger_event: str, active: bool = True
) -> None:
    """Upsert a read-only shell sequence keyed by `trigger_event`.

    Behavior:
      - First deploy: insert a fresh row with the supplied fields.
      - Re-deploy: if a row with this `trigger_event` already exists,
        sync `name` and `description` to the latest code values. This
        lets us evolve the admin-facing copy (e.g. U02's terminal-stage
        list) without requiring a manual DB edit on the live system.
      - The `active` flag is NEVER touched on re-deploy — admin's toggle
        intent wins over the seed default (e.g. they may have turned
        P02b off intentionally; redeploying shouldn't flip it back on).

    Lookup is by `trigger_event` (immutable code constant) so admin
    renames in the editor don't cause us to create duplicate rows.

    Marked `created_by="system:external"` so future engine work can
    recognize and skip these (e.g. the run-completion notifier wouldn't
    ever fire for a shell since no run can be started against it)."""
    db = get_db()
    try:
        existing = (
            db.query(FollowUpSequence)
            .filter(FollowUpSequence.trigger_event == trigger_event)
            .first()
        )
        if existing:
            changed = False
            if existing.name != name:
                existing.name = name
                changed = True
            if (existing.description or "") != description:
                existing.description = description
                changed = True
            if changed:
                existing.updated_at = _now()
                db.commit()
                logger.info(f"Refreshed external workflow shell: {name}")
            return
        db.add(FollowUpSequence(
            id=str(uuid.uuid4()),
            name=name,
            description=description,
            trigger_event=trigger_event,
            pause_on_events="",
            active=active,
            version=1,
            send_window_start_hour=8,
            send_window_end_hour=20,
            timezone="America/Chicago",
            created_at=_now(),
            updated_at=_now(),
            created_by="system:external",
        ))
        db.commit()
        logger.info(f"Seeded external workflow shell: {name}")
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed external shell {name!r} (non-fatal): {e}")
    finally:
        db.close()


def seed_external_workflow_shells() -> None:
    """Surface the migrated GHL workflows that don't fit the FollowUpStep
    model — P02a-d (ad attribution) and P03-REPLY (address reply catcher)
    — as read-only shell sequences in the workflow editor. Admin can
    toggle each one off to disable the underlying handler."""
    # P02a-d — one shell per ad creative tag
    _seed_external_workflow_shell(
        name="P02a Ad Tag — See This Grey",
        description=(
            "Tags the GHL contact with `ad from \"see this grey\"` when a "
            "Facebook lead form with name `FENCE REVIVE-FULL DETAIL -GREY - "
            "SEE THIS GREY AD 5/11/2026-copy` is submitted.\n\n"
            "Runs synchronously after lead intake — actual logic lives in "
            "services/ad_attribution.py. Toggle Active off to disable the "
            "handler. Form name + tag are edited in code, not here."
        ),
        trigger_event="external:form_submitted:see_this_grey",
    )
    _seed_external_workflow_shell(
        name="P02b Ad Tag — Walk Outside",
        description=(
            "Tags the GHL contact with `ad from \"walk outside\"` when a "
            "Facebook lead form with name `FENCE REVIVE-FULL DETAIL -GREY - "
            "WALK OUTSIDE AD 5/11/2026` is submitted.\n\n"
            "Runs synchronously after lead intake — actual logic lives in "
            "services/ad_attribution.py. Toggle Active off to disable the "
            "handler. Form name + tag are edited in code, not here."
        ),
        trigger_event="external:form_submitted:walk_outside",
    )
    _seed_external_workflow_shell(
        name="P02c Ad Tag — Premium 1",
        description=(
            "Tags the GHL contact with `ad from premium 1` when a Facebook "
            "lead form with name `FENCE REVIVE-FULL DETAIL -PREMIUM AD "
            "5/11/2026` is submitted.\n\n"
            "Runs synchronously after lead intake — actual logic lives in "
            "services/ad_attribution.py. Toggle Active off to disable the "
            "handler. Form name + tag are edited in code, not here."
        ),
        trigger_event="external:form_submitted:premium_1",
    )
    _seed_external_workflow_shell(
        name="P02d Ad Tag — Premium 2",
        description=(
            "Tags the GHL contact with `ad from premium 2` when a Facebook "
            "lead form with name `FENCE REVIVE-FULL DETAIL -PREMIUM 2 AD "
            "5/11/2026-` is submitted.\n\n"
            "Runs synchronously after lead intake — actual logic lives in "
            "services/ad_attribution.py. Toggle Active off to disable the "
            "handler. Form name + tag are edited in code, not here."
        ),
        trigger_event="external:form_submitted:premium_2",
    )
    # P03-REPLY — fires when a customer tagged `asking-for-address` replies
    _seed_external_workflow_shell(
        name=EXTERNAL_WORKFLOW_P03_REPLY_NAME,
        description=(
            "When a contact tagged `asking-for-address` replies AND isn't "
            "already tagged `responded to address`, this handler:\n"
            "  1. Tags the contact `responded to address`\n"
            "  2. Moves the lead to the `Responded to Address Follow Up` stage\n"
            "  3. Notifies Olga (WhatsApp) and Alan (SMS) with the "
            "'replied to address' alert\n\n"
            "Runs synchronously on inbound message webhook — actual logic "
            "lives in services/reply_handlers.py. Toggle Active off to "
            "disable the handler."
        ),
        trigger_event="external:customer_replied_with_tag:asking-for-address",
    )
    # P04-REPLY — fires when a customer tagged `estimate sent` replies
    _seed_external_workflow_shell(
        name=EXTERNAL_WORKFLOW_P04_REPLY_NAME,
        description=(
            "When a contact tagged `estimate sent` replies AND isn't "
            "already tagged `replied to estimate`, this handler:\n"
            "  1. Tags the contact `replied to estimate`\n"
            "  2. Moves the lead to the `RESPONDED TO ESTIMATE` stage\n"
            "  3. SMS Alan + WhatsApp Olga with a 🔥 'they responded' alert "
            "containing their reply text\n\n"
            "The existing on_customer_reply hook already pauses any active "
            "P1 Sterling Estimate Sent runs, which covers Alan's "
            "'Remove from Workflow: P04a/P04b' step from the GHL spec.\n\n"
            "Runs synchronously on inbound message webhook — actual logic "
            "lives in services/reply_handlers.py. Toggle Active off to "
            "disable the handler."
        ),
        trigger_event="external:customer_replied_with_tag:estimate sent",
    )
    # P06-REPLY — fires when a customer tagged `cold lead` replies
    _seed_external_workflow_shell(
        name=EXTERNAL_WORKFLOW_P06_REPLY_NAME,
        description=(
            "When a contact tagged `cold lead` replies AND isn't already "
            "tagged `replied to long term nurture`, this handler:\n"
            "  1. Tags the contact `replied to long term nurture`\n"
            "  2. Moves the lead to the `Responded to long term nurture` "
            "stage\n"
            "  3. SMS Alan + WhatsApp Olga with the spec's 🔥 alert body\n\n"
            "The existing on_customer_reply hook already pauses any active "
            "P06: Long Term Nurture run, covering the spec's "
            "'Remove from Workflow: P06' step.\n\n"
            "Runs synchronously on inbound message webhook — actual logic "
            "lives in services/reply_handlers.py. Toggle Active off to "
            "disable the handler."
        ),
        trigger_event="external:customer_replied_with_tag:cold lead",
    )
    # U02 — pauses all active runs on the lead when it enters a terminal
    # pipeline stage
    _seed_external_workflow_shell(
        name=EXTERNAL_WORKFLOW_U02_NAME,
        description=(
            "Stops all active follow-up runs on a lead when its GHL "
            "pipeline stage transitions to one of:\n"
            "  • DECLINED ESTIMATE\n"
            "  • Top Priority-Responded to Estimate\n"
            "  • DEAL CLOSED & NOT SCHEDULED\n"
            "  • CLOSED & SCHEDULED\n"
            "  • Cold Leads (Never answered)\n\n"
            "Triggered from two surfaces: (a) the follow-up engine's "
            "move_column action whenever WE move a lead, and (b) the "
            "5-min GHL poller when Olga or Alan moves a lead manually "
            "in GHL.\n\n"
            "Actual logic lives in services/terminal_stage_guard.py. "
            "Toggle Active off to disable the guard. The terminal stage "
            "list is in code — edit there to add/remove stages."
        ),
        trigger_event="external:pipeline_stage_changed:terminal",
    )


def seed_test_sequence() -> None:
    """Idempotent — creates a single test sequence on first boot so admin
    has something to fire from the Settings page. Inactive by default;
    admin flips it on when ready to test."""
    db = get_db()
    try:
        existing = db.query(FollowUpSequence).filter(
            FollowUpSequence.name == "iMessage → SMS fallback test"
        ).first()
        if existing:
            return
        seq_id = str(uuid.uuid4())
        seq = FollowUpSequence(
            id=seq_id,
            name="iMessage → SMS fallback test",
            description=(
                "Single-message test. Sends one message via the configured "
                "iMessage number; if delivery fails, falls back to SMS. "
                "Use Settings → Follow-up Engine → 'Send test sequence' "
                "to fire it against Fragne's lead."
            ),
            trigger_event="",  # manual only
            pause_on_events="customer_replied",
            active=False,
            version=1,
            created_at=_now(),
            updated_at=_now(),
            created_by="system",
        )
        db.add(seq)
        db.add(FollowUpStep(
            id=str(uuid.uuid4()),
            sequence_id=seq_id,
            position=0,
            delay_hours=0,  # fire immediately when run starts
            channel="sms",
            message_template=(
                "Hey {{customer_first_name}}, this is the A&T's Fence Staining "
                "test message — if you got this on blue, iMessage is working. "
                "If you got it on green, the SMS fallback fired. Either way, "
                "the system is alive."
            ),
            use_ai_personalization=False,
            created_at=_now(),
            updated_at=_now(),
        ))
        db.commit()
        logger.info(f"Seeded test follow-up sequence: {seq_id}")
    except Exception as e:
        db.rollback()
        logger.warning(f"Failed to seed test sequence (non-fatal): {e}")
    finally:
        db.close()


def start_run(lead_id: str, sequence_id: str, *, actor: str = "manual:system", test_mode: bool = False) -> Optional[str]:
    """Create a new active run. Returns run_id (or None on validation failure)."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return None
        seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == sequence_id).first()
        if not seq:
            return None
        # First step's delay + window schedule the first send.
        first_step = (
            db.query(FollowUpStep)
            .filter(FollowUpStep.sequence_id == seq.id, FollowUpStep.position == 0)
            .first()
        )
        if first_step:
            next_due = _compute_next_due_at(
                _now_dt(), first_step, seq, ignore_window=test_mode,
            )
        else:
            next_due = _now()
        run_id = str(uuid.uuid4())
        run = FollowUpRun(
            id=run_id,
            lead_id=lead_id,
            sequence_id=sequence_id,
            current_step=0,
            status="active",
            paused_reason="",
            next_due_at=next_due,
            last_sent_at="",
            started_at=_now(),
            started_by=actor,
            test_mode=test_mode,
        )
        db.add(run)
        _log_event(db, run_id, "started", {"sequence_id": sequence_id, "test_mode": test_mode}, actor=actor)
        db.commit()
        return run_id
    except Exception as e:
        db.rollback()
        logger.error(f"start_run failed for lead={lead_id} seq={sequence_id}: {e}")
        return None
    finally:
        db.close()
