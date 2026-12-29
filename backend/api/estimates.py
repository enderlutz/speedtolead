"""
Estimates API — approve/send estimates, generate PDF, proposal system.
"""
from __future__ import annotations
import uuid
import json
import logging
import math
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, HTTPException, Query, BackgroundTasks, UploadFile, File, Form, Depends
from api.auth import get_current_user_optional, require_staff
from fastapi.responses import Response
from pydantic import BaseModel, StrictBool
from database import get_db, Estimate, Lead, PdfTemplate, Proposal, ProposalPage, SmsQueue, EstimateCorrectionRequest
from api.settings import get_promotion_markup_percent
from services.notifications import notify_estimate_sent, notify_new_lead_red, notify_custom_proposal_sent
from services.estimator import tier_of_line, tiers_from_breakdown
from services.pdf_generator import generate_filled_pdf, rasterize_pdf_pages, generate_preview_pages
from services.template_cache import get_template as get_cached_template
from services.ghl import send_sms, send_email, add_contact_note, add_contact_tag, update_opportunity_stage
from services import supabase_storage
from services.at_fence_handoff import SISTER_LINE
from config import get_settings as _get_settings, proposal_link


def _upload_page_to_storage(token: str, page_num: int, jpeg_data: bytes) -> str:
    """Upload a single page JPEG to Supabase Storage. Returns the storage
    path string on success, empty string on failure. Failures are non-
    fatal — caller still stores the BLOB in image_data so the legacy
    backend route can serve it."""
    bucket = _get_settings().supabase_proposal_pages_bucket
    storage_path = f"{token}/page-{page_num}.jpg"
    public = supabase_storage.upload_image(bucket, storage_path, jpeg_data, content_type="image/jpeg")
    return storage_path if public else ""

# New GHL pipeline "ESTIMATE SENT" stage ID — used to advance v2 leads when
# their estimate is approved + sent.
V2_ESTIMATE_SENT_STAGE_ID = "dc3600f2-009b-4075-95fa-786823131416"
from services.pipeline_stages_b import ESTIMATE_SENT_STAGE_ID_B


def _estimate_sent_tag(lead: "Lead") -> str:
    """The GHL 'estimate sent' tag for this lead's pipeline. B (STERLING) uses
    its own tag 'estimate sent sterling' (exact lowercase spelling) so Alan's
    B-side GHL workflows fire off the right trigger."""
    return "estimate sent sterling" if lead.pipeline_version == "v2b" else "estimate sent"


# ── Sales sprint 2026-12-01 (WS-BE3): dashboard-owned leads ──────────────
# Every helper below is a no-op for GHL-owned leads (sales_owner 'ghl', the
# default), so today's sends are unchanged.

def _dashboard_owned(lead) -> bool:
    """The dashboard follows this lead up, so the GHL 'estimate sent' tag
    (which starts GHL's P04 follow-ups) must never be added to it."""
    return (getattr(lead, "sales_owner", "") or "ghl") == "dashboard"


def _estimate_send_board_on(db) -> bool:
    try:
        from services import sales_flags
        return sales_flags.is_on(db, sales_flags.ESTIMATE_SEND_SALES_BOARD)
    except Exception:  # noqa: BLE001 - unreadable = today's send
        return False


def _sales_stage_estimate_sent(db, lead, user: dict | None = None, estimate_id: str = "") -> None:
    """The estimate was SUCCESSFULLY delivered (Phase 2B: every caller now
    calls this only after the text or email actually went out). Stamps
    estimates.sent_by + the first-presentation anchor for every lead; moves
    a dashboard-owned lead to Estimate Presented (audit row + outbox)."""
    try:
        from services.sales_stage import mark_estimate_sent
        actor = ((user or {}).get("sub") or "").strip() or "system"
        mark_estimate_sent(db, lead, actor=actor, estimate_id=estimate_id or "")
    except Exception as e:  # noqa: BLE001 - the customer already has the estimate
        logger.warning(f"sales_stage estimate_sent failed for {lead.id}: {e}")
    # Phase 2D: what the customer got, frozen (estimate_versions_on only).
    if estimate_id:
        try:
            from services.estimate_quality import snapshot_if_on
            est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
            snapshot_if_on(db, est, actor=((user or {}).get("sub") or "").strip() or "system", reason="sent")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"estimate version (sent) failed for {estimate_id}: {e}")


def _estimate_sms_block_reason(db, lead) -> str:
    """'' when the customer estimate text may go out, else the eligibility
    reason. GHL-owned leads always ''."""
    if not _dashboard_owned(lead):
        return ""
    try:
        from services.sales_stage import estimate_sms_allowed
        ok, why = estimate_sms_allowed(db, lead)
        return "" if ok else (why or "blocked")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"eligibility check failed for {lead.id}: {e}")
        return ""


def _log_estimate_tag_skipped_dashboard(lead, estimate_id: str = "") -> None:
    log_event(lead.id, "estimate_sent_tag_skipped",
              "Dashboard follows this lead up, so the GHL 'estimate sent' tag was not added "
              "(GHL P04 follow-ups will not start)",
              {"estimate_id": estimate_id, "reason": "dashboard_owned"})


def _parse_dt(iso: str | None):
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except Exception:
        return None
from services.activity_log import log_event
from services.event_bus import publish
from config import get_settings
import clock

router = APIRouter()
logger = logging.getLogger(__name__)


class _NoOpportunity(Exception):
    """GHL wouldn't give us an opportunity to send against."""


def _ensure_sterling_a_opportunity(lead: Lead, signature_price: float) -> bool:
    """Give a call-in lead its opportunity at the moment of sending.

    A customer who phones in gets a GHL contact but no opportunity, so the
    dashboard holds them as a "contact" row: off the Sterling Leads A board,
    and with nothing for the estimate-sent follow-up workflows to move. Alan
    used to put them into the pipeline by hand in GHL and wait up to five
    minutes for the poller to pull the card in before he could send.

    Now sending does it: an opportunity is created in Sterling Leads A ("fence
    staining new automation flow") straight at ESTIMATE SENT, the lead joins
    the A board, and the normal send — proposal text plus the "estimate
    sent" tag that starts the follow-ups — runs as for any other lead.

    Returns True when it created one. Raises _NoOpportunity when GHL won't,
    so nothing is sent half-done. Leads that already have an opportunity, and
    B leads, are left alone.
    """
    if lead.ghl_opportunity_id or lead.pipeline_version not in ("contact", "v2", "", None):
        return False
    if not (lead.ghl_contact_id and lead.ghl_location_id):
        raise _NoOpportunity("This lead has no GHL contact to attach an opportunity to.")
    from services.poller import TARGET_PIPELINE, _find_pipeline_and_stages
    from services.ghl import create_opportunity

    pipeline_id, stages = _find_pipeline_and_stages(lead.ghl_location_id)
    if not pipeline_id:
        raise _NoOpportunity(f"Couldn't find the '{TARGET_PIPELINE}' pipeline in GHL.")
    stage_id = stages.get("estimate sent") or V2_ESTIMATE_SENT_STAGE_ID
    opp_id = create_opportunity(
        location_id=lead.ghl_location_id,
        pipeline_id=pipeline_id,
        pipeline_stage_id=stage_id,
        contact_id=lead.ghl_contact_id,
        name=lead.contact_name or "Fence staining",
        monetary_value=signature_price or 0,
    )
    if not opp_id:
        raise _NoOpportunity("GHL didn't create the opportunity.")
    lead.ghl_opportunity_id = opp_id
    lead.pipeline_version = "v2"
    lead.ghl_pipeline_stage_id = stage_id
    log_event(lead.id, "opportunity_created_on_send",
              "Call-in lead had no opportunity — created one in Sterling Leads A at ESTIMATE SENT",
              {"opportunity_id": opp_id, "pipeline_id": pipeline_id})
    return True


def _mark_lead_estimate_sent(lead: Lead, push_ghl: bool = True) -> None:
    """Update a lead to the 'estimate sent' state on whichever pipeline it lives on.
    v1 leads use kanban_column; v2 leads also need ghl_pipeline_stage_id, and we
    push the stage change back to GHL when there's a real opportunity to update.
    push_ghl=False (the Sterling Sales send, 2026-12-10): the dashboard board
    moves, but the GHL card is never sent to A/B's old ESTIMATE SENT; it goes
    to Sterling Sales / Estimate Presented once the estimate is delivered."""
    lead.kanban_column = "estimate_sent"
    # Pick the pipeline's own "estimate sent" stage. v1 uses kanban_column only.
    stage_id = None
    if lead.pipeline_version == "v2":
        stage_id = V2_ESTIMATE_SENT_STAGE_ID
    elif lead.pipeline_version == "v2b":
        stage_id = ESTIMATE_SENT_STAGE_ID_B
    if stage_id:
        lead.ghl_pipeline_stage_id = stage_id
        if lead.ghl_opportunity_id and push_ghl:
            try:
                update_opportunity_stage(lead.ghl_opportunity_id, stage_id, lead.ghl_location_id or None)
            except Exception as e:
                logger.warning(f"Failed to push estimate-sent stage to GHL for {lead.id}: {e}")
    _schedule_next_day_estimate_followup(lead)


def _schedule_next_day_estimate_followup(lead: Lead) -> None:
    """After an estimate is sent, drop the lead onto the Daily Task List the
    NEXT calendar day so the team follows up (both Sterling A and B). Creates an
    all-day follow-up due tomorrow (Central), superseding any pending one — the
    task list's 'one pending follow-up per lead' model. Best-effort."""
    try:
        from sqlalchemy.orm import object_session
        from zoneinfo import ZoneInfo
        from database import TaskFollowUp
        db = object_session(lead)
        if db is None:
            return
        central = ZoneInfo("America/Chicago")
        tomorrow_ct = (datetime.now(timezone.utc).astimezone(central) + timedelta(days=1))
        due_ct = tomorrow_ct.replace(hour=12, minute=0, second=0, microsecond=0)  # noon anchor
        due_utc = due_ct.astimezone(timezone.utc).isoformat()
        # Only the hand-made follow-ups this replaces; sales-sprint task kinds
        # (new_lead, closer_handback, promised_callback, followup_touch) stay.
        from sqlalchemy import or_
        (db.query(TaskFollowUp)
           .filter(TaskFollowUp.lead_id == lead.id, TaskFollowUp.status == "pending",
                   or_(TaskFollowUp.kind == "manual", TaskFollowUp.kind.is_(None), TaskFollowUp.kind == ""))
           .update({TaskFollowUp.status: "cancelled"}, synchronize_session=False))
        db.add(TaskFollowUp(
            id=str(uuid.uuid4()),
            lead_id=lead.id,
            due_at=due_utc,
            all_day=True,
            action_type="call",
            note="Follow up on estimate",
            status="pending",
            created_at=datetime.now(timezone.utc).isoformat(),
            created_by="System",
        ))
    except Exception as e:
        logger.warning(f"Estimate follow-up scheduling failed for {lead.id}: {e}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# Proposal header fields (new template additions). "Prepared by" is always the
# company; the proposal number is a running sequence rendered as SF-<year>-
# <seq:05d>. Numbering starts at 4435 because 4434 fence-staining jobs were
# completed before the dashboard started numbering proposals.
PREPARED_BY = "Sterling Fence Staining"
_PROPOSAL_SEQ_BASE = 4434


def _format_proposal_number(seq: int | None, created_at: str | None = None) -> str:
    """Render a proposal number like SF-2026-04435. Year comes from created_at
    (fallback: current year). Empty string when there's no sequence yet."""
    if not seq:
        return ""
    year = ""
    if created_at:
        try:
            year = str(datetime.fromisoformat(created_at.replace("Z", "+00:00")).year)
        except (ValueError, TypeError):
            year = ""
    if not year:
        year = str(clock.today_ct().year)
    return f"SF-{year}-{int(seq):05d}"


def _next_proposal_seq(db) -> int:
    """The next proposal sequence number: max(existing, base) + 1. Base-anchored
    so the very first proposal is 4435 and deletions never reuse a number."""
    from sqlalchemy import func
    current = db.query(func.max(Proposal.proposal_seq)).scalar() or 0
    return max(int(current), _PROPOSAL_SEQ_BASE) + 1


def _two_line_address(address: str) -> str:
    """Format a stored full address as two lines for the proposal header:
    line 1 = street + number, line 2 = city, state, zip. Splits on the first
    comma (matches the '{street}, {city}, {state} {zip}' format we store).
    Returns the address unchanged (single line) when there's no comma."""
    addr = (address or "").strip()
    if "," not in addr:
        return addr
    street, rest = addr.split(",", 1)
    return f"{street.strip()}\n{rest.strip()}"


def _format_price(amount: float, include_financing: bool) -> str:
    # Monthly/financing display retired — proposal + PDF show the upfront
    # price only. include_financing kept on the signature so existing call
    # sites don't break, but it no longer changes the output.
    # Per Alan: show cents now ($1,024.20) instead of rounding up to the
    # next whole dollar. Still rounds UP, just to the nearest cent, so we
    # never quote a hair under what the price actually is.
    del include_financing
    cents = math.ceil(amount * 100) / 100
    return f"${cents:,.2f}"


def _original_price(amount: float, discount_percent: float) -> float | None:
    """Recover the pre-discount "was" price.

    Our embedded tier prices are ALREADY the discounted price (e.g. 20% off),
    so the slashed "original" is the price we discounted FROM — i.e. reverse
    the discount: original = discounted / (1 - d).  NOT discounted * (1 + d),
    which would tack the percentage onto the already-reduced number.

    Example: a $1,000 discounted price at 20% off → original $1,250
    (1000 / 0.80), so "You save $250" — a true 20% off.

    Returns None when the promotion is disabled or the percent is out of the
    valid 0-99 range (100%+ can't be reversed)."""
    if discount_percent <= 0 or discount_percent >= 100 or amount <= 0:
        return None
    return amount / (1.0 - discount_percent / 100.0)


def _format_slashed_price(amount: float, markup_percent: float) -> str:
    """Build the slashed "summer special" pre-discount price string — the price
    we discounted FROM. Empty when the promotion is off (markup=0) or the amount
    is zero, so the PDF renderer skips the strike-through. Rounded UP to a clean
    whole dollar."""
    orig = _original_price(amount, markup_percent)
    if orig is None:
        return ""
    return f"${math.ceil(orig):,}"


def _slashed_price_values(tiers: dict, markup_percent: float) -> dict:
    """Build the three slashed-price values to inject into the PDF
    template fill payload. Centralised so estimates.py only has to call
    this once per render site."""
    return {
        "essential_slashed_price": _format_slashed_price(tiers.get("essential", 0), markup_percent),
        "signature_slashed_price": _format_slashed_price(tiers.get("signature", 0), markup_percent),
        "legacy_slashed_price": _format_slashed_price(tiers.get("legacy", 0), markup_percent),
    }


def _format_save_amount(amount: float, markup_percent: float) -> str:
    """The "You save $X" line for each tier card on the new template.

    Includes the "You save" prefix in the same text run so the admin
    only positions one field per tier instead of two. Empty when the
    promotion is off (markup=0) so the line disappears cleanly along
    with the strikethrough — same behaviour as _format_slashed_price.

    Rounded UP so the savings amount stays a clean whole dollar and
    visually matches the strikethrough + actual price."""
    orig = _original_price(amount, markup_percent)
    if orig is None:
        return ""
    # Difference between the two prices AS SHOWN (both ceil'd) so the page
    # always reads consistently: was − save = actual.
    save = math.ceil(orig) - math.ceil(amount)
    if save <= 0:
        return ""
    return f"You save ${save:,}"


def _save_amount_values(tiers: dict, markup_percent: float) -> dict:
    """The three "YOU SAVE $X" values for the new proposal template's
    savings line. Same shape as _slashed_price_values."""
    return {
        "essential_save_price": _format_save_amount(tiers.get("essential", 0), markup_percent),
        "signature_save_price": _format_save_amount(tiers.get("signature", 0), markup_percent),
        "legacy_save_price": _format_save_amount(tiers.get("legacy", 0), markup_percent),
    }


# Affirm financing, per Alan: divide the tier price by a flat 36 months and
# disclose that term on the page (the asterisk is meant to point at an
# eligibility footnote — add one to the template if it isn't there). The
# page still says nothing about rate/APR — Affirm sets the customer's real
# terms at approval, so this is a starting point, not a quote. One constant
# so the term moves in a single edit and stays in sync with the
# "for N mo.*" text. The PDF renders the "$X/mo" and "for N mo.*" halves
# in different sizes/colors — see MONTHLY_FIELD_KEYS in pdf_generator.py —
# so this format is also the split point that renderer parses on " for ".
FINANCING_MONTHS = 36


def _format_monthly_price(amount: float) -> str:
    """The "$X.XX/mo for 36 mo.*" line under a tier price. Empty when the
    tier has no price, so the renderer skips the slot instead of printing
    "$0.00/mo". Rounded UP to the nearest cent, same as _format_price."""
    if amount <= 0:
        return ""
    monthly = math.ceil((amount / FINANCING_MONTHS) * 100) / 100
    return f"${monthly:,.2f}/mo for {FINANCING_MONTHS} mo.*"


def _monthly_values(tiers: dict) -> dict:
    """The three Affirm monthly-financing values for the tier cards. Same
    shape as _slashed_price_values so each fill site stays a one-liner."""
    return {
        "essential_monthly": _format_monthly_price(tiers.get("essential", 0)),
        "signature_monthly": _format_monthly_price(tiers.get("signature", 0)),
        "legacy_monthly": _format_monthly_price(tiers.get("legacy", 0)),
    }


class ApproveBody(BaseModel):
    force_send: bool = False
    field_overrides: dict | None = None
    extra_fields: list[dict] | None = None
    scheduled_send_at: str | None = None  # ISO datetime — None = send immediately
    # Customer-facing delivery channels. At least one must be true.
    # Defaults preserve historical behavior: SMS only.
    send_sms: bool = True
    # Explicit for this delivery only. Confirmed customers can also choose all insides.
    unconfirmed_sections: StrictBool = False
    # Tells the preset apart from the customer's explicit "Pick a time".
    ten_minute_preset: StrictBool = False
    also_email: bool = False  # If true + lead has contact_email, also email a copy
    # When False, the "estimate sent" GHL tag is NOT applied. Used by the
    # "Send Without Tag" button to fire the proposal without triggering
    # tag-driven GHL workflows (P1 Sterling Estimate Sent, P04-REPLY,
    # etc). Default True preserves the historical send behavior.
    apply_tag: bool = True
    # The lead page's Follow-ups On/Off switch (Alan 2026-12-10). None = old
    # callers: follows apply_tag. With estimate_send_sales_board_on, On =
    # Sequence B starts when the estimate is delivered, Off = it never does.
    # With that switch off, On/Off is today's tag / no tag.
    followups: bool | None = None
    # The interactive page (/p/<token>) or the PDF. None = carry the lead's
    # last choice forward, else the Settings default (see _proposal_version_for).
    interactive: bool | None = None
    # The numbered scope drawing confirmed for this send: "current", a filed
    # drawing's id, or "none". Interactive sends freeze it with the prices.
    scope_drawing: str | None = None
    # Phase 2D: the sender read the pre-send quality warnings. Only matters
    # when estimate_quality_block_on is on (then 'error' warnings block).
    acknowledge_warnings: bool = False


def _same_day_send_times(scheduled: str | None) -> tuple[str | None, str]:
    """Validate the same-day preset before approval. The SMS worker compares UTC strings."""
    from services.contact_hours import window

    now = clock.now_utc()
    opens, closes = window(now)
    if not opens <= now < closes:
        raise HTTPException(400, "Use the same-day estimate option during Houston business hours.")
    deadline = closes.astimezone(timezone.utc).isoformat()
    if scheduled is None:
        return None, deadline
    target = _parse_dt(scheduled)
    if not target or not target.tzinfo or target <= now:
        raise HTTPException(400, "The send time is invalid or has passed. Select Send in 10 minutes again.")
    if target >= closes:
        raise HTTPException(400, "This estimate must go out before closing today. Choose Send now.")
    # The browser sets the preset. Allow small clock differences but cap the actual wait.
    latest = now + timedelta(minutes=10)
    if target > latest + timedelta(seconds=30):
        raise HTTPException(400, "For same-day delivery, choose Send now or Send in 10 minutes.")
    # The worker polls every 30s. Leave a full minute for the last dispatch
    # so a click at 7:19:59 does not strand a 7:29:59 text behind a 7:30 close.
    last_slot = closes - timedelta(minutes=1)
    if last_slot <= now:
        raise HTTPException(400, "The last scheduled slot has passed. Choose Send now before closing.")
    return min(target, latest, last_slot).astimezone(timezone.utc).isoformat(), deadline


def _validate_unconfirmed_sections(db, lead: Lead, est: Estimate, body: ApproveBody) -> None:
    """Check the actual quote before changing status, creating a link, or calling GHL."""
    from services.company_cam import FENCE_SIDE_GROUPS
    from services.eligibility import can_send

    if not body.send_sms or not lead.ghl_contact_id or not lead.contact_phone:
        raise HTTPException(400, "The unconfirmed sections message requires SMS and a contact with a phone number.")
    allowed, _ = can_send(db, lead, "sms", automated=False)
    if not allowed:
        raise HTTPException(400, "The customer's contact preferences block this text.")
    if (lead.division or "fence") != "fence" or est.service_type != "fence_staining":
        raise HTTPException(400, "The unconfirmed sections message is for fence staining estimates only.")
    if (est.status != "pending" or db.query(Proposal.id).filter(Proposal.lead_id == lead.id).first()
            or db.query(Estimate.id).filter(Estimate.lead_id == lead.id,
                                           (Estimate.status == "sent") | (Estimate.sent_at != "")).first()):
        raise HTTPException(400, "The unconfirmed sections message is only for the first estimate.")

    # The interactive proposal freezes estimate inputs. The PDF reads the lead form.
    inside = FENCE_SIDE_GROUPS["Inside"]
    inputs, form = est.to_dict()["inputs"], lead.to_dict()["form_data"]
    for data in (inputs, form):
        sides = data.get("fence_sides") if isinstance(data, dict) else None
        if not isinstance(sides, list) or len(sides) != len(inside) or not all(s in sides for s in inside):
            raise HTTPException(400, "Select all four inside sections only, then Save & Recalculate before sending.")
    try:
        feet = float(str(inputs.get("linear_feet")))
        match = math.isfinite(feet) and feet > 0 and feet == float(str(form.get("linear_feet")))
    except (ValueError, OverflowError):
        match = False
    if not match:
        raise HTTPException(400, "Check the inside length, then Save & Recalculate before sending.")


def _proposal_version_for(db, lead, requested: bool | None) -> str:
    """"interactive" or "pdf" for a proposal about to go out.

    Asked for outright on the send; else whatever this lead's latest
    proposal is (the per-lead switch on the Payment links panel carries
    forward); else the Settings default, Sterling only. Alan (2026-10-12)
    flipped the switch, pressed Send now and got the PDF: the switch only
    reached the proposal that already existed.
    """
    if (lead.division or "").lower() == "brick":
        return "pdf"   # A&T untouched (Alan, 2026-10-11)
    # 2026-11-01 (Alan): "the interactive page is default from now on". The
    # send screen has no PDF/interactive chip any more; only a caller that
    # asks for the PDF outright gets it.
    if requested is False:
        return "pdf"
    return "interactive"


class PreviewBody(BaseModel):
    field_overrides: dict | None = None
    extra_fields: list[dict] | None = None


def _send_estimate_email_copy(lead, proposal_url: str, tiers_dict: dict, from_at: bool = False) -> tuple[bool, str]:
    """Send the proposal as an email through GHL alongside the SMS send.
    Returns (sent_ok, info_message). Soft-fails when the lead has no email
    on file — we just skip the email and let the SMS path do its thing,
    so an Olga mis-click on 'Also email' doesn't break the approve flow.

    Replies route back into GHL Conversations on the contact thread, so
    the existing inbound message webhook + P04-REPLY handler keep working
    without any extra plumbing on the email path."""
    email_to = (lead.contact_email or "").strip()
    if not email_to:
        return (False, "no_email_on_file")
    if not lead.ghl_contact_id:
        return (False, "no_ghl_contact_id")

    first_name = (lead.contact_name or "").split()[0].title() if lead.contact_name else "there"
    subject = "Your Sterling Fence Staining Estimate"
    # Plain-but-friendly HTML. Mirrors the SMS body so customers who
    # received both don't see conflicting info. The proposal page itself
    # is the source of truth for pricing detail.
    html_body = (
        f"<p>Hey {first_name},</p>"
        f"<p>Here's your estimate from Sterling Fence Staining — "
        f"three finish options laid out so you can pick what fits:</p>"
        + (f"<p>{SISTER_LINE}</p>" if from_at else "") +
        f"<p><a href=\"{proposal_url}\" "
        f"style=\"background:#1d4ed8;color:#fff;padding:10px 18px;"
        f"text-decoration:none;border-radius:6px;display:inline-block;\">"
        f"View Your Estimate</a></p>"
        f"<p>Or paste this link in a browser:<br>"
        f"<a href=\"{proposal_url}\">{proposal_url}</a></p>"
        f"<p>Reply here or shoot us a text if you want to chat through it. "
        f"Thanks!</p>"
        f"<p>— Sterling Fence Staining</p>"
    )
    ok = send_email(
        contact_id=lead.ghl_contact_id,
        subject=subject,
        html_body=html_body,
        location_id=lead.ghl_location_id or None,
    )
    return (ok, "sent" if ok else "send_failed")


@router.get("/estimates")
def list_estimates(status: str | None = Query(None), user: dict = Depends(require_staff)):
    db = get_db()
    try:
        q = db.query(Estimate)
        if status:
            q = q.filter(Estimate.status == status)
        estimates = q.order_by(Estimate.created_at.desc()).all()
        return [e.to_dict() for e in estimates]
    finally:
        db.close()


@router.get("/estimates/sent-log")
def sent_log(limit: int = Query(200), offset: int = Query(0), user: dict = Depends(require_staff)):
    """Return sent estimates with lead info, sqft, and full pricing breakdown."""
    db = get_db()
    try:
        rows = (
            db.query(Estimate, Lead)
            .join(Lead, Estimate.lead_id == Lead.id)
            .filter(Estimate.status.in_(["sent", "closed"]))
            .order_by(Estimate.sent_at.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )

        # Fetch proposals for timing data
        est_ids = [e.id for e, _ in rows]
        proposals = {}
        if est_ids:
            from sqlalchemy.orm import defer
            for p in db.query(Proposal).options(defer(Proposal.pdf_data)).filter(Proposal.estimate_id.in_(est_ids)).all():
                proposals[p.estimate_id] = p

        results = []
        for est, lead in rows:
            est_dict = est.to_dict()
            inputs = est_dict.get("inputs") or {}
            tiers = est_dict.get("tiers") or {}
            breakdown = est_dict.get("breakdown") or []

            # Time to send: dashboard sync → estimate sent (fall back to created_at for old leads)
            synced_dt = _parse_dt(lead.dashboard_synced_at or lead.created_at)
            sent_dt = _parse_dt(est.sent_at)
            time_to_send_mins = None
            if synced_dt and sent_dt:
                diff = (sent_dt - synced_dt).total_seconds() / 60
                if diff >= 0:
                    time_to_send_mins = round(diff, 1)

            # Time to view: estimate sent → proposal first viewed
            time_to_view_mins = None
            prop = proposals.get(est.id)
            if prop and prop.first_viewed_at and sent_dt:
                viewed_dt = _parse_dt(prop.first_viewed_at)
                if viewed_dt:
                    diff = (viewed_dt - sent_dt).total_seconds() / 60
                    if diff >= 0:
                        time_to_view_mins = round(diff, 1)

            results.append({
                "id": est_dict["id"],
                "lead_id": lead.id,
                "contact_name": lead.contact_name,
                "contact_phone": lead.contact_phone,
                "address": lead.address,
                "zip_code": lead.zip_code,
                "location_label": lead.location_label,
                "service_type": est_dict["service_type"],
                "sent_at": est_dict["sent_at"],
                "created_at": est_dict["created_at"],
                "sqft": inputs.get("_sqft", 0),
                "zone": inputs.get("_zone", ""),
                "zone_surcharge": inputs.get("_zone_surcharge", 0),
                "height": inputs.get("_height", 0),
                "age_bracket": inputs.get("_age_bracket", ""),
                "size_surcharge_applied": inputs.get("_size_surcharge_applied", False),
                "approval_status": est_dict["approval_status"],
                "approval_reason": est_dict["approval_reason"],
                "tiers": tiers,
                "breakdown": breakdown,
                "estimate_low": est_dict["estimate_low"],
                "estimate_high": est_dict["estimate_high"],
                "linear_feet": inputs.get("linear_feet", ""),
                "fence_height": inputs.get("fence_height", ""),
                "fence_age": inputs.get("fence_age", ""),
                "priority": inputs.get("_priority", lead.priority),
                "closed_tier": est_dict.get("closed_tier"),
                "closed_at": est_dict.get("closed_at"),
                "closed_price": est_dict.get("closed_price"),
                "closed_actual_sqft": est_dict.get("closed_actual_sqft"),
                "closed_upsell_per_sqft": est_dict.get("closed_upsell_per_sqft"),
                "closed_discounts": est_dict.get("closed_discounts", []),
                "closed_upsell_notes": est_dict.get("closed_upsell_notes", ""),
                "closed_notes": est_dict.get("closed_notes", ""),
                "precall_done": est_dict.get("precall_done", False),
                "precall_at": est_dict.get("precall_at"),
                "precall_notes": est_dict.get("precall_notes", ""),
                "time_to_call_minutes": (
                    round((_parse_dt(est.precall_at) - synced_dt).total_seconds() / 60, 1)
                    if est.precall_at and synced_dt and _parse_dt(est.precall_at)
                    and (_parse_dt(est.precall_at) - synced_dt).total_seconds() >= 0
                    else None
                ),
                "time_to_send_minutes": time_to_send_mins,
                "time_to_view_minutes": time_to_view_mins,
                "proposal_viewed": prop.first_viewed_at is not None if prop else False,
            })

        return results
    finally:
        db.close()


@router.get("/estimates/pending-action")
def pending_action(pipeline_version: str | None = Query(None), user: dict = Depends(require_staff)):
    """Estimates that need VA action: green/yellow ready to send, red needing review."""
    db = get_db()
    try:
        q = (
            db.query(Estimate, Lead)
            .join(Lead, Estimate.lead_id == Lead.id)
            .filter(Estimate.status == "pending")
            .filter(Estimate.estimate_low > 0)
            .filter(Lead.is_test.is_(False))
            .filter(Lead.status != "archived")
        )
        if pipeline_version and pipeline_version in ("v1", "v2"):
            q = q.filter(Lead.pipeline_version == pipeline_version)
        estimates = q.order_by(Estimate.created_at.desc()).all()

        results = []
        for est, lead in estimates:
            est_dict = est.to_dict()
            results.append({
                **est_dict,
                "contact_name": lead.contact_name,
                "contact_phone": lead.contact_phone,
                "address": lead.address,
                "location_label": lead.location_label,
                "kanban_column": lead.kanban_column,
                "priority": lead.priority,
                "pipeline_version": lead.pipeline_version or "v1",
            })

        return results
    finally:
        db.close()


@router.get("/estimates/{estimate_id}")
def get_estimate(estimate_id: str, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        return est.to_dict()
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/preview-pdf")
def preview_estimate_pdf(estimate_id: str, body: PreviewBody | None = None, user: dict = Depends(require_staff)):
    """Generate a preview of the filled PDF and return base64 JPEG pages."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        template = get_cached_template()
        if not template:
            raise HTTPException(status_code=404, detail="No PDF template uploaded")

        field_map = template["field_map"] if isinstance(template["field_map"], dict) else json.loads(template["field_map"])
        tiers = est.to_dict()["tiers"]
        _fd_fin = lead.to_dict().get("form_data", {})
        _fin = _fd_fin.get("include_financing", True) is not False
        markup = get_promotion_markup_percent(db)
        values = {
            "customer_name": (lead.contact_name or "").title(),
            "address": lead.address,
            "property_address": _two_line_address(lead.address or ""),
            "prepared_by": PREPARED_BY,
            # Projected number for the preview — not yet consumed/stored.
            "proposal_number": _format_proposal_number(_next_proposal_seq(db)),
            "essential_price": _format_price(tiers.get("essential", 0), _fin),
            "signature_price": _format_price(tiers.get("signature", 0), _fin),
            "legacy_price": _format_price(tiers.get("legacy", 0), _fin),
            **_monthly_values(tiers),
            "date": clock.now_ct().strftime("%B %d, %Y"),
            **_slashed_price_values(tiers, markup),
            **_save_amount_values(tiers, markup),
        }

        # Add pricing_includes from form_data fence_sides
        fd = lead.to_dict().get("form_data", {})
        fence_sides = fd.get("fence_sides", [])
        if isinstance(fence_sides, str):
            fence_sides = [s.strip() for s in fence_sides.split(",") if s.strip()]
        values["pricing_includes"] = _build_pricing_includes(fence_sides, fd)

        overrides = body.field_overrides if body else None
        extra = body.extra_fields if body else None

        pages = generate_preview_pages(
            template["pdf_data"], field_map, values, overrides, extra,
        )
        return {"pages": [{"page_num": i, "image_data": img} for i, img in enumerate(pages)]}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Preview failed for {estimate_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


def _sqft_from_estimate(est) -> float:
    """Square footage used to build the estimate (stored as inputs._sqft by the
    estimator). 0 when unknown."""
    try:
        return float((est.to_dict().get("inputs") or {}).get("_sqft", 0) or 0)
    except Exception:
        return 0.0


def _build_pricing_includes(fence_sides: list[str], form_data: dict | None = None) -> str:
    """Generate pricing includes text from selected fence sides."""
    inside_all = {"Inside Front", "Inside Left", "Inside Back", "Inside Right"}
    outside_all = {"Outside Front", "Outside Left", "Outside Back", "Outside Right"}

    inside_checked = [s for s in fence_sides if s in inside_all]
    outside_checked = [s for s in fence_sides if s in outside_all]

    parts: list[str] = []

    if len(inside_checked) == 4:
        parts.append("Inside Fences")
    elif inside_checked:
        # "Inside Front, Back, Right"
        directions = [s.replace("Inside ", "") for s in inside_checked]
        parts.append("Inside " + ", ".join(directions))

    if len(outside_checked) == 4:
        parts.append("Outside Fences")
    elif outside_checked:
        directions = [s.replace("Outside ", "") for s in outside_checked]
        parts.append("Outside " + ", ".join(directions))

    return ", ".join(parts) if parts else "fence"


def _alert_team_sms_failure(*, customer_name: str, customer_phone: str, proposal_url: str, lead_id: str) -> None:
    """Surface a permanent send_sms failure to Alan + Fragne so they can
    manually share the proposal link with the customer.

    Pulls the actual GHL error context (HTTP status + response body) from
    services/ghl.last_send_error() so the alert + the persisted event
    capture the WHY of the failure — not just that it failed. Without
    this, retroactive diagnosis is impossible after Railway logs roll.

    Sends to Alan + Fragne (matches the existing 'worker arrived' alert
    pattern). Olga intentionally excluded — these are urgent action items
    for ops/dev, not the VA team."""
    settings = get_settings()
    # Grab the failure context BEFORE we send our own SMSes (each of those
    # calls overwrites _last_send_error).
    from services import ghl as _ghl
    err = _ghl.last_send_error() or {}
    status_code = err.get("status_code")
    body_excerpt = (err.get("response_excerpt") or "")[:200]
    exception = err.get("exception") or "unknown"

    msg = (
        f"⚠️ Estimate SMS FAILED\n"
        f"Customer: {customer_name}\n"
        f"Phone: {customer_phone}\n"
        f"GHL status: {status_code}\n"
        f"Reason: {exception[:100]}\n"
        f"Action: text them the link manually:\n"
        f"{proposal_url}\n"
        f"(Lead {lead_id[:8]})"
    )
    for label, contact_id in (("alan", settings.owner_ghl_contact_id), ("fragne", settings.fragne_ghl_contact_id)):
        if not contact_id:
            continue
        try:
            send_sms(contact_id, msg)
        except Exception as e:
            logger.warning(f"Could not alert {label} of SMS failure for lead {lead_id}: {e}")
    # Persist full forensics in automation_log so we can query failures
    # by GHL status code, error type, time window, etc. — even after
    # Railway logs roll out.
    try:
        log_event(lead_id, "sms_delivery_failed",
                  f"GHL SMS failed: status={status_code} reason={exception[:120]}",
                  {
                      "customer_phone": customer_phone,
                      "proposal_url": proposal_url,
                      "ghl_status_code": status_code,
                      "ghl_response_excerpt": body_excerpt,
                      "exception": exception,
                  })
    except Exception:
        pass


def _alert_team_pipeline_failure(reason: str, *, customer_name: str, customer_phone: str, lead_id: str, proposal_url: str = "",
                                 review_only: bool = False) -> None:
    """Surface any other Approve & Send background-pipeline failure —
    PDF generation, rasterization, or an unhandled exception anywhere in
    _approve_estimate_background — to Alan + Fragne.

    Without this, the VA gets a normal "sent" toast the moment the
    request returns (status flips synchronously, before any of this
    runs) and a background failure only ever exists in a server log
    nobody watches day-to-day — the customer silently never receives
    anything. Mirrors _alert_team_sms_failure's channel (SMS to
    Alan + Fragne) but doesn't assume the failure was GHL-shaped."""
    settings = get_settings()
    action = ("Review the estimate and contact preferences during office hours." if review_only
              else "Check the estimate and resend manually.")
    msg = (
        f"⚠️ Estimate send failed (server-side)\n"
        f"Customer: {customer_name}\n"
        f"Phone: {customer_phone}\n"
        f"Reason: {reason[:150]}\n"
        + (f"Link: {proposal_url}\n" if proposal_url else "")
        + f"(Lead {lead_id[:8]}) — {action}"
    )
    for label, contact_id in (("alan", settings.owner_ghl_contact_id), ("fragne", settings.fragne_ghl_contact_id)):
        if not contact_id:
            continue
        try:
            send_sms(contact_id, msg)
        except Exception as e:
            logger.warning(f"Could not alert {label} of pipeline failure for lead {lead_id}: {e}")
    try:
        log_event(lead_id, "estimate_send_pipeline_failed",
                  f"Approve & Send background failure: {reason[:150]}",
                  {"customer_phone": customer_phone, "proposal_url": proposal_url, "reason": reason})
    except Exception:
        pass


def _record_estimate_sent(
    *,
    lead_id: str,
    estimate_id: str,
    tiers: dict | None,
    sig_price,
    actor_sub: str = "",
    actor_name: str = "",
    occurred_at: str | None = None,
    channel: str = "sms",
) -> None:
    """Record the funnel event for an estimate reaching the customer.

    There are three send paths in this file (approve & send, custom PDF
    proposal, regenerate/resend) and they each logged a different subset of
    the facts — one carries no price at all and one passes no metadata
    whatsoever. This is the single shape they all go through, so "estimates
    sent today, by rep, worth how much" has one answer.

    `value` is the Signature tier, which is the headline number the customer
    is quoted; all three tiers ride along in `detail` because the tier they
    eventually buy isn't known yet at send time.

    Deduped on the estimate id: re-sending the same estimate is a re-send,
    not a second estimate. Never raises — the customer already has the link.
    """
    try:
        from services import sales_events
        sales_events.record(
            sales_events.ESTIMATE_SENT,
            lead_id,
            {"sub": actor_sub, "name": actor_name},
            value=sig_price,
            detail={
                "estimate_id": estimate_id,
                "tiers": tiers or {},
                "channel": channel,
            },
            occurred_at=occurred_at,
            dedupe_key=f"estimate_sent:{estimate_id}",
        )
    except Exception:
        logger.exception("Could not record estimate_sent funnel event (non-fatal)")


def _approve_estimate_background(
    *,
    proposal_id: str,
    token: str,
    estimate_id: str,
    lead_id: str,
    body_field_overrides: dict | None,
    body_extra_fields: list[dict] | None,
    send_sms_flag: bool,
    also_email_flag: bool,
    scheduled_send_at: str | None,
    apply_tag: bool = True,
    sender_name: str = "",
    sender_sub: str = "",
    unconfirmed_sections: bool = False,
    send_before: str | None = None,
):
    """Heavy work for /estimates/{id}/approve, run after the response is
    sent so VA gets a sub-second reply instead of waiting 3-7s for PDF gen.

    Does, in order:
      - generate filled PDF (PyMuPDF)
      - rasterize PDF pages to JPEG
      - upload each page JPEG to Supabase Storage
      - persist ProposalPage rows + fill the Proposal row's pdf_data/page_count
      - send customer SMS (or queue if scheduled) — ONLY after PDF is ready
        so the SMS link is guaranteed live
      - send customer email if also_email_flag
      - add GHL contact note + tag
      - notify Alan + Olga
      - publish estimate_sent SSE event

    Self-contained — opens its own DB session, swallows + logs any errors so
    a single failure doesn't crash uvicorn's task runner. Failures DO leave
    the proposal row without pdf_data; admin can use the existing /save-pdf
    flow to re-generate."""
    settings = get_settings()
    now = _now()
    db = get_db()
    lead = None
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        proposal = db.query(Proposal).filter(Proposal.id == proposal_id).first()
        if not est or not lead or not proposal:
            logger.error(
                f"BG approve_estimate: missing record est={bool(est)} lead={bool(lead)} proposal={bool(proposal)} "
                f"(ids: est={estimate_id}, lead={lead_id}, proposal={proposal_id})"
            )
            return

        # ── PDF generation ────────────────────────────────────────────
        # An interactive proposal is only the interactive page (Alan,
        # 2026-10-18): no PDF, no page pictures. They were 51 MB + ~13 MB a
        # customer that nobody saw, and slowed the send.
        interactive = (proposal.proposal_version or "") == "interactive"
        pdf_bytes = None
        template = get_cached_template()
        if template and template["pdf_data"] and not interactive:
            try:
                field_map = json.loads(template["field_map"]) if isinstance(template["field_map"], str) else template["field_map"]
                tiers = est.to_dict()["tiers"]
                _fd_fin = lead.to_dict().get("form_data", {})
                _fin = _fd_fin.get("include_financing", True) is not False
                markup = get_promotion_markup_percent(db)
                values = {
                    "customer_name": (lead.contact_name or "").title(),
                    "address": lead.address,
                    "property_address": _two_line_address(lead.address or ""),
                    "prepared_by": PREPARED_BY,
                    "proposal_number": _format_proposal_number(proposal.proposal_seq, proposal.created_at),
                    "essential_price": _format_price(tiers.get("essential", 0), _fin),
                    "signature_price": _format_price(tiers.get("signature", 0), _fin),
                    "legacy_price": _format_price(tiers.get("legacy", 0), _fin),
                    **_monthly_values(tiers),
                    "date": clock.now_ct().strftime("%B %d, %Y"),
                    **_slashed_price_values(tiers, markup),
                    **_save_amount_values(tiers, markup),
                }
                fd = lead.to_dict().get("form_data", {})
                fence_sides = fd.get("fence_sides", [])
                if isinstance(fence_sides, str):
                    fence_sides = [s.strip() for s in fence_sides.split(",") if s.strip()]
                values["pricing_includes"] = _build_pricing_includes(fence_sides, fd)

                merged_map = field_map
                extra = None
                if body_field_overrides:
                    merged_map = {**field_map}
                    for k, v in body_field_overrides.items():
                        if k in merged_map:
                            merged_map[k] = {**merged_map[k], **v}
                        else:
                            merged_map[k] = v
                if body_extra_fields:
                    extra = body_extra_fields

                pdf_bytes = generate_filled_pdf(template["pdf_data"], merged_map, values, extra)
            except Exception as e:
                logger.error(f"BG approve_estimate: PDF generation failed: {e}")
                _alert_team_pipeline_failure(
                    f"PDF generation failed: {e}",
                    customer_name=lead.contact_name or "(unnamed)",
                    customer_phone=lead.contact_phone or "(no phone)",
                    lead_id=lead.id,
                )

        # ── Rasterize + upload pages ──────────────────────────────────
        page_count = 0
        if pdf_bytes:
            try:
                jpeg_pages = rasterize_pdf_pages(pdf_bytes, dpi_scale=2.0, quality=85)
                page_count = len(jpeg_pages)
                for i, jpeg_data in enumerate(jpeg_pages):
                    storage_path = _upload_page_to_storage(token, i, jpeg_data)
                    db.add(ProposalPage(
                        id=str(uuid.uuid4()),
                        proposal_id=proposal_id,
                        token=token,
                        page_num=i,
                        image_data=jpeg_data,
                        storage_path=storage_path,
                        created_at=now,
                    ))
            except Exception as e:
                logger.error(f"BG approve_estimate: PDF rasterization/upload failed: {e}")
                _alert_team_pipeline_failure(
                    f"PDF rasterization/upload failed: {e}",
                    customer_name=lead.contact_name or "(unnamed)",
                    customer_phone=lead.contact_phone or "(no phone)",
                    lead_id=lead.id,
                )

        # Fill in the Proposal row so the customer endpoint can serve it.
        proposal.pdf_data = pdf_bytes
        proposal.pdf_page_count = page_count
        db.commit()

        proposal_url = proposal_link(token, lead.division)
        tiers_dict = est.to_dict()["tiers"]
        sig_price = tiers_dict.get("signature", 0)

        # A page-less proposal means PDF gen or rasterization failed above
        # (already logged + alerted there) — never text a customer a link
        # to a proposal page that has nothing on it.
        ready = interactive or page_count > 0
        if send_sms_flag and not ready:
            _alert_team_pipeline_failure(
                "Proposal has 0 pages — customer SMS withheld to avoid sending a broken link",
                customer_name=lead.contact_name or "(unnamed)",
                customer_phone=lead.contact_phone or "(no phone)",
                lead_id=lead.id,
                proposal_url=proposal_url,
            )

        # ── Customer SMS (immediate or queued) ────────────────────────
        # Dashboard-owned leads pass the eligibility gate (staff send, so
        # only do-not-contact / DND block). GHL-owned leads: unchanged.
        sms_block = _estimate_sms_block_reason(db, lead) if (send_sms_flag and ready) else ""
        if send_before:
            from services.sms_worker import same_day_block_reason
            # Serialize queue creation with Cancel Estimate. A rep can cancel
            # while the PDF or interactive proposal is being prepared.
            db.refresh(est, with_for_update=bool(scheduled_send_at))
            db.refresh(proposal, attribute_names=["status"])
            if est.status != "sent" or proposal.status == "cancelled":
                return
            sms_block = sms_block or same_day_block_reason(db, lead, send_before)
        if sms_block:
            log_event(lead.id, "estimate_sms_blocked",
                      f"Estimate text not sent: {sms_block}",
                      {"token": token, "reason": sms_block})
            _alert_team_pipeline_failure(
                f"Estimate text not sent ({sms_block})",
                customer_name=lead.contact_name or "(unnamed)",
                customer_phone=lead.contact_phone or "(no phone)",
                lead_id=lead.id,
                proposal_url=proposal_url,
                review_only=bool(send_before),
            )
            if send_before:
                # Do not start follow-ups or send an email copy for a blocked preset.
                return
        if send_sms_flag and ready and not sms_block and lead.ghl_contact_id and lead.contact_phone:
            from services.at_fence_handoff import estimate_text, unconfirmed_estimate_text
            if unconfirmed_sections:
                customer_msg = unconfirmed_estimate_text(db, lead, proposal_url, sender_sub, sender_name)
            else:
                customer_msg = estimate_text(db, lead, proposal_url)

            if scheduled_send_at:
                db.add(SmsQueue(
                    id=str(uuid.uuid4()),
                    lead_id=lead.id,
                    ghl_contact_id=lead.ghl_contact_id,
                    ghl_location_id=lead.ghl_location_id or "",
                    message_body=customer_msg,
                    proposal_url=proposal_url,
                    send_at=scheduled_send_at,
                    send_before=send_before,
                    status="pending",
                    created_at=now,
                    # Carried so the worker can fire them WITH the estimate.
                    apply_tag=bool(apply_tag) and not _dashboard_owned(lead),
                    also_email=bool(also_email_flag),
                    estimate_id=estimate_id,
                ))
                db.commit()
                log_event(lead.id, "estimate_sms_scheduled",
                          f"SMS scheduled for {scheduled_send_at}. Proposal: {proposal_url}",
                          {"token": token, "signature_price": sig_price, "scheduled_send_at": scheduled_send_at})
            else:
                sms_sent_ok = send_sms(lead.ghl_contact_id, customer_msg, lead.ghl_location_id or None)
                log_event(lead.id, "estimate_sent_to_customer",
                          f"{'SMS sent' if sms_sent_ok else 'SMS FAILED'} with proposal link: {proposal_url}",
                          {"token": token, "signature_price": sig_price, "sms_sent": sms_sent_ok})
                # The funnel event. Fired here rather than in the request
                # handler because this is the moment the customer actually
                # got a price — a failed send is not an estimate sent.
                # Deduped on the estimate id so a re-send of the same
                # estimate doesn't inflate anyone's count.
                if sms_sent_ok:
                    _record_estimate_sent(
                        lead_id=lead.id, estimate_id=estimate_id,
                        tiers=tiers_dict, sig_price=sig_price,
                        actor_sub=sender_sub, actor_name=sender_name,
                        occurred_at=now, channel="sms",
                    )
                    _sales_stage_estimate_sent(db, lead, {"sub": sender_sub}, estimate_id)
                # CRITICAL — send_sms already retries 3x internally. If it
                # still returned False, that's a PERMANENT failure (GHL
                # auth/contact-validation/A2P 10DLC/etc). VA already got
                # the success toast and moved on, so nobody knows the
                # customer didn't get the link unless we surface it here.
                if not sms_sent_ok:
                    _alert_team_sms_failure(
                        customer_name=lead.contact_name or "(unnamed)",
                        customer_phone=lead.contact_phone or "(no phone)",
                        proposal_url=proposal_url,
                        lead_id=lead.id,
                    )

        # ── Customer email ────────────────────────────────────────────
        if also_email_flag and not scheduled_send_at and lead.ghl_contact_id:
            from services.at_fence_handoff import came_from_at
            email_ok, email_info = _send_estimate_email_copy(lead, proposal_url, tiers_dict,
                                                             from_at=came_from_at(db, lead))
            log_event(
                lead.id,
                "estimate_emailed_to_customer" if email_ok else "estimate_email_skipped",
                f"Email result: {email_info} ({lead.contact_email or 'no email'})",
                {"token": token, "email_to": lead.contact_email or "", "email_sent": email_ok},
            )
            if email_ok:
                # Delivered by email (the SMS branch above covers texts). A
                # no-op when the text already moved it (same stage).
                _sales_stage_estimate_sent(db, lead, {"sub": sender_sub}, estimate_id)

        # ── GHL note + tag ────────────────────────────────────────────
        if lead.ghl_contact_id:
            estimate_number = (
                db.query(Estimate)
                .filter(
                    Estimate.lead_id == lead.id,
                    Estimate.status.in_(["sent", "closed"]),
                )
                .count()
            )

            fd_note = lead.to_dict().get("form_data", {}) or {}
            sides_raw = fd_note.get("fence_sides", [])
            if isinstance(sides_raw, str):
                sides_list = [s.strip() for s in sides_raw.split(",") if s.strip()]
            else:
                sides_list = list(sides_raw or [])
            sides_text = _build_pricing_includes(sides_list, fd_note)

            if scheduled_send_at:
                header = f"Estimate #{estimate_number} scheduled for {scheduled_send_at}" if estimate_number > 1 \
                    else f"Estimate scheduled for {scheduled_send_at}"
            else:
                header = f"Estimate #{estimate_number} sent" if estimate_number > 1 else "Estimate sent"
            _sqft = _sqft_from_estimate(est)
            note_body = (
                f"{header} — Essential: ${tiers_dict.get('essential', 0):,.2f} | "
                f"Signature: ${tiers_dict.get('signature', 0):,.2f} | "
                f"Legacy: ${tiers_dict.get('legacy', 0):,.2f}\n"
                + (f"Sq ft: {_sqft:,.0f}\n" if _sqft > 0 else "")
                + f"Sides included: {sides_text}\n"
                f"Proposal: {proposal_url}"
            )
            add_contact_note(lead.ghl_contact_id, note_body, lead.ghl_location_id or None)
            # Tag gates whether the GHL P1/P04 follow-up automations fire.
            # When VA picks "Send Without Tag", we still send the proposal +
            # update stage + log everything, but suppress this tag so the
            # GHL workflows don't kick in.
            if apply_tag and _dashboard_owned(lead):
                _log_estimate_tag_skipped_dashboard(lead, estimate_id)
            elif apply_tag and scheduled_send_at:
                # Deferred to the moment the estimate actually goes out. The
                # tag is what starts the GHL follow-up automations, and firing
                # it now would chase a customer about an estimate they have
                # not received yet.
                log_event(lead.id, "estimate_sent_tag_deferred",
                          f"'Estimate sent' tag held until the scheduled send at {scheduled_send_at}",
                          {"estimate_id": estimate_id, "scheduled_send_at": scheduled_send_at})
            elif apply_tag:
                add_contact_tag(lead.ghl_contact_id, _estimate_sent_tag(lead), lead.ghl_location_id or None)
            else:
                log_event(lead.id, "estimate_sent_tag_skipped",
                          "Estimate sent without applying 'estimate sent' GHL tag "
                          "(GHL automations P1 / P04-REPLY will not fire for this send)",
                          {"estimate_id": estimate_id, "reason": "user_requested_no_tag"})

        # ── Push signature price → GHL monetaryValue (only if unset) ──
        # Lives in the BG task because it adds 1-2 extra GHL calls (read
        # current value, optionally write new value). VA already got their
        # response by now — this runs out-of-band. Wrapped in try/except so
        # a failure never blocks the rest of the BG flow.
        try:
            from services.opportunity_value import push_signature_price_if_unset
            push_signature_price_if_unset(lead, db)
        except Exception as e:
            logger.warning(f"opportunity_value push failed for lead {lead.id}: {e}")

        # ── Team notify + activity log + SSE ──────────────────────────
        notify_estimate_sent(lead.to_dict(), tiers_dict, sender_name=sender_name)
        log_event(lead.id, "estimate_approved",
                  (f"Estimate approved for {lead.contact_name}, SMS scheduled for {scheduled_send_at}"
                   if scheduled_send_at else f"Estimate approved and sent to {lead.contact_name}"),
                  {"estimate_id": estimate_id, "tiers": tiers_dict})
        publish("estimate_sent", {
            "lead_id": lead.id,
            "contact_name": lead.contact_name,
            "proposal_url": proposal_url,
            "tiers": tiers_dict,
        })
    except Exception as e:
        logger.error(f"BG approve_estimate failed: {e}")
        try:
            db.rollback()
        except Exception:
            pass
        _alert_team_pipeline_failure(
            f"Approve & Send background task crashed: {e}",
            customer_name=(lead.contact_name if lead else "(unknown)") or "(unnamed)",
            customer_phone=(lead.contact_phone if lead else "(unknown)") or "(no phone)",
            lead_id=lead.id if lead else lead_id,
        )
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/approve")
def approve_estimate(estimate_id: str, background_tasks: BackgroundTasks, body: ApproveBody | None = None, user: dict | None = Depends(get_current_user_optional)):
    """Approve an estimate. The request handler does only validation +
    status flip + proposal-stub creation, then schedules the slow work
    (PDF gen, rasterize, page upload, customer SMS, GHL note/tag, team
    notify) as a BackgroundTask that runs AFTER the response is sent.
    VA sees a sub-second response; customer SMS only fires once the PDF
    is fully ready so the link in the SMS is guaranteed live."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        if est.status == "sent":
            raise HTTPException(status_code=400, detail="Estimate already sent")

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        if lead.pipeline_version == "v1":
            raise HTTPException(
                status_code=400,
                detail="This lead is on the legacy GHL pipeline. Export it to the new pipeline before sending — the old GHL account is no longer reachable for SMS.",
            )

        # Resolve channel flags. `body` is optional on this endpoint, so when
        # absent we fall back to the legacy defaults (SMS only, no email).
        send_sms_flag = bool(body.send_sms) if body else True
        also_email_flag = bool(body.also_email) if body else False
        if not send_sms_flag and not also_email_flag:
            raise HTTPException(
                status_code=400,
                detail="Pick at least one delivery channel — SMS or email.",
            )
        scheduled_send_at = body.scheduled_send_at if body else None
        if scheduled_send_at and not send_sms_flag:
            raise HTTPException(
                status_code=400,
                detail="Scheduled sends currently support SMS only. Send email immediately or schedule SMS.",
            )
        send_before = None
        if body and (body.ten_minute_preset or body.unconfirmed_sections):
            if not send_sms_flag:
                raise HTTPException(400, "The ten-minute option requires SMS.")
            # Two reps can have the same first estimate open. Check the latest
            # record after acquiring the lock, not just the initial screen state.
            db.refresh(lead, with_for_update=True)
            db.refresh(est, with_for_update=True)
            if est.status == "sent":
                raise HTTPException(400, "Estimate already sent or scheduled")
            if body.unconfirmed_sections:
                _validate_unconfirmed_sections(db, lead, est, body)
            scheduled_send_at, send_before = _same_day_send_times(scheduled_send_at)

        # Phase 2D: pre-send quality warnings. Shown in the response; they
        # block only with estimate_quality_block_on (error level, until the
        # sender acknowledges them). A failing check never blocks a send.
        quality_warnings: list = []
        try:
            from services import estimate_quality as eq
            quality_warnings = eq.quality_checks(db, est, lead)
            blockers = eq.blocking(db, quality_warnings)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"estimate quality checks failed for {estimate_id}: {e}")
            blockers = []
        if blockers and not (body and body.acknowledge_warnings):
            raise HTTPException(status_code=409, detail={
                "message": "Check these before sending: " + " ".join(w["message"] for w in blockers),
                "quality_warnings": quality_warnings})

        settings = get_settings()
        now = _now()

        # The lead page's Follow-ups switch (2026-12-10). Old callers that
        # only send apply_tag keep meaning what they meant.
        if body is not None and body.followups is not None:
            followups = bool(body.followups)
        else:
            followups = bool(body.apply_tag) if body else True
        apply_tag = followups
        board_send = _estimate_send_board_on(db)

        if board_send:
            # Sterling Sales send: the dashboard owns the lead from here. No
            # A card is made or moved and no old tag is added; once the
            # estimate is delivered the card goes to Sterling Sales /
            # Estimate Presented (moved there, or made there for a call-in)
            # and, with Follow-ups on, Sequence B starts.
            from services.sales_stage import take_over_on_send
            take_over_on_send(db, lead, followups=followups,
                              actor=((user or {}).get("sub") or "").strip() or "system")
            opportunity_created = False
        else:
            # A call-in lead with no opportunity gets one now, before anything is
            # sent — if GHL refuses, nothing goes out and the VA is told why.
            try:
                tiers = json.loads(est.tiers) if isinstance(est.tiers, str) else (est.tiers or {})
                opportunity_created = _ensure_sterling_a_opportunity(lead, float(tiers.get("signature") or 0))
            except _NoOpportunity as e:
                raise HTTPException(status_code=502, detail=f"{e} Nothing was sent — try again.")

        # Status flip + lead update happen synchronously so the dashboard
        # reflects "sent" immediately even though the PDF is still cooking.
        est.status = "sent"
        est.sent_at = now
        lead.status = "sent"
        _mark_lead_estimate_sent(lead, push_ghl=not board_send)
        lead.updated_at = now

        # Create proposal STUB row. pdf_data + page_count get filled in by
        # the background task. The token is valid immediately — the
        # customer endpoint handles "no pages yet" gracefully (rare; SMS
        # isn't sent until BG completes).
        token = str(uuid.uuid4())[:12]
        proposal_id = str(uuid.uuid4())
        proposal = Proposal(
            id=proposal_id,
            token=token,
            estimate_id=estimate_id,
            lead_id=lead.id,
            status="sent",
            proposal_version=_proposal_version_for(db, lead, body.interactive if body else None),
            proposal_seq=_next_proposal_seq(db),
            pdf_data=None,
            pdf_page_count=0,
            created_at=now,
        )
        db.add(proposal)
        # One proposal, several options (Alan, 2026-10-13): the lead's saved
        # draft options freeze onto this proposal when it's interactive.
        if proposal.proposal_version == "interactive":
            # Frozen at send (Alan, 2026-10-13): the saved options, or this
            # estimate with the drawing confirmed for it. Later edits to the
            # estimate or the scope never change what the customer has.
            from api.proposal_live import freeze_on_send
            n_opts = freeze_on_send(db, lead, est, proposal_id, body.scope_drawing if body else None,
                                    by=(user or {}).get("name") or (user or {}).get("sub") or "")
            log_event(lead.id, "proposal_frozen", f"{n_opts} option{'s' if n_opts != 1 else ''} on this proposal"
                      + (f", drawing {body.scope_drawing}" if body and body.scope_drawing and n_opts == 1 else ""))
        db.commit()
        # Phase 2B: Estimate Presented moves only once the customer actually
        # got it (_approve_estimate_background on SMS/email success, or the
        # SMS worker for a scheduled send). It used to move here, before the
        # background send ran, so a failed or scheduled send still counted.

        try:
            from services.lead_activity import record_activity
            record_activity(lead.id, user, "estimate_sent", "Sent estimate (Approve & Send)")
        except Exception:
            pass

        proposal_url = proposal_link(token, lead.division)

        # Capture only primitives + IDs — the background task opens its
        # own DB session and reloads everything fresh.
        background_tasks.add_task(
            _approve_estimate_background,
            proposal_id=proposal_id,
            token=token,
            estimate_id=estimate_id,
            lead_id=lead.id,
            body_field_overrides=(body.field_overrides if body else None),
            body_extra_fields=(body.extra_fields if body else None),
            send_sms_flag=send_sms_flag,
            unconfirmed_sections=body.unconfirmed_sections if body else False,
            send_before=send_before,
            also_email_flag=also_email_flag,
            scheduled_send_at=scheduled_send_at,
            apply_tag=apply_tag,
            sender_name=((user or {}).get("name") or "").strip(),
            # The stable identity too, not just the display name — the
            # scoreboard groups on `sub`, and a display name can drift.
            sender_sub=((user or {}).get("sub") or "").strip(),
        )

        result = est.to_dict()
        result["proposal_url"] = proposal_url
        result["proposal_token"] = token
        # The fields below describe what the BG task WILL do, since the
        # response returns before that work completes. Frontend toast can
        # stay positive ("Sent!") — failures are logged + surfaced via
        # activity log, not response status.
        result["pdf_generated"] = True
        result["sms_sent"] = bool(send_sms_flag and not scheduled_send_at)
        result["sms_scheduled"] = bool(scheduled_send_at)
        result["scheduled_send_at"] = scheduled_send_at
        result["opportunity_created"] = opportunity_created
        result["quality_warnings"] = quality_warnings
        return result

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to approve estimate {estimate_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/custom-proposal")
async def send_custom_proposal(lead_id: str, file: UploadFile = File(...), brick: bool = Form(False), user: dict | None = Depends(get_current_user_optional)):
    """Upload a pre-made PDF and send it to the customer as a proposal.

    Same customer experience as a generated estimate — a /proposal/{token}
    link, the same PDF-page viewer, and the same 'Here it is!' SMS — but the
    PDF is the admin's own file instead of a template fill. For one-off custom
    quotes. Behaves like a full estimate send: creates the anchoring estimate,
    moves the lead to Estimate Sent, applies the 'estimate sent' tag (so the
    GHL follow-up automations fire), and notes + notifies the team.

    Synchronous (custom PDFs are small) so the admin gets a definitive
    sent/failed result. No tier prices are stored — the price lives in the PDF."""
    settings = get_settings()
    pdf_bytes = await file.read()
    if not pdf_bytes or pdf_bytes[:5] != b"%PDF-":
        raise HTTPException(400, "Please upload a valid PDF file.")
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")

        now = _now()
        token = str(uuid.uuid4())[:12]
        proposal_id = str(uuid.uuid4())
        estimate_id = str(uuid.uuid4())

        # Rasterize the uploaded PDF to page JPEGs (same pipeline as a
        # generated proposal) and push each to Storage for the CDN viewer.
        try:
            jpeg_pages = rasterize_pdf_pages(pdf_bytes, dpi_scale=2.0, quality=85)
        except Exception as e:
            logger.error(f"custom-proposal: rasterize failed for lead {lead_id}: {e}")
            raise HTTPException(400, "Couldn't read that PDF — is it a valid PDF file?")
        page_count = len(jpeg_pages)
        if page_count == 0:
            raise HTTPException(400, "That PDF has no pages.")

        # Anchoring estimate — the proposal viewer requires one. Prices stay
        # blank (the PDF carries them); label + note mark it as a custom send.
        latest = (db.query(Estimate).filter(Estimate.lead_id == lead_id)
                    .order_by(Estimate.created_at.desc()).first())
        service_type = (latest.service_type if latest else "") or "fence_staining"
        db.add(Estimate(
            id=estimate_id, lead_id=lead_id, service_type=service_type,
            status="sent", inputs="{}", breakdown="[]", tiers="{}",
            label="Custom PDF", owner_notes="Custom PDF proposal uploaded",
            created_at=now, sent_at=now,
        ))
        db.add(Proposal(
            id=proposal_id, token=token, estimate_id=estimate_id, lead_id=lead.id,
            status="sent", proposal_version="custom_pdf",
            header_variant=("brick" if brick else ""),
            pdf_data=pdf_bytes, pdf_page_count=page_count, created_at=now,
        ))
        for i, jpeg_data in enumerate(jpeg_pages):
            storage_path = _upload_page_to_storage(token, i, jpeg_data)
            db.add(ProposalPage(
                id=str(uuid.uuid4()), proposal_id=proposal_id, token=token,
                page_num=i, image_data=jpeg_data, storage_path=storage_path, created_at=now,
            ))

        # Full send: advance the lead + push the stage to GHL.
        lead.status = "sent"
        _mark_lead_estimate_sent(lead)
        lead.updated_at = now
        db.commit()
        # Phase 2B: Estimate Presented moves on the successful text below,
        # not here (a failed text is not a presentation).

        try:
            from services.lead_activity import record_activity
            record_activity(lead.id, user, "proposal_sent", "Sent a custom proposal")
        except Exception:
            pass

        proposal_url = proposal_link(token, lead.division)

        # Customer SMS — identical copy to a generated estimate.
        sms_sent = False
        sms_block = _estimate_sms_block_reason(db, lead)
        if sms_block:
            log_event(lead.id, "estimate_sms_blocked", f"Custom proposal text not sent: {sms_block}",
                      {"token": token, "reason": sms_block})
        if lead.ghl_contact_id and lead.contact_phone and not sms_block:
            brand = "Sterling Brick Staining" if brick else "Sterling Fence Staining"
            from services.at_fence_handoff import estimate_text
            customer_msg = estimate_text(db, lead, proposal_url, brand)
            sms_sent = send_sms(lead.ghl_contact_id, customer_msg, lead.ghl_location_id or None)
            log_event(lead.id, "estimate_sent_to_customer",
                      f"{'SMS sent' if sms_sent else 'SMS FAILED'} with CUSTOM proposal link: {proposal_url}",
                      {"token": token, "sms_sent": sms_sent, "custom_pdf": True})
            if sms_sent:
                # A hand-built PDF has no computed tiers, so this event
                # carries no amount. Left genuinely empty rather than
                # guessed — the data-quality panel counts these as
                # "estimates with no amount", which is the truth.
                sub, name = ((user or {}).get("sub") or ""), ((user or {}).get("name") or "")
                _record_estimate_sent(
                    lead_id=lead.id, estimate_id=estimate_id,
                    tiers=None, sig_price=None,
                    actor_sub=sub.strip(), actor_name=name.strip(),
                    occurred_at=now, channel="custom_pdf",
                )
                _sales_stage_estimate_sent(db, lead, user, estimate_id)
            if not sms_sent:
                _alert_team_sms_failure(
                    customer_name=lead.contact_name or "(unnamed)",
                    customer_phone=lead.contact_phone or "(no phone)",
                    proposal_url=proposal_url, lead_id=lead.id,
                )

        # GHL note + 'estimate sent' tag (fires the P1/P04 follow-up automations).
        if lead.ghl_contact_id:
            add_contact_note(lead.ghl_contact_id,
                             f"Custom proposal sent — {proposal_url}",
                             lead.ghl_location_id or None)
            if _dashboard_owned(lead):
                _log_estimate_tag_skipped_dashboard(lead, estimate_id)
            else:
                add_contact_tag(lead.ghl_contact_id, _estimate_sent_tag(lead), lead.ghl_location_id or None)

        # Team notify + activity log + SSE (same event the board listens on).
        notify_custom_proposal_sent(lead.to_dict(), proposal_url)
        log_event(lead.id, "custom_proposal_sent",
                  f"Custom PDF proposal sent to {lead.contact_name}",
                  {"estimate_id": estimate_id, "token": token, "page_count": page_count})
        publish("estimate_sent", {
            "lead_id": lead.id,
            "contact_name": lead.contact_name,
            "proposal_url": proposal_url,
            "tiers": {},
        })

        return {
            "proposal_url": proposal_url,
            "proposal_token": token,
            "estimate_id": estimate_id,
            "page_count": page_count,
            "sms_sent": sms_sent,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"send_custom_proposal failed for lead {lead_id}: {e}")
        raise HTTPException(500, "Failed to send custom proposal")
    finally:
        db.close()


@router.get("/leads/{lead_id}/custom-proposals")
def list_custom_proposals(lead_id: str, user: dict = Depends(require_staff)):
    """Active custom-PDF proposals for a lead — powers the manage/cancel list
    on the send card. Cancelled ones drop off. Cancel each via the standard
    /estimates/{estimate_id}/cancel using the estimate_id returned here."""
    settings = get_settings()
    db = get_db()
    try:
        rows = (
            db.query(Proposal, Estimate)
            .join(Estimate, Estimate.id == Proposal.estimate_id)
            .filter(
                Proposal.lead_id == lead_id,
                Proposal.proposal_version == "custom_pdf",
                Proposal.status != "cancelled",
            )
            .order_by(Proposal.created_at.desc())
            .all()
        )
        return {"proposals": [
            {
                "estimate_id": est.id,
                "token": prop.token,
                "created_at": prop.created_at,
                "page_count": prop.pdf_page_count or 0,
                "header_variant": prop.header_variant or "",
                "status": prop.status,
                "proposal_url": proposal_link(prop.token, lead.division),
            }
            for prop, est in rows
        ]}
    finally:
        db.close()


@router.get("/sms-queue")
def get_sms_queue(status: str = Query("pending"), user: dict = Depends(require_staff)):
    """List scheduled SMS messages."""
    db = get_db()
    try:
        msgs = (
            db.query(SmsQueue, Lead)
            .join(Lead, SmsQueue.lead_id == Lead.id)
            .filter(SmsQueue.status == status)
            .order_by(SmsQueue.send_at.asc())
            .limit(50)
            .all()
        )
        return [{
            "id": m.id,
            "lead_id": m.lead_id,
            "contact_name": lead.contact_name,
            "message_body": m.message_body,
            "proposal_url": m.proposal_url,
            "send_at": m.send_at,
            "sent_at": m.sent_at,
            "status": m.status,
            "attempts": m.attempts,
            "error_message": m.error_message,
            "created_at": m.created_at,
        } for m, lead in msgs]
    finally:
        db.close()


@router.post("/sms-queue/{message_id}/cancel")
def cancel_scheduled_sms(message_id: str, user: dict = Depends(require_staff)):
    """Cancel a pending scheduled SMS."""
    db = get_db()
    try:
        msg = db.query(SmsQueue).filter(SmsQueue.id == message_id, SmsQueue.status == "pending").with_for_update().first()
        if not msg:
            raise HTTPException(status_code=404, detail="Message not found or already sent")
        msg.status = "cancelled"
        db.commit()
        log_event(msg.lead_id, "scheduled_sms_cancelled", "Scheduled SMS cancelled by user")
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/sms-queue/{message_id}/send-now")
def send_scheduled_sms_now(message_id: str, user: dict = Depends(require_staff)):
    """Force-send a scheduled SMS immediately."""
    db = get_db()
    try:
        msg = db.query(SmsQueue).filter(SmsQueue.id == message_id, SmsQueue.status == "pending").with_for_update().first()
        if not msg:
            raise HTTPException(status_code=404, detail="Message not found or already sent")

        if msg.send_before:
            from services.sms_worker import same_day_block_reason
            lead = db.get(Lead, msg.lead_id)
            reason = same_day_block_reason(db, lead, msg.send_before)
            if reason or lead.ghl_contact_id != msg.ghl_contact_id:
                raise HTTPException(400, reason or "Recipient changed since scheduling")
        sent = send_sms(msg.ghl_contact_id, msg.message_body, msg.ghl_location_id or None)
        if sent:
            msg.status = "sent"
            msg.sent_at = _now()
            db.commit()
            log_event(msg.lead_id, "scheduled_sms_sent_now", f"Scheduled SMS force-sent. Proposal: {msg.proposal_url}")
            return {"status": "sent"}
        else:
            msg.attempts = (msg.attempts or 0) + 1
            msg.error_message = "Manual send failed — GHL returned false"
            db.commit()
            raise HTTPException(status_code=500, detail="SMS send failed")
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/request-review")
def request_review(estimate_id: str, user: dict = Depends(require_staff)):
    """Send quick-approve SMS to Alan for a RED estimate."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        settings = get_settings()

        # Generate approval token
        approval_token = str(uuid.uuid4())[:16]
        est.approval_token = approval_token
        db.commit()

        approve_url = f"{settings.frontend_url}/approve/{approval_token}"
        tiers = est.to_dict()["tiers"]

        msg = (
            f"Review needed: {lead.contact_name} — {lead.address}\n"
            f"Reason: {est.approval_reason}\n"
            f"Essential ${tiers.get('essential', 0):,.2f} / "
            f"Signature ${tiers.get('signature', 0):,.2f} / "
            f"Legacy ${tiers.get('legacy', 0):,.2f}\n"
            f"Approve: {approve_url}"
        )

        if settings.owner_ghl_contact_id:
            send_sms(settings.owner_ghl_contact_id, msg)
            log_event(lead.id, "review_requested", f"Quick-approve SMS sent to Alan", {"approval_token": approval_token})

        return {"status": "ok", "approval_token": approval_token}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/estimates/quick-approve/{token}")
def quick_approve(token: str):
    """Public endpoint: Alan clicks approve link from SMS."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.approval_token == token).first()
        if not est:
            raise HTTPException(status_code=404, detail="Invalid or expired approval token")

        # Clear token so it can't be reused
        est.approval_token = None
        db.commit()

        # Now run the full approval flow
        return approve_estimate(est.id, ApproveBody(force_send=True))

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.get("/estimates/quick-approve/{token}/info")
def quick_approve_info(token: str):
    """Public endpoint: get estimate info for the quick-approve page."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.approval_token == token).first()
        if not est:
            raise HTTPException(status_code=404, detail="Invalid or expired token")

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        est_dict = est.to_dict()
        return {
            "estimate_id": est.id,
            "contact_name": lead.contact_name,
            "address": lead.address,
            "location_label": lead.location_label,
            "approval_status": est.approval_status,
            "approval_reason": est.approval_reason,
            "tiers": est_dict["tiers"],
            "sqft": est_dict["inputs"].get("_sqft", 0),
            "zone": est_dict["inputs"].get("_zone", ""),
        }
    finally:
        db.close()


class BreakdownItemOverride(BaseModel):
    label: str
    rate: float | None = None    # per-unit rate (e.g. $/sqft)
    qty: float | None = None     # quantity (e.g. sqft)
    value: float                 # subtotal (rate × qty, or flat amount)
    note: str = ""
    # "essential" | "signature" | "legacy" on a tier's base line; absent on a
    # surcharge, which applies to every tier.
    tier: str | None = None


class BreakdownOverrideBody(BaseModel):
    items: list[BreakdownItemOverride]


@router.put("/estimates/{estimate_id}/breakdown")
def override_breakdown(estimate_id: str, body: BreakdownOverrideBody, user: dict = Depends(require_staff)):
    """Override the estimate breakdown and recompute the three prices from it.

    Each tier is its own base line plus every surcharge line — see
    services.estimator.tiers_from_breakdown for why, and for the bug the
    old "sum everything" rule caused."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        old_tiers = json.loads(est.tiers) if isinstance(est.tiers, str) else (est.tiers or {})
        try:
            old_items = json.loads(est.breakdown) if isinstance(est.breakdown, str) else (est.breakdown or [])
        except (ValueError, TypeError):
            old_items = []

        # Build breakdown for storage. The tier tag rides along so a reworded
        # label still knows which price it belongs to.
        breakdown = []
        for item in body.items:
            line = {"label": item.label, "value": round(item.value, 2), "note": item.note,
                    "rate": item.rate, "qty": item.qty}
            tier = tier_of_line({"tier": item.tier, "label": item.label})
            if tier:
                line["tier"] = tier
            breakdown.append(line)

        new_tiers = tiers_from_breakdown(breakdown, old_tiers, old_items)
        new_essential = new_tiers["essential"]
        new_signature = new_tiers["signature"]
        new_legacy = new_tiers["legacy"]

        est.breakdown = json.dumps(breakdown)
        est.tiers = json.dumps(new_tiers)
        est.estimate_low = new_signature
        est.estimate_high = new_signature
        db.commit()
        # Phase 2D: version history (estimate_versions_on only; never raises).
        from services.estimate_quality import snapshot_if_on
        snapshot_if_on(db, est, actor=(user.get("sub") if isinstance(user, dict) else "") or "",
                       reason="breakdown_edited")

        log_event(est.lead_id, "breakdown_overridden",
                  f"Manual breakdown edit: Essential ${new_essential:,.2f} / Signature ${new_signature:,.2f} / Legacy ${new_legacy:,.2f}")

        return est.to_dict()

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Breakdown override failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class SavePdfField(BaseModel):
    id: str
    page: int
    x: float
    y: float
    font_size: float
    color: str = "#2B2B2B"
    value: str = ""
    bold: bool = False
    width: float = 0  # text box width (0 = no box)


class SavePdfBody(BaseModel):
    fields: list[SavePdfField]
    send: bool = False
    # Channels for the customer-facing send (only used when send=True).
    # Default mirrors the legacy behavior: SMS only.
    send_sms: bool = True
    also_email: bool = False  # If true + lead has contact_email, also email a copy


@router.post("/estimates/{estimate_id}/save-pdf")
def save_estimate_pdf(estimate_id: str, body: SavePdfBody, user: dict | None = Depends(get_current_user_optional)):
    """Generate PDF from canvas editor fields, optionally send to customer."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        template = get_cached_template()
        if not template or not template["pdf_data"]:
            raise HTTPException(status_code=404, detail="No PDF template")

        settings = get_settings()
        now = _now()

        # Build field_map + values from canvas fields
        field_map = {}
        values = {}
        extra_fields = []
        for f in body.fields:
            if f.id.startswith("custom_"):
                extra_fields.append({
                    "page": f.page, "x": f.x, "y": f.y,
                    "font_size": f.font_size, "color": f.color, "value": f.value,
                })
            else:
                field_map[f.id] = {
                    "page": f.page, "x": f.x, "y": f.y,
                    "font_size": f.font_size, "color": f.color,
                    "width": f.width or 0,
                }
                values[f.id] = f.value

        # Generate PDF with per-request bold fields (don't mutate global)
        from services.pdf_generator import BOLD_FIELDS as _DEFAULT_BOLD, generate_filled_pdf as _gen_pdf
        # Always bold: customer_name + all prices + all Affirm monthly figures
        # — never overridden by frontend
        _ALWAYS_BOLD = {
            "customer_name", "essential_price", "signature_price", "legacy_price",
            "essential_monthly", "signature_monthly", "legacy_monthly",
        }
        local_bold = set(_DEFAULT_BOLD)
        for f in body.fields:
            if f.id in _ALWAYS_BOLD:
                continue  # These are always bold
            if f.bold:
                local_bold.add(f.id)
            else:
                local_bold.discard(f.id)

        # Temporarily swap bold fields for this request
        import services.pdf_generator as _pdf_mod
        _saved_bold = _pdf_mod.BOLD_FIELDS
        _pdf_mod.BOLD_FIELDS = local_bold
        try:
            pdf_bytes = generate_filled_pdf(template["pdf_data"], field_map, values, extra_fields or None)
        finally:
            _pdf_mod.BOLD_FIELDS = _saved_bold

        # Rasterize pages
        jpeg_pages = rasterize_pdf_pages(pdf_bytes, dpi_scale=2.0, quality=85)

        # Create/update proposal
        token = str(uuid.uuid4())[:12]
        proposal_id = str(uuid.uuid4())

        # Delete old proposal pages for this estimate
        old_proposals = db.query(Proposal).filter(Proposal.estimate_id == estimate_id).all()
        for op in old_proposals:
            db.query(ProposalPage).filter(ProposalPage.proposal_id == op.id).delete()
            db.delete(op)

        for i, jpeg_data in enumerate(jpeg_pages):
            storage_path = _upload_page_to_storage(token, i, jpeg_data)
            db.add(ProposalPage(
                id=str(uuid.uuid4()),
                proposal_id=proposal_id,
                token=token,
                page_num=i,
                image_data=jpeg_data,
                storage_path=storage_path,
                created_at=now,
            ))

        proposal = Proposal(
            id=proposal_id, token=token, estimate_id=estimate_id,
            lead_id=lead.id, status="sent" if body.send else "draft",
            proposal_version="pdf", pdf_data=pdf_bytes,
            pdf_page_count=len(jpeg_pages), created_at=now,
        )
        db.add(proposal)

        if body.send:
            if est.status == "sent":
                raise HTTPException(status_code=400, detail="Already sent")
            if lead.pipeline_version == "v1":
                raise HTTPException(
                    status_code=400,
                    detail="This lead is on the legacy GHL pipeline. Export it to the new pipeline before sending — the old GHL account is no longer reachable for SMS.",
                )
            est.status = "sent"
            est.sent_at = now
            lead.status = "sent"
            _mark_lead_estimate_sent(lead)
            lead.updated_at = now

            proposal_url = proposal_link(token, lead.division)
            _delivered = False   # Phase 2B: Estimate Presented only on a real delivery

            # Resolve channels. At least one must be on.
            send_sms_flag = bool(body.send_sms)
            also_email_flag = bool(body.also_email)
            if not send_sms_flag and not also_email_flag:
                raise HTTPException(
                    status_code=400,
                    detail="Pick at least one delivery channel — SMS or email.",
                )

            # SMS customer (when SMS channel is on). Dashboard-owned leads
            # pass the eligibility gate first; GHL-owned: unchanged.
            sms_block = _estimate_sms_block_reason(db, lead) if send_sms_flag else ""
            if sms_block:
                log_event(lead.id, "estimate_sms_blocked", f"Estimate text not sent: {sms_block}",
                          {"reason": sms_block})
            if send_sms_flag and not sms_block and lead.ghl_contact_id and lead.contact_phone:
                tiers_dict = est.to_dict()["tiers"]
                sig_price = tiers_dict.get("signature", 0)
                first_name = (lead.contact_name or "").split()[0].title() if lead.contact_name else "there"
                from services.at_fence_handoff import estimate_text
                customer_msg = estimate_text(db, lead, proposal_url)
                sms_sent = send_sms(lead.ghl_contact_id, customer_msg, lead.ghl_location_id or None)
                log_event(lead.id, "estimate_sent_to_customer",
                          f"{'SMS sent' if sms_sent else 'SMS FAILED'}: {proposal_url}")
                if sms_sent:
                    _delivered = True
                    _record_estimate_sent(
                        lead_id=lead.id, estimate_id=est.id,
                        tiers=tiers_dict, sig_price=sig_price,
                        actor_sub=((user or {}).get("sub") or "").strip(),
                        actor_name=((user or {}).get("name") or "").strip(),
                        occurred_at=now, channel="sms",
                    )
                if not sms_sent:
                    _alert_team_sms_failure(
                        customer_name=lead.contact_name or "(unnamed)",
                        customer_phone=lead.contact_phone or "(no phone)",
                        proposal_url=proposal_url,
                        lead_id=lead.id,
                    )

            # Email customer (when Email channel is on). Soft-fails on
            # missing contact_email.
            if also_email_flag and lead.ghl_contact_id:
                tiers_dict = est.to_dict()["tiers"]
                from services.at_fence_handoff import came_from_at
                email_ok, email_info = _send_estimate_email_copy(lead, proposal_url, tiers_dict,
                                                                 from_at=came_from_at(db, lead))
                log_event(
                    lead.id,
                    "estimate_emailed_to_customer" if email_ok else "estimate_email_skipped",
                    f"Email result: {email_info} ({lead.contact_email or 'no email'})",
                )
                _delivered = _delivered or bool(email_ok)

            # GHL tag + note. "estimate sent" with a space matches Alan's
            # GHL workflow vocabulary, which is what P1 Sterling Estimate
            # Sent + P04-REPLY trigger off of.
            if lead.ghl_contact_id:
                if _dashboard_owned(lead):
                    _log_estimate_tag_skipped_dashboard(lead, est.id)
                else:
                    add_contact_tag(lead.ghl_contact_id, _estimate_sent_tag(lead), lead.ghl_location_id or None)
                tiers_dict = est.to_dict()["tiers"]
                _sqft = _sqft_from_estimate(est)
                add_contact_note(lead.ghl_contact_id,
                    f"Estimate sent — Essential: ${tiers_dict.get('essential',0):,.2f} | "
                    f"Signature: ${tiers_dict.get('signature',0):,.2f} | Legacy: ${tiers_dict.get('legacy',0):,.2f}\n"
                    + (f"Sq ft: {_sqft:,.0f}\n" if _sqft > 0 else "")
                    + f"Proposal: {proposal_url}",
                    lead.ghl_location_id or None)

            # Notify team
            notify_estimate_sent(lead.to_dict(), est.to_dict()["tiers"], sender_name=((user or {}).get("name") or "").strip())
            publish("estimate_sent", {"lead_id": lead.id, "contact_name": lead.contact_name})

        db.commit()
        if body.send and _delivered:
            _sales_stage_estimate_sent(db, lead, user, est.id)

        result = est.to_dict()
        result["proposal_url"] = proposal_link(token, lead.division) if body.send else None
        result["proposal_token"] = token
        return result

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Save PDF failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class PrecallBody(BaseModel):
    done: bool
    notes: str | None = None


# ─── Correction Requests ──────────────────────────────────────────────────

# When the user adds a 'Requote Requested' stage in GHL, paste the stage ID
# here to enable automatic GHL stage moves on submit. Until then, correction
# requests fire SMS/dashboard alerts but don't touch GHL.
V2_REQUOTE_REQUESTED_STAGE_ID = ""


@router.get("/correction-requests")
def list_correction_requests(status: str = Query("pending"), user: dict = Depends(require_staff)):
    """List correction requests. Default returns pending; pass status=resolved
    or status=all for the others. Used by the dashboard red alert card."""
    db = get_db()
    try:
        q = (
            db.query(EstimateCorrectionRequest, Lead)
            .join(Lead, EstimateCorrectionRequest.lead_id == Lead.id)
        )
        if status == "pending":
            q = q.filter(EstimateCorrectionRequest.resolved_at.is_(None))
        elif status == "resolved":
            q = q.filter(EstimateCorrectionRequest.resolved_at.isnot(None))
        rows = q.order_by(EstimateCorrectionRequest.requested_at.desc()).limit(50).all()
        return [{
            **cr.to_dict(),
            "contact_name": lead.contact_name,
            "contact_phone": lead.contact_phone,
            "address": lead.address,
        } for cr, lead in rows]
    finally:
        db.close()


@router.post("/correction-requests/{request_id}/resolve")
def resolve_correction_request(request_id: str, user: dict = Depends(require_staff)):
    """Mark a correction request as resolved. Clears Estimate.correction_pending
    if there are no other unresolved requests for the same estimate."""
    db = get_db()
    try:
        cr = db.query(EstimateCorrectionRequest).filter(EstimateCorrectionRequest.id == request_id).first()
        if not cr:
            raise HTTPException(status_code=404, detail="Correction request not found")
        if cr.resolved_at:
            raise HTTPException(status_code=400, detail="Already resolved")

        cr.resolved_at = _now()

        # Clear correction_pending only if no other unresolved requests remain
        other_pending = (
            db.query(EstimateCorrectionRequest)
            .filter(
                EstimateCorrectionRequest.estimate_id == cr.estimate_id,
                EstimateCorrectionRequest.id != cr.id,
                EstimateCorrectionRequest.resolved_at.is_(None),
            )
            .count()
        )
        if other_pending == 0:
            est = db.query(Estimate).filter(Estimate.id == cr.estimate_id).first()
            if est:
                est.correction_pending = False

        db.commit()
        log_event(cr.lead_id, "correction_resolved", f"Marked correction request {cr.id} resolved")
        return cr.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/precall")
def log_precall(estimate_id: str, body: PrecallBody, user: dict = Depends(require_staff)):
    """Log whether the VA made a pre-estimate call."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        est.precall_done = body.done
        est.precall_at = _now() if body.done else None
        est.precall_notes = body.notes if body.done else None

        # Mirror onto lead so kanban cards can show a "called" indicator without
        # joining estimates on every list query.
        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if lead:
            lead.precall_done = body.done

        db.commit()

        return est.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class CloseDiscount(BaseModel):
    amount: float
    type: str  # "dollar" or "percent"
    reason: str


class CloseBody(BaseModel):
    tier: str  # essential, signature, legacy, custom
    closed_at: str | None = None
    closed_price: float | None = None
    actual_sqft: float | None = None
    upsell_per_sqft: float | None = None
    discounts: list[CloseDiscount] = []
    upsell_notes: str | None = None
    close_notes: str | None = None


@router.post("/estimates/{estimate_id}/close")
def close_estimate(estimate_id: str, body: CloseBody, user: dict = Depends(require_staff)):
    """Mark an estimate as closed/won with the selected tier.

    Authenticated as of 2026-10-01. This had no auth dependency and took no
    user at all, so the single most valuable transition in the funnel — a deal
    becoming real — was both open to the internet and credited to nobody.
    Every caller already sends a JWT (`api.closeEstimate` goes through
    `request()`), so requiring one changes no working flow.
    """
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        # Determine closed price
        if body.closed_price is not None:
            final_price = body.closed_price
        elif body.tier == "custom":
            raise HTTPException(status_code=400, detail="Custom tier requires closed_price")
        else:
            tiers = est.to_dict()["tiers"]
            final_price = float(tiers.get(body.tier, 0))

        est.closed_tier = body.tier
        est.closed_at = body.closed_at or _now()
        est.closed_price = final_price
        est.closed_actual_sqft = body.actual_sqft
        est.closed_upsell_per_sqft = body.upsell_per_sqft
        est.closed_discounts = json.dumps([d.model_dump() for d in body.discounts]) if body.discounts else None
        est.closed_upsell_notes = body.upsell_notes
        est.closed_notes = body.close_notes
        est.status = "closed"

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if lead:
            lead.status = "closed"
            lead.updated_at = _now()

        # Free up storage: clear PDF binary from proposal (JPEG pages stay for viewing)
        proposal = db.query(Proposal).filter(Proposal.estimate_id == estimate_id).first()
        if proposal and proposal.pdf_data:
            proposal.pdf_data = None
            logger.info(f"Cleared pdf_data for closed proposal {proposal.id}")

        db.commit()

        log_event(est.lead_id, "estimate_closed",
                  f"Closed: {body.tier.title()} — ${final_price:,.2f}",
                  {"tier": body.tier, "revenue": final_price})

        # Phase 2A (2026-12-02): closing an estimate records the tier and
        # price the customer chose; it is NOT a sale. Closed Won comes only
        # from verified money or an authorized override
        # (services/sale_lifecycle.py), which writes the one booked WON
        # event per sale. This used to write a second, unverified WON
        # (never used in production: 0 rows).
        try:
            from services.sale_lifecycle import _audit
            _audit(db, est.lead_id, actor=(user or {}).get("sub") or "", event="estimate_closed_unverified",
                   to_value=est.id, reason=f"{body.tier} {final_price:.2f}: not a sale until money or an override")
            db.commit()
        except Exception:
            logger.exception("Could not audit estimate close (non-fatal)")

        return est.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/reopen")
def reopen_estimate(estimate_id: str, user: dict = Depends(require_staff)):
    """Revert a closed estimate back to sent status."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        if est.status != "closed":
            raise HTTPException(status_code=400, detail="Estimate is not closed")

        est.closed_tier = None
        est.closed_at = None
        est.closed_price = None
        est.closed_actual_sqft = None
        est.closed_upsell_per_sqft = None
        est.closed_discounts = None
        est.closed_upsell_notes = None
        est.closed_notes = None
        est.status = "sent"

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if lead:
            lead.status = "sent"
            lead.updated_at = _now()

        db.commit()

        log_event(est.lead_id, "estimate_reopened",
                  f"Deal reopened — reverted to sent (by {(user.get('sub') if isinstance(user, dict) else '') or 'unknown'})")
        return est.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/estimates/{estimate_id}/cancel")
def cancel_estimate(estimate_id: str, user: dict = Depends(require_staff)):
    """Cancel a sent estimate — reverts to pending, marks proposal cancelled."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).with_for_update().first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        if est.status != "sent":
            raise HTTPException(status_code=400, detail="Only sent estimates can be cancelled")

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()

        # Stop any pending preset in the same transaction that invalidates the
        # link. Otherwise a customer who calls back can still get a stale SMS.
        for pending in db.query(SmsQueue).filter(
            SmsQueue.lead_id == est.lead_id, SmsQueue.estimate_id == estimate_id,
            SmsQueue.status == "pending", SmsQueue.send_before.isnot(None),
        ).with_for_update().all():
            pending.status = "cancelled"

        proposal = db.query(Proposal).filter(
            Proposal.estimate_id == estimate_id, Proposal.status != "cancelled"
        ).order_by(Proposal.created_at.desc()).first()
        if proposal:
            proposal.status = "cancelled"

        # Revert estimate. Normal estimates go back to "pending" so they can be
        # edited + re-sent; a custom-PDF estimate has nothing to re-send, so we
        # mark it "cancelled" outright instead of leaving a phantom empty
        # pending estimate cluttering the lead's estimate list.
        est.status = "cancelled" if (proposal and proposal.proposal_version == "custom_pdf") else "pending"
        est.sent_at = None

        # Revert lead status
        if lead:
            lead.status = "estimated"
            lead.kanban_column = "hot_lead"
            lead.updated_at = datetime.now(timezone.utc).isoformat()

        db.commit()

        log_event(est.lead_id, "estimate_cancelled",
                  f"Estimate cancelled for {lead.contact_name if lead else 'unknown'} "
                  f"(by {(user.get('sub') if isinstance(user, dict) else '') or 'unknown'})")
        publish("estimate_cancelled", {"lead_id": est.lead_id, "estimate_id": est.id})

        return est.to_dict()

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to cancel estimate {estimate_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.get("/estimates/{estimate_id}/pdf")
def get_estimate_pdf(estimate_id: str):
    """Generate and return filled PDF for an estimate."""
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")

        # Custom-PDF proposals carry the admin's uploaded file — serve that
        # verbatim instead of regenerating from the template (which would
        # produce a $0 template fill since a custom estimate has no tiers).
        custom = (
            db.query(Proposal)
            .filter(Proposal.estimate_id == estimate_id, Proposal.proposal_version == "custom_pdf")
            .order_by(Proposal.created_at.desc())
            .first()
        )
        if custom and custom.pdf_data:
            return Response(
                content=custom.pdf_data,
                media_type="application/pdf",
                headers={"Content-Disposition": f"inline; filename=proposal_{estimate_id}.pdf"},
            )

        lead = db.query(Lead).filter(Lead.id == est.lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        template = get_cached_template()
        if not template:
            raise HTTPException(status_code=404, detail="No PDF template uploaded")

        # Proposal number for this estimate (the sent proposal carries the seq).
        prop = (
            db.query(Proposal)
            .filter(Proposal.estimate_id == estimate_id)
            .order_by(Proposal.created_at.desc())
            .first()
        )
        proposal_number = _format_proposal_number(prop.proposal_seq, prop.created_at) if prop else ""

        field_map = template["field_map"] if isinstance(template["field_map"], dict) else json.loads(template["field_map"])
        tiers = est.to_dict()["tiers"]
        _fd_fin = lead.to_dict().get("form_data", {})
        _fin = _fd_fin.get("include_financing", True) is not False
        markup = get_promotion_markup_percent(db)
        values = {
            "customer_name": (lead.contact_name or "").title(),
            "address": lead.address,
            "property_address": _two_line_address(lead.address or ""),
            "prepared_by": PREPARED_BY,
            "proposal_number": proposal_number,
            "essential_price": _format_price(tiers.get("essential", 0), _fin),
            "signature_price": _format_price(tiers.get("signature", 0), _fin),
            "legacy_price": _format_price(tiers.get("legacy", 0), _fin),
            **_monthly_values(tiers),
            "date": clock.now_ct().strftime("%B %d, %Y"),
            **_slashed_price_values(tiers, markup),
            **_save_amount_values(tiers, markup),
        }
        pdf_bytes = generate_filled_pdf(template["pdf_data"], field_map, values)

        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"inline; filename=estimate_{estimate_id}.pdf"},
        )
    finally:
        db.close()
