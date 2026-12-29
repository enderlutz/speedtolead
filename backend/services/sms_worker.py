"""
SMS Queue Worker — processes scheduled SMS messages.
Polls every 30 seconds for messages where send_at <= now and status == 'pending'.
"""
from __future__ import annotations
import logging
import time
import clock
from datetime import datetime, timezone
from database import get_db, SmsQueue, Lead
from services.ghl import send_sms
from services.activity_log import log_event
from services.event_bus import publish

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
EXPIRED_PRESET = "Houston closing time passed. Review this estimate before sending again."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def same_day_block_reason(db, lead, send_before: str) -> str:
    """Recheck the original closing deadline and SMS preferences at delivery."""
    from services.eligibility import can_send

    deadline = clock.parse_iso(send_before)
    if not deadline or clock.now_utc() >= deadline:
        return EXPIRED_PRESET
    if not lead or not lead.ghl_contact_id or not lead.contact_phone or lead.pipeline_version == "v1":
        return "Check the recipient before sending this estimate."
    allowed, why = can_send(db, lead, "sms", automated=False)
    return "" if allowed else (why or "SMS blocked by customer preferences")


def _run_deferred_followups(db, msg, lead) -> None:
    """Applies the GHL tag and sends the email copy, once the estimate is out.

    Held back at schedule time on purpose: the tag starts the follow-up
    automations, so firing it early chased customers about an estimate they
    had not been sent. Failures here are logged, never raised — the estimate
    itself has already gone, and that is the part that matters.
    """
    if not lead or not lead.ghl_contact_id:
        return
    from database import Estimate
    from services.ghl import add_contact_tag

    # A dashboard-owned lead is followed up by the dashboard, never by GHL's
    # "estimate sent" tag workflows (sprint 2026-12-01). Re-checked here, at
    # send time, because ownership can change after the text was queued.
    if getattr(msg, "apply_tag", False) and _dashboard_owned(lead):
        log_event(msg.lead_id, "estimate_sent_tag_skipped",
                  "'Estimate sent' tag not applied: the dashboard follows up this lead")
    elif getattr(msg, "apply_tag", False):
        try:
            from api.estimates import _estimate_sent_tag

            add_contact_tag(lead.ghl_contact_id, _estimate_sent_tag(lead), lead.ghl_location_id or None)
            log_event(msg.lead_id, "estimate_sent_tag_applied",
                      "'Estimate sent' tag applied now the scheduled estimate has gone out")
        except Exception as e:
            logger.error(f"SMS worker: could not apply tag for lead {msg.lead_id}: {e}")

    if getattr(msg, "also_email", False):
        try:
            from api.estimates import _send_estimate_email_copy

            est = db.query(Estimate).filter(Estimate.id == (msg.estimate_id or "")).first()
            tiers = est.to_dict().get("tiers", {}) if est else {}
            ok, info = _send_estimate_email_copy(lead, msg.proposal_url, tiers)
            log_event(msg.lead_id,
                      "estimate_emailed_to_customer" if ok else "estimate_email_skipped",
                      f"Scheduled email copy: {info} ({lead.contact_email or 'no email'})")
        except Exception as e:
            logger.error(f"SMS worker: could not email lead {msg.lead_id}: {e}")


def _dashboard_owned(lead) -> bool:
    return bool(lead) and (getattr(lead, "sales_owner", "") or "ghl") == "dashboard"


def _send_allowed(db, lead) -> tuple[bool, str]:
    """May the queued estimate text go out now? GHL-owned leads: always, as
    before. Dashboard-owned: the eligibility gate (staff send, not automated).
    Missing modules = allowed (sprint 2026-12-01)."""
    if lead is None or not _dashboard_owned(lead):
        return True, "ok"
    try:
        from services.sales_stage import estimate_sms_allowed
    except Exception:  # noqa: BLE001
        estimate_sms_allowed = None
    if estimate_sms_allowed is not None:
        return estimate_sms_allowed(db, lead)
    try:
        from services.eligibility import can_send
    except Exception:  # noqa: BLE001
        return True, "ok"
    ok, why = can_send(db, lead, "sms", automated=False)
    return bool(ok), str(why or "")


def _mark_estimate_sent(db, lead, estimate_id: str = "") -> None:
    """Dashboard-owned leads move to estimate_sent once the text is out
    (no-op for GHL leads). Never breaks the worker. Phase 2B passes the
    estimate so the sender and the latest-presentation anchor are kept.
    GHL-owned leads too (2026-12-05): their Sequence B anchor was never
    stamped on a scheduled send; the stage itself still moves only for
    dashboard-owned leads (mark_estimate_sent decides)."""
    if lead is None:
        return
    try:
        from services.sales_stage import mark_estimate_sent
        mark_estimate_sent(db, lead, actor="sms_worker", estimate_id=estimate_id or "")
    except Exception as e:  # noqa: BLE001
        logger.error(f"SMS worker: estimate_sent stage failed for lead {lead.id}: {e}")


def _alert_scheduled_failure(msg, lead) -> None:
    """Tells the team a scheduled estimate never reached the customer."""
    try:
        from api.estimates import _alert_team_sms_failure, _alert_team_pipeline_failure

        if msg.error_message == EXPIRED_PRESET:
            _alert_team_pipeline_failure(
                EXPIRED_PRESET, customer_name=lead.contact_name or "(unnamed)",
                customer_phone=lead.contact_phone or "(no phone)", lead_id=msg.lead_id,
                proposal_url=msg.proposal_url or "", review_only=True,
            )
            return

        _alert_team_sms_failure(
            customer_name=(lead.contact_name if lead else "") or "(unnamed)",
            customer_phone=(lead.contact_phone if lead else "") or "(no phone)",
            proposal_url=msg.proposal_url or "",
            lead_id=msg.lead_id,
        )
    except Exception as e:
        logger.error(f"SMS worker: could not alert on failed scheduled send {msg.id}: {e}")


def process_pending_messages():
    """Find and send all due messages."""
    db = get_db()
    try:
        now_iso = _now()
        pending = (
            db.query(SmsQueue)
            .filter(SmsQueue.status == "pending", SmsQueue.send_at <= now_iso)
            .order_by(SmsQueue.send_at.asc())
            .limit(20)
            .all()
        )

        if not pending:
            return

        logger.info(f"SMS worker: {len(pending)} messages due")

        for msg in pending:
            try:
                # Skip messages whose lead is on the legacy v1 pipeline — their
                # ghl_contact_id points at the dead old GHL account, so the send
                # would fail at the API layer no matter how many times we retry.
                # Mark them clearly so anyone watching the queue can see they
                # need an export rather than thinking the worker is broken.
                lead = db.query(Lead).filter(Lead.id == msg.lead_id).first()
                if lead and lead.pipeline_version == "v1":
                    msg.status = "blocked"
                    msg.error_message = "Lead is on legacy pipeline — export to new pipeline before sending"
                    db.commit()
                    logger.info(f"SMS worker: blocked scheduled SMS for v1 lead {msg.lead_id} (needs export)")
                    log_event(msg.lead_id, "scheduled_sms_blocked",
                              "Scheduled SMS blocked — lead is on legacy pipeline, export before sending")
                    continue

                ok, why = _send_allowed(db, lead)
                if not ok:
                    msg.status = "blocked"
                    msg.error_message = f"Not allowed to text this customer: {why}"
                    db.commit()
                    logger.info(f"SMS worker: blocked scheduled SMS for lead {msg.lead_id} ({why})")
                    log_event(msg.lead_id, "scheduled_sms_blocked",
                              f"Scheduled estimate text not sent: {why}")
                    continue

                # Rate limit: wait between sends
                time.sleep(2)

                if msg.send_before:
                    # A customer or a rep can change plans during the wait. Re-read
                    # just before dispatch, including on retries and worker restarts.
                    db.refresh(msg, with_for_update=True)
                    if msg.status != "pending":
                        db.commit()
                        continue
                    if lead:
                        db.refresh(lead)
                    reason = same_day_block_reason(db, lead, msg.send_before)
                    if not reason and lead.ghl_contact_id != msg.ghl_contact_id:
                        reason = "Recipient changed since scheduling"
                    if reason:
                        msg.status = "blocked"
                        msg.error_message = reason
                        db.commit()
                        log_event(msg.lead_id, "scheduled_sms_blocked", reason)
                        if reason == EXPIRED_PRESET:
                            _alert_scheduled_failure(msg, lead)
                        continue

                msg.attempts = (msg.attempts or 0) + 1
                sent = send_sms(msg.ghl_contact_id, msg.message_body, msg.ghl_location_id or None)

                if sent:
                    msg.status = "sent"
                    msg.sent_at = _now()
                    db.commit()
                    logger.info(f"SMS worker: sent scheduled message for lead {msg.lead_id}")
                    log_event(msg.lead_id, "scheduled_sms_sent",
                              f"Scheduled SMS sent to customer. Proposal: {msg.proposal_url}")
                    # Everything that was held back so it wouldn't reach the
                    # customer before the estimate did.
                    _run_deferred_followups(db, msg, lead)
                    _mark_estimate_sent(db, lead, getattr(msg, "estimate_id", "") or "")
                    publish("estimate_sent", {
                        "lead_id": msg.lead_id,
                        "proposal_url": msg.proposal_url,
                        "scheduled": True,
                    })
                else:
                    if msg.attempts >= MAX_ATTEMPTS:
                        msg.status = "failed"
                        msg.error_message = f"Failed after {MAX_ATTEMPTS} attempts"
                        db.commit()
                        logger.error(f"SMS worker: message {msg.id} failed after {MAX_ATTEMPTS} attempts")
                        log_event(msg.lead_id, "scheduled_sms_failed",
                                  f"Scheduled SMS failed after {MAX_ATTEMPTS} attempts")
                        # Nobody was being told. The lead still reads "estimate
                        # sent" on the board, so a silent failure here looks
                        # exactly like a success until the customer never
                        # replies — three customers were lost this way.
                        _alert_scheduled_failure(msg, lead)
                    else:
                        # Leave as pending, will retry next cycle
                        msg.error_message = f"attempt:{msg.attempts}|send_sms returned false"
                        db.commit()
                        logger.warning(f"SMS worker: message {msg.id} attempt {msg.attempts} failed, will retry")

            except Exception as e:
                logger.error(f"SMS worker: error processing message {msg.id}: {e}")
                msg.error_message = f"attempt:{msg.attempts}|{str(e)[:200]}"
                if msg.attempts >= MAX_ATTEMPTS:
                    msg.status = "failed"
                db.commit()

    except Exception as e:
        logger.error(f"SMS worker error: {e}")
    finally:
        db.close()
