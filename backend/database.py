from __future__ import annotations
import json
import logging
from datetime import datetime, timezone
from sqlalchemy import create_engine, Column, Text, Float, Integer, BigInteger, LargeBinary, Boolean, Index, Numeric, UniqueConstraint, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker, deferred, validates
from config import get_settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _j(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except (json.JSONDecodeError, TypeError):
            return {}
    return v if v is not None else {}


class Lead(Base):
    __tablename__ = "leads"
    __table_args__ = (
        Index("idx_leads_ghl_contact_id", "ghl_contact_id"),
        Index("idx_leads_status", "status"),
        Index("idx_leads_kanban_column", "kanban_column"),
        Index("idx_leads_created_at", "created_at"),
        Index("idx_leads_pipeline_version", "pipeline_version"),
        Index("idx_leads_name_key", "name_key"),
        Index("idx_leads_phone_key", "phone_key"),
        Index("idx_leads_phonetic_key", "phonetic_key"),
        Index("idx_leads_calls_checked_at", "calls_checked_at"),
        Index("idx_leads_messages_checked_at", "messages_checked_at"),
    )

    id = Column(Text, primary_key=True)
    ghl_contact_id = Column(Text, unique=True, nullable=True)
    ghl_location_id = Column(Text, default="")
    location_label = Column(Text, default="")
    contact_name = Column(Text, default="")
    contact_phone = Column(Text, default="")
    contact_email = Column(Text, default="")
    address = Column(Text, default="")
    zip_code = Column(Text, default="")
    # ── Identity lookup keys ──────────────────────────────────────────
    # Precomputed by services/identity.stamp_lead_keys() so a spoken or typed
    # customer name can be resolved without scanning every row through Python.
    # Kept as columns rather than computed per query because ilike is
    # case-insensitive on Postgres but ASCII-only on SQLite — matching has to
    # behave the same in tests as in production.
    name_key = Column(Text, default="")          # normalized contact_name
    phonetic_key = Column(Text, default="")      # spelling-tolerant key
    phone_key = Column(Text, default="")         # last 10 digits of the phone
    # Spellings Alan has confirmed mean THIS customer ("Nalonso" on the
    # Nolasco row). This — not the phonetic key — is what handles badly
    # mangled voice transcription; see services/name_match.phonetic_key.
    identity_aliases = Column(Text, default="[]")   # JSON list of strings
    # Soft pointer to the canonical Lead when a human has confirmed two rows
    # are the same person. NEVER set automatically. Nothing is moved or
    # deleted; the resolver just follows it.
    duplicate_of = Column(Text, default="")
    # When the call poller last asked GHL whether this lead has new calls.
    # Ordering on it turns the poller from "re-scan the same arbitrary 200
    # leads every 10 minutes forever" into a rotation that covers everyone.
    # Empty string sorts first, so a lead never checked goes to the front.
    calls_checked_at = Column(Text, default="")
    # Same rotation cursor for the text-message poller: least recently
    # checked first, stamped every visit. See services/poller.py.
    messages_checked_at = Column(Text, default="")
    service_type = Column(Text, default="fence_staining")
    status = Column(Text, default="new")
    kanban_column = Column(Text, default="new_lead")
    priority = Column(Text, default="MEDIUM")
    # Manual "top priority" star, toggled by an admin from the Hit List. Purely a
    # visual flag (does not reorder the queue). Distinct from `priority` above.
    starred = Column(Boolean, default=False, nullable=False)
    pipeline_version = Column(Text, default="v1", nullable=False)
    # Company division this lead belongs to: "fence" (Sterling Fence Staining,
    # the default/original) or "brick" (Sterling Brick Staining). Scopes the
    # whole dashboard when a division is active. Existing rows backfill to "fence".
    division = Column(Text, default="fence", nullable=False)
    form_data = Column(Text, default="{}")
    customer_responded = Column(Boolean, default=False)
    customer_response_text = Column(Text, default="")
    precall_done = Column(Boolean, default=False)
    ghl_opportunity_id = Column(Text, default="")
    ghl_pipeline_stage_id = Column(Text, default="")
    is_test = Column(Boolean, default=False)
    # New-customer pricing (Alan, 2026-11-04: "10% more on everything" for a
    # brand-new person; anyone already in the system keeps today's prices).
    # The percent every price for this lead goes up by, set once when the
    # lead is first created (services/new_pricing.py) and never after. 0 =
    # today's prices, which is every lead that existed before this shipped.
    price_uplift_pct = Column(Float, default=0.0)
    # Internal-only estimator routing — NOT a GHL stage. "" (none) |
    # "needed" (admin dropped it in the Estimator Needed column, awaiting a
    # scheduled visit) | "scheduled" (an EstimatorVisit now exists). Lives
    # purely on the dashboard; never pushed to GHL.
    estimator_status = Column(Text, default="")
    # Free-text notes the estimator takes during the on-site estimate. Shown in
    # the Estimator tab on Lead Detail (and the estimator's own lead page).
    estimator_notes = Column(Text, default="")
    # Dashboard-only Daily Task List status overlay. "" = none; the only value
    # today is "waiting_updated_estimate" (customer wants a requote). Never
    # pushed to GHL; cleared automatically whenever the GHL stage changes.
    daily_task_status = Column(Text, default="")
    viewed_at = Column(Text, nullable=True)
    proposal_viewed_at = Column(Text, nullable=True)
    proposal_last_viewed_at = Column(Text, nullable=True)
    proposal_view_count = Column(Integer, default=0)
    ghl_created_at = Column(Text, default="")
    dashboard_synced_at = Column(Text, default="")
    # Speed to lead (Alan, 2026-10-19): the on-call person a new lead was
    # given to, when the 5-minute clock started, when they first called
    # (seen in GHL or tapped "I called"), and when Alan was told nobody had.
    oncall_to = Column(Text, default="")           # users.username
    oncall_at = Column(Text, default="")           # ISO UTC, clock start
    first_call_at = Column(Text, default="")
    first_call_by = Column(Text, default="")
    oncall_late_at = Column(Text, default="")
    # A call-back promised on a call, with the time when one was said
    # (Alan, 2026-10-19: "call me back at 5" → text whoever's on at 5).
    callback_at = Column(Text, default="")         # ISO UTC
    callback_note = Column(Text, default="")       # "asked for a call at 5:00 PM"
    callback_source = Column(Text, default="")     # recording id it came from
    callback_alerted_at = Column(Text, default="")
    callback_owner = Column(Text, default="")      # users.username who promised it
    # Who on the team typed this contact into GHL by hand (a referral, a
    # call-in), or "" for a form fill. No 5-minute clock, not in speed to lead
    # (Alan, 2026-10-20, Teila Ebrahimi: Amir's referral, Olga added her).
    added_by = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    # Single Google-Maps measurement screenshot uploaded by the VA for admin
    # review. Single image at a time — re-upload replaces it; delete clears it.
    # Wrapped in deferred() — every Lead query in webhooks/poller is a
    # single-row .first() lookup; without this, every one of those (90k+
    # per week) would stream the full image BLOB. Now it loads only on
    # explicit attribute access (the upload/view endpoints).
    measurement_image_data = deferred(Column(LargeBinary, nullable=True))
    # Existence flag — set on upload so to_dict() can answer "is there an image?"
    # without triggering a BLOB load. Accessing measurement_image_data directly
    # (even `is not None`) forces SQLAlchemy to fetch the full BLOB from
    # Postgres, which is fatal for egress when the dashboard fetches many leads.
    has_measurement_image = Column(Boolean, default=False, nullable=False)
    measurement_filename = Column(Text, default="")
    measurement_mime = Column(Text, default="")
    measurement_uploaded_at = Column(Text, nullable=True)
    measurement_uploaded_by = Column(Text, default="")

    # Fence Staining Scope tool — a VA-traced blue/red fence markup over an
    # uploaded aerial screenshot, sent to the customer before the estimate to
    # visually confirm scope. Same deferred-BLOB + existence-flag pattern as
    # measurement_image_data above, doubled for the two images involved: the
    # raw upload (source) and the branded export the customer actually sees.
    fence_scope_source_image = deferred(Column(LargeBinary, nullable=True))
    has_fence_scope_source = Column(Boolean, default=False, nullable=False)
    fence_scope_source_mime = Column(Text, default="")
    fence_scope_export_image = deferred(Column(LargeBinary, nullable=True))
    has_fence_scope_export = Column(Boolean, default=False, nullable=False)
    fence_scope_export_mime = Column(Text, default="")
    # JSON array of traced segments: [{id, color, points:[{x,y}...], arrowDirection}, ...]
    # Coordinates are normalized 0.0-1.0 against the source image so the scope
    # survives re-export at any resolution.
    fence_scope_segments_json = Column(Text, default="")
    # How far the aerial screenshot is turned for display: 0/90/180/270. A
    # phone screenshot of a map rarely arrives with the street on the right
    # side, and the traced points are rotated with it, so this has to be
    # stored or a reload would put the trace back on an unrotated photo.
    fence_scope_rotation = Column(Integer, default=0, nullable=False)
    # Mirrored left-to-right, applied before the rotation. Needed because an
    # aerial screenshot's street can end up on the wrong side of the house.
    fence_scope_mirrored = Column(Boolean, default=False, nullable=False)
    # Sharpen + contrast + colour lift, applied client-side when rendering.
    fence_scope_enhanced = Column(Boolean, default=False, nullable=False)
    # A photorealistic re-render of the screenshot from OpenAI's image model —
    # stored ALONGSIDE the original, never over it, because the model redraws
    # the property rather than enhancing it and the original is the only
    # trustworthy record of what's actually there.
    fence_scope_ai_image = deferred(Column(LargeBinary, nullable=True))
    has_fence_scope_ai = Column(Boolean, default=False, nullable=False)
    fence_scope_ai_mime = Column(Text, default="")
    # Model, quality, requested size and token usage, for tracking spend.
    fence_scope_ai_meta = Column(Text, default="")
    fence_scope_ai_generated_at = Column(Text, nullable=True)
    # Which photo the scope actually uses: the original, or the re-render.
    fence_scope_use_ai = Column(Boolean, default=False, nullable=False)
    # Unguessable token for the public image URL texted to the customer. Their
    # phone fetches the picture itself, so it cannot sit behind a login.
    fence_scope_share_token = Column(Text, nullable=True)
    fence_scope_sent_at = Column(Text, nullable=True)
    # The number of the drawing open in the editor ("Photo 2"). NULL = one
    # past the highest filed drawing. Kept so reopening Photo 1 still calls it
    # Photo 1 (Alan, 2026-10-14).
    fence_scope_drawing_no = Column(Integer, nullable=True)
    # A carrier-sized copy of the export. The full-quality PNG runs to 8MB and
    # MMS tops out at 5MB, so what gets texted is a compressed JPEG — kept
    # beside the original rather than replacing it.
    fence_scope_mms_image = deferred(Column(LargeBinary, nullable=True))
    fence_scope_mms_mime = Column(Text, default="")
    fence_scope_updated_at = Column(Text, nullable=True)
    fence_scope_updated_by = Column(Text, default="")

    # Marketing attribution. Default to "ad" because virtually all leads come
    # from paid ads; admin can override on the lead detail page if it's a
    # referral / GMB / repeat customer.
    lead_source = Column(Text, default="ad")

    # Follow-up engine routing:
    #   delivery_method — "unknown" | "imessage" | "sms". Engine tries
    #     iMessage first when unknown; sets sms on the first iMessage
    #     failure so future sends skip the latency tax.
    #   do_not_contact — true after the AI detects an opt-out reply
    #     ("stop texting", "don't message me again"). Sets a hard floor:
    #     no further follow-up sends, period.
    #   last_send_failure — most recent GHL-side send failure reason for
    #     debugging.
    delivery_method = Column(Text, default="unknown")
    do_not_contact = Column(Boolean, default=False)
    last_send_failure = Column(Text, default="")

    # Deposit flow — anti-cancellation gate added 2026-06-07 after Alan
    # reported 3 customer cancellations in 3 days. Flat $250, non-refundable.
    # Lives on Lead (not ScheduledJob) because the deposit invoice is sent
    # BEFORE the job is scheduled — once the customer agrees on a sales call,
    # before any ScheduledJob row exists.
    #
    # deposit_status state machine:
    #   ""          — default; no deposit flow started for this lead
    #   "pending"   — invoice + payment link sent, awaiting customer payment
    #   "paid"      — QB webhook confirmed receipt
    #   "waived"    — Alan explicitly skipped (trusted customer)
    deposit_status = Column(Text, default="")
    deposit_amount = Column(Numeric(10, 2), default=0)
    deposit_invoice_sent_at = Column(Text, nullable=True)
    deposit_paid_at = Column(Text, nullable=True)
    # Public URL the customer taps to pay. Comes from QuickBooks when the
    # deposit invoice is created.
    deposit_payment_link = Column(Text, default="")
    # QB invoice id for the deposit — used by the webhook handler to map
    # an incoming payment confirmation back to the right Lead row.
    deposit_qb_invoice_id = Column(Text, default="")
    # How the deposit was paid when recorded manually (e.g. "Zelle", "Cash",
    # "Check"). Empty for QB-link payments (the normal, automatic path).
    deposit_paid_method = Column(Text, default="")

    # Sprint 3 T3.A (2026-06-07). Geocoded lat/lng for route-clustering
    # against ScheduledJob.lat/lng. Lazy-filled the first time the
    # nearby-jobs endpoint is hit for a lead that has an address but no
    # coords yet — same pattern ScheduledJob uses. ZIP is already on
    # Lead via the existing zip_code column, so no duplicate column here.
    lat = Column(Float, default=0.0)
    lng = Column(Float, default=0.0)
    geocoded_at = Column(Text, nullable=True)

    # Exterior painting (stucco/brick) photo-based AI estimate.
    # exterior_capture_token: unguessable token issued to the customer
    #   so they can hit /capture/<token> to upload photos without auth.
    # exterior_photos_json: JSON list of {url, source, uploaded_at, label}
    #   for both customer-captured + VA-added photos.
    # exterior_estimate_json: the AI estimator's output + any VA overrides
    #   ({sqft_min, sqft_max, perimeter_ft, height_ft, stories, opening_pct,
    #    confidence, generated_at, va_overrides, applied_sqft}).
    exterior_capture_token = Column(Text, default="", index=True)
    exterior_photos_json = Column(Text, default="[]")
    exterior_estimate_json = Column(Text, default="{}")
    # Activity timeline for the customer's capture-page session. Stamped
    # on link-send, page-open, photo-upload, submit, cancel. Lets VA see
    # at a glance whether the customer is engaging, stalled, or done —
    # drives the status pill on the Exterior tab. Separate from the
    # estimate_json so a re-run of the AI estimator doesn't blow it away.
    exterior_activity_json = Column(Text, default="{}")

    # FenceScope guided video-estimate capture (see fencescope.md). Same
    # token + activity-timeline pattern as the exterior capture above, kept as
    # its own columns so the two customer-capture flows never conflate. The
    # video + damage photos themselves live in VideoEstimateSubmission rows
    # (Supabase Storage), not on the lead.
    video_capture_token = Column(Text, default="", index=True)
    video_capture_activity_json = Column(Text, default="{}")

    # Sales pipeline (sprint 2026-12-01, docs/audits/sprint-72h-plan-2026-12-01.md
    # M1). Blank = not on the 5-stage board yet. sales_stage is one of
    # new_lead | info_needed | estimate_sent | won | closed. sales_owner says who
    # drives the stage: 'ghl' (today's behaviour) until a lead is cut over.
    sales_stage = Column(Text, default="")
    sales_stage_at = Column(Text, default="")
    closed_reason = Column(Text, default="")
    sales_owner = Column(Text, default="ghl")
    deal_owner = Column(Text, default="")       # closer credited with the deal
    claimed_by = Column(Text, default="")       # claim lock: who is working it now
    claimed_at = Column(Text, default="")
    meta_lead_id = Column(Text, default="")     # Meta lead-form id (CAPI key)
    # The job's real value once won, when the dashboard has no sale of its own
    # for it (Alan 2026-12-14: the 192 paid jobs moved in from GHL showed their
    # estimate price, not what was agreed and paid). Same number as the GHL
    # Closed Won card. NULL = work it out from the sale / estimate as before.
    won_value = Column(Float, nullable=True)
    # Phase 2A/2B (2026-12-02, _PHASE2_COLUMNS). Lead owner = deal_owner,
    # task owner = task_follow_ups.assigned_to, closing credit = closed_by.
    closed_by = Column(Text, default="")
    first_contact_by = Column(Text, default="")
    seq_a_anchor_at = Column(Text, default="")
    seq_b_anchor_at = Column(Text, default="")
    sales_opp_id = Column(Text, default="")

    @validates("contact_email")
    def _fix_email(self, _key, value):
        """"name@gmailcom" is saved as "name@gmail.com", wherever it came from."""
        from services.email_fix import clean_email
        return clean_email(value) if isinstance(value, str) else value

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "ghl_contact_id": self.ghl_contact_id,
            "ghl_location_id": self.ghl_location_id,
            "location_label": self.location_label,
            "contact_name": self.contact_name,
            "contact_phone": self.contact_phone,
            "contact_email": self.contact_email,
            "address": self.address,
            "zip_code": self.zip_code,
            # The house's saved map point. The lead page's measuring map opens
            # on it; without it the map looked the typed address up again and
            # a typo sent it to the wrong place (2026-12-18).
            "lat": float(self.lat or 0),
            "lng": float(self.lng or 0),
            "service_type": self.service_type,
            "price_uplift_pct": float(self.price_uplift_pct or 0),
            "status": self.status,
            "kanban_column": self.kanban_column,
            "priority": self.priority,
            "starred": bool(self.starred),
            "pipeline_version": self.pipeline_version or "v1",
            "division": self.division or "fence",
            "ghl_pipeline_stage_id": self.ghl_pipeline_stage_id or "",
            "estimator_status": self.estimator_status or "",
            "form_data": _j(self.form_data),
            "customer_responded": bool(self.customer_responded),
            "customer_response_text": self.customer_response_text or "",
            "precall_done": bool(self.precall_done),
            "ghl_opportunity_id": self.ghl_opportunity_id or "",
            "viewed_at": self.viewed_at,
            "proposal_viewed_at": self.proposal_viewed_at,
            "proposal_last_viewed_at": self.proposal_last_viewed_at,
            "proposal_view_count": self.proposal_view_count or 0,
            "ghl_created_at": self.ghl_created_at or self.created_at,
            "dashboard_synced_at": self.dashboard_synced_at or self.created_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "measurement_uploaded": bool(self.has_measurement_image),
            "measurement_filename": self.measurement_filename or "",
            "measurement_uploaded_at": self.measurement_uploaded_at,
            "measurement_uploaded_by": self.measurement_uploaded_by or "",
            "fence_scope_has_source": bool(self.has_fence_scope_source),
            "fence_scope_has_export": bool(self.has_fence_scope_export),
            "fence_scope_updated_at": self.fence_scope_updated_at,
            "fence_scope_updated_by": self.fence_scope_updated_by or "",
            "lead_source": self.lead_source or "ad",
            "delivery_method": self.delivery_method or "unknown",
            "do_not_contact": bool(self.do_not_contact),
            "last_send_failure": self.last_send_failure or "",
            "deposit_status": self.deposit_status or "",
            "deposit_amount": float(self.deposit_amount or 0),
            "deposit_invoice_sent_at": self.deposit_invoice_sent_at,
            "deposit_paid_at": self.deposit_paid_at,
            "deposit_payment_link": self.deposit_payment_link or "",
            "deposit_qb_invoice_id": self.deposit_qb_invoice_id or "",
            "deposit_paid_method": self.deposit_paid_method or "",
            "exterior_capture_token": self.exterior_capture_token or "",
            "exterior_photos": _j(self.exterior_photos_json) if self.exterior_photos_json else [],
            "exterior_estimate": _j(self.exterior_estimate_json) if self.exterior_estimate_json else {},
            "exterior_activity": _j(self.exterior_activity_json) if self.exterior_activity_json else {},
            "video_capture_token": self.video_capture_token or "",
            "video_capture_activity": _j(self.video_capture_activity_json) if self.video_capture_activity_json else {},
        }


class Estimate(Base):
    __tablename__ = "estimates"
    __table_args__ = (
        Index("idx_estimates_lead_id", "lead_id"),
        Index("idx_estimates_status", "status"),
        Index("idx_estimates_sent_at", "sent_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    service_type = Column(Text, default="fence_staining")
    status = Column(Text, default="pending")
    inputs = Column(Text, default="{}")
    breakdown = Column(Text, default="[]")
    estimate_low = Column(Float, default=0.0)
    estimate_high = Column(Float, default=0.0)
    tiers = Column(Text, default="{}")
    approval_status = Column(Text, default="")
    approval_reason = Column(Text, default="")
    approval_token = Column(Text, nullable=True)
    owner_notes = Column(Text, default="")
    created_at = Column(Text, default="")
    sent_at = Column(Text, nullable=True)
    closed_tier = Column(Text, nullable=True)  # essential, signature, legacy, custom
    closed_at = Column(Text, nullable=True)
    closed_price = Column(Float, nullable=True)
    closed_actual_sqft = Column(Float, nullable=True)
    closed_upsell_per_sqft = Column(Float, nullable=True)
    closed_discounts = Column(Text, nullable=True)  # JSON array
    closed_upsell_notes = Column(Text, nullable=True)
    closed_notes = Column(Text, nullable=True)
    precall_done = Column(Boolean, default=False)
    precall_at = Column(Text, nullable=True)
    precall_notes = Column(Text, nullable=True)
    correction_pending = Column(Boolean, default=False)

    # Free-form label the VA can attach to a sent estimate to identify it in
    # the lead's history (e.g. "v1 — 6ft cedar", "after Olga discount").
    # Local-only annotation; never pushed to GHL.
    label = Column(Text, default="")
    # Phase 2B (2026-12-02): who built it / who sent it (usernames).
    prepared_by = Column(Text, default="")
    sent_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "service_type": self.service_type,
            "status": self.status,
            "inputs": _j(self.inputs),
            "breakdown": _j(self.breakdown) if self.breakdown else [],
            "estimate_low": self.estimate_low,
            "estimate_high": self.estimate_high,
            "tiers": _j(self.tiers),
            "approval_status": self.approval_status,
            "approval_reason": self.approval_reason,
            "approval_token": self.approval_token,
            "owner_notes": self.owner_notes or "",
            "created_at": self.created_at,
            "sent_at": self.sent_at,
            "closed_tier": self.closed_tier,
            "closed_at": self.closed_at,
            "closed_price": self.closed_price,
            "closed_actual_sqft": self.closed_actual_sqft,
            "closed_upsell_per_sqft": self.closed_upsell_per_sqft,
            "closed_discounts": _j(self.closed_discounts) if self.closed_discounts else [],
            "closed_upsell_notes": self.closed_upsell_notes or "",
            "closed_notes": self.closed_notes or "",
            "precall_done": self.precall_done or False,
            "precall_at": self.precall_at,
            "precall_notes": self.precall_notes or "",
            "correction_pending": bool(self.correction_pending),
            "label": self.label or "",
        }


class EstimateCorrectionRequest(Base):
    """Customer-submitted requests to correct an estimate (e.g., wrong fence sides).
    Multiple requests per estimate are allowed — each submission is a new row so
    history is preserved. The parent estimate's correction_pending flag mirrors
    whether any unresolved request exists."""
    __tablename__ = "estimate_correction_requests"
    __table_args__ = (
        Index("idx_correction_requests_estimate", "estimate_id"),
        Index("idx_correction_requests_lead", "lead_id"),
        Index("idx_correction_requests_resolved_at", "resolved_at"),
    )

    id = Column(Text, primary_key=True)
    estimate_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    text = Column(Text, nullable=False)
    requested_at = Column(Text, nullable=False)
    resolved_at = Column(Text, nullable=True)
    resolved_by = Column(Text, nullable=True)
    escalated_at = Column(Text, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "estimate_id": self.estimate_id,
            "lead_id": self.lead_id,
            "text": self.text,
            "requested_at": self.requested_at,
            "resolved_at": self.resolved_at,
            "resolved_by": self.resolved_by,
            "escalated_at": self.escalated_at,
            "status": "resolved" if self.resolved_at else "pending",
        }


class Proposal(Base):
    __tablename__ = "proposals"
    __table_args__ = (
        Index("idx_proposals_estimate_id", "estimate_id"),
        Index("idx_proposals_lead_id", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    token = Column(Text, unique=True, nullable=False)
    estimate_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    status = Column(Text, default="sent")  # sent, viewed
    proposal_version = Column(Text, default="pdf")
    # Header brand override for the customer proposal view. "" = default
    # (Sterling Fence Staining + "sides included" list); "brick" = Sterling
    # Brick Staining with the sides list hidden (whole-house brick staining).
    header_variant = Column(Text, default="")
    # Running proposal number sequence. Rendered on the PDF as
    # SF-<year>-<seq:05d>. Assigned once when the estimate is sent; NULL for
    # legacy proposals + custom-PDF sends (the number is a template field).
    proposal_seq = Column(Integer, nullable=True)
    # Deferred — only loaded when the customer/admin actually downloads
    # the full PDF. Every Proposal list/get query would otherwise stream
    # the whole BLOB.
    pdf_data = deferred(Column(LargeBinary, nullable=True))
    pdf_page_count = Column(Integer, default=0)
    first_viewed_at = Column(Text, nullable=True)
    last_viewed_at = Column(Text, nullable=True)
    view_count = Column(Integer, default=0)
    created_at = Column(Text, default="")
    # The interactive proposal's quoted price ends 30 days after the send
    # unless the office extended it, per customer, to this ISO date.
    extended_until = Column(Text, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "token": self.token,
            "estimate_id": self.estimate_id,
            "lead_id": self.lead_id,
            "status": self.status,
            "proposal_version": self.proposal_version,
            "header_variant": self.header_variant or "",
            "has_pdf": (self.pdf_page_count or 0) > 0,
            "first_viewed_at": self.first_viewed_at,
            "last_viewed_at": self.last_viewed_at,
            "view_count": self.view_count or 0,
            "created_at": self.created_at,
        }


class ProposalPage(Base):
    """Pre-rasterized JPEG pages for instant PDF viewing."""
    __tablename__ = "proposal_pages"
    __table_args__ = (
        Index("idx_proposal_pages_token_page", "token", "page_num"),
        Index("idx_proposal_pages_proposal_id", "proposal_id"),
    )

    id = Column(Text, primary_key=True)
    proposal_id = Column(Text, nullable=False)
    token = Column(Text, nullable=False)
    page_num = Column(Integer, nullable=False)
    # Deferred — proposal page JPEGs only load when explicitly served
    # via the page-image endpoint (Supabase Storage is the primary path
    # now; this is legacy fallback).
    image_data = deferred(Column(LargeBinary, nullable=False))  # JPEG bytes (legacy + fallback)
    # Path inside Supabase Storage (e.g. "<token>/page-0.jpg"). When set,
    # the customer-facing proposal view loads the image directly from the
    # Storage CDN — bypasses our backend entirely. Empty = serve from
    # image_data via the legacy /proposal/{token}/page/{n} endpoint.
    storage_path = Column(Text, default="")
    created_at = Column(Text, default="")


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("idx_messages_lead_id", "lead_id"),
        Index("idx_messages_ghl_message_id", "ghl_message_id"),
    )

    id = Column(Text, primary_key=True)
    ghl_contact_id = Column(Text, default="")
    lead_id = Column(Text, nullable=True)
    direction = Column(Text, default="inbound")  # inbound, outbound
    body = Column(Text, default="")
    message_type = Column(Text, default="SMS")
    ghl_message_id = Column(Text, nullable=True, unique=True)
    created_at = Column(Text, default="")
    # GHL returns an `attachments` array on every message; the poller stored
    # only `body` until 2026-09-29, so a customer's photo or video arrived as
    # an empty message and the AI readers saw nothing where a picture was.
    # Customers send fence photos, damage close-ups and colours they like.
    # JSON array of URLs, "[]" when there are none.
    attachments_json = Column(Text, default="[]")
    # Inbound emails only: when the customer's own words were fetched from
    # the full email (services/email_replies.py). Empty = not yet.
    email_checked_at = Column(Text, default="")
    # Delivery tracking (sprint 2026-12-01, M8). Blank = not tracked.
    delivery_status = Column(Text, default="")
    provider_id = Column(Text, default="")


class Contact(Base):
    """A 1:1 mirror of the GHL contact list.

    Why this exists: the lead pipeline only ever created rows for contacts
    that had an *opportunity card* in one of two pipelines, so a contact with
    no card was invisible to the whole dashboard — 469 of 1,972 on the day
    this was written. `leads` is therefore a subset of the customer base, not
    the customer base, and no audit run against it can be complete.

    This table is the complete set. GHL is the system of record: every field
    here is overwritten from GHL on each sync, names included. One row per GHL
    contact (`ghl_contact_id` unique), ordered by `date_added` so the page
    reads in the same order as the GHL contact list.

    `lead_id` links to the pipeline row when one exists — matched on GHL id
    first, then on `phone_key` so a contact re-created in a newer GHL account
    attaches to the lead it already had instead of duplicating it.
    """
    __tablename__ = "contacts"
    __table_args__ = (
        Index("idx_contacts_phone_key", "phone_key"),
        Index("idx_contacts_date_added", "date_added"),
        Index("idx_contacts_lead_id", "lead_id"),
        Index("idx_contacts_location", "ghl_location_id"),
    )

    id = Column(Text, primary_key=True)
    ghl_contact_id = Column(Text, unique=True, nullable=False)
    ghl_location_id = Column(Text, default="")
    name = Column(Text, default="")
    first_name = Column(Text, default="")
    last_name = Column(Text, default="")
    phone = Column(Text, default="")
    # Last 10 digits — services.name_match.phone_key. The dedupe key, since
    # the same person is written "+1281…", "(281) …" and "281-…" across
    # accounts, forms and imports.
    phone_key = Column(Text, default="")
    email = Column(Text, default="")
    address = Column(Text, default="")
    city = Column(Text, default="")
    state = Column(Text, default="")
    postal_code = Column(Text, default="")
    country = Column(Text, default="")
    source = Column(Text, default="")
    # Where they came from (services/lead_channel.py): website, facebook_ad,
    # facebook_messenger, phone_call, added_by_team; plus the Meta campaign,
    # ad set and ad (names and ids) on an ad lead. Refreshed every sweep.
    channel = Column(Text, default="")
    ad_campaign = Column(Text, default="")
    ad_campaign_id = Column(Text, default="")
    ad_set = Column(Text, default="")
    ad_set_id = Column(Text, default="")
    ad_name = Column(Text, default="")
    ad_id = Column(Text, default="")
    contact_type = Column(Text, default="")      # GHL "type": lead | customer
    tags_json = Column(Text, default="[]")
    # GHL's own do-not-disturb flag. Mirrored so the contact list can show it;
    # the send path still enforces Lead.do_not_contact separately.
    dnd = Column(Boolean, default=False)
    # GHL's per-channel opt-out for texts (dndSettings.SMS). Set by a STOP
    # reply — or by Twilio when the number bounces; dnd_note keeps GHL's
    # reason so the two can be told apart. The all-channel `dnd` above is
    # only ever set by hand, which is why it was 2 of 2,042.
    dnd_sms = Column(Boolean, default=False)
    dnd_note = Column(Text, default="")
    date_added = Column(Text, default="")        # GHL dateAdded — the sort order
    date_updated = Column(Text, default="")
    lead_id = Column(Text, nullable=True)        # NULL = in GHL, never a lead
    # How lead_id was resolved: "ghl_id" | "phone" | "" (no lead).
    link_method = Column(Text, default="")
    first_synced_at = Column(Text, default="")
    synced_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "ghl_contact_id": self.ghl_contact_id,
            "ghl_location_id": self.ghl_location_id or "",
            "name": self.name or "",
            "first_name": self.first_name or "",
            "last_name": self.last_name or "",
            "phone": self.phone or "",
            "phone_key": self.phone_key or "",
            "email": self.email or "",
            "address": self.address or "",
            "city": self.city or "",
            "state": self.state or "",
            "postal_code": self.postal_code or "",
            "source": self.source or "",
            "contact_type": self.contact_type or "",
            "tags": _j(self.tags_json) or [],
            "dnd": bool(self.dnd),
            "dnd_sms": bool(self.dnd_sms),
            "dnd_note": self.dnd_note or "",
            "date_added": self.date_added or "",
            "date_updated": self.date_updated or "",
            "lead_id": self.lead_id,
            "link_method": self.link_method or "",
            "synced_at": self.synced_at or "",
        }


class PricingConfig(Base):
    __tablename__ = "pricing_config"

    service_type = Column(Text, primary_key=True)
    config = Column(Text, default="{}")  # JSON
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "service_type": self.service_type,
            "config": _j(self.config),
            "updated_at": self.updated_at,
        }


class AutomationLog(Base):
    __tablename__ = "automation_log"

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=True)
    event_type = Column(Text, default="")
    detail = Column(Text, default="")
    metadata_json = Column(Text, default="{}")
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "event_type": self.event_type,
            "detail": self.detail,
            "metadata": _j(self.metadata_json),
            "created_at": self.created_at,
        }


class GhlFieldMapping(Base):
    __tablename__ = "ghl_field_mapping"

    ghl_field_id = Column(Text, primary_key=True)
    ghl_field_key = Column(Text, default="")
    ghl_field_name = Column(Text, default="")
    our_field_name = Column(Text, nullable=True)
    created_at = Column(Text, default="")


class NotificationLog(Base):
    __tablename__ = "notifications_log"

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    channel = Column(Text, default="")
    recipient = Column(Text, default="")
    event = Column(Text, default="")
    detail = Column(Text, default="")
    created_at = Column(Text, default="")


class User(Base):
    __tablename__ = "users"

    id = Column(Text, primary_key=True)
    username = Column(Text, unique=True, nullable=False)
    display_name = Column(Text, default="")
    password_hash = Column(Text, nullable=False)
    role = Column(Text, default="va")  # admin, va, worker
    # Cosmetic job title shown instead of the role label ("Lead Tech",
    # "Crew Chief"). Display only — `role` above is what actually governs
    # access, so a title can never widen what someone can see.
    job_title = Column(Text, default="")
    employee_id = Column(Text, nullable=True, default="")  # set when role == "worker", links to Employee row
    # Manager capability: a worker-role user who sees ALL jobs (not just ones
    # assigned to them) while keeping the price-free employee view. Used for a
    # project manager who oversees every crew without admin tools.
    see_all_jobs = Column(Boolean, default=False)
    # No daily clock-in for this person (Alan, 2026-10-16: Chris is paid a
    # flat amount per job, not by the hour).
    no_clock_in = Column(Boolean, default=False)
    # Crew screens in Spanish for this person (Alan, 2026-10-16: Jose).
    spanish = Column(Boolean, default=False)
    # A worker's usual hourly rate (Alan, 2026-10-20): pay on a job defaults
    # to it, so "Pay not set" only shows when there's no rate on file.
    hourly_rate = Column(Float, default=0.0)
    # Day-rate workers (Alan, 2026-12-20: two new HOA workers, "$180 bucks
    # 7am-5pm"). day_rate > 0 = paid by the day; they tap Start my day /
    # End my day at the storage unit, and day_hours ("07:00-17:00") is what
    # the office checks those taps against.
    day_rate = Column(Float, default=0.0)
    day_hours = Column(Text, default="")
    # Per-account permission overrides — JSON {permission_key: bool} layered on
    # top of the role defaults (see api/permissions.py). Empty = pure role
    # defaults. The base role still governs server-side data security.
    permissions = Column(Text, default="{}")
    # Archived / offboarded account — blocks login without deleting the row
    # (so history + linked data stay intact). Flip back to False to re-enable.
    disabled = Column(Boolean, default=False)
    # On call (Alan, 2026-10-19): where this person gets new-lead alerts.
    # The VAs have Honduran numbers, so WhatsApp, not SMS/iMessage.
    phone = Column(Text, default="")               # E.164, e.g. +15550100001
    alert_channel = Column(Text, default="whatsapp")   # whatsapp | sms
    ghl_user_id = Column(Text, default="")         # GHL user: leads get assigned to them in GHL
    ghl_contact_id = Column(Text, default="")      # their own GHL contact, used to message them
    created_at = Column(Text, default="")
    # Sales roles + availability routing (sprint 2026-12-01, M2). Off by
    # default so nobody is routed anything until switched on.
    closer = Column(Boolean, default=False)
    followup_specialist = Column(Boolean, default=False)
    availability = Column(Text, default="off")
    availability_at = Column(Text, default="")


class OnCallShift(Base):
    """Who answers new leads when (Alan, 2026-10-19). One row per person per
    block of a day; the schedule changes week to week. Minutes from
    midnight, Houston time."""
    __tablename__ = "on_call_shifts"
    __table_args__ = (Index("idx_on_call_shifts_date", "date"),)

    id = Column(Text, primary_key=True)
    username = Column(Text, default="")
    date = Column(Text, default="")                # YYYY-MM-DD, Houston
    start_min = Column(Integer, default=480)       # 8:00
    end_min = Column(Integer, default=1200)        # 20:00
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")
    reminded_at = Column(Text, default="")         # the 10-minutes-before text went out

    def to_dict(self) -> dict:
        return {"id": self.id, "username": self.username or "", "date": self.date or "",
                "start_min": int(self.start_min or 0), "end_min": int(self.end_min or 0)}


class OnCallBreak(Base):
    """"I need a break, can someone cover?" (Alan, 2026-10-19). Open until
    someone on the team taps "I'll take it"; then the schedule is split so
    they're on for the window and the requester is back on after it."""
    __tablename__ = "on_call_breaks"
    __table_args__ = (Index("idx_on_call_breaks_date", "date"),)

    id = Column(Text, primary_key=True)
    username = Column(Text, default="")            # who needs the break
    date = Column(Text, default="")                # YYYY-MM-DD, Houston
    start_min = Column(Integer, default=0)
    end_min = Column(Integer, default=0)
    status = Column(Text, default="open")          # open | taken | cancelled
    taken_by = Column(Text, default="")
    taken_at = Column(Text, default="")
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {"id": self.id, "username": self.username or "", "date": self.date or "",
                "start_min": int(self.start_min or 0), "end_min": int(self.end_min or 0),
                "status": self.status or "open", "taken_by": self.taken_by or ""}


class RolePermission(Base):
    """Per-role permission default overrides. One row per role (admin|va|worker)
    holding a JSON {permission_key: bool} map applied on top of the code
    baseline in api/permissions.py. Lets an admin retune what each role sees by
    default without touching every account."""
    __tablename__ = "role_permissions"

    role = Column(Text, primary_key=True)            # admin | va | worker
    permissions = Column(Text, default="{}")         # JSON {key: bool} overrides
    updated_at = Column(Text, default="")


class AiFenceAnalysis(Base):
    __tablename__ = "ai_fence_analyses"
    __table_args__ = (
        Index("idx_ai_fence_address", "normalized_address"),
    )

    id = Column(Text, primary_key=True)
    address = Column(Text, nullable=False)
    normalized_address = Column(Text, nullable=False)
    lat = Column(Float, default=0.0)
    lng = Column(Float, default=0.0)
    zip_code = Column(Text, default="")
    analysis_json = Column(Text, default="{}")
    total_linear_feet = Column(Float, default=0.0)
    overall_confidence = Column(Text, default="")
    model_used = Column(Text, default="")
    created_at = Column(Text, default="")


class SmsQueue(Base):
    __tablename__ = "sms_queue"
    __table_args__ = (
        Index("idx_sms_queue_pending", "send_at"),
        Index("idx_sms_queue_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    ghl_contact_id = Column(Text, nullable=False)
    ghl_location_id = Column(Text, default="")
    message_body = Column(Text, nullable=False)
    proposal_url = Column(Text, default="")
    send_at = Column(Text, nullable=False)  # ISO timestamp — when to send
    # Exclusive UTC deadline for same-day estimate texts. Older and explicitly
    # scheduled deliveries have no deadline.
    send_before = Column(Text, nullable=True)
    sent_at = Column(Text, nullable=True)
    status = Column(Text, default="pending")  # pending, sent, cancelled, failed
    error_message = Column(Text, default="")
    attempts = Column(Integer, default=0)
    created_at = Column(Text, default="")
    # Everything that must happen WITH the estimate, not before it. The GHL
    # tag fires the follow-up automations, so applying it at schedule time
    # meant the customer got chased about an estimate they hadn't been sent.
    # Default False so a row written by older code can't double-apply a tag
    # that was already applied.
    apply_tag = Column(Boolean, default=False, nullable=False)
    also_email = Column(Boolean, default=False, nullable=False)
    estimate_id = Column(Text, default="")


class PdfTemplate(Base):
    __tablename__ = "pdf_templates"

    id = Column(Text, primary_key=True)
    filename = Column(Text, default="")
    # Deferred — template PDF source bytes only loaded by the editor when
    # admin opens the template for visual editing.
    pdf_data = deferred(Column(LargeBinary, nullable=True))
    page_count = Column(Integer, default=0)
    field_map = Column(Text, default="{}")
    page_sizes_json = Column(Text, default="[]")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class PdfFieldMapPreset(Base):
    """A saved, named "version" of a PDF field mapping — positions only, no PDF.
    Lets an admin swap the proposal template's background artwork and re-apply
    the exact same coordinate mapping instead of re-placing every field by hand
    (which takes 10-20 min). The mapping and the background are decoupled."""
    __tablename__ = "pdf_field_map_presets"

    id = Column(Text, primary_key=True)
    name = Column(Text, nullable=False)
    field_map = Column(Text, default="{}")   # JSON: {field_name: {page,x,y,...}}
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class ChatbotMessage(Base):
    __tablename__ = "chatbot_messages"
    __table_args__ = (
        Index("idx_chatbot_msgs_token", "proposal_token"),
        Index("idx_chatbot_msgs_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    proposal_token = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    direction = Column(Text, default="user")  # user, assistant, human
    content = Column(Text, default="")
    is_escalated = Column(Boolean, default=False)
    escalation_reason = Column(Text, nullable=True)
    created_at = Column(Text, default="")


class ChatbotConfig(Base):
    __tablename__ = "chatbot_config"

    id = Column(Text, primary_key=True, default="default")
    enabled = Column(Boolean, default=False)
    bot_name = Column(Text, default="Amy")
    # Deferred — chatbot avatar only loaded when /chatbot/profile-picture
    # endpoint serves it.
    profile_picture = deferred(Column(LargeBinary, nullable=True))
    google_review_link = Column(Text, default="")
    google_review_stars = Column(Float, default=5.0)
    google_review_count = Column(Integer, default=0)
    preset_q1 = Column(Text, default="")
    preset_a1 = Column(Text, default="")
    preset_q2 = Column(Text, default="")
    preset_a2 = Column(Text, default="")
    preset_q3 = Column(Text, default="")
    preset_a3 = Column(Text, default="")
    system_prompt = Column(Text, default="")
    test_only_lead_ids = Column(Text, default="")
    updated_at = Column(Text, default="")


class CallRecording(Base):
    __tablename__ = "call_recordings"
    __table_args__ = (
        Index("idx_call_recordings_lead", "lead_id"),
        Index("idx_call_recordings_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=True)
    ghl_contact_id = Column(Text, default="")
    ghl_location_id = Column(Text, default="")
    ghl_call_id = Column(Text, unique=True, nullable=True)
    recording_url = Column(Text, default="")
    # Deferred — recording audio only loaded by the playback/download
    # endpoint. Listings + has_recording_data flag cover the metadata case.
    recording_data = deferred(Column(LargeBinary, nullable=True))
    # Set to True when recording_data BLOB is uploaded. Lets listing endpoints
    # answer "is there audio?" without loading the BLOB into memory — accessing
    # recording_data directly (even just `bool(self.recording_data)`) forces
    # SQLAlchemy to fetch the entire BLOB from Postgres, which previously
    # turned every Call Coach page load into hundreds of MB of egress.
    has_recording_data = Column(Boolean, default=False, nullable=False)
    duration_seconds = Column(Integer, default=0)
    call_direction = Column(Text, default="outbound")
    caller_name = Column(Text, default="")
    recorded_by = Column(Text, default="")  # logged-in user who hit Record (in-browser uploads only)
    status = Column(Text, default="pending")  # pending, transcribed, analyzed, failed
    # A recording is not proof anybody spoke to us: a call that rings out to
    # voicemail still "completes" and still yields audio, of the greeting plus
    # the rep talking to a machine. 1,200 of 3,098 transcripts (39%) are
    # these. Set from the transcript — duration cannot separate them.
    # See services/voicemail.py.
    is_voicemail = Column(Boolean, default=False, nullable=False)
    is_archived = Column(Boolean, default=False)  # soft-delete: hidden from default views, admins can still see
    archived_at = Column(Text, nullable=True)
    is_favorite = Column(Boolean, default=False)  # starred for training/reference
    notes = Column(Text, default="")               # freeform admin notes — manual context
    created_at = Column(Text, default="")
    transcribed_at = Column(Text, nullable=True)
    analyzed_at = Column(Text, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "ghl_contact_id": self.ghl_contact_id,
            "duration_seconds": self.duration_seconds,
            "call_direction": self.call_direction,
            "caller_name": self.caller_name,
            "recorded_by": self.recorded_by or "",
            "status": self.status,
            "is_archived": bool(self.is_archived),
            "archived_at": self.archived_at,
            "is_favorite": bool(self.is_favorite),
            "notes": self.notes or "",
            "created_at": self.created_at,
            "transcribed_at": self.transcribed_at,
            "analyzed_at": self.analyzed_at,
            "has_recording": bool(self.recording_url) or bool(self.has_recording_data),
        }


class CallTranscript(Base):
    __tablename__ = "call_transcripts"
    __table_args__ = (
        Index("idx_call_transcripts_recording", "recording_id"),
    )

    id = Column(Text, primary_key=True)
    recording_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=True)
    full_text = Column(Text, default="")
    segments = Column(Text, default="[]")  # JSON: [{speaker, text, start, end}]
    speaker_map = Column(Text, default="{}")  # JSON: {0: "Alan", 1: "Customer"}
    confidence = Column(Float, default=0.0)
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "recording_id": self.recording_id,
            "lead_id": self.lead_id,
            "full_text": self.full_text,
            "segments": _j(self.segments) if self.segments else [],
            "speaker_map": _j(self.speaker_map) if self.speaker_map else {},
            "confidence": self.confidence,
            "created_at": self.created_at,
        }


class CallIntent(Base):
    """What the CUSTOMER said on a call — the signal a callback list ranks on.

    Sits alongside CallAnalysis rather than inside it, because they answer
    different questions from the same transcript. CallAnalysis grades Olga's
    intake technique (its own prompt says "this is NOT a sales call"); this
    reads the other side of the conversation: what the customer wanted, what
    is stopping them, and when they asked to be called back.

    One row per recording. See services/call_intent.py.
    """
    __tablename__ = "call_intents"
    __table_args__ = (
        Index("idx_call_intents_recording", "recording_id"),
        Index("idx_call_intents_lead", "lead_id"),
        # The callback list's hot path: due callbacks, soonest first.
        Index("idx_call_intents_callback", "callback_at"),
    )

    id = Column(Text, primary_key=True)
    recording_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=True)

    wanted = Column(Text, default="")            # what they asked for
    blocker = Column(Text, default="unknown")    # price | timing | spouse_or_partner | ...
    blocker_detail = Column(Text, default="")
    commitment = Column(Text, default="")        # what THEY said they'd do
    # The customer's own words ("call me after Thursday"), kept so a wrong
    # date can always be traced back to what was actually said.
    callback_phrase = Column(Text, default="")
    # Resolved against the day of the CALL, in Houston time. Empty when they
    # named no day — an empty callback is correct, a guessed one sends Alan
    # to ring someone who never asked.
    callback_at = Column(Text, default="")       # YYYY-MM-DD or ""
    temperature = Column(Text, default="unknown")  # hot | warm | cold | unknown
    one_line = Column(Text, default="")          # what Alan reads before dialling
    # Three to five sentences for the person making the next call. Added
    # 2026-09-09 after the one-liner proved too thin to dial from; rows
    # without one are re-read.
    brief = Column(Text, default="")
    quoted_price_mentioned = Column(Boolean, default=False)
    # The package the CUSTOMER said they want on this call: essential |
    # signature | legacy, "" when they never said. NULL = read before this
    # was asked (Alan 2026-12-10: the deal value follows the package they
    # told us, Signature when they never did).
    package_wanted = Column(Text, nullable=True)
    # When the CALL happened (the recording's timestamp), as opposed to
    # created_at, which is when it was read. The backlog reads newest calls
    # first, so for a lead with several calls the most recently WRITTEN row
    # is their OLDEST call — ranking on read time would headline a stale one.
    call_at = Column(Text, default="")
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "recording_id": self.recording_id,
            "call_at": self.call_at or "",
            "lead_id": self.lead_id or "",
            "wanted": self.wanted or "",
            "blocker": self.blocker or "unknown",
            "blocker_detail": self.blocker_detail or "",
            "commitment": self.commitment or "",
            "callback_phrase": self.callback_phrase or "",
            "callback_at": self.callback_at or "",
            "temperature": self.temperature or "unknown",
            "one_line": self.one_line or "",
            "brief": self.brief or "",
            "quoted_price_mentioned": bool(self.quoted_price_mentioned),
            "package_wanted": self.package_wanted or "",
            "created_at": self.created_at or "",
        }


class ThreadIntent(Base):
    """What the CUSTOMER said over text — the CallIntent read, off a thread.

    Most of a customer conversation happens by SMS, and until this existed
    none of it reached the callback list. One row per read of a lead's whole
    thread; the thread is re-read whenever a message newer than
    `through_message_at` lands, so the latest row is the current state.

    `awaiting_reply` is a FACT computed from the messages — the customer's
    text is the last one in the thread — never the model's impression. It is
    the single most actionable thing on the list, so it must not depend on a
    reading. See services/thread_intent.py.
    """
    __tablename__ = "thread_intents"
    __table_args__ = (
        Index("idx_thread_intents_lead", "lead_id"),
        Index("idx_thread_intents_callback", "callback_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)

    # The newest message this read covered. Anything newer means the thread
    # has moved on and needs reading again.
    through_message_id = Column(Text, default="")
    through_message_at = Column(Text, default="")
    message_count = Column(Integer, default=0)
    inbound_count = Column(Integer, default=0)
    last_inbound_at = Column(Text, default="")
    last_outbound_at = Column(Text, default="")
    awaiting_reply = Column(Boolean, default=False)

    wanted = Column(Text, default="")
    blocker = Column(Text, default="unknown")
    blocker_detail = Column(Text, default="")
    commitment = Column(Text, default="")
    callback_phrase = Column(Text, default="")
    # Resolved against the day of the customer's LAST message, Houston time.
    callback_at = Column(Text, default="")       # YYYY-MM-DD or ""
    temperature = Column(Text, default="unknown")
    one_line = Column(Text, default="")
    brief = Column(Text, default="")             # see CallIntent.brief
    quoted_price_mentioned = Column(Boolean, default=False)
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id or "",
            "through_message_id": self.through_message_id or "",
            "through_message_at": self.through_message_at or "",
            "message_count": int(self.message_count or 0),
            "inbound_count": int(self.inbound_count or 0),
            "last_inbound_at": self.last_inbound_at or "",
            "last_outbound_at": self.last_outbound_at or "",
            "awaiting_reply": bool(self.awaiting_reply),
            "wanted": self.wanted or "",
            "blocker": self.blocker or "unknown",
            "blocker_detail": self.blocker_detail or "",
            "commitment": self.commitment or "",
            "callback_phrase": self.callback_phrase or "",
            "callback_at": self.callback_at or "",
            "temperature": self.temperature or "unknown",
            "one_line": self.one_line or "",
            "brief": self.brief or "",
            "quoted_price_mentioned": bool(self.quoted_price_mentioned),
            "created_at": self.created_at or "",
        }


class CallTone(Base):
    """How a call sounded (Alan, 2026-10-25): Gemini's listen to the
    recording, kept so it's paid for once. The talk numbers are worked out
    from the transcript on each read (services/call_tone.py)."""
    __tablename__ = "call_tones"

    recording_id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=True, index=True)
    listen_json = Column(Text, default="")   # Gemini's JSON, "" until listened to
    model = Column(Text, default="")
    error = Column(Text, default="")
    created_at = Column(Text, default="")


class CallAnalysis(Base):
    __tablename__ = "call_analyses"
    __table_args__ = (
        Index("idx_call_analyses_recording", "recording_id"),
        Index("idx_call_analyses_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    recording_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=True)
    summary = Column(Text, default="")
    summary_one_line = Column(Text, default="")
    stage_evaluation = Column(Text, default="[]")   # JSON array — per-stage rubric evaluation
    boundary_violations = Column(Text, default="[]")  # JSON array — price quoted, date committed, etc.
    what_went_well = Column(Text, default="")
    next_action = Column(Text, default="")           # the ONE actionable thing for next call
    coaching_tips = Column(Text, default="[]")  # JSON array — kept for backward compat
    sentiment = Column(Text, default="neutral")
    customer_sentiment = Column(Text, default="neutral")
    objections = Column(Text, default="[]")  # JSON array
    key_topics = Column(Text, default="[]")  # JSON array
    customer_data_extracted = Column(Text, default="{}")  # JSON object
    call_score = Column(Integer, default=0)  # 1-10
    close_likelihood = Column(Text, default="unknown")  # intake_complete | needs_followup | off_script
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "recording_id": self.recording_id,
            "lead_id": self.lead_id,
            "summary": self.summary,
            "summary_one_line": self.summary_one_line or "",
            "stage_evaluation": _j(self.stage_evaluation) if self.stage_evaluation else [],
            "boundary_violations": _j(self.boundary_violations) if self.boundary_violations else [],
            "what_went_well": self.what_went_well or "",
            "next_action": self.next_action or "",
            "coaching_tips": _j(self.coaching_tips) if self.coaching_tips else [],
            "sentiment": self.sentiment,
            "customer_sentiment": self.customer_sentiment,
            "objections": _j(self.objections) if self.objections else [],
            "key_topics": _j(self.key_topics) if self.key_topics else [],
            "customer_data_extracted": _j(self.customer_data_extracted) if self.customer_data_extracted else {},
            "call_score": self.call_score,
            "close_likelihood": self.close_likelihood,
            "created_at": self.created_at,
        }


class CoachingProfile(Base):
    """Self-learning summary of how leadership (Alan + admins) coaches the
    VA — distilled from CallReview rows by Claude. Append-only history;
    the latest row is the active profile injected into call analyses."""
    __tablename__ = "coaching_profiles"
    __table_args__ = (
        Index("idx_coaching_profiles_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    profile_text = Column(Text, default="")
    reviews_count_at_gen = Column(Integer, default=0)  # how many reviews existed when this was generated
    generated_by = Column(Text, default="system")      # "system" (auto) or admin display name
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "profile_text": self.profile_text or "",
            "reviews_count_at_gen": self.reviews_count_at_gen or 0,
            "generated_by": self.generated_by or "system",
            "created_at": self.created_at,
        }


class CallReview(Base):
    """Admin (e.g., Alan) leaves coaching feedback on a recorded call. Olga
    is notified and can read or listen back. Append-only — multiple reviews
    per call preserved as a coaching history."""
    __tablename__ = "call_reviews"
    __table_args__ = (
        Index("idx_call_reviews_recording", "recording_id"),
        Index("idx_call_reviews_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    recording_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=True)
    reviewer_user_id = Column(Text, default="")  # JWT sub
    reviewer_name = Column(Text, default="")
    text = Column(Text, default="")  # final transcript-or-typed body
    # Deferred — reviewer voice-note only loaded when admin plays it back.
    audio_data = deferred(Column(LargeBinary, nullable=True))  # only set if reviewer spoke
    # Existence flag set on upload — avoids loading the audio BLOB from
    # Postgres every time we serialize a review (egress hot path).
    has_audio_data = Column(Boolean, default=False, nullable=False)
    audio_mime = Column(Text, default="")  # e.g. "audio/webm"
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "recording_id": self.recording_id,
            "lead_id": self.lead_id,
            "reviewer_user_id": self.reviewer_user_id,
            "reviewer_name": self.reviewer_name,
            "text": self.text or "",
            "has_audio": bool(self.has_audio_data),
            "audio_mime": self.audio_mime or "",
            "created_at": self.created_at,
        }


# --- Crew (employees + time + payments) ---
# Owner-walled financial tracking for 1099 subcontractors. All currency stored
# as Numeric(10,2) (decimal under the hood) — never float, never integer cents.
# Dates that represent "the day" (work_date, payment_date, start_date) are
# stored as Text in YYYY-MM-DD format and interpreted as Central Time in the UI.

from sqlalchemy import Numeric


class Employee(Base):
    """1099 subcontractor / crew member. Soft-deleted via status flip; never
    hard-deleted so historical time entries + payments remain joinable."""
    __tablename__ = "employees"
    __table_args__ = (
        Index("idx_employees_status", "status"),
    )

    id = Column(Text, primary_key=True)
    first_name = Column(Text, nullable=False)
    last_name = Column(Text, nullable=False)
    display_name = Column(Text, default="")
    role = Column(Text, default="")
    pay_type = Column(Text, default="hourly")        # hourly | daily | per_job | salary (V1: hourly only)
    pay_rate = Column(Numeric(10, 2), nullable=False, default=0)
    phone = Column(Text, default="")
    email = Column(Text, default="")
    address = Column(Text, default="")
    start_date = Column(Text, default="")            # YYYY-MM-DD
    status = Column(Text, default="active")          # active | inactive
    # Deferred — W9 PDF only loaded when admin downloads for 1099 prep.
    w9_file_data = deferred(Column(LargeBinary, nullable=True))  # blob storage matches call recordings precedent
    # QuickBooks Payroll Elite linkage. qb_employee_id maps to Intuit's
    # Employee.Id; qb_time_user_id maps to QB Time's User.Id (separate API
    # at rest.tsheets.com). Empty until the employee is synced. Read by
    # services/qb_payroll_sync.py — never edited from the dashboard UI.
    qb_employee_id = Column(Text, default="")
    qb_time_user_id = Column(Text, default="")
    qb_synced_at = Column(Text, default="")
    # Crew App: unguessable token for this employee's public phone page
    # (/crew/{token}, no login — same pattern as proposal pages). Empty until
    # the PM generates one.
    crew_token = Column(Text, default="")
    # ── Identity ──────────────────────────────────────────────────────
    # Spellings that mean THIS person. Christian's row carries
    # ["Christian", "Chris T"]; Cris's carries ["Cris"]; Chris's carries
    # ["Chris"]. Note what this does NOT do: it never merges them. It makes
    # a spoken "Chris" match two or more rows, which is what forces the
    # resolver to ask instead of picking. That refusal is the mechanism.
    identity_aliases = Column(Text, default="[]")   # JSON list of strings
    phonetic_key = Column(Text, default="")
    # Which language this person's messages are written in. A property of the
    # person, not a per-message decision — deciding it per message is how one
    # crew member ended up with the wrong language for days.
    preferred_language = Column(Text, default="en")   # en | es
    # A temporary override, e.g. "put Luis in English". Scope is REQUIRED and
    # must be "message" (consumed once, then cleared) or "until" (expires on
    # until_date). There is deliberately no unbounded override: the one time
    # this was done informally, nobody could say how long it applied.
    # {language, scope, until_date, reason, set_by, set_at}
    language_override = Column(Text, default="{}")
    # Existence flag set on upload. Crew listing endpoints serialized every
    # employee twice via bool(w9_file_data) — each access loaded the entire
    # W9 PDF blob from Postgres. This flag avoids that hit.
    has_w9_file = Column(Boolean, default=False, nullable=False)
    w9_file_name = Column(Text, default="")
    w9_file_mime = Column(Text, default="")
    w9_uploaded_at = Column(Text, nullable=True)
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self, include_balance: bool = False) -> dict:
        return {
            "id": self.id,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "display_name": self.display_name or f"{self.first_name} {self.last_name}".strip(),
            "role": self.role or "",
            "pay_type": self.pay_type or "hourly",
            "pay_rate": float(self.pay_rate or 0),
            "phone": self.phone or "",
            "email": self.email or "",
            "address": self.address or "",
            "start_date": self.start_date or "",
            "status": self.status or "active",
            "w9_uploaded": bool(self.has_w9_file),
            "w9_file_name": self.w9_file_name or "",
            "w9_uploaded_at": self.w9_uploaded_at,
            "w9_missing": (not bool(self.has_w9_file)) and (self.status == "active"),
            "notes": self.notes or "",
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class TimeEntry(Base):
    """One day of work for one employee. Earnings snapshot the rate at
    entry-time so future rate changes don't drift historical balances."""
    __tablename__ = "time_entries"
    __table_args__ = (
        Index("idx_time_entries_employee", "employee_id"),
        Index("idx_time_entries_work_date", "work_date"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)
    work_date = Column(Text, nullable=False)         # YYYY-MM-DD, Central Time
    hours = Column(Numeric(10, 2), nullable=False, default=0)
    rate_at_entry = Column(Numeric(10, 2), nullable=False, default=0)
    earnings = Column(Numeric(10, 2), nullable=False, default=0)
    job_reference = Column(Text, default="")
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "employee_id": self.employee_id,
            "work_date": self.work_date,
            "hours": float(self.hours or 0),
            "rate_at_entry": float(self.rate_at_entry or 0),
            "earnings": float(self.earnings or 0),
            "job_reference": self.job_reference or "",
            "notes": self.notes or "",
            "created_at": self.created_at,
            "created_by": self.created_by or "",
        }


class Payment(Base):
    """One disbursement to one employee. Three split components — wages
    (against earned), reimbursements (gas/supplies), bonuses/tips — all
    counting toward the 1099 total per Alan's direction (non-accountable
    reimbursement plan, no receipts)."""
    __tablename__ = "payments"
    __table_args__ = (
        Index("idx_payments_employee", "employee_id"),
        Index("idx_payments_payment_date", "payment_date"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)
    payment_date = Column(Text, nullable=False)      # YYYY-MM-DD, Central Time
    wage_amount = Column(Numeric(10, 2), nullable=False, default=0)
    reimbursement_amount = Column(Numeric(10, 2), default=0)
    reimbursement_note = Column(Text, default="")
    bonus_amount = Column(Numeric(10, 2), default=0)
    bonus_note = Column(Text, default="")
    payment_method = Column(Text, nullable=False)    # cash | zelle | check | venmo | cashapp | other
    payment_method_other = Column(Text, default="")  # required if payment_method == "other"
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")

    def to_dict(self) -> dict:
        wage = float(self.wage_amount or 0)
        reimb = float(self.reimbursement_amount or 0)
        bonus = float(self.bonus_amount or 0)
        return {
            "id": self.id,
            "employee_id": self.employee_id,
            "payment_date": self.payment_date,
            "wage_amount": wage,
            "reimbursement_amount": reimb,
            "reimbursement_note": self.reimbursement_note or "",
            "bonus_amount": bonus,
            "bonus_note": self.bonus_note or "",
            "total_paid": round(wage + reimb + bonus, 2),
            "payment_method": self.payment_method or "cash",
            "payment_method_other": self.payment_method_other or "",
            "notes": self.notes or "",
            "created_at": self.created_at,
            "created_by": self.created_by or "",
        }


class ScheduledJob(Base):
    """One scheduled fence-staining job. Created when admin/VA hits "Schedule"
    on a closed lead. Mirrored to Google Calendar via google_event_id."""
    __tablename__ = "scheduled_jobs"
    __table_args__ = (
        Index("idx_scheduled_jobs_lead", "lead_id"),
        Index("idx_scheduled_jobs_date", "job_date"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    # Division this job belongs to ("fence" | "brick") — inherited from its lead.
    division = Column(Text, default="fence", nullable=False)
    job_date = Column(Text, nullable=False)               # YYYY-MM-DD, Central Time — the CUSTOMER-FACING date (Google invite)
    arrival_time = Column(Text, default="07:30")          # HH:MM, default 7:30 AM — customer-facing time
    estimated_duration_hours = Column(Numeric(10, 2), default=0)
    # PM's INTERNAL schedule override — what the crew actually works to. Never
    # touches the Google Calendar invite (customer keeps job_date/arrival_time).
    # Empty/0 = no override → the crew sees the invite values. Set by the PM in
    # My Schedule.
    internal_job_date = Column(Text, default="")          # YYYY-MM-DD or "" (use job_date)
    internal_arrival_time = Column(Text, default="")      # HH:MM or "" (use arrival_time)
    internal_duration_hours = Column(Numeric(10, 2), default=0)   # 0 = use estimated_duration_hours
    # Private notes between Admin and the Project Manager on this job. Never
    # shown to workers (stripped from the worker to_dict).
    pm_private_notes = Column(Text, default="")
    package_tier = Column(Text, default="")               # essential | signature | legacy | custom
    closed_price = Column(Numeric(10, 2), default=0)
    # Invoice-style service line items (2026-07-30). JSON array of
    # {key, label, price, description}. Source of truth for the "Services"
    # block on the Google invite. package_tier (primary staining tier) and
    # closed_price (sum of line prices) are kept in sync on save for
    # back-compat with proposals, accounting, and the worker view. Empty
    # "[]" on legacy rows → the invite falls back to the old Package/Price
    # lines.
    services_json = Column(Text, default="[]")
    # Visit label for multi-visit sales (2026-08-08). A customer's sale is
    # often several dated jobs — clean day, stain day, a finish-up — so this
    # labels each visit on the calendar + crew view: "Clean" | "Stain" |
    # "Finish-up" | free text. Empty on single-visit / legacy jobs. Only the
    # priced (sale) job carries services/closed_price; extra visits are
    # scheduling-only (no price), so revenue never double-counts.
    job_label = Column(Text, default="")
    # Whether the closed_price line on the Google invite should show "+ Tax".
    # Internal bookkeeping signal — does NOT actually calculate tax. New jobs
    # default off; admin opts in per-job via the schedule modal checkbox.
    closed_price_plus_tax = Column(Boolean, default=False)
    # Optional override for the proposal URL on the Google invite. When set,
    # the invite uses this verbatim instead of auto-resolving from the lead's
    # latest Proposal row. Lets admin paste a manual link (e.g. a re-sent or
    # reformatted proposal) without disturbing the source data.
    custom_proposal_url = Column(Text, default="")
    color_choice = Column(Text, default="")               # stain color(s), comma-separated when multiple
    # Per-color gallons breakdown when a job uses MORE THAN ONE color, so the PM
    # can track gallons used per color. JSON object {colorName: gallons}. Empty
    # for single-color jobs (they use stain_gallons_used for the single total).
    color_gallons = Column(Text, default="")
    # Free-text "Customer Question checklist" the crew fills on the SOP page:
    # anything the customer mentioned, extra cleaning they noticed, or a neighbor
    # who could use a service. Visible to admin/PM; a lead-gen signal.
    customer_question_notes = Column(Text, default="")
    needs_test_spots = Column(Boolean, default=False)     # separate same-day test patches
    gallons_estimate = Column(Numeric(10, 2), default=0)  # stain ASSIGNED — admin's planned amount (sqft/175 default; editable)
    bleach_gallons = Column(Numeric(10, 2), default=0)    # bleach USED — crew input, post-cleanup
    # Stain the crew actually USED, entered from the SOP field report
    # alongside the post-staining photos. Kept separate from gallons_estimate
    # (assigned) so admin can compare planned vs actual.
    stain_gallons_used = Column(Numeric(10, 2), default=0)
    # Crew's inspection notes, entered alongside the inspection photos.
    inspection_notes = Column(Text, default="")
    address = Column(Text, default="")                    # snapshot from lead at schedule time
    zip_code = Column(Text, default="")                   # for weather lookup
    # Geocoded coordinates for the worker map. Filled on job create from the
    # address (Google Maps) or ZIP (Open-Meteo fallback). 0.0 means "not yet
    # geocoded" — listScheduledJobs lazy-geocodes on first read.
    lat = Column(Float, default=0.0)
    lng = Column(Float, default=0.0)
    customer_email = Column(Text, default="")             # invite recipient
    customer_phone = Column(Text, default="")
    customer_name = Column(Text, default="")
    # Admin-curated override for the "Sides:" line on the Google invite +
    # worker view. CSV of selected sides ("Inside of fence, Outside Back").
    # When non-empty, beats the auto-resolution from lead.form_data.fence_sides.
    # Use case: customer removes a side after the proposal, admin checks
    # boxes to reflect what the crew will actually stain.
    fence_sides_override = Column(Text, default="")
    # Free-form addendum appended to the Sides line. Catches one-off sides
    # the proposal didn't enumerate ("includes back deck rails").
    additional_sides_text = Column(Text, default="")
    # Free-form fence description that REPLACES the whole Sides line on the
    # invite (2026-07-30). When non-empty, the side checkboxes + additional
    # text are ignored and this text shows verbatim instead.
    sides_custom_text = Column(Text, default="")
    job_description = Column(Text, default="")            # LEGACY single-text field; new flows use worker_notes + customer_notes below
    # Split notes: worker_notes ends up on My Day + worker calendar view (sanitized);
    # customer_notes ends up in the Google invite description block above the
    # marketing copy. admin_notes is internal-only and never leaves the dashboard.
    worker_notes = Column(Text, default="")
    customer_notes = Column(Text, default="")
    admin_notes = Column(Text, default="")                # admin-only, not on customer invite
    google_event_id = Column(Text, default="")            # Calendar event id for updates/deletes
    # The viewable Google Calendar URL (htmlLink in Google's response). Stored
    # so the customer thank-you SMS can include a tap-to-view link to the
    # event — handy when the customer wants to add it to their phone calendar.
    google_event_html_link = Column(Text, default="")
    customer_invited = Column(Boolean, default=False)
    customer_thank_you_sent = Column(Boolean, default=False)
    status = Column(Text, default="scheduled")            # scheduled | in_progress | completed | cancelled
    # Lifecycle timestamps + actors. started_at is set when a worker hits
    # "Start Job" from the My Day view (also fires team SMS so admin can
    # stage the invoice). completed_at on "Complete Job". started_by /
    # completed_by capture the worker user_id for audit.
    started_at = Column(Text, nullable=True)
    completed_at = Column(Text, nullable=True)
    started_by = Column(Text, default="")
    completed_by = Column(Text, default="")
    # The stable id alongside the display text. started_by/completed_by mixed
    # three kinds of value row to row — a username, a display name, or a
    # literal like "System" — so neither could be trusted to identify a
    # person. The legacy columns keep being written (to_dict ships them to the
    # frontend); these are the ones to read.
    started_by_user_id = Column(Text, default="")
    completed_by_user_id = Column(Text, default="")
    # Materials (stain, sealer, brushes, etc.) consumed on the job. Single
    # number entered by admin after the crew finishes. Drops directly out of
    # gross profit so per-job margins reflect real material spend.
    materials_cost = Column(Numeric(10, 2), default=0)
    materials_notes = Column(Text, default="")
    # Payment tracking. Customer pays in full at the job site (cash, Zelle,
    # check, etc.) OR finances via BNPL. payment_status: unpaid | paid |
    # bnpl_financed. amount_collected lets us track partials (deposit + final).
    payment_status = Column(Text, default="unpaid")
    amount_collected = Column(Numeric(10, 2), default=0)
    payment_method = Column(Text, default="")             # cash | zelle | check | quickbooks_invoice | …
    bnpl_vendor = Column(Text, default="")                # "Wisetack", "Affirm", etc — only when status=bnpl_financed
    paid_at = Column(Text, nullable=True)
    paid_marked_by = Column(Text, default="")
    # QuickBooks linkage — set when admin generates an invoice via QB. Once
    # the invoice is paid (webhook), payment_status flips to "paid" and
    # amount_collected is filled in from the QB sales receipt.
    qb_invoice_id = Column(Text, default="")
    qb_invoice_url = Column(Text, default="")             # public link admin can SMS to customer
    qb_invoice_status = Column(Text, default="")          # draft | sent | viewed | paid | void
    qb_invoice_amount = Column(Numeric(10, 2), default=0)
    qb_invoice_sent_at = Column(Text, nullable=True)
    qb_invoice_paid_at = Column(Text, nullable=True)
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self, *, role: str = "admin") -> dict:
        """Role-aware serialization. Workers don't see price/customer_notes/admin_notes,
        but DO see package_tier, color_choice, bleach_gallons + worker_notes — they
        need those to do the job. Anything free-text that workers receive is run
        through sanitize_for_worker so a stray "$1859" or proposal URL pasted by
        an admin doesn't leak."""
        base = {
            "id": self.id,
            "lead_id": self.lead_id,
            "job_date": self.job_date,
            "arrival_time": self.arrival_time or "07:30",
            "estimated_duration_hours": float(self.estimated_duration_hours or 0),
            # PM internal-schedule override (crew works to these when set; the
            # customer invite keeps job_date/arrival_time). Visible to workers.
            "internal_job_date": self.internal_job_date or "",
            "internal_arrival_time": self.internal_arrival_time or "",
            "internal_duration_hours": float(self.internal_duration_hours or 0),
            "address": self.address or "",
            "zip_code": self.zip_code or "",
            "lat": float(self.lat or 0.0),
            "lng": float(self.lng or 0.0),
            "customer_name": self.customer_name or "",
            # Workers get this deliberately (2026-08-30): the crew calls the
            # customer when they're heading over and while they're on site.
            # Contact info, not commercial info, so it sits above the worker
            # cut-off — unlike customer_email, which is the calendar-invite
            # recipient and stays admin-side.
            "customer_phone": self.customer_phone or "",
            "division": self.division or "fence",
            "package_tier": self.package_tier or "",
            "job_label": self.job_label or "",
            "color_choice": self.color_choice or "",
            "needs_test_spots": bool(self.needs_test_spots),
            "gallons_estimate": float(self.gallons_estimate or 0),   # stain assigned
            "bleach_gallons": float(self.bleach_gallons or 0),       # bleach used
            "stain_gallons_used": float(self.stain_gallons_used or 0),
            "inspection_notes": self.inspection_notes or "",
            "customer_question_notes": self.customer_question_notes or "",
            "job_description": self.job_description or "",
            "worker_notes": self.worker_notes or "",
            "status": self.status or "scheduled",
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "google_event_id": self.google_event_id or "",
        }
        if role == "worker":
            # Strip price / proposal URLs / sales vocab from anything free-text
            # before workers see it. Same sanitizer is applied to Google event
            # descriptions over in google_calendar.list_events when role=worker
            # so both sources are consistent. customer_notes never leaves the
            # backend for workers — that block is customer-facing copy and
            # often includes the price/proposal language we'd just strip.
            from services.role_sanitizer import sanitize_for_worker
            base["job_description"] = sanitize_for_worker(base.get("job_description") or "")
            base["worker_notes"] = sanitize_for_worker(base.get("worker_notes") or "")
            base["inspection_notes"] = sanitize_for_worker(base.get("inspection_notes") or "")
            base["customer_question_notes"] = sanitize_for_worker(base.get("customer_question_notes") or "")
            return base  # workers see only what's needed to do the job
        # admin / va get everything (package_tier already in base now since
        # workers also see it; the other admin-only fields land here).
        base.update({
            "closed_price": float(self.closed_price or 0),
            "closed_price_plus_tax": bool(self.closed_price_plus_tax),
            # Invoice-style service line items (admin/VA only — carries price).
            "services": _j(self.services_json) if self.services_json else [],
            "custom_proposal_url": self.custom_proposal_url or "",
            "fence_sides_override": self.fence_sides_override or "",
            "additional_sides_text": self.additional_sides_text or "",
            "sides_custom_text": self.sides_custom_text or "",
            "google_event_html_link": self.google_event_html_link or "",
            "customer_email": self.customer_email or "",
            "customer_notes": self.customer_notes or "",
            "admin_notes": self.admin_notes or "",
            "pm_private_notes": self.pm_private_notes or "",   # admin ↔ PM only (never returned to workers)
            "customer_invited": bool(self.customer_invited),
            "customer_thank_you_sent": bool(self.customer_thank_you_sent),
            "materials_cost": float(self.materials_cost or 0),
            "materials_notes": self.materials_notes or "",
            "payment_status": self.payment_status or "unpaid",
            "amount_collected": float(self.amount_collected or 0),
            "payment_method": self.payment_method or "",
            "bnpl_vendor": self.bnpl_vendor or "",
            "paid_at": self.paid_at,
            "paid_marked_by": self.paid_marked_by or "",
            "qb_invoice_id": self.qb_invoice_id or "",
            "qb_invoice_url": self.qb_invoice_url or "",
            "qb_invoice_status": self.qb_invoice_status or "",
            "qb_invoice_amount": float(self.qb_invoice_amount or 0),
            "qb_invoice_sent_at": self.qb_invoice_sent_at,
            "qb_invoice_paid_at": self.qb_invoice_paid_at,
            "started_by": self.started_by or "",
            "completed_by": self.completed_by or "",
            "created_at": self.created_at,
            "created_by": self.created_by or "",
            "updated_at": self.updated_at,
        })
        return base


class EmployeeEventView(Base):
    """Admin-curated, worker-facing description for a single calendar event.

    Why this exists: the Google Calendar event description is customer-facing
    copy that carries the price + proposal URL. Workers must NEVER see the
    price (the hard rule from Alan). By default we auto-strip that text via
    sanitize_for_worker, but Alan wants to control exactly what the crew sees
    per event instead of trusting the auto-stripper. This row holds his
    curated text.

    Keyed by google_event_id (not scheduled_job_id) so it works uniformly for
    events created through the dashboard AND events Alan books directly in
    Google. One row per event; absent row = fall back to auto-strip.

    Safety: the stored text is STILL run through sanitize_for_worker before it
    reaches a worker, so even an accidental "$2,221" typed here can't leak the
    price. This table is the admin's preference layer, not the security
    boundary — role gating + sanitization remain the boundary."""
    __tablename__ = "employee_event_views"

    google_event_id = Column(Text, primary_key=True)
    # The admin's curated worker-facing description. Empty string is a valid
    # value meaning "show the crew nothing extra" — distinct from no row at
    # all (which means "use the auto-stripped default").
    description = Column(Text, default="")
    updated_at = Column(Text, default="")
    updated_by = Column(Text, default="")   # JWT display name of the editor

    def to_dict(self) -> dict:
        return {
            "google_event_id": self.google_event_id,
            "description": self.description or "",
            "updated_at": self.updated_at,
            "updated_by": self.updated_by or "",
        }


class CallTouch(Base):
    """One row per 'marked as called' click in the Call List panel.

    Append-only log — we don't update existing rows when a lead is called
    again, we INSERT a new touch. The call-list query suppresses leads
    that have a touch in the last 24 hours (rolling window), so calling
    a lead drops them off the queue for a day, then they reappear if
    still in-range. Audit trail also lets us answer 'who called this
    customer and when' at any point in the future."""
    __tablename__ = "call_touches"
    __table_args__ = (
        Index("idx_call_touches_lead", "lead_id"),
        Index("idx_call_touches_marked_at", "marked_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    marked_at = Column(Text, default="")     # ISO datetime UTC
    marked_by = Column(Text, default="")     # display name from JWT


class TaskFollowUp(Base):
    """A scheduled follow-up action for the Daily Task List — e.g. 'call them
    back Thursday 2pm'. Manual, per-lead reminder the VA sets after a call, so
    the lead reappears on the task list under the day it's due. Distinct from
    the automated FollowUpSequence SMS engine. One pending row per lead at a
    time (creating a new one supersedes the prior pending)."""
    __tablename__ = "task_follow_ups"
    __table_args__ = (
        Index("idx_task_follow_ups_lead", "lead_id"),
        Index("idx_task_follow_ups_due", "due_at"),
        Index("idx_task_follow_ups_status", "status"),
        # One pending task per (lead, kind) (sprint 2026-12-01, M7). Also
        # created by _run_migrations() for databases that predate it.
        Index("uq_task_follow_ups_pending_kind", "lead_id", "kind", unique=True,
              sqlite_where=text("status = 'pending'"),
              postgresql_where=text("status = 'pending'")),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    due_at = Column(Text, default="")            # ISO datetime UTC
    all_day = Column(Boolean, default=False)     # True = do it any time that day (no set time)
    action_type = Column(Text, default="call")   # call | text | other
    note = Column(Text, default="")
    status = Column(Text, default="pending")     # pending | done | cancelled
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    completed_at = Column(Text, nullable=True)
    # Sprint 2026-12-01 (M7). kind: manual (today's VA reminder) | new_lead |
    # closer_handback | promised_callback | followup_touch.
    kind = Column(Text, default="manual")
    assigned_to = Column(Text, default="")
    run_id = Column(Text, default="")          # FollowUpRun that made it, if any
    step_index = Column(Integer, nullable=True)
    outcome = Column(Text, default="")
    # Sales desk (2026-12-26): the end of an agreed time window ("between 2
    # and 4"), or closing time for an all_day call-back. "" = an exact time.
    due_end = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "due_at": self.due_at or "",
            "due_end": self.due_end or "",
            "all_day": bool(self.all_day),
            "action_type": self.action_type or "call",
            "note": self.note or "",
            "status": self.status or "pending",
            "created_at": self.created_at or "",
            "created_by": self.created_by or "",
            "completed_at": self.completed_at,
            "kind": self.kind or "manual",
            "assigned_to": self.assigned_to or "",
            "run_id": self.run_id or "",
            "step_index": self.step_index,
            "outcome": self.outcome or "",
        }


class LeadActivity(Base):
    """Append-only audit trail of who touched a lead and what they did. Powers
    the Daily Task List owner-avatars + the Activity tab. Calls and follow-ups
    already live in their own tables (CallDisposition, TaskFollowUp) and are
    unioned into the feed at read time; this table captures the OTHER attributed
    actions (stage moves, note edits, estimate/proposal sends)."""
    __tablename__ = "lead_activity"
    __table_args__ = (
        Index("idx_lead_activity_lead", "lead_id"),
        Index("idx_lead_activity_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    actor_name = Column(Text, default="")     # display name from JWT (e.g. "Alan")
    actor_sub = Column(Text, default="")      # username from JWT (e.g. "alanbonner")
    action_type = Column(Text, default="")    # stage_changed | note_edited | call_note_edited | estimate_sent | proposal_sent
    summary = Column(Text, default="")        # human one-liner
    created_at = Column(Text, default="")     # ISO datetime UTC


class CompanyCamJob(Base):
    """The job-site record for one customer — one row per lead.

    Keyed on the lead, not on a scheduled job. The crew fields already
    existed on ScheduledJob and were never adopted: 58 jobs, 0 completed, 3
    with gallons, and job_photos holds 0 rows against 2,420 leads. See
    services/company_cam.py for the full reasoning.
    """
    __tablename__ = "company_cam_jobs"
    __table_args__ = (Index("idx_company_cam_jobs_lead", "lead_id"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, unique=True, nullable=False)

    # Seeded from the latest sent estimate, then editable. The crew's number
    # wins — they are the ones standing at the fence.
    sqft = Column(Float, default=0.0)
    sqft_edited = Column(Boolean, default=False, nullable=False)
    gallons_needed = Column(Float, default=0.0)
    gallons_edited = Column(Boolean, default=False, nullable=False)

    package = Column(Text, default="")            # essential | signature | legacy
    # Integer cents. SQLAlchemy degrades Numeric to float on SQLite, and this
    # is money. Alan-only in the UI; the crew never sees it.
    final_price_cents = Column(Integer, default=0)

    # Where the customer actually is on colour, per area of the fence:
    # [{area, status: confirmed|choosing|not_chosen, colors: [...]}]. A single
    # colour field could not express "front gates settled, insides still
    # between three", which is the common case once photos fail to do the
    # colours justice. See services/company_cam.py.
    color_plan_json = Column(Text, default="[]")
    color = Column(Text, default="")
    color_confirmed = Column(Boolean, default=False, nullable=False)
    # Alan's rule: show the customer the colour even when it is already
    # confirmed, because we do not do things without confirming.
    color_shown_at = Column(Text, default="")
    color_shown_by = Column(Text, default="")

    # Required when no scope photo exists, so nobody arrives without knowing
    # what is and is not included.
    scope_explanation = Column(Text, default="")

    cleaning_notes = Column(Text, default="")
    staining_notes = Column(Text, default="")
    # The morning briefing (Alan, 2026-10-20): what to pick up and where, what
    # to protect, the gate code. Shows at the top of the crew's screen with the
    # colour, sides and gallons pulled from the job.
    briefing = Column(Text, default="")

    upsells_json = Column(Text, default="[]")     # service keys the crew ticked
    upsell_notes = Column(Text, default="")

    # What actually happened, filled in at the end of the job. Separate from
    # the estimates above, because the gap between them is the thing worth
    # knowing — for pricing, and for the stain inventory.
    actual_sqft = Column(Float, default=0.0)
    stain_gallons_used = Column(Float, default=0.0)
    stain_gallons_bought = Column(Float, default=0.0)
    bleach_gallons_used = Column(Float, default=0.0)
    final_color = Column(Text, default="")
    # The stain they officially went with, as a Stain Inventory row (brand +
    # finish + colour), and whether the fence had stain on it before. Both
    # feed the coverage file: sq ft a gallon per stain, fence age and prior
    # stain (Alan, 2026-10-15). previously_stained: "yes" | "no" | "" (not
    # confirmed; the customer's form answer shows instead).
    final_stain_id = Column(Text, default="")
    previously_stained = Column(Text, default="")
    # What the fence is made of, set by the cleaner on site: "pine" |
    # "cedar" | "other" | "" (not checked yet). Changes how far a gallon goes.
    wood_type = Column(Text, default="")
    # Does the stain they chose go on every side in the fence scope? "yes" |
    # "no" (some sides get another stain: the colour rows say which) | "".
    color_all_sides = Column(Text, default="")
    # Repairs on this job (Alan, 2026-10-15), set by the office: counts by
    # part ({"pickets": 15, "rotboard": 0, ...}) plus the picket wood and
    # post height, and a note for the crew ("a 2x4 needs screwing in").
    # The cleaner confirms the exact pickets with the customer and marks
    # each with spray paint, so the stainer replaces the right ones.
    repairs_json = Column(Text, default="")
    # The picket length the cleaner measured on site, in feet (Alan,
    # 2026-10-27: the crew showed up with 6 ft pickets for an 8 ft fence).
    picket_length_ft = Column(Float, default=0.0)
    repair_notes = Column(Text, default="")
    pickets_marked_at = Column(Text, default="")
    pickets_marked_by = Column(Text, default="")
    # Extra repairs the customer agreed to on site, counted by the cleaner
    # with them at the fence (same keys as repairs_json counts). Billed at
    # the price list; confirmed once the customer says yes, which puts them
    # on the calendar event and tells Alan to add them to the invoice.
    extras_json = Column(Text, default="")
    # Someone else wants a quote (Alan, 2026-10-16: "neighbor or friend"):
    # "none" | "details" (the crew got name and number) | "no_details" (the
    # customer mentioned someone; Alan calls the customer to find out who).
    # neighbor_sent_at: when it went to Alan.
    neighbor_status = Column(Text, default="")
    # Bleach the office wants the cleaner to bring, in gallons (Alan, 2026-10-16).
    bleach_gallons_to_bring = Column(Float, default=0.0)
    # Crew accounts on this job, as usernames (Alan, 2026-10-16: Chris sees
    # only Yogi and Taiyeb). Crew see only jobs they're on; office sees all.
    crew_json = Column(Text, default="[]")
    neighbor_sent_at = Column(Text, default="")
    extras_confirmed_at = Column(Text, default="")
    # The office's real measurement before the job (Alan, 2026-11-12: "Save,
    # and then it's actual job measurement. That way we don't have to tell
    # the AI every single time"). Never touches the estimate.
    measure_feet = Column(Float, default=0.0)
    measure_height = Column(Float, default=0.0)
    measure_confirmed_at = Column(Text, default="")
    measure_confirmed_by = Column(Text, default="")
    # Per-run, per-face measurements on a confirmed job (Alan, 2026-11-23):
    # each fence run traced once with its faces and the stain on each, see
    # services/job_runs.py. Empty = the job still runs on the single total.
    runs_json = Column(Text, default="[]")
    # The cleaner checked the run measurements on site, separate from the
    # customer's finish being settled, so measuring can finish first.
    runs_verified_at = Column(Text, default="")
    runs_verified_by = Column(Text, default="")
    runs_finish_confirmed_at = Column(Text, default="")
    runs_finish_confirmed_by = Column(Text, default="")
    # The fence sides the runs were last lined up with (JSON list), so a scope
    # change knows which side faces were added or taken away.
    runs_sides_basis = Column(Text, default="")
    # Other stains the stainer used on this job, besides the main one: mixed
    # in, or a different stain on part of the fence (Alan, 2026-11-24).
    # [{"stain_id": "...", "gallons": 1.0}]. Comes off the shelf like the main one.
    extra_stains_json = Column(Text, default="[]")
    extras_confirmed_by = Column(Text, default="")

    # Ticked keys from CLEANER_CHECKLIST / STAINER_CHECKLIST.
    cleaner_checklist_json = Column(Text, default="[]")
    stainer_checklist_json = Column(Text, default="[]")

    neighbor_interested = Column(Boolean, default=False, nullable=False)
    # A referral is a lead, so it is captured as one rather than as prose.
    # All optional — a first name and a phone number is already enough for
    # Alan to make the call.
    neighbor_first_name = Column(Text, default="")
    neighbor_last_name = Column(Text, default="")
    neighbor_phone = Column(Text, default="")
    neighbor_project = Column(Text, default="")
    neighbor_notes = Column(Text, default="")

    almost_done_sent_at = Column(Text, default="")
    almost_done_sent_by = Column(Text, default="")
    # How the crew handled it (Alan, 2026-10-15): "walked" = the customer was
    # home and they walked it together; "texted" = the crew texted it from
    # their own phone; "ghl" = sent through GHL (the old button).
    almost_done_how = Column(Text, default="")
    # The crew tapped "Job done" at the end (Alan, 2026-10-16). Drives the
    # "Job done" step of the customer journey and tells Alan to invoice.
    completed_at = Column(Text, default="")
    completed_by = Column(Text, default="")
    # Brand-new or freshly cleaned fence (Alan, 2026-10-18: exolei's is new):
    # no cleaning step, the crew see only the staining side.
    no_cleaning = Column(Boolean, default=False, nullable=False)
    # Job costing (Alan, 2026-10-19). "Job done" takes the stain and bleach
    # used out of inventory once and prices them at the running average cost
    # per gallon right then. `materials_logged_at` makes that happen once; an
    # undo of "Job done" puts the gallons back and clears it.
    materials_logged_at = Column(Text, default="")
    stain_cost = Column(Float, default=0)       # dollars
    bleach_cost = Column(Float, default=0)      # dollars
    # Pressure washing (Alan, 2026-10-19): the services the office ticked,
    # as keys from services/company_cam.py PW_SERVICES (["house_wash", ...]).
    # The crew photographs each one before and after.
    pw_services_json = Column(Text, default="[]")
    # A service the office typed that isn't on the list ("Back patio"), keyed
    # x_<slug> → label, and a note per service for the crew ("all the pavers
    # in the back") keyed by service (Alan, 2026-10-21, Amir).
    pw_custom_json = Column(Text, default="{}")
    pw_notes_json = Column(Text, default="{}")
    # How a washing job was finished, picked when they tapped "I'm finished":
    # "home_happy" (checked with the customer, they're happy) |
    # "called_sent_photos" (not home: called and sent photos) | "".
    # When is completed_at / completed_by, the same "Job done" stamp.
    pw_finished_how = Column(Text, default="")
    # Bleach used on a washing job: logged, never taken off the stain shelf
    # (Alan, 2026-10-19: "a separate thing, we could log it").
    pw_bleach_gallons = Column(Float, default=0.0)
    # Paid another way and closed out from the Invoice Queue (Alan,
    # 2026-10-23): cash, check, Zelle, QuickBooks... A Stripe balance or
    # paid-in-full link closes a job by itself; this is for everything else.
    closed_at = Column(Text, default="")
    closed_by = Column(Text, default="")
    closed_how = Column(Text, default="")
    # Taken off the Invoice Queue by hand (Alan, 2026-12-16). Only the card
    # goes: the customer, the payments and the calendar stay as they are.
    queue_removed_at = Column(Text, default="")
    queue_removed_by = Column(Text, default="")

    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class CrewPayHistory(Base):
    """One row per change to a crew line's pay (Alan, 2026-10-28: "keep a
    history in case this happens again"). A line is a person, a day and a
    task on one job; the row keeps what the pay was and what it became, who
    changed it and from where. Lines taken off a job keep their last pay
    here. A "note" row is a pay fact with no line to carry it. See
    services/crew_pay_history.py."""
    __tablename__ = "crew_pay_history"
    id = Column(Text, primary_key=True)
    lead_id = Column(Text, default="", index=True)
    username = Column(Text, default="", index=True)
    work_date = Column(Text, default="")        # the day worked, "YYYY-MM-DD"
    task = Column(Text, default="")
    action = Column(Text, default="")           # added | set | removed | note
    before_type = Column(Text, default="")      # flat | hourly | included | ""
    before_pay = Column(Float, default=0.0)
    after_type = Column(Text, default="")
    after_pay = Column(Float, default=0.0)
    changed_by = Column(Text, default="")
    changed_at = Column(Text, default="")
    source = Column(Text, default="")           # job page | pm hq | note
    note = Column(Text, default="")


class WeekCheckin(Base):
    """Friday's "How did the week go?" from one employee (Alan, 2026-10-28,
    after the truck battery died at a customer's house and nobody told him):
    three questions in his words, answered from the phone, read only by the
    office. One row per person per week (week_ending = that week's Friday).
    truck_json holds the vehicle tap-list, only for whoever drives a company
    truck. See api/week_checkin.py."""
    __tablename__ = "week_checkins"
    id = Column(Text, primary_key=True)
    username = Column(Text, default="", index=True)
    week_ending = Column(Text, default="", index=True)   # "YYYY-MM-DD", a Friday
    lost = Column(Text, default="")            # Did we lose anything this week?
    customer_said = Column(Text, default="")   # Did a customer say anything we need to do better?
    improve = Column(Text, default="")         # Anything else I could do better?
    truck_json = Column(Text, default="{}")    # {"battery": "ok" | "needs", ...}
    lang = Column(Text, default="")            # "es" when written in Spanish
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class DailyScore(Base):
    """One row per Houston day: the three numbers over the 30 days ending
    that day (cost to get a customer, close rate, profit per job) plus the
    money watch (Stripe, the bank). Alan, 2026-10-29: "capture this every
    single day from now on". Everything behind the numbers is in data_json.
    See services/scoreboard.py."""
    __tablename__ = "daily_scores"
    day = Column(Text, primary_key=True)      # "YYYY-MM-DD", Houston
    cac = Column(Float, nullable=True)
    close_rate = Column(Float, nullable=True)
    profit_per_job = Column(Float, nullable=True)
    data_json = Column(Text, default="{}")
    saved_at = Column(Text, default="")


class CompanyCamPhoto(Base):
    """One job-site photo.

    Bytes go to Supabase Storage and we keep the CDN url, because a crew
    uploads a dozen photos per side and Alan then views them repeatedly —
    exactly the metered-DB-egress problem that moved proposal images out of
    Postgres (see services/supabase_storage.py). image_data is the fallback
    for deployments with no Storage configured, which is how local dev runs.
    """
    __tablename__ = "company_cam_photos"
    __table_args__ = (
        Index("idx_company_cam_photos_lead_section", "lead_id", "section", "seq"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    # fence_scope | clean_before | clean_after | stain_before | stain_after,
    # or pw_<service>_before | pw_<service>_after on a pressure-washing job
    section = Column(Text, nullable=False)
    seq = Column(Integer, default=1)
    # Which side of the fence this is, in the crew's own words.
    side = Column(Text, default="")
    note = Column(Text, default="")
    # Who wrote the note and when (Alan, 2026-10-17: "it says who left the
    # note"). The photo's uploader can differ from whoever adds the note.
    note_by = Column(Text, default="")
    note_at = Column(Text, default="")
    is_damage = Column(Boolean, default=False, nullable=False)
    # Left off the customer's job-done page: the office unticks it on the
    # invoice (Alan, 2026-10-29).
    customer_hidden = Column(Boolean, default=False, nullable=False)
    # Shown on the job-done page even though it isn't an after photo: the
    # office ticks it in "More photos from this job" (Alan, 2026-11-01, when
    # a phone failed and the stained fence was only in the before photos).
    customer_shown = Column(Boolean, default=False, nullable=False)
    # How the office cropped it for the customer (Alan, 2026-11-13: a water
    # bottle on the lawn): JSON {"x","y","w","h"}, fractions of the photo.
    # Empty = the whole photo. The original is never changed.
    customer_crop = Column(Text, default="")

    storage_url = Column(Text, default="")
    image_data = deferred(Column(LargeBinary, nullable=True))
    has_image_data = Column(Boolean, default=False, nullable=False)
    mime = Column(Text, default="image/jpeg")

    uploaded_at = Column(Text, default="")
    uploaded_by = Column(Text, default="")
    # When the camera took it, from the phone (Alan, 2026-10-20: "so I can
    # see when they arrived at the job"). Differs from uploaded_at on a
    # photo picked from the gallery or sent later on a weak signal.
    taken_at = Column(Text, default="")
    # The login (username) that took it, for each worker's own check-in and
    # check-out (2026-11-02). uploaded_by is a display name and can change.
    uploaded_sub = Column(Text, default="")
    # The worker typed the time: picked from their photos later, the camera
    # time missing or wrong (Alan, 2026-11-02). Shown as "typed".
    time_typed = Column(Boolean, default=False, nullable=False)


class JobVisit(Base):
    """One worker's leave from one job on one day (Alan, 2026-11-02: "every
    worker that gets to the job… both submit before pictures… both submit
    after pictures… each worker is separate"). Arrival is that worker's first
    before photo of the day; this row is the check-out: when, why (finished,
    rained out, the customer changed the job, left early, other) and what got
    done (e.g. 11 pickets)."""
    __tablename__ = "job_visits"
    __table_args__ = (Index("idx_job_visits_lead", "lead_id"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    username = Column(Text, nullable=False)
    name = Column(Text, default="")
    work_date = Column(Text, nullable=False)      # YYYY-MM-DD, Houston
    task = Column(Text, default="")
    left_at = Column(Text, default="")
    reason = Column(Text, default="")             # finished | rain | scope | early | other
    note = Column(Text, default="")
    done_json = Column(Text, default="{}")
    created_at = Column(Text, default="")
    # They checked out later and typed when they left (Alan, 2026-11-02).
    left_typed = Column(Boolean, default=False, nullable=False)


class HoursLog(Base):
    """The hours a worker types in at the end of the day (Alan, 2026-11-02:
    "they log their hours at the end of the day… what time they started and
    what time they finished"). One row per person per day, Houston times."""
    __tablename__ = "hours_log"
    __table_args__ = (UniqueConstraint("username", "work_date", name="uq_hours_log_user_day"),)

    id = Column(Text, primary_key=True)
    username = Column(Text, nullable=False)
    name = Column(Text, default="")
    work_date = Column(Text, nullable=False)    # YYYY-MM-DD
    start = Column(Text, default="")            # "HH:MM", 24-hour
    end = Column(Text, default="")
    minutes = Column(Integer, default=0)
    note = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class LoginEvent(Base):
    """Every login try and app open (Alan, 2026-12-22: "create a system to be
    able to have that [login history], that'll always be good to have").
    kind: login (worked), wrong_password, blocked (account turned off),
    unknown_user, app_open (an already-logged-in phone opening the app, at
    most once per 10 minutes per person) and admin_switch (an admin used
    "Log in as"). Never the password."""
    __tablename__ = "login_events"

    id = Column(Text, primary_key=True)
    username = Column(Text, default="", index=True)   # the account, "" if none matched
    typed = Column(Text, default="")                   # what was typed, for unknown names
    name = Column(Text, default="")
    kind = Column(Text, nullable=False)
    ok = Column(Boolean, default=False)
    ip = Column(Text, default="")
    device = Column(Text, default="")                  # "iPhone · Safari"
    user_agent = Column(Text, default="")
    by_admin = Column(Text, default="")                # who switched into it, if anyone
    at = Column(Text, nullable=False, index=True)      # UTC ISO


class CrewReimbursement(Base):
    """Money a worker spent out of pocket for a job and is owed back (Alan,
    2026-11-07: Brent bought the HOA column supplies at Lowe's on his own
    card). One row per receipt; it shows on Crew hours next to that week's
    pay until the office marks it paid."""
    __tablename__ = "crew_reimbursements"

    id = Column(Text, primary_key=True)
    username = Column(Text, nullable=False)
    name = Column(Text, default="")
    work_date = Column(Text, nullable=False)    # YYYY-MM-DD, the day of the receipt
    amount = Column(Float, default=0.0)
    what = Column(Text, default="")             # "Lowe's: brushes, rollers, tape"
    lead_id = Column(Text, default="")          # the job it was for, when known
    paid_at = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")


class CrewWeekPaid(Base):
    """A worker's week marked paid on Crew hours (Alan, 2026-11-08: "make sure
    it says paid"). Office-only; the crew's own My Hours never shows it. One
    row per worker per week (Monday start). Receipts paid with it are listed
    so un-marking puts them back."""
    __tablename__ = "crew_week_paid"

    id = Column(Text, primary_key=True)
    username = Column(Text, nullable=False)
    week_start = Column(Text, nullable=False)   # YYYY-MM-DD, the Monday
    week_end = Column(Text, default="")
    amount = Column(Float, default=0.0)
    method = Column(Text, default="")           # zelle | cashapp | cash | venmo | check | other
    paid_on = Column(Text, default="")          # YYYY-MM-DD
    receipt_ids = Column(Text, default="[]")    # JSON: receipts paid back with this
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")


class ContentItem(Base):
    """A photo or video for social media (Alan, 2026-10-17). The file goes
    straight from the phone to Storage, untouched, so the quality stays
    exactly what was shot; this row is what we know about it: which
    customer, when, a note, raw / edited / posted."""
    __tablename__ = "content_items"
    __table_args__ = (
        Index("idx_content_items_lead", "lead_id"),
        Index("idx_content_items_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    kind = Column(Text, default="photo")           # photo | video
    filename = Column(Text, default="")
    mime = Column(Text, default="")
    size = Column(BigInteger, default=0)
    storage_path = Column(Text, default="")
    storage_url = Column(Text, default="")
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    duration_seconds = Column(Float, nullable=True)
    uploaded = Column(Boolean, default=False, nullable=False)

    lead_id = Column(Text, nullable=True)          # the customer it was shot at
    # The job as the editor should read it. Filled from the lead when it's
    # tagged, then editable here without touching the real estimate (Alan,
    # 2026-10-17: "I can edit the package, the color, sold for").
    customer_name = Column(Text, default="")
    address = Column(Text, default="")
    package = Column(Text, default="")
    color = Column(Text, default="")
    sold_for = Column(Float, nullable=True)
    note = Column(Text, default="")
    shot_on = Column(Text, default="")             # YYYY-MM-DD, the job's calendar day when tagged
    status = Column(Text, default="raw")           # raw | edited | posted

    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    archived = Column(Boolean, default=False, nullable=False)


class LeadMeasurement(Base):
    """Every measurement photo taken for a lead, kept — not just the latest.

    `leads.measurement_image_data` holds a single image and a re-upload
    replaces it, which is wrong for how the work is actually done: a job
    often needs several views (all the insides in one, the back run in
    another), each measured separately, and the footage is the sum. Losing
    the earlier shot means re-measuring from scratch to check anything.

    So each capture appends a row here and is numbered for display —
    "Photo 1", "Photo 2" — while the legacy columns on `leads` keep
    mirroring the most recent one so existing readers (the Measurement card,
    the fence-scope source) carry on working untouched.

    `linear_feet` is what was traced in THIS view. The lead's total is the
    sum across its rows, which is why re-capturing a view must replace its
    row rather than add a second one for the same ground.
    """
    __tablename__ = "lead_measurements"
    __table_args__ = (
        Index("idx_lead_measurements_lead", "lead_id", "seq"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    # 1-based display order. Gaps are fine after a delete — the number is a
    # stable label for a photo, not a count, so renumbering on delete would
    # silently rename the photo someone wrote a note about.
    seq = Column(Integer, default=1)
    label = Column(Text, default="")              # optional override of "Photo N"
    # "" = the estimator's measurement; "job" = the office's final measurement
    # for the crew's square footage (Alan, 2026-10-18), never seen by the
    # estimator and never touching the lead's linear feet.
    purpose = Column(Text, default="")
    # Deferred: listing endpoints must not drag the bytes along.
    image_data = deferred(Column(LargeBinary, nullable=True))
    has_image = Column(Boolean, default=False, nullable=False)
    mime = Column(Text, default="image/png")
    linear_feet = Column(Float, nullable=True)    # traced in this view, not the job total
    # Enough to re-open the same view later, or re-capture it at a new zoom.
    center_lat = Column(Float, nullable=True)
    center_lng = Column(Float, nullable=True)
    zoom = Column(Integer, nullable=True)
    source = Column(Text, default="satellite_capture")   # satellite_capture | upload
    # Which estimate the photo was taken for (Alan, 2026-10-08: "every time
    # you do a photo, it's tagged to an estimate"). Set to the lead's newest
    # estimate at capture/upload; older rows are placed by time when listed.
    estimate_id = Column(Text, nullable=True)
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "seq": int(self.seq or 1),
            "label": self.label or f"Photo {int(self.seq or 1)}",
            "has_image": bool(self.has_image),
            "mime": self.mime or "image/png",
            "linear_feet": self.linear_feet,
            "center_lat": self.center_lat,
            "center_lng": self.center_lng,
            "zoom": self.zoom,
            "source": self.source or "",
            "estimate_id": self.estimate_id,
            "created_at": self.created_at or "",
            "created_by": self.created_by or "",
        }


class SalesEvent(Base):
    """Append-only log of the sales funnel: every step, when it happened, and
    who did it.

    Why a new table rather than reusing one of the four that already exist:

    - `AutomationLog` is the closest in spirit but has **no actor column and
      no indexes**, and its 49 legacy event types are a notification feed, not
      a funnel. `estimate_sent_to_customer` has fired 1,711 times without once
      recording who sent it.
    - `LeadActivity` has the right actor shape but is lead-scoped with a thin
      vocabulary and no numeric column, and it is load-bearing for the Daily
      Task List owner-avatars — widening it would churn that feed.
    - `CallDisposition` / `CallTouch` are call-specific and stay that way.

    Both of those keep doing their current jobs. This table is the one place
    that answers "how fast, how many, who, and from which ad".

    Conventions that matter:

    - `occurred_at` is when the thing happened in the real world, UTC ISO
      text — the same storage shape as every other timestamp in this schema,
      so `clock.day_bounds_utc()` ranges work as plain >=/< comparisons.
      `created_at` is when we wrote the row; for a backfill the two differ.
    - `actor_sub` is the stable identity (`User.username`, the JWT `sub`) and
      is what you GROUP BY. `actor_name` is a display copy that may drift.
      Both empty means genuinely unattributable — an automated GHL workflow
      step or a pre-attribution backfill — never "we forgot".
    - `value_cents` is an integer on purpose. The rest of this schema stores
      money as Float (`closed_price`, `sale_amount`); summing dollars as
      floats across thousands of rows drifts, and these sums are reported as
      revenue. Convert at the edges, never compare this to a Float column.
    - `dedupe_key` is how a backfill stays idempotent. Build it from immutable
      facts (e.g. `"estimate_sent:<estimate_id>"`), not from a timestamp.
      NULL for live app events, which are already one-per-action. Postgres
      and SQLite both permit repeated NULLs under UNIQUE.
    """
    __tablename__ = "sales_events"
    __table_args__ = (
        # (event_type, occurred_at) serves "estimates sent this week";
        # (actor_sub, occurred_at) serves the per-rep scoreboard;
        # (lead_id, occurred_at) serves one lead's timeline.
        Index("idx_sales_events_type_at", "event_type", "occurred_at"),
        Index("idx_sales_events_actor_at", "actor_sub", "occurred_at"),
        Index("idx_sales_events_lead_at", "lead_id", "occurred_at"),
    )

    id = Column(Text, primary_key=True)
    # Nullable: a lead_created event can precede the lead row during a sweep,
    # and ad-level events are not always lead-scoped.
    lead_id = Column(Text, nullable=True)
    event_type = Column(Text, nullable=False)
    actor_sub = Column(Text, default="")       # User.username / JWT "sub" — GROUP BY this
    actor_name = Column(Text, default="")      # display copy, may drift
    value_cents = Column(Integer, nullable=True)
    detail_json = Column(Text, default="{}")   # reason codes, outcomes, tier, ad ids
    occurred_at = Column(Text, nullable=False)  # ISO UTC — when it happened
    source = Column(Text, default="app")       # app | ghl | backfill
    dedupe_key = Column(Text, unique=True, nullable=True)
    created_at = Column(Text, default="")      # ISO UTC — when we wrote it

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "event_type": self.event_type,
            "actor_sub": self.actor_sub or "",
            "actor_name": self.actor_name or "",
            "value_cents": self.value_cents,
            "detail": _j(self.detail_json),
            "occurred_at": self.occurred_at or "",
            "source": self.source or "app",
            "created_at": self.created_at or "",
        }


class CallDisposition(Base):
    """One row per call Alan (or any staff) logs after talking to a lead.
    Append-only history — every call gets a new row so we can track
    multi-touch sales sequences and compute outcome metrics.

    The audit (2026-06-04) identified this as the single biggest data
    gap blocking measurement: without it, we couldn't answer 'why don't
    calls close?' or 'how many touches before a deal?'. Sprint 2 T2.A
    closes the gap.

    `outcome` is a short enum string:
      closed           — deal closed on the call (good)
      objection_price  — customer balked at price
      objection_timing — not ready yet, life thing, etc.
      objection_spouse — needs to check with spouse / partner first
      objection_hoa    — HOA approval / restriction concern
      no_answer        — didn't pick up
      voicemail        — left a voicemail
      voicemail_texted — left a voicemail and sent a text
      callback         — customer asked to be called back later
      other            — anything else (notes-only)
    """
    __tablename__ = "call_dispositions"
    __table_args__ = (
        Index("idx_call_dispositions_lead", "lead_id"),
        Index("idx_call_dispositions_disposed_at", "disposed_at"),
        Index("idx_call_dispositions_outcome", "outcome"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    outcome = Column(Text, nullable=False)
    notes = Column(Text, default="")
    # Who logged the disposition + when. disposed_at is the call-end time
    # the staff member taps the button — close enough to "when the call
    # happened" for funnel metrics.
    disposed_at = Column(Text, default="")        # ISO datetime UTC
    disposed_by = Column(Text, default="")        # JWT display name
    disposed_by_sub = Column(Text, default="")    # JWT sub (username) for audit
    # Optional callback scheduling: when outcome == "callback", admin can
    # set the date/time they intend to retry. Surfaces in the call list
    # panel so the lead reappears at the right moment.
    callback_at = Column(Text, nullable=True)     # ISO datetime UTC
    # Manually-entered sale amount when outcome == "closed" (closed-won). Feeds
    # the "revenue closed today" figure on the Hit List stats bar. Null for any
    # non-closed disposition. Temporary manual entry until it's wired to QB.
    sale_amount = Column(Float, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "outcome": self.outcome,
            "notes": self.notes or "",
            "disposed_at": self.disposed_at or "",
            "disposed_by": self.disposed_by or "",
            "disposed_by_sub": self.disposed_by_sub or "",
            "callback_at": self.callback_at,
            "sale_amount": self.sale_amount,
        }


class JobAssignment(Base):
    """Many-to-many: which workers are assigned to which scheduled job.
    Workers' calendar view filters on this table."""
    __tablename__ = "job_assignments"
    __table_args__ = (
        Index("idx_job_assignments_job", "scheduled_job_id"),
        Index("idx_job_assignments_employee", "employee_id"),
    )

    id = Column(Text, primary_key=True)
    scheduled_job_id = Column(Text, nullable=False)
    employee_id = Column(Text, nullable=False)
    notified_at = Column(Text, nullable=True)             # SMS-on-assignment timestamp
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "scheduled_job_id": self.scheduled_job_id,
            "employee_id": self.employee_id,
            "notified_at": self.notified_at,
            "created_at": self.created_at,
        }


# ── Crew App (field crew phone page + task tracking) ────────────────────────
# The "job" is an existing ScheduledJob (date/package/color/sides/gallons). We
# split it into JobTasks (clean/stain/powerwash) done by different Employees on
# different days, track button-tap TimeSegments (travel/work/shop), and let the
# PM schedule + rain-shuffle from a week grid. Reuses Employee (crew_token added)
# and ScheduledJob rather than forking new people/job tables.

class JobTask(Base):
    """One unit of crew work on a scheduled job — clean, stain, or powerwash.
    A job usually has clean → stain, done by different people on different days.
    Actual hours = Σ its work TimeSegments (so rain-interrupted tasks that resume
    on another day still total correctly)."""
    __tablename__ = "job_tasks"
    __table_args__ = (
        Index("idx_job_tasks_scheduled_job", "scheduled_job_id"),
        Index("idx_job_tasks_status", "status"),
    )

    id = Column(Text, primary_key=True)
    scheduled_job_id = Column(Text, nullable=False)       # → ScheduledJob.id
    lead_id = Column(Text, default="")                    # denormalized (job.lead_id)
    task_type = Column(Text, nullable=False)              # clean | stain | powerwash
    budgeted_hours = Column(Numeric(10, 2), nullable=True)  # Phase 1: PM enters; Phase 2: estimator
    status = Column(Text, default="pending")              # pending | in_progress | interrupted | complete
    progress_note = Column(Text, default="")              # "3 of 4 sides stained, rain"
    bleach_gallons = Column(Numeric(10, 2), nullable=True)  # cleaner enters at completion
    stain_gallons = Column(Numeric(10, 2), nullable=True)   # stainer enters at completion
    stain_color = Column(Text, default="")                # confirmed by stainer (may differ from estimate)
    wrapping_up_at = Column(Text, nullable=True)          # crew tapped "~20 min out"
    completed_at = Column(Text, nullable=True)
    sort_order = Column(Integer, default=0)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        def _num(v):
            try:
                return float(v) if v is not None else None
            except (TypeError, ValueError):
                return None
        return {
            "id": self.id,
            "scheduled_job_id": self.scheduled_job_id,
            "lead_id": self.lead_id or "",
            "task_type": self.task_type,
            "budgeted_hours": _num(self.budgeted_hours),
            "status": self.status or "pending",
            "progress_note": self.progress_note or "",
            "bleach_gallons": _num(self.bleach_gallons),
            "stain_gallons": _num(self.stain_gallons),
            "stain_color": self.stain_color or "",
            "wrapping_up_at": self.wrapping_up_at,
            "completed_at": self.completed_at,
            "sort_order": self.sort_order or 0,
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
        }


class CrewAssignment(Base):
    """PM schedules a JobTask to an Employee on a date, with a route sort order,
    as primary or backup (rain plan B). Distinct from JobAssignment (which is
    job↔worker only) — this is task-level + dated + backup-aware."""
    __tablename__ = "crew_assignments"
    __table_args__ = (
        Index("idx_crew_assignments_task", "job_task_id"),
        Index("idx_crew_assignments_worker_date", "employee_id", "work_date"),
        UniqueConstraint("job_task_id", "employee_id", "work_date", name="uq_crew_assignment"),
    )

    id = Column(Text, primary_key=True)
    job_task_id = Column(Text, nullable=False)            # → JobTask.id
    employee_id = Column(Text, nullable=False)            # → Employee.id
    work_date = Column(Text, nullable=False)              # YYYY-MM-DD, Central
    sort_order = Column(Integer, default=0)               # route order within the day
    is_backup = Column(Boolean, default=False)            # rain plan B
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "job_task_id": self.job_task_id,
            "employee_id": self.employee_id,
            "work_date": self.work_date,
            "sort_order": self.sort_order or 0,
            "is_backup": bool(self.is_backup),
            "created_at": self.created_at or "",
        }


class TimeSegment(Base):
    """A timestamped interval per worker: travel | work | shop. Work segments
    attach to a JobTask; a task can have many across days (rain = multiple partial
    sessions). Server guard: at most one open (ended_at IS NULL) segment per worker."""
    __tablename__ = "time_segments"
    __table_args__ = (
        Index("idx_time_segments_worker", "employee_id"),
        Index("idx_time_segments_task", "job_task_id"),
        Index("idx_time_segments_open", "employee_id", "ended_at"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)            # → Employee.id
    kind = Column(Text, nullable=False)                   # travel | work | shop
    job_task_id = Column(Text, nullable=True)             # NULL unless kind='work'
    started_at = Column(Text, nullable=False)             # ISO UTC
    ended_at = Column(Text, nullable=True)                # NULL = currently running
    end_reason = Column(Text, default="")                # done | rain | other
    auto_closed = Column(Boolean, default=False)          # midnight guard flagged it for PM review
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "employee_id": self.employee_id,
            "kind": self.kind,
            "job_task_id": self.job_task_id,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason or "",
            "auto_closed": bool(self.auto_closed),
            "created_at": self.created_at or "",
        }


class EstimateDelay(Base):
    """One row per lead that has gone 24h+ without an estimate. Drives the
    blocking modal + kanban badge + Alan SMS. Resolved when an estimate is
    sent OR when status flips to non-pending."""
    __tablename__ = "estimate_delays"
    __table_args__ = (
        Index("idx_estimate_delays_lead", "lead_id"),
        Index("idx_estimate_delays_resolved", "resolved_at"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False, unique=True)
    detected_at = Column(Text, nullable=False)            # when 24h threshold tripped
    reason_code = Column(Text, default="")                # dropdown value
    reason_other_text = Column(Text, default="")          # free text when reason_code == "other"
    reason_added_at = Column(Text, nullable=True)
    reason_added_by = Column(Text, default="")
    alan_notified_at = Column(Text, nullable=True)        # SMS sent on detect
    alan_reason_notified_at = Column(Text, nullable=True) # SMS sent when reason filled in
    resolved_at = Column(Text, nullable=True)             # estimate sent OR badge manually removed
    resolved_by = Column(Text, default="")
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "detected_at": self.detected_at,
            "reason_code": self.reason_code or "",
            "reason_other_text": self.reason_other_text or "",
            "reason_added_at": self.reason_added_at,
            "reason_added_by": self.reason_added_by or "",
            "alan_notified_at": self.alan_notified_at,
            "alan_reason_notified_at": self.alan_reason_notified_at,
            "resolved_at": self.resolved_at,
            "resolved_by": self.resolved_by or "",
            "created_at": self.created_at,
            "is_resolved": bool(self.resolved_at),
        }


class TaskAllocation(Base):
    """Sub-record of a TimeEntry — explains HOW a day's hours got spent.
    One day total (TimeEntry) may have many TaskAllocations: e.g., for
    Miguel on 2026-05-06 (8h total) → 1h driving (Customer A), 3.5h
    staining (Customer A), 1h driving (Customer B), 2h staining (Customer
    B), 0.5h cleanup (Customer B). Sum of allocations should equal the
    parent TimeEntry.hours; if not, UI shows a reconciliation warning.

    Per spec, admin enters all of these (no worker self-input yet)."""
    __tablename__ = "task_allocations"
    __table_args__ = (
        Index("idx_task_allocations_time_entry", "time_entry_id"),
        Index("idx_task_allocations_lead", "lead_id"),
        Index("idx_task_allocations_employee_date", "employee_id", "work_date"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)
    time_entry_id = Column(Text, nullable=False)         # FK to TimeEntry
    work_date = Column(Text, nullable=False)             # denormalized for query speed
    lead_id = Column(Text, nullable=False)               # which customer
    task_name = Column(Text, nullable=False)             # free-form, autocomplete from past entries
    hours = Column(Numeric(10, 2), nullable=False, default=0)
    notes = Column(Text, default="")
    # Pay-for-performance override. When > 0, this allocation costs the
    # company `flat_pay_amount` regardless of hours × rate. Lets admin pay a
    # fixed dollar amount for a job (e.g., "you get $400 for staining the
    # Mendez fence") instead of paying hourly. The hourly fallback is the
    # cleanest backward-compat path: existing allocations have flat_pay = 0
    # and continue to be costed as hours × rate_at_entry.
    flat_pay_amount = Column(Numeric(10, 2), default=0)
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "employee_id": self.employee_id,
            "time_entry_id": self.time_entry_id,
            "work_date": self.work_date,
            "lead_id": self.lead_id,
            "task_name": self.task_name,
            "hours": float(self.hours or 0),
            "notes": self.notes or "",
            "flat_pay_amount": float(self.flat_pay_amount or 0),
            "created_at": self.created_at,
            "created_by": self.created_by or "",
            "updated_at": self.updated_at,
        }


class Reimbursement(Base):
    """Out-of-pocket expense an employee paid for that didn't go through
    the admin's card. Receipt photo required (LargeBinary blob). Tied to
    a customer's lead so it shows up on the Lead Detail "Time Spent" tab.
    Status is admin's pending/approved confirmation."""
    __tablename__ = "reimbursements"
    __table_args__ = (
        Index("idx_reimbursements_employee", "employee_id"),
        Index("idx_reimbursements_lead", "lead_id"),
        Index("idx_reimbursements_status", "status"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    expense_date = Column(Text, nullable=False)          # YYYY-MM-DD, when employee paid
    amount = Column(Numeric(10, 2), nullable=False, default=0)
    description = Column(Text, default="")               # e.g., "extra stain, paint roller"
    # Deferred — receipt photo only loaded when admin opens the
    # reimbursement detail view.
    receipt_data = deferred(Column(LargeBinary, nullable=True))    # photo blob (W9 pattern)
    # Existence flag set on upload — keeps the receipt photo BLOB out of
    # every reimbursement listing serialization.
    has_receipt_data = Column(Boolean, default=False, nullable=False)
    receipt_filename = Column(Text, default="")
    receipt_mime = Column(Text, default="")
    status = Column(Text, default="pending")             # pending | approved | rejected
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    approved_at = Column(Text, nullable=True)
    approved_by = Column(Text, default="")

    def to_dict(self, include_receipt: bool = False) -> dict:
        out = {
            "id": self.id,
            "employee_id": self.employee_id,
            "lead_id": self.lead_id,
            "expense_date": self.expense_date,
            "amount": float(self.amount or 0),
            "description": self.description or "",
            "receipt_uploaded": bool(self.has_receipt_data),
            "receipt_filename": self.receipt_filename or "",
            "status": self.status or "pending",
            "notes": self.notes or "",
            "created_at": self.created_at,
            "created_by": self.created_by or "",
            "approved_at": self.approved_at,
            "approved_by": self.approved_by or "",
        }
        if include_receipt:
            out["receipt_mime"] = self.receipt_mime or ""
        return out


class GoogleOAuthToken(Base):
    """Single-row table holding Alan's Google Calendar OAuth tokens.
    One calendar for all jobs (per spec). Refresh token persists; access
    token is short-lived and refreshed on demand."""
    __tablename__ = "google_oauth_tokens"

    id = Column(Text, primary_key=True)                   # always "alan" — single-row pattern
    refresh_token = Column(Text, nullable=False)
    access_token = Column(Text, default="")
    access_token_expires_at = Column(Text, default="")    # ISO8601
    calendar_id = Column(Text, default="primary")         # "primary" or specific cal id
    connected_email = Column(Text, default="")            # which Google account is linked
    connected_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class SopTemplate(Base):
    """Standard Operating Procedure template — the master checklist for a
    service type. Edited rarely by admin; reused on every scheduled job.
    Snapshotted into a SopRun at job-create time so future template edits
    don't rewrite history."""
    __tablename__ = "sop_templates"
    __table_args__ = (
        Index("idx_sop_templates_service", "service_type"),
        Index("idx_sop_templates_default", "service_type", "is_default"),
    )

    id = Column(Text, primary_key=True)
    name = Column(Text, nullable=False)
    service_type = Column(Text, nullable=False, default="fence_staining")
    description = Column(Text, default="")
    is_default = Column(Boolean, default=False)        # the auto-attach pick for this service
    active = Column(Boolean, default=True)             # soft-disable without deleting
    # Reference card shown above the checklist on the worker view —
    # job-spec data the crew should glance at (Min Temp, Spray Tips, Dry
    # Time, etc.). JSON list of {label, value} pairs.
    reference_data = Column(Text, default="[]")
    # Branching options. When non-empty, the worker picks one before
    # starting the run; only steps whose branch_key matches (or is empty)
    # are shown. Used for things like "Bleach / Chemical" vs "Power
    # Washing" — different workflows on the same job type. JSON list of
    # {key, label, subtitle, icon} objects.
    branches = Column(Text, default="[]")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    created_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "service_type": self.service_type or "fence_staining",
            "description": self.description or "",
            "is_default": bool(self.is_default),
            "active": bool(self.active),
            "reference_data": _j(self.reference_data) if self.reference_data else [],
            "branches": _j(self.branches) if self.branches else [],
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
            "created_by": self.created_by or "",
        }


class SopTemplateStep(Base):
    """One step in an SOP template. Workers tick these off (via the
    snapshotted copy on the run, not this row directly). Step order is
    explicit (order_index) — template editor reorders by updating it."""
    __tablename__ = "sop_template_steps"
    __table_args__ = (
        Index("idx_sop_steps_template", "sop_template_id"),
        Index("idx_sop_steps_order", "sop_template_id", "order_index"),
    )

    id = Column(Text, primary_key=True)
    sop_template_id = Column(Text, nullable=False)
    order_index = Column(Integer, default=0)
    title = Column(Text, nullable=False)
    description = Column(Text, default="")             # optional context for the worker
    required = Column(Boolean, default=True)
    # 5 buckets: pre-arrival | setup | execution | cleanup | wrap-up
    category = Column(Text, default="execution")
    # Free-text section heading shown to the worker (e.g. "Bleach /
    # Chemical Wash"). Multiple steps with the same section_name render
    # together as one collapsible group. Empty string falls back to
    # category-based grouping.
    section_name = Column(Text, default="")
    # Branch this step belongs to (matches a key in the parent template's
    # `branches` JSON). Empty string = always show. Used for the
    # bleach-vs-power-wash style mutually-exclusive workflows.
    branch_key = Column(Text, default="")
    photo_required = Column(Boolean, default=False)    # legacy single-photo gate, retained for back-compat
    # SOP V3: multi-photo + alternative step kinds.
    # photo_min_count > 0 means the worker must attach at least N photos
    # before the step can be checked off. When > 1 it implicitly enables
    # the multi-photo gallery UI on the worker's view.
    photo_min_count = Column(Integer, default=0)
    # Step kind. Default "checkbox" preserves the existing behavior. Other
    # kinds drive different worker UI + completion logic:
    #   - "checkbox": tick-to-complete, optional notes/photos (existing)
    #   - "multiselect_alert": worker picks from N options. If any are
    #     selected on submit, an SMS fires to Alan via GHL with the
    #     selected items + a link to the lead. Used for the "anything
    #     else dirty in the house?" upsell-detection flow.
    kind = Column(Text, default="checkbox")
    # Free-form per-kind configuration (JSON). For multiselect_alert:
    #   {"options": ["Windows", "Pool deck", ...],
    #    "alert_text": "House inspection at {{customer_name}} — dirty: {{selected}}. {{lead_url}}"}
    config_json = Column(Text, default="{}")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "sop_template_id": self.sop_template_id,
            "order_index": self.order_index or 0,
            "title": self.title,
            "description": self.description or "",
            "required": bool(self.required),
            "category": self.category or "execution",
            "section_name": self.section_name or "",
            "branch_key": self.branch_key or "",
            "photo_required": bool(self.photo_required),
            "photo_min_count": int(self.photo_min_count or 0),
            "kind": self.kind or "checkbox",
            "config": _j(self.config_json) if self.config_json else {},
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
        }


class SopRun(Base):
    """One instance of an SOP template attached to one ScheduledJob. The
    template's steps are snapshotted into steps_json at attach time —
    later edits to the parent template don't mutate this run.

    steps_json shape:
      [{
        "step_id": "<uuid from template>",
        "order_index": 0,
        "title": "Pre-arrival call",
        "description": "...",
        "required": true,
        "category": "pre-arrival",
        "photo_required": false,
        "completed": false,
        "completed_at": null,
        "completed_by": null,
        "note": "",
        "photo_id": null,
        "help_requested_at": null,
        "help_requested_by": null,
        "help_note": ""
      }, ...]
    """
    __tablename__ = "sop_runs"
    __table_args__ = (
        Index("idx_sop_runs_job", "scheduled_job_id"),
        Index("idx_sop_runs_template", "sop_template_id"),
        Index("idx_sop_runs_status", "status"),
    )

    id = Column(Text, primary_key=True)
    scheduled_job_id = Column(Text, nullable=False, unique=True)  # one run per job
    sop_template_id = Column(Text, nullable=False)
    template_name_snapshot = Column(Text, default="")
    # Snapshotted reference data + branches so historical runs render
    # exactly as they did at attach time even if the parent template gets
    # rewritten later.
    reference_data_snapshot = Column(Text, default="[]")
    branches_snapshot = Column(Text, default="[]")
    # Which branch the worker picked at run-start (empty = no branch
    # picked yet OR template has no branches). Steps with a branch_key
    # that doesn't match this are hidden in the worker's view.
    selected_branch = Column(Text, default="")
    steps_json = Column(Text, nullable=False, default="[]")
    status = Column(Text, default="pending")           # pending | in_progress | completed
    started_at = Column(Text, nullable=True)
    started_by = Column(Text, default="")
    completed_at = Column(Text, nullable=True)
    snapshot_at = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        steps = _j(self.steps_json) if self.steps_json else []
        if not isinstance(steps, list):
            steps = []
        # Aggregates computed against VISIBLE steps only — steps from a
        # branch the worker didn't pick shouldn't count against completion.
        selected = (self.selected_branch or "").strip()

        def _is_visible(s: dict) -> bool:
            bk = (s.get("branch_key") or "").strip()
            if not bk:
                return True
            if not selected:
                # No branch picked yet — hide branched steps entirely so the
                # worker isn't graded against work that hasn't been chosen.
                return False
            return bk == selected

        visible = [s for s in steps if _is_visible(s)]
        total = len(visible)
        required_total = sum(1 for s in visible if s.get("required"))
        completed_count = sum(1 for s in visible if s.get("completed"))
        required_completed = sum(1 for s in visible if s.get("required") and s.get("completed"))
        return {
            "id": self.id,
            "scheduled_job_id": self.scheduled_job_id,
            "sop_template_id": self.sop_template_id,
            "template_name_snapshot": self.template_name_snapshot or "",
            "reference_data": _j(self.reference_data_snapshot) if self.reference_data_snapshot else [],
            "branches": _j(self.branches_snapshot) if self.branches_snapshot else [],
            "selected_branch": selected,
            "steps": steps,
            "status": self.status or "pending",
            "started_at": self.started_at,
            "started_by": self.started_by or "",
            "completed_at": self.completed_at,
            "snapshot_at": self.snapshot_at or "",
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
            # Useful aggregates so the frontend doesn't recompute them
            "total_steps": total,
            "completed_steps": completed_count,
            "required_total": required_total,
            "required_completed": required_completed,
            "completion_pct": round((completed_count / total * 100), 1) if total > 0 else 0.0,
        }


class SopRunPhoto(Base):
    """Optional photo attached to a step on a SopRun. Photo IDs in
    steps_json point here. Stored as LargeBinary blob, same pattern as
    measurement images and reimbursement receipts."""
    __tablename__ = "sop_run_photos"
    __table_args__ = (
        Index("idx_sop_run_photos_run", "sop_run_id"),
    )

    id = Column(Text, primary_key=True)
    sop_run_id = Column(Text, nullable=False)
    step_id = Column(Text, nullable=False)             # the step_id within steps_json
    # Deferred — SOP step photo only loaded when the worker/admin opens
    # that specific step's image.
    photo_data = deferred(Column(LargeBinary, nullable=True))
    filename = Column(Text, default="")
    mime = Column(Text, default="")
    # Optional tag — "before" / "after" / "general". Currently informational
    # (we count by sop_run_id+step_id, not by kind). Future-friendly so we
    # can split a single step's photos into "before" and "after" buckets.
    photo_kind = Column(Text, default="general")
    uploaded_at = Column(Text, default="")
    uploaded_by = Column(Text, default="")


class JobPhoto(Base):
    """Worker-uploaded job-site photo in one of three fixed categories:
    inspection | post_cleanup | post_staining. Attached directly to a
    ScheduledJob (NOT a SOP run) so every assigned job has the same three
    upload buckets in the worker app regardless of whether a SOP template
    happens to be configured for that service.

    Unlimited photos per category (the crew shoots ~4 each, but we don't cap).
    Egress: photo_data is deferred — list endpoints return metadata only;
    the bytes load only on the per-photo fetch route. Same pattern as
    SopRunPhoto / measurement images / reimbursement receipts."""
    __tablename__ = "job_photos"
    __table_args__ = (
        Index("idx_job_photos_job", "scheduled_job_id"),
    )

    id = Column(Text, primary_key=True)
    scheduled_job_id = Column(Text, nullable=False)
    category = Column(Text, nullable=False)            # inspection | post_cleanup | post_staining
    # Per-service before/after tracking (PM-HQ service model). When a photo is
    # tied to a specific service the crew is assigned to, job_task_id → JobTask.id
    # and phase is "before" | "after". Empty for the legacy 3-bucket job photos.
    job_task_id = Column(Text, default="")
    phase = Column(Text, default="")                   # before | after | "" (legacy)
    # Deferred — a job's photo bytes load only when someone opens that
    # specific thumbnail, never in the metadata list.
    photo_data = deferred(Column(LargeBinary, nullable=True))
    filename = Column(Text, default="")
    mime = Column(Text, default="")
    uploaded_at = Column(Text, default="")
    uploaded_by = Column(Text, default="")

    def meta_dict(self) -> dict:
        """Metadata only — never includes photo_data (egress-safe)."""
        return {
            "id": self.id,
            "scheduled_job_id": self.scheduled_job_id,
            "category": self.category,
            "job_task_id": self.job_task_id or "",
            "phase": self.phase or "",
            "filename": self.filename or "",
            "mime": self.mime or "image/jpeg",
            "uploaded_at": self.uploaded_at or "",
            "uploaded_by": self.uploaded_by or "",
        }


class EstimatorVisit(Base):
    """A scheduled estimate appointment for the estimator (Emmanuel). Created
    when an admin drags a lead to the internal 'Estimator Needed' kanban column
    and picks a slot. visit_order is the driving order within the day (0 = first
    stop visited, ascending). drive_minutes_from_prev is the approx Google
    Distance-Matrix drive time from the previous stop, cached at schedule time.

    Keyed by estimator_user_id = the estimator's username (JWT sub), so the
    model already supports more than one estimator if we add them later."""
    __tablename__ = "estimator_visits"
    __table_args__ = (
        Index("idx_estimator_visits_day", "estimator_user_id", "visit_date"),
        Index("idx_estimator_visits_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, default="")
    estimator_user_id = Column(Text, nullable=False)
    visit_date = Column(Text, nullable=False)          # "YYYY-MM-DD"
    start_time = Column(Text, default="")              # "HH:MM" 24h
    duration_minutes = Column(Integer, default=60)
    visit_order = Column(Integer, default=0)           # 0 = first stop of the day
    customer_name = Column(Text, default="")
    address = Column(Text, default="")
    lat = Column(Float, nullable=True)
    lng = Column(Float, nullable=True)
    drive_minutes_from_prev = Column(Float, nullable=True)
    status = Column(Text, default="scheduled")         # scheduled | done | canceled
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id or "",
            "estimator_user_id": self.estimator_user_id,
            "visit_date": self.visit_date,
            "start_time": self.start_time or "",
            "duration_minutes": self.duration_minutes or 60,
            "visit_order": self.visit_order or 0,
            "customer_name": self.customer_name or "",
            "address": self.address or "",
            "lat": self.lat,
            "lng": self.lng,
            "drive_minutes_from_prev": self.drive_minutes_from_prev,
            "status": self.status or "scheduled",
            "notes": self.notes or "",
            "created_at": self.created_at or "",
        }


class EstimatorTimeEntry(Base):
    """A clock-in / clock-out span for the estimator. clock_out is null while
    they're still on the clock. work_date is the local date of clock-in, kept
    denormalized for fast per-day lookups."""
    __tablename__ = "estimator_time_entries"
    __table_args__ = (
        Index("idx_estimator_time_day", "estimator_user_id", "work_date"),
    )

    id = Column(Text, primary_key=True)
    estimator_user_id = Column(Text, nullable=False)
    work_date = Column(Text, default="")               # "YYYY-MM-DD"
    clock_in = Column(Text, default="")                # ISO timestamp
    clock_out = Column(Text, nullable=True)            # ISO timestamp, null = open
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "estimator_user_id": self.estimator_user_id,
            "work_date": self.work_date or "",
            "clock_in": self.clock_in or "",
            "clock_out": self.clock_out,
            "is_open": not self.clock_out,
        }


class WorkerShift(Base):
    """A worker's general daily check-in / check-out — a shift clock for the
    whole day, separate from the per-job start/complete on My Schedule.
    clock_out is null while they're still on the clock. work_date is the local
    (Central) date of check-in, denormalized for fast per-day lookups. Mirrors
    EstimatorTimeEntry but keyed by employee_id (the worker's Employee row)."""
    __tablename__ = "worker_shifts"
    __table_args__ = (
        Index("idx_worker_shifts_day", "employee_id", "work_date"),
    )

    id = Column(Text, primary_key=True)
    employee_id = Column(Text, nullable=False)
    work_date = Column(Text, default="")               # "YYYY-MM-DD" Central
    clock_in = Column(Text, default="")                # ISO timestamp UTC
    clock_out = Column(Text, nullable=True)            # ISO timestamp, null = open
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "employee_id": self.employee_id,
            "work_date": self.work_date or "",
            "clock_in": self.clock_in or "",
            "clock_out": self.clock_out,
            "is_open": not self.clock_out,
        }


class EstimatorLocationPing(Base):
    """One GPS sample from the estimator's phone while the Estimator page is
    open (foreground tracking). The admin-only drive-path map strings these
    into the route actually driven for a given day. High-volume but tiny rows;
    indexed by (estimator, work_date) for the daily path query."""
    __tablename__ = "estimator_location_pings"
    __table_args__ = (
        Index("idx_estimator_pings_day", "estimator_user_id", "work_date"),
    )

    id = Column(Text, primary_key=True)
    estimator_user_id = Column(Text, nullable=False)
    work_date = Column(Text, default="")               # "YYYY-MM-DD"
    ts = Column(Text, default="")                       # ISO timestamp
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    accuracy_m = Column(Float, nullable=True)

    def to_dict(self) -> dict:
        return {
            "ts": self.ts or "",
            "lat": self.lat,
            "lng": self.lng,
            "accuracy_m": self.accuracy_m,
        }


class EstimatorPhoto(Base):
    """A photo the estimator shoots during an estimate, attached to the LEAD
    (not a job — the job usually doesn't exist yet at estimate time). These are
    the 'pre-inspection' pictures: the scheduling/SOP inspection bucket surfaces
    them for whatever ScheduledJob later links to the same lead, via a
    job-scoped read endpoint. Egress: photo_data is deferred + a has-flag so
    metadata lists never stream BLOBs (same pattern as JobPhoto)."""
    __tablename__ = "estimator_photos"
    __table_args__ = (
        Index("idx_estimator_photos_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    photo_data = deferred(Column(LargeBinary, nullable=True))
    has_photo_data = Column(Boolean, default=False, nullable=False)
    # Newer photos/videos live in Supabase Storage (no DB egress on view; also
    # how videos — too big for a DB BLOB — are supported). Legacy rows keep
    # photo_data and leave these empty.
    media_url = Column(Text, default="")
    storage_path = Column(Text, default="")
    filename = Column(Text, default="")
    mime = Column(Text, default="")
    uploaded_at = Column(Text, default="")
    uploaded_by = Column(Text, default="")

    def meta_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "filename": self.filename or "",
            "mime": self.mime or "image/jpeg",
            "uploaded_at": self.uploaded_at or "",
            "uploaded_by": self.uploaded_by or "",
            # Present → the frontend loads straight from the CDN (and knows to
            # render <video> vs <img> from mime). Empty → legacy DB-blob row.
            "media_url": self.media_url or "",
        }


class EstimatorRecording(Base):
    """An audio recording of the estimate conversation, captured in-browser
    (MediaRecorder) and attached to the lead. Egress: audio_data deferred +
    has-flag; the bytes load only on the per-recording playback route."""
    __tablename__ = "estimator_recordings"
    __table_args__ = (
        Index("idx_estimator_recordings_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    audio_data = deferred(Column(LargeBinary, nullable=True))
    has_audio_data = Column(Boolean, default=False, nullable=False)
    # Newer recordings live in Supabase Storage (no DB egress on playback).
    # audio_url = public CDN URL; storage_path = object path for deletion.
    # Legacy rows keep audio_data and leave these empty.
    audio_url = Column(Text, default="")
    storage_path = Column(Text, default="")
    mime = Column(Text, default="audio/webm")
    duration_seconds = Column(Float, nullable=True)
    filename = Column(Text, default="")
    recorded_at = Column(Text, default="")
    recorded_by = Column(Text, default="")

    def meta_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "mime": self.mime or "audio/webm",
            "duration_seconds": self.duration_seconds,
            "filename": self.filename or "",
            "recorded_at": self.recorded_at or "",
            "recorded_by": self.recorded_by or "",
            # Present → the frontend plays straight from the CDN. Empty →
            # legacy row, fall back to the /recordings/{id} BLOB route.
            "audio_url": self.audio_url or "",
        }


class FenceScopeVersion(Base):
    """A scope of work that was already texted to a customer, kept as a record.

    A customer who says "that's wrong, the image is flipped" needs a corrected
    scope back within seconds. Before this, the only way to change a sent scope
    was to delete it and start over — which wiped the ChatGPT drone render and
    cost a minute of regeneration for what is usually a thirty-second fix to
    the lines.

    So the expensive things stay on the lead and are NEVER duplicated: the
    aerial photo and the drone render are generated once per property and every
    revision reuses them. A version stores only the cheap part — the markings,
    the orientation, and the carrier-sized JPEG the customer actually received.

    The full 6MB export is deliberately not kept. The ~1MB texted copy is what
    the share link serves and it is big enough to look at, so carrying the
    export for every superseded version would multiply storage for nothing.

    Each version keeps its OWN share token, so a link already sitting in a
    customer's texts goes on showing the image they were sent rather than
    silently changing under them. Alan's call, and it makes the record honest.
    """
    __tablename__ = "fence_scope_versions"
    __table_args__ = (
        Index("idx_fence_scope_versions_lead", "lead_id"),
        Index("idx_fence_scope_versions_token", "share_token"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, index=True, nullable=False)
    # 1-based, in the order they were sent. Shown to staff as "Scope v2".
    version_no = Column(Integer, default=1, nullable=False)

    # The markings exactly as they were when this went out.
    segments_json = Column(Text, default="")
    rotation = Column(Integer, default=0, nullable=False)
    mirrored = Column(Boolean, default=False, nullable=False)
    enhanced = Column(Boolean, default=False, nullable=False)
    use_ai = Column(Boolean, default=False, nullable=False)

    # What the customer received, and the link that still serves it.
    mms_image = deferred(Column(LargeBinary, nullable=True))
    mms_mime = Column(Text, default="")
    share_token = Column(Text, nullable=True)
    # Its own photo and drone view, so it can be reopened and edited even
    # after a later drawing used a new photo (Alan, 2026-10-14: "I can't go
    # back to version 1"). Empty on drawings filed before then: those reuse
    # whatever photo is on the lead.
    source_image = deferred(Column(LargeBinary, nullable=True))
    source_mime = Column(Text, default="")
    ai_image = deferred(Column(LargeBinary, nullable=True))
    ai_mime = Column(Text, default="")

    sent_at = Column(Text, nullable=True)
    archived_at = Column(Text, nullable=True)
    archived_by = Column(Text, default="")

    def to_dict(self):
        """Metadata only — never the image bytes, which are deferred on purpose."""
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "version_no": self.version_no,
            "segment_count": _segment_count_of(self.segments_json),
            "rotation": self.rotation or 0,
            "mirrored": bool(self.mirrored),
            "used_ai": bool(self.use_ai),
            "sent_at": self.sent_at,
            "archived_at": self.archived_at,
            "archived_by": self.archived_by or "",
            # A saved picture (mime is set with it; the bytes stay deferred).
            "has_image": bool(self.mms_mime or self.share_token),
        }


def _segment_count_of(raw: str) -> int:
    try:
        parsed = json.loads(raw or "[]")
        return len(parsed) if isinstance(parsed, list) else 0
    except (TypeError, ValueError):
        return 0


class VideoEstimateSubmission(Base):
    """One FenceScope guided video-estimate submission for a lead (see
    fencescope.md). The customer walks their fence filming a guided video and
    snaps damage close-ups; staff count pickets at review to get linear feet,
    then quote. The video + photos live in Supabase Storage (never DB BLOBs —
    video is too big for Postgres); we keep only URLs + metadata here, so this
    whole model is egress-safe by construction (no deferred columns). A lead's
    token is reusable, so a lead can accumulate several submissions — the newest
    non-terminal one is the 'current' one to review."""
    __tablename__ = "video_estimate_submissions"
    __table_args__ = (
        Index("idx_video_estimate_submissions_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    created_at = Column(Text, default="")

    # The guided walk video (Supabase Storage CDN URL + object path for delete).
    video_url = Column(Text, default="")
    video_storage_path = Column(Text, default="")
    video_mime = Column(Text, default="video/mp4")
    video_duration_seconds = Column(Float, nullable=True)
    video_bytes = Column(Integer, nullable=True)

    # Customer-reported damage. damage_json = {rotten_boards, leaning_posts,
    # damaged_caps, loose_rails} → int counts. damage_photos_json = list of
    # {id, url, storage_path, label, uploaded_at} close-up photos.
    damage_json = Column(Text, default="{}")
    damage_photos_json = Column(Text, default="[]")

    # Back side they want done but couldn't reach (trees / neighbor / no gate).
    # Same linear footage; condition unknown → quote clause + dashboard flag.
    both_sides_requested = Column(Boolean, default=False, nullable=False)
    back_side_accessible = Column(Boolean, default=True, nullable=False)

    # Review lifecycle: submitted → quoted | redo_requested | unusable.
    status = Column(Text, default="submitted")
    reviewed_by = Column(Text, default="")
    reviewed_at = Column(Text, nullable=True)

    # Phase 2 AI frame-analysis draft (nullable until we build it). We store
    # both the AI draft and (later) the human-corrected linear feet so we can
    # compute model variance over ~50 jobs before ever auto-quoting.
    ai_linear_feet_draft = Column(Float, nullable=True)
    ai_confidence = Column(Float, nullable=True)

    # Phase 4 add-on services (windows / house wash / driveway). Built day one,
    # UI later — avoids a migration when we ship the add-on step.
    addon_services_json = Column(Text, default="{}")

    # Raw video purged after 90 days (frames/measurements kept). Stamped when
    # the purge sweep deletes the Storage object so the UI shows "video expired".
    video_purged_at = Column(Text, nullable=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "created_at": self.created_at or "",
            "video_url": self.video_url or "",
            "video_mime": self.video_mime or "video/mp4",
            "video_duration_seconds": self.video_duration_seconds,
            "video_bytes": self.video_bytes,
            "video_purged_at": self.video_purged_at,
            "damage": _j(self.damage_json) if self.damage_json else {},
            "damage_photos": _j(self.damage_photos_json) if self.damage_photos_json else [],
            "both_sides_requested": bool(self.both_sides_requested),
            "back_side_accessible": bool(self.back_side_accessible),
            "status": self.status or "submitted",
            "reviewed_by": self.reviewed_by or "",
            "reviewed_at": self.reviewed_at,
            "ai_linear_feet_draft": self.ai_linear_feet_draft,
            "ai_confidence": self.ai_confidence,
            "addon_services": _j(self.addon_services_json) if self.addon_services_json else {},
        }


class CallScript(Base):
    """A named call script in the company's shared script library. The VA's
    sticky panel on Lead Detail renders the selected script as a template with
    {{var}} substitutions + {{#if X}}{{/if}} conditional blocks against the
    lead's data. Admin manages the library via Settings → Call Script.

    Originally a single-row table (id='default'); now multi-row. The seeded
    'default' row is kept and named 'Main Script' so existing content survives
    the upgrade. New scripts get a uuid id. sort_order controls dropdown order
    (ascending); ties break on name."""
    __tablename__ = "call_scripts"

    id = Column(Text, primary_key=True)              # "default" (seed) or uuid
    name = Column(Text, default="")                  # dropdown label
    content = Column(Text, nullable=False, default="")
    sort_order = Column(Integer, default=0)
    updated_at = Column(Text, default="")
    updated_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name or "",
            "content": self.content or "",
            "sort_order": self.sort_order or 0,
            "updated_at": self.updated_at or "",
            "updated_by": self.updated_by or "",
        }


class WrappedCache(Base):
    """One row per generated Wrapped digest (weekly or monthly). The full
    Claude-narrated payload is stored as JSON so subsequent reads are free
    — no Claude API call when admin re-opens the same week's wrap.

    id is `<cadence>:<period_key>` — e.g. "weekly:2026-05-09" (Saturday end
    date) or "monthly:2026-05". Idempotent — if the dispatcher fires a
    second time we just update generated_at."""
    __tablename__ = "wrapped_cache"
    __table_args__ = (
        Index("idx_wrapped_cache_period", "cadence", "period_key"),
    )

    id = Column(Text, primary_key=True)
    cadence = Column(Text, nullable=False)              # "weekly" | "monthly"
    period_key = Column(Text, nullable=False)           # YYYY-MM-DD (week_end) or YYYY-MM
    payload_json = Column(Text, nullable=False)         # full digest incl. Claude narrative
    claude_input_tokens = Column(Integer, default=0)
    claude_output_tokens = Column(Integer, default=0)
    generated_at = Column(Text, nullable=False)


class QuickBooksToken(Base):
    """Single-row OAuth token for the connected Intuit QuickBooks Online
    company. Mirrors the GoogleOAuthToken pattern. Tokens get refreshed
    on demand; we keep `realm_id` (the QB company id) since every QB API
    call needs it as a path component."""
    __tablename__ = "quickbooks_tokens"

    id = Column(Text, primary_key=True)                    # always "default"
    realm_id = Column(Text, default="")                    # QB company id
    refresh_token = Column(Text, nullable=False)
    access_token = Column(Text, default="")
    access_token_expires_at = Column(Text, default="")     # ISO8601
    refresh_token_expires_at = Column(Text, default="")    # ISO8601 (~100 days)
    company_name = Column(Text, default="")
    environment = Column(Text, default="sandbox")          # sandbox | production
    connected_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    # W4 (2026-06-08). Last time Intuit POSTed to /quickbooks/webhook AND
    # the signature verified. Bumped on every successful webhook receipt.
    # Surfaced via /quickbooks/status so the Accounting page can render a
    # health pill — if this gets stale (>24h) while outstanding invoices
    # exist, the webhook is probably broken. Empty string = never received.
    last_webhook_received_at = Column(Text, default="")


class QuickbooksInvoice(Base):
    """Canonical mirror of every QBO Invoice, keyed by the QuickBooks invoice
    id, with a nullable lead_id for the manual assignment. Lets us pull the
    full invoice list (who paid, how much, what's outstanding) and attach each
    to a lead the way Google-Calendar events attach to a ScheduledJob.

    Separate from the denormalized qb_invoice_* columns on ScheduledJob (which
    track only the invoices WE generate); this table is the superset — every
    invoice in the QBO company, including ones created directly in QuickBooks."""
    __tablename__ = "quickbooks_invoices"
    __table_args__ = (
        Index("idx_qb_invoices_lead", "lead_id"),
        Index("idx_qb_invoices_status", "status"),
    )

    id = Column(Text, primary_key=True)                    # our uuid
    # QBO Invoice.Id for invoices; "salesreceipt:<Id>" for sales receipts.
    # QBO numbers each entity type separately, so Invoice 42 and
    # SalesReceipt 42 both exist — the prefix keeps this unique column
    # honest. Bare ids stay bare so existing rows need no rewrite.
    qb_invoice_id = Column(Text, unique=True, nullable=False)
    doc_number = Column(Text, default="")                  # DocNumber (invoice #)
    customer_ref_id = Column(Text, default="")            # QBO CustomerRef.value
    customer_name = Column(Text, default="")              # CustomerRef.name
    customer_email = Column(Text, default="")             # BillEmail.Address
    total_amount = Column(Numeric, default=0)             # TotalAmt
    balance = Column(Numeric, default=0)                  # Balance (outstanding)
    amount_paid = Column(Numeric, default=0)             # TotalAmt - Balance
    status = Column(Text, default="unpaid")               # paid | partial | unpaid | void
    # invoice | sales_receipt. A SalesReceipt is what QBO records when money
    # arrives with no invoice behind it — a payment link. Same revenue, and it
    # lives in this table so the Revenue page and the monthly breakdown pick it
    # up without knowing the difference.
    txn_type = Column(Text, default="invoice")
    txn_date = Column(Text, default="")                   # TxnDate
    due_date = Column(Text, default="")                   # DueDate
    private_note = Column(Text, default="")               # PrivateNote (carries Lead ID for our invoices)
    lead_id = Column(Text, nullable=True)                 # manual assignment
    assigned_by = Column(Text, default="")
    assigned_at = Column(Text, default="")
    synced_at = Column(Text, default="")                  # last pull from QBO
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        def _num(v):
            try:
                return float(v) if v is not None else 0.0
            except (TypeError, ValueError):
                return 0.0
        return {
            "id": self.id,
            "qb_invoice_id": self.qb_invoice_id,
            "doc_number": self.doc_number or "",
            "customer_ref_id": self.customer_ref_id or "",
            "customer_name": self.customer_name or "",
            "customer_email": self.customer_email or "",
            "total_amount": _num(self.total_amount),
            "balance": _num(self.balance),
            "amount_paid": _num(self.amount_paid),
            "status": self.status or "unpaid",
            "txn_type": self.txn_type or "invoice",
            "txn_date": self.txn_date or "",
            "due_date": self.due_date or "",
            "lead_id": self.lead_id,
            "assigned_by": self.assigned_by or "",
            "assigned_at": self.assigned_at or "",
            "synced_at": self.synced_at or "",
        }


class QBTimeToken(Base):
    """Single-row OAuth token for the connected QuickBooks Time (formerly
    TSheets) account. Separate from QuickBooksToken because QB Time runs
    on different infrastructure (rest.tsheets.com) with its own developer
    app + OAuth surface.

    QB Time tokens are unusually long-lived — access tokens default to
    1 year, refresh tokens never expire until next exchange. Refresh
    logic is therefore much more relaxed than QBO."""
    __tablename__ = "qbtime_tokens"

    id = Column(Text, primary_key=True)                    # always "default"
    company_id = Column(Text, default="")                  # QB Time company id (returned with token)
    user_id = Column(Text, default="")                     # QB Time user id (the admin who authorized)
    refresh_token = Column(Text, nullable=False)
    access_token = Column(Text, default="")
    access_token_expires_at = Column(Text, default="")     # ISO8601
    company_name = Column(Text, default="")
    connected_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class OverheadEntry(Base):
    """Recurring monthly overhead — rent, insurance, fuel, software, etc.
    Used by the Accounting page to compute margins and net profit. Each row
    represents one ongoing cost; the per-month total is the sum of all
    active entries' monthly_amount."""
    __tablename__ = "overhead_entries"

    id = Column(Text, primary_key=True)
    category = Column(Text, default="")        # "Rent", "Insurance", "Fuel", "Software"…
    description = Column(Text, default="")     # freeform — "Office on Cypress Pkwy"
    monthly_amount = Column(Numeric(10, 2), nullable=False, default=0)
    active = Column(Boolean, default=True)     # toggle off without deleting (history preserved)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category or "",
            "description": self.description or "",
            "monthly_amount": float(self.monthly_amount or 0),
            "active": bool(self.active),
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
        }


class StainInventoryItem(Base):
    """One stain on the shelf: brand + finish + colour + how many gallons.

    Deliberately just a number. Alan counts the storage unit and writes down a
    total per colour — a 5-gallon with 3 left plus two full 1-gallons is simply
    "5 gallons of Pine Bark". Tracking each physical container was tried and
    thrown out: it made the daily edit a chore for a number that gets eyeballed
    anyway."""
    __tablename__ = "stain_inventory"

    id = Column(Text, primary_key=True)
    brand = Column(Text, default="")               # "Valspar", "Ready Seal"…
    finish_type = Column(Text, default="")         # see FINISH_TYPES in api/stain_inventory.py
    color_name = Column(Text, default="")          # "Pine Bark", "Natural Cedar #512"…
    gallons = Column(Float, default=0)             # what's on hand right now
    notes = Column(Text, default="")
    active = Column(Boolean, default=True)         # toggle off without losing the row
    # Running average cost per gallon (Alan, 2026-10-19): each receipt-backed
    # purchase blends its price into what's on the shelf, so a job is costed
    # at what that stain really cost us. Each purchase keeps its own price in
    # material_purchases for the by-store comparison.
    avg_cost = Column(Float, default=0)
    last_counted_at = Column(Text, default="")     # the 2-week shelf count
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "brand": self.brand or "",
            "finish_type": self.finish_type or "",
            "color_name": self.color_name or "",
            "gallons": round(float(self.gallons or 0), 2),
            "avg_cost": round(float(self.avg_cost or 0), 2),
            "last_counted_at": self.last_counted_at or "",
            "notes": self.notes or "",
            "active": bool(self.active),
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
        }


class IdentityDistinct(Base):
    """Two leads a human has confirmed are DIFFERENT people.

    Micheal at 9403 Calwood Cir and Micheal Jessop at 19802 Laguna Hills Ct
    look like duplicates to any matcher and will keep looking like duplicates
    forever. Recording the judgment once does double duty: the duplicate
    review stops raising the pair, and the resolver reads it as proof they
    must never collapse.

    Stored with the two ids sorted, so a pair is recorded once regardless of
    which order it was reviewed in.
    """
    __tablename__ = "identity_distinct"
    __table_args__ = (
        UniqueConstraint("lead_id_a", "lead_id_b", name="uq_identity_distinct"),
        Index("idx_identity_distinct_a", "lead_id_a"),
    )

    id = Column(Text, primary_key=True)
    lead_id_a = Column(Text, nullable=False)     # always the lexically smaller id
    lead_id_b = Column(Text, nullable=False)
    confirmed_by = Column(Text, default="")      # User.username
    confirmed_at = Column(Text, default="")
    note = Column(Text, default="")

    @staticmethod
    def pair(a: str, b: str) -> tuple[str, str]:
        return (a, b) if a <= b else (b, a)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id_a": self.lead_id_a,
            "lead_id_b": self.lead_id_b,
            "confirmed_by": self.confirmed_by or "",
            "confirmed_at": self.confirmed_at or "",
            "note": self.note or "",
        }


class FencePhoto(Base):
    """A reference photo of a finished fence, filed under the stain colour it
    was done in. Shown to customers on sales calls — "this is what Pine Bark
    looks like" — which is why each one can carry a note and a link to the
    lead whose fence it is ("this is the Johnson place over on Oak").

    Storage-only, no BLOB column. Serving photos out of Postgres would pull
    megabytes through the DB per view and burn metered egress; Supabase
    Storage CDN egress is separate and cached. Two derivatives per photo —
    `url` (≤1600px, what fills the screen) and `thumb_url` (≤400px, the grid)
    — so opening a colour on a phone mid-call isn't a 20 MB download."""
    __tablename__ = "fence_photos"
    __table_args__ = (Index("idx_fence_photos_stain", "stain_id"),)

    id = Column(Text, primary_key=True)
    stain_id = Column(Text, nullable=False)        # -> stain_inventory.id
    url = Column(Text, default="")                 # public CDN URL, full size
    storage_path = Column(Text, default="")
    thumb_url = Column(Text, default="")
    thumb_storage_path = Column(Text, default="")
    note = Column(Text, default="")                # optional — "2 coats, west-facing"
    lead_id = Column(Text, nullable=True)          # optional customer this fence belongs to
    # When the job was actually done (YYYY-MM-DD). Entered by hand — the photo
    # might be uploaded long after. Drives "we did this three months ago",
    # which decides whether it's worth sending a customer to go look at it.
    completed_on = Column(Text, default="")
    # Whether this customer is OK with us giving their number to a prospect.
    # Defaults to False — never share until someone actively says yes.
    share_phone = Column(Boolean, default=False)
    width = Column(Integer, default=0)             # of the full-size derivative
    height = Column(Integer, default=0)
    bytes = Column(Integer, default=0)
    mime = Column(Text, default="image/jpeg")
    uploaded_by = Column(Text, default="")
    uploaded_at = Column(Text, default="")

    def to_dict(self, lead: dict | None = None) -> dict:
        """`lead` carries the linked customer's live name/address/phone/area.
        Deliberately NOT stored on the row — if a customer's address is fixed
        on the lead, every photo should follow, not keep a stale copy."""
        info = lead or {}
        return {
            "id": self.id,
            "stain_id": self.stain_id or "",
            "url": self.url or "",
            "thumb_url": self.thumb_url or self.url or "",
            "note": self.note or "",
            "lead_id": self.lead_id or "",
            "lead_name": info.get("name", ""),
            "lead_address": info.get("address", ""),
            "lead_phone": info.get("phone", ""),
            "area": info.get("area", ""),
            "completed_on": self.completed_on or "",
            "share_phone": bool(self.share_phone),
            "width": int(self.width or 0),
            "height": int(self.height or 0),
            "bytes": int(self.bytes or 0),
            "mime": self.mime or "image/jpeg",
            "uploaded_by": self.uploaded_by or "",
            "uploaded_at": self.uploaded_at or "",
        }


class MaterialPurchase(Base):
    """One receipt: stain, bleach or shop supplies bought on the company card
    (Alan, 2026-10-19). A receipt photo is required. Stain and bleach add
    gallons to the shelf and blend their price into the item's average cost;
    shop supplies (tips, tape, tarps) don't touch the shelf and get spread
    across the month's jobs in job costing. Each row keeps its own price per
    gallon and store, so Lowe's vs Home Depot vs Sherwin-Williams is visible."""
    __tablename__ = "material_purchases"
    __table_args__ = (Index("idx_material_purchases_date", "purchased_on"),)

    id = Column(Text, primary_key=True)
    category = Column(Text, default="stain")       # stain | bleach | supplies
    stain_id = Column(Text, default="")            # the shelf item (stain or bleach)
    store = Column(Text, default="")               # lowes | home_depot | sherwin_williams | gulf_coast | other
    gallons = Column(Float, default=0)
    total_cost = Column(Float, default=0)          # dollars, tax included, as on the receipt
    purchased_on = Column(Text, default="")        # YYYY-MM-DD
    description = Column(Text, default="")
    lead_id = Column(Text, default="")             # bought for this job, if any
    receipt_data = deferred(Column(LargeBinary, nullable=True))
    has_receipt = Column(Boolean, default=False)
    receipt_mime = Column(Text, default="image/jpeg")
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        gal = float(self.gallons or 0)
        cost = float(self.total_cost or 0)
        return {
            "id": self.id,
            "category": self.category or "stain",
            "stain_id": self.stain_id or "",
            "store": self.store or "",
            "gallons": round(gal, 2),
            "total_cost": round(cost, 2),
            "cost_per_gallon": round(cost / gal, 2) if gal > 0 else 0.0,
            "purchased_on": self.purchased_on or "",
            "description": self.description or "",
            "lead_id": self.lead_id or "",
            "has_receipt": bool(self.has_receipt),
            "created_by": self.created_by or "",
            "created_at": self.created_at or "",
        }


class StainMovement(Base):
    """Audit row for every change to a stain's gallon count.

    `delta_gallons` is signed (+ bought, − used), so a stain's history sums to
    its current total. Exists because workers will eventually be entering usage
    from the field and a wrong number has to be traceable to a person. Nothing
    in the main UI depends on it — it's the receipt, not the ledger."""
    __tablename__ = "stain_movements"
    __table_args__ = (Index("idx_stain_movements_stain", "stain_id"),)

    id = Column(Text, primary_key=True)
    stain_id = Column(Text, default="")
    action = Column(Text, default="")              # added | updated | removed | purchased | used | returned | counted
    previous_gallons = Column(Float, default=0)
    delta_gallons = Column(Float, default=0)       # signed
    resulting_gallons = Column(Float, default=0)
    actor = Column(Text, default="")               # display name of whoever did it
    note = Column(Text, default="")
    lead_id = Column(Text, default="")             # the job it was used on, or bought for
    unit_cost = Column(Float, default=0)           # $ per gallon at the time
    created_at = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id or "",
            "unit_cost": round(float(self.unit_cost or 0), 2),
            "stain_id": self.stain_id or "",
            "action": self.action or "",
            "previous_gallons": float(self.previous_gallons or 0),
            "delta_gallons": float(self.delta_gallons or 0),
            "resulting_gallons": float(self.resulting_gallons or 0),
            "actor": self.actor or "",
            "note": self.note or "",
            "created_at": self.created_at or "",
        }


class SystemConfig(Base):
    """Singleton-style key/value config for things the admin tweaks at
    runtime but don't fit a settings UI of their own (master toggles,
    test-lead pointers, channel from-numbers). Kept tiny on purpose —
    when a key gets complex, promote it to its own table."""
    __tablename__ = "system_config"

    key = Column(Text, primary_key=True)
    value = Column(Text, default="")
    updated_at = Column(Text, default="")

    @staticmethod
    def get(db, key: str, default: str = "") -> str:
        row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        return (row.value if row else default) or default

    @staticmethod
    def set(db, key: str, value: str) -> None:
        row = db.query(SystemConfig).filter(SystemConfig.key == key).first()
        now = datetime.now(timezone.utc).isoformat()
        if row:
            row.value = value
            row.updated_at = now
        else:
            db.add(SystemConfig(key=key, value=value, updated_at=now))
        db.commit()


class Document(Base):
    """A PDF or file Alan keeps for the business: plans, playbooks, the
    numbers (Alan, 2026-10-16: "somewhere we can store all these PDFs very
    simply"). Owner-only: some hold customer names and money. Kept in the
    database, not public storage, for the same reason."""
    __tablename__ = "documents"
    __table_args__ = (Index("idx_documents_created", "created_at"),)

    id = Column(Text, primary_key=True)
    title = Column(Text, nullable=False, default="")
    filename = Column(Text, default="")
    mime = Column(Text, default="application/pdf")
    size = Column(Integer, default=0)
    data = Column(LargeBinary, nullable=False)
    created_at = Column(Text, default="")
    created_by = Column(Text, default="")
    archived = Column(Boolean, default=False)
    # Which section of the page it sits in, and a line on what it's for.
    category = Column(Text, default="other")
    blurb = Column(Text, default="")


class Idea(Base):
    """One idea in Alan's playbook (2026-10-30: "ideas for different things
    in the business… I like to work on a few different ideas a day… log my
    progress"). Sorted by area of the business and by when; it moves through
    stages and keeps a dated log. Private to Alan."""
    __tablename__ = "ideas"
    __table_args__ = (Index("idx_ideas_area", "area"),)

    id = Column(Text, primary_key=True)
    area = Column(Text, nullable=False, default="operations")
    title = Column(Text, nullable=False, default="")
    details = Column(Text, default="")
    stage = Column(Text, default="idea")          # idea | working | testing | done | parked
    timeframe = Column(Text, default="someday")   # week | month | quarter | year | someday
    source = Column(Text, default="")             # where it came from, e.g. "10M plan"
    sort = Column(Integer, default=0)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class IdeaLog(Base):
    """A dated progress note on an idea ("called 3 HOAs today")."""
    __tablename__ = "idea_logs"
    __table_args__ = (Index("idx_idea_logs_idea", "idea_id"),)

    id = Column(Text, primary_key=True)
    idea_id = Column(Text, nullable=False)
    body = Column(Text, default="")
    stage = Column(Text, default="")               # the stage it moved to, when the note is a move
    created_at = Column(Text, default="")


class TrainingModule(Base):
    """One lesson in the VA training course (Alan, 2026-10-16): a screen
    recording of him doing the task (Loom), the steps written out from it, the
    mistakes to avoid, a checklist and a short quiz. Replaces the old call
    simulator on the Training page."""
    __tablename__ = "training_modules"
    __table_args__ = (Index("idx_training_modules_pos", "position"),)

    id = Column(Text, primary_key=True)
    position = Column(Integer, nullable=False, default=0)
    section = Column(Text, default="")
    title = Column(Text, nullable=False, default="")
    summary = Column(Text, default="")          # why this matters, 1–3 lines
    record_note = Column(Text, default="")      # admin only: what to record for it
    videos_json = Column(Text, default="[]")    # [{"label", "url"}]
    steps = Column(Text, default="")            # one step per line; "Say: …" lines are the words to use
    mistakes = Column(Text, default="")         # one per line
    checklist_json = Column(Text, default="[]") # [str]
    quiz_json = Column(Text, default="[]")      # [{"q", "options": [str], "answer": int}]
    transcript = Column(Text, default="")
    status = Column(Text, nullable=False, default="draft")  # draft | published | archived
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    updated_by = Column(Text, default="")


class TrainingProgress(Base):
    """Where one person is on one module: watched, checklist ticks, quiz."""
    __tablename__ = "training_progress"
    __table_args__ = (UniqueConstraint("user_sub", "module_id", name="uq_training_progress"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_sub = Column(Text, nullable=False)
    user_name = Column(Text, default="")
    module_id = Column(Text, nullable=False)
    watched_at = Column(Text, nullable=True)
    checked_json = Column(Text, default="[]")   # indexes of ticked checklist items
    quiz_score = Column(Integer, nullable=True)  # % right on the last try
    passed_at = Column(Text, nullable=True)
    done_at = Column(Text, nullable=True)
    updated_at = Column(Text, default="")


class BrandingAsset(Base):
    """Company branding files the admin uploads at runtime — currently just
    the logo used on customer-facing scope images.

    Lives in the database rather than as a file committed to the repo so
    swapping a logo never needs a code change or a deploy, and so it can be
    replaced from a phone. One row per asset kind; `kind` is the key.

    Deliberately NOT in SystemConfig — that table is TEXT key/value and its
    own docstring says to promote a key to its own table once it stops being
    a simple string. A binary image is exactly that case."""
    __tablename__ = "branding_assets"

    kind = Column(Text, primary_key=True)  # "logo"
    image_data = deferred(Column(LargeBinary, nullable=True))
    mime = Column(Text, default="")
    filename = Column(Text, default="")
    updated_at = Column(Text, default="")
    updated_by = Column(Text, default="")


class FollowUpSequence(Base):
    """A named follow-up cadence (template) that runs against leads.

    `trigger_event` describes when a FollowUpRun is auto-started for a
    lead — e.g. "kanban_changed:estimate_sent" or "lead_created". Empty
    trigger_event means "manual only" (admin starts via API/button).

    `active` is the per-sequence on/off. The global master toggle lives in
    SystemConfig key "followup_master_on" and gates the engine entirely.
    Both must be true for a sequence to actually fire."""
    __tablename__ = "followup_sequences"
    __table_args__ = (
        Index("idx_fu_seq_active", "active"),
        Index("idx_fu_seq_trigger", "trigger_event"),
    )

    id = Column(Text, primary_key=True)
    name = Column(Text, nullable=False)
    description = Column(Text, default="")
    trigger_event = Column(Text, default="")
    # Inbound events that pause an active run on this sequence.
    # Comma-separated list, e.g. "customer_replied,kanban_changed:closed_won".
    pause_on_events = Column(Text, default="customer_replied")
    active = Column(Boolean, default=False)
    version = Column(Integer, default=1)
    # Send window — sequence-level default. Steps can override individually.
    # Hours are local to `timezone`. Sends scheduled outside the window are
    # deferred to the next day's window start.
    send_window_start_hour = Column(Integer, default=8)    # 08:00 local
    send_window_end_hour = Column(Integer, default=20)     # 20:00 local
    timezone = Column(Text, default="America/Chicago")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    created_by = Column(Text, default="")
    # Sequence family (sprint 2026-12-01, M3): 'A' | 'B'. A lead has at most
    # one active run per family. Blank = not in a family (today's sequences).
    family = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description or "",
            "trigger_event": self.trigger_event or "",
            "pause_on_events": self.pause_on_events or "",
            "active": bool(self.active),
            "version": self.version or 1,
            "send_window_start_hour": int(self.send_window_start_hour if self.send_window_start_hour is not None else 8),
            "send_window_end_hour": int(self.send_window_end_hour if self.send_window_end_hour is not None else 20),
            "timezone": self.timezone or "America/Chicago",
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
            "created_by": self.created_by or "",
            "family": self.family or "",
        }


class FollowUpStep(Base):
    """One step in a sequence — delay + message body + channel.

    `delay_hours` is measured from the PRIOR step's send time (or
    run.started_at for position 0). The engine schedules each step's
    next_due_at as it advances, never pre-computing the whole sequence."""
    __tablename__ = "followup_steps"
    __table_args__ = (
        Index("idx_fu_step_seq", "sequence_id"),
        Index("idx_fu_step_order", "sequence_id", "position"),
    )

    id = Column(Text, primary_key=True)
    sequence_id = Column(Text, nullable=False)
    position = Column(Integer, default=0)
    delay_hours = Column(Numeric(10, 2), default=24)        # hours after prior step (or run start for step 0)
    # wait_kind controls how delay_hours is interpreted:
    #   "hours"        : wait exactly delay_hours from prior step
    #   "minutes"      : delay_hours is in minutes (used when admin wants <1h)
    #   "calendar_day" : advance to next calendar day in sequence.timezone,
    #                    then snap to this step's window_start (or sequence
    #                    default). delay_hours ignored in this mode.
    wait_kind = Column(Text, default="hours")
    # Optional per-step window — overrides the sequence-level send window.
    # If set, the step can only fire between window_start..window_end (local).
    # Null = inherit sequence window.
    window_start_hour = Column(Integer, default=None)
    window_start_minute = Column(Integer, default=0)
    window_end_hour = Column(Integer, default=None)
    window_end_minute = Column(Integer, default=0)
    # action_kind: "send_message" (default) | "add_tag" | "move_column"
    # add_tag mirrors `tag_value` to GHL. move_column sets `column_value`
    # (a GHL pipeline stage ID) on the lead + pushes to GHL.
    action_kind = Column(Text, default="send_message")
    tag_value = Column(Text, default="")
    # GHL pipeline stage ID for move_column actions (e.g. "Long Term Nurture"
    # has ID d836628c-3094-4a63-b95a-8a5358d251d0). Unused for other actions.
    column_value = Column(Text, default="")
    # Branch on a lead field (e.g. "fence_age"). When set, the engine reads
    # `lead.{branch_field}` and looks up `variants[value]` for the body.
    # Empty branch_field means a single linear step (message_template used).
    branch_field = Column(Text, default="")
    # JSON: {branch_value: message_body, "_default": fallback_body}
    variants = Column(Text, default="{}")
    channel = Column(Text, default="sms")                    # "sms" | "email" (email = Phase 5+)
    message_template = Column(Text, default="")
    # Optional image attachment URL for MMS / iMessage. Sent as the only
    # attachment when set. Used by P0 Sterling Intake's "fence we just
    # finished nearby" photo. Empty string = no attachment.
    attachment_url = Column(Text, default="")
    # When true, the engine asks Claude to personalize the body before
    # sending. The template still defines voice/structure; Claude swaps
    # in lead-specific data via context vars.
    use_ai_personalization = Column(Boolean, default=False)
    # Free-form per-step conditions (JSON). Reserved for Phase 4+ workflow
    # editor — e.g. skip-if-not-replied-yet checks. Currently unused.
    skip_if_conditions = Column(Text, default="{}")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    # Sprint 2026-12-01 (M4): day-based cadence + script approval gate.
    # day_offset NULL = use delay_hours/wait_kind as today. enabled defaults
    # TRUE so existing steps keep firing exactly as before.
    day_offset = Column(Float, nullable=True)
    kind = Column(Text, default="")            # sms | email | call_task | mail
    approved_at = Column(Text, default="")
    approved_by = Column(Text, default="")
    enabled = Column(Boolean, default=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "sequence_id": self.sequence_id,
            "position": self.position or 0,
            "delay_hours": float(self.delay_hours or 0),
            "wait_kind": self.wait_kind or "hours",
            "window_start_hour": self.window_start_hour if self.window_start_hour is not None else None,
            "window_start_minute": int(self.window_start_minute or 0),
            "window_end_hour": self.window_end_hour if self.window_end_hour is not None else None,
            "window_end_minute": int(self.window_end_minute or 0),
            "action_kind": self.action_kind or "send_message",
            "tag_value": self.tag_value or "",
            "column_value": self.column_value or "",
            "branch_field": self.branch_field or "",
            "variants": _j(self.variants) if self.variants else {},
            "channel": self.channel or "sms",
            "message_template": self.message_template or "",
            "attachment_url": self.attachment_url or "",
            "use_ai_personalization": bool(self.use_ai_personalization),
            "skip_if_conditions": _j(self.skip_if_conditions) if self.skip_if_conditions else {},
            "created_at": self.created_at or "",
            "updated_at": self.updated_at or "",
            "day_offset": self.day_offset,
            "kind": self.kind or "",
            "approved_at": self.approved_at or "",
            "approved_by": self.approved_by or "",
            "enabled": True if self.enabled is None else bool(self.enabled),
        }


class FollowUpRun(Base):
    """A live execution of a sequence for a specific lead.

    The engine maintains `next_due_at` as it advances. The tick loop
    finds runs where status='active' AND next_due_at <= now and fires
    the current step."""
    __tablename__ = "followup_runs"
    __table_args__ = (
        Index("idx_fu_run_lead", "lead_id"),
        Index("idx_fu_run_due", "status", "next_due_at"),
        Index("idx_fu_run_seq", "sequence_id"),
        # No double enrollment (sprint 2026-12-01, M5): one active/deferred
        # run per (lead, family). Blank family = legacy runs, not covered.
        # Also created by _run_migrations() for databases that predate it.
        Index("uq_followup_runs_active_family", "lead_id", "family", unique=True,
              sqlite_where=text("family <> '' AND status IN ('active','deferred')"),
              postgresql_where=text("family <> '' AND status IN ('active','deferred')")),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    sequence_id = Column(Text, nullable=False)
    current_step = Column(Integer, default=0)
    # active | paused | stopped | completed | failed
    status = Column(Text, default="active", nullable=False)
    paused_reason = Column(Text, default="")
    next_due_at = Column(Text, default="")      # ISO timestamp
    last_sent_at = Column(Text, default="")
    started_at = Column(Text, default="")
    started_by = Column(Text, default="")        # "trigger:<event>" | "manual:<username>"
    completed_at = Column(Text, default="")
    test_mode = Column(Boolean, default=False)   # admin-initiated test run
    # Sprint 2026-12-01 (M5). family copies the sequence's family at enroll
    # time so the unique index above can see it. classification 1/2/3,
    # cohort pilot/new/recovery-1..4, mode 'shadow' | 'live'.
    family = Column(Text, default="")
    anchor_at = Column(Text, default="")
    classification = Column(Integer, nullable=True)
    deferred_until = Column(Text, default="")
    deferral_reason = Column(Text, default="")
    cohort = Column(Text, default="")
    mode = Column(Text, default="live")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lead_id": self.lead_id,
            "sequence_id": self.sequence_id,
            "current_step": self.current_step or 0,
            "status": self.status or "active",
            "paused_reason": self.paused_reason or "",
            "next_due_at": self.next_due_at or "",
            "last_sent_at": self.last_sent_at or "",
            "started_at": self.started_at or "",
            "started_by": self.started_by or "",
            "completed_at": self.completed_at or "",
            "test_mode": bool(self.test_mode),
            "family": self.family or "",
            "anchor_at": self.anchor_at or "",
            "classification": self.classification,
            "deferred_until": self.deferred_until or "",
            "deferral_reason": self.deferral_reason or "",
            "cohort": self.cohort or "",
            "mode": self.mode or "live",
        }


class FollowUpEvent(Base):
    """Immutable audit log for every action the engine takes on a run.

    Used by the intervention UI to show "what's happened on this run" and
    by the learning module to compute reply rates / outcomes. Never
    updated after insert — when state changes, new events get appended."""
    __tablename__ = "followup_events"
    __table_args__ = (
        Index("idx_fu_event_run", "run_id"),
        Index("idx_fu_event_run_created", "run_id", "created_at"),
        # Idempotent sending (sprint 2026-12-01, M6). NULLs never collide, so
        # rows written before the column existed are untouched.
        Index("uq_followup_events_idempotency_key", "idempotency_key", unique=True),
    )

    id = Column(Text, primary_key=True)
    run_id = Column(Text, nullable=False)
    event_type = Column(Text, nullable=False)
    # JSON payload — shape depends on event_type. Conventions:
    #   step_sent: {"step_position": 0, "method": "imessage", "from_number": "+1…",
    #               "ghl_message_id": "…", "body": "…"}
    #   imessage_fallback: {"step_position": 0, "ghl_message_id": "…",
    #                       "failure_reason": "Number is Android"}
    #   paused: {"reason": "customer_replied" | "opt_out_detected" | "manual"}
    #   resumed: {"by": "admin:fragned"}
    #   stopped: {"by": "admin:fragned"}
    payload = Column(Text, default="{}")
    actor = Column(Text, default="ai")           # "ai" | "admin:<username>"
    created_at = Column(Text, default="", nullable=False)
    # Sprint 2026-12-01 (M6). idempotency_key = "<run_id>:<step_index>".
    # outcome: sent | skipped_missed | blocked_ineligible | blocked_unapproved
    # | failed | shadow.
    idempotency_key = Column(Text, nullable=True)
    outcome = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "run_id": self.run_id,
            "event_type": self.event_type,
            "payload": _j(self.payload) if self.payload else {},
            "actor": self.actor or "ai",
            "created_at": self.created_at,
            "idempotency_key": self.idempotency_key,
            "outcome": self.outcome or "",
        }


class SalesAuditLog(Base):
    """Append-only trail of sales stage / claim / hand-off changes (sprint
    2026-12-01, M9). from_value/to_value hold the before/after; never updated
    after insert."""
    __tablename__ = "sales_audit_log"
    __table_args__ = (
        Index("idx_sales_audit_log_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, default="")
    actor = Column(Text, default="")
    event = Column(Text, default="")
    from_value = Column(Text, default="")
    to_value = Column(Text, default="")
    reason = Column(Text, default="")
    at = Column(Text, default="")


class AIThought(Base):
    """A single observation/diagnosis from any Operator AI module.

    Generic by design — any background loop (follow-up engine, future
    procurement watcher, sales aged-quote scanner) can write thoughts via
    services.ai_thought_bus.publish. The front-end /agents page renders
    them as a unified Diagnosis Feed. Admin approves/dismisses each one;
    approving may trigger a proposed action (encoded in
    proposed_action_payload) but the bus is observer-only — it never
    auto-applies."""
    __tablename__ = "ai_thoughts"
    __table_args__ = (
        Index("idx_ai_thoughts_status_created", "status", "created_at"),
        Index("idx_ai_thoughts_source_ref", "source", "source_ref_id"),
    )

    id = Column(Text, primary_key=True)
    created_at = Column(Text, default="", nullable=False)
    # Module that produced this thought. Used for filtering + UI grouping.
    source = Column(Text, default="")               # "followup" | "followup_learning" | future modules
    source_ref_id = Column(Text, default="")        # lead_id | run_id | job_id (whatever the source refers to)
    # Severity drives the UI tint + sort order.
    severity = Column(Text, default="medium")        # "low" | "medium" | "high"
    category = Column(Text, default="")              # human-readable bucket: "Sales", "Field", "Procurement"…
    title = Column(Text, nullable=False)             # short headline ("23 aged quotes leaking ~$18k")
    summary = Column(Text, default="")               # paragraph of detail rendered under the title
    # Proposed action — what the AI thinks should happen. Text is what we
    # show in the card; payload is the structured form the approve handler
    # uses to actually execute (e.g. {"kind":"start_followup","sequence_id":"…"}).
    proposed_action_text = Column(Text, default="")
    proposed_action_payload = Column(Text, default="{}")
    confidence_pct = Column(Integer, default=70)     # 0-100, just shown to humans
    # Lifecycle:
    #   active     — visible in the feed, awaiting decision
    #   approved   — admin clicked Approve; action executed (or queued)
    #   dismissed  — admin clicked Dismiss
    #   snoozed    — temporarily hidden until snooze_until
    #   executed   — terminal state after approved action ran
    #   superseded — replaced by a newer, more accurate version of the same thought
    status = Column(Text, default="active", nullable=False)
    snooze_until = Column(Text, default="")
    decided_at = Column(Text, default="")
    decided_by = Column(Text, default="")            # username of the admin
    decision_note = Column(Text, default="")

    def to_dict(self) -> dict:
        try:
            payload = json.loads(self.proposed_action_payload or "{}")
        except Exception:
            payload = {}
        return {
            "id": self.id,
            "created_at": self.created_at or "",
            "source": self.source or "",
            "source_ref_id": self.source_ref_id or "",
            "severity": self.severity or "medium",
            "category": self.category or "",
            "title": self.title,
            "summary": self.summary or "",
            "proposed_action_text": self.proposed_action_text or "",
            "proposed_action_payload": payload,
            "confidence_pct": int(self.confidence_pct or 0),
            "status": self.status or "active",
            "snooze_until": self.snooze_until or "",
            "decided_at": self.decided_at or "",
            "decided_by": self.decided_by or "",
            "decision_note": self.decision_note or "",
        }


class TrainingPersonaBank(Base):
    """A persona derived from a real (anonymized) lead.

    Seeded by `services.training_persona_seeder` against a sample of
    real leads pulled from the DB. PII is scrubbed at generation time —
    only the fence shape, zip area, and any captured tone/notes flow
    into the persona. The source_lead_id is kept for forensics so we
    can re-roll a stale persona if a lead's data changes materially.
    """
    __tablename__ = "training_persona_bank"
    __table_args__ = (
        Index("idx_training_persona_bank_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    created_at = Column(Text, default="", nullable=False)
    source_lead_id = Column(Text, default="")              # the real lead this was derived from
    name = Column(Text, default="")                         # anonymized display name (e.g. "Customer A")
    headline = Column(Text, default="")
    age = Column(Integer, default=0)
    gender = Column(Text, default="")
    location = Column(Text, default="")                     # zip-level fuzz only
    fence_context = Column(Text, default="")
    backstory = Column(Text, default="")
    traits_json = Column(Text, default="[]")
    default_mood = Column(Text, default="friendly")
    available_moods_json = Column(Text, default='["friendly","busy","skeptical"]')
    voice_id = Column(Text, default="default")
    active = Column(Boolean, default=True, nullable=False)

    def to_persona_dict(self) -> dict:
        try:
            traits = json.loads(self.traits_json or "[]")
        except Exception:
            traits = []
        try:
            moods = json.loads(self.available_moods_json or "[]")
        except Exception:
            moods = ["friendly", "busy", "skeptical"]
        return {
            "id": self.id,
            "name": self.name or "",
            "headline": self.headline or "",
            "age": int(self.age or 0),
            "gender": self.gender or "",
            "location": self.location or "",
            "fence_context": self.fence_context or "",
            "backstory": self.backstory or "",
            "default_mood": self.default_mood or "friendly",
            "available_moods": moods,
            "traits": traits,
            "voice_id": self.voice_id or "default",
            "source": "real_lead",
        }


class TrainingCoachingNote(Base):
    """A coaching tidbit captured mid-call via the "corvette sandwich" trigger.

    Per user (2026-06-12): Alan (or any rep) can say "corvette" during a live
    training call, and the text between two consecutive "corvette" utterances
    is captured as a note. These notes get injected into future grill personas'
    backstories (so the customer knows what an A-rep should be doing) and into
    the post-call grading prompt (so reps get scored against accumulated rules).
    """
    __tablename__ = "training_coaching_notes"
    __table_args__ = (
        Index("idx_training_coaching_notes_created", "created_at"),
    )

    id = Column(Text, primary_key=True)
    created_at = Column(Text, default="", nullable=False)
    note_text = Column(Text, default="", nullable=False)
    captured_in_session_id = Column(Text, default="")     # which TrainingSession the note came from
    captured_by_user_id = Column(Text, default="")        # User.username who said the trigger
    captured_by_name = Column(Text, default="")           # display name (for UI)
    active = Column(Boolean, default=True, nullable=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "created_at": self.created_at or "",
            "note_text": self.note_text or "",
            "captured_in_session_id": self.captured_in_session_id or "",
            "captured_by_user_id": self.captured_by_user_id or "",
            "captured_by_name": self.captured_by_name or "",
            "active": bool(self.active),
        }


class TrainingSession(Base):
    """One voice sales-training practice call.

    Created when a rep clicks Start on the Training page; closed when
    they hit End (or the WS drops). transcript_json holds the full
    Anthropic-shape conversation; score_json holds the Phase 4 coaching
    rubric (empty in earlier phases). persona_snapshot_json freezes the
    persona at session start so later persona edits don't rewrite history.
    """
    __tablename__ = "training_sessions"
    __table_args__ = (
        Index("idx_training_sessions_rep_started", "rep_user_id", "started_at"),
    )

    id = Column(Text, primary_key=True)
    rep_user_id = Column(Text, default="", nullable=False)   # User.username (the rep who practiced)
    rep_display_name = Column(Text, default="")
    persona_id = Column(Text, default="", nullable=False)    # curated id or persona_bank id
    persona_source = Column(Text, default="curated")         # "curated" | "real_lead" (phase 3)
    persona_snapshot_json = Column(Text, default="{}")        # full persona dict at session start
    mood = Column(Text, default="")                          # phase 2 mood variant ("busy"/"friendly"/"skeptical")
    started_at = Column(Text, default="", nullable=False)
    ended_at = Column(Text, default="")
    duration_seconds = Column(Integer, default=0)
    transcript_json = Column(Text, default="[]")              # [{"role": "...", "content": "...", "ts": "..."}]
    score_json = Column(Text, default="{}")                   # phase 4 coaching rubric
    audio_seconds = Column(Integer, default=0)                # total TTS audio synthesized (for cost tracking)
    audio_segments_json = Column(Text, default="[]")          # phase 5: [{turn_index, role, url, content_type, ts}]
    is_baseline = Column(Boolean, default=False, nullable=False)  # set when Alan completes a grill call — used as gold standard

    def to_dict(self) -> dict:
        try:
            transcript = json.loads(self.transcript_json or "[]")
        except Exception:
            transcript = []
        try:
            score = json.loads(self.score_json or "{}")
        except Exception:
            score = {}
        try:
            persona = json.loads(self.persona_snapshot_json or "{}")
        except Exception:
            persona = {}
        try:
            segments = json.loads(self.audio_segments_json or "[]")
        except Exception:
            segments = []
        return {
            "id": self.id,
            "rep_user_id": self.rep_user_id or "",
            "rep_display_name": self.rep_display_name or "",
            "persona_id": self.persona_id or "",
            "persona_source": self.persona_source or "curated",
            "persona": persona,
            "mood": self.mood or "",
            "started_at": self.started_at or "",
            "ended_at": self.ended_at or "",
            "duration_seconds": int(self.duration_seconds or 0),
            "transcript": transcript,
            "score": score,
            "audio_seconds": int(self.audio_seconds or 0),
            "audio_segments": segments,
        }


# --- Engine / Session ---

_engine = None
_SessionLocal = None


class LeadObjection(Base):
    """One objection a customer raised, found by the objection scanner.

    Tagged per message or per transcript line, so one customer can carry
    several and they can change over time. `timing` is decided in code from
    the moment it was said against the first estimate send — never by the
    model. Removing a wrong tag sets removed_at; the row stays so a rescan
    won't put it back.
    """
    __tablename__ = "lead_objections"
    __table_args__ = (
        Index("idx_lead_objections_lead", "lead_id"),
        UniqueConstraint("lead_id", "source_id", "line", "category", name="uq_lead_objection"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    category = Column(Text, nullable=False)
    source = Column(Text, default="")          # text | call
    source_id = Column(Text, default="")       # message id or call recording id
    line = Column(Integer, nullable=True)      # transcript segment index for a call
    quote = Column(Text, default="")
    said_at = Column(Text, default="")         # UTC ISO
    timing = Column(Text, default="")          # before_estimate | after_estimate
    mid_call_send = Column(Boolean, default=False)
    confidence = Column(Text, default="high")
    created_at = Column(Text, default="")
    removed_at = Column(Text, nullable=True)
    removed_by = Column(Text, default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id, "lead_id": self.lead_id, "category": self.category,
            "source": self.source or "", "source_id": self.source_id or "",
            "line": self.line, "quote": self.quote or "", "said_at": self.said_at or "",
            "timing": self.timing or "", "mid_call_send": bool(self.mid_call_send),
            "confidence": self.confidence or "high", "created_at": self.created_at or "",
        }


class ObjectionScan(Base):
    """A text or call the objection scanner has already read, so it is read
    once. Keyed on the source so a re-poll never pays twice."""
    __tablename__ = "objection_scans"

    source_key = Column(Text, primary_key=True)   # "text:<id>" | "call:<id>"
    lead_id = Column(Text, nullable=False, index=True)
    scanned_at = Column(Text, default="")
    found = Column(Integer, default=0)
    # "live" — the scanner reading new texts and calls (counts toward its
    # daily cap) | "backfill" — the one-off pass over old history | "skip" —
    # nothing to read (empty text, voicemail, no transcript), marked so the
    # lead stops coming back as due.
    kind = Column(Text, default="live")


class ProposalOption(Base):
    """One priced choice inside an interactive proposal (Alan, 2026-10-13:
    "one proposal, two options"). Saved from the lead's estimate and scope
    drawing as they stand, then frozen: the prices, sides, feet and the
    drawing are copied here, so changing the estimate for option 2 never
    touches option 1. Draft options (proposal_id NULL) attach to the next
    interactive proposal sent for the lead."""
    __tablename__ = "proposal_options"
    __table_args__ = (
        Index("idx_proposal_options_lead", "lead_id"),
        Index("idx_proposal_options_proposal", "proposal_id"),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    proposal_id = Column(Text, nullable=True)
    position = Column(Integer, default=0)
    label = Column(Text, default="")        # "Your side only"
    note = Column(Text, default="")         # one plain line under the label
    tiers = Column(Text, default="{}")      # {"essential": 836.28, ...}
    feet = Column(Integer, default=0)
    sides = Column(Text, default="[]")
    scope_image = deferred(Column(LargeBinary, nullable=True))
    scope_mime = Column(Text, default="")
    has_scope = Column(Boolean, default=False)
    estimate_id = Column(Text, default="")
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


class PayLink(Base):
    """A payment link texted to a customer: one token, one amount, one kind.
    Opening it makes a fresh Stripe Checkout session (sessions expire; the
    link doesn't). The webhook is the only thing that marks it paid. The
    token doubles as the key for the after-payment screens and holds their
    answers. (Alan's post-payment spec, 2026-10-10.)"""
    __tablename__ = "pay_links"
    __table_args__ = (Index("idx_pay_links_lead", "lead_id"),)

    token = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)                 # deposit | full | balance | extra | done
    amount_cents = Column(Integer, nullable=False, default=0)
    description = Column(Text, default="")
    status = Column(Text, default="open", nullable=False)  # open | paid | void
    stripe_session_id = Column(Text, nullable=True)
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")
    sent_at = Column(Text, nullable=True)
    paid_at = Column(Text, nullable=True)
    answers = Column(Text, default="{}")                # the after screens, saved per tap
    answered_at = Column(Text, nullable=True)
    # The sale a deposit books (Alan, 2026-10-11): the package and the job
    # total. Paid deposit = a won job at this price; the final payment then
    # records what was really collected.
    job_tier = Column(Text, nullable=True)
    job_total_cents = Column(Integer, nullable=True)
    # An itemized invoice (Alan, 2026-10-13): [{name, description, amount_cents}]
    # plus what was already paid, so the customer sees each line and the credit.
    items = Column(Text, nullable=True)
    credit_cents = Column(Integer, nullable=True)
    # 1 = Klarna switched off for this link (Alan, 2026-10-13: Klarna costs
    # him ~3% on a final invoice nobody asked to finance). NULL = allowed.
    no_financing = Column(Integer, nullable=True)
    # The last time the customer tapped Pay and went to Stripe, and when the
    # office was last told a tapped-but-not-paid link is stuck (Jeff,
    # 2026-10-16: Stripe's page stayed blank on his phone).
    checkout_started_at = Column(Text, nullable=True)
    stuck_alerted_at = Column(Text, nullable=True)
    # When the customer opened the pay page (bots and staff previews skipped).
    first_viewed_at = Column(Text, nullable=True)
    last_viewed_at = Column(Text, nullable=True)
    view_count = Column(Integer, nullable=True)
    # The proposal option the customer picked, when it had more than one.
    option_id = Column(Text, nullable=True)
    # The after-payment screens: when they were opened (staff previews and
    # link-preview bots skipped) and the furthest screen reached, as
    # {"step": 3, "of": 6, "screen": "Google review"} (Alan, 2026-10-14).
    after_first_viewed_at = Column(Text, nullable=True)
    after_last_viewed_at = Column(Text, nullable=True)
    after_view_count = Column(Integer, nullable=True)
    after_furthest = Column(Text, nullable=True)
    # "finance" = made by the proposal's Apply for Klarna button: the pay page
    # walks them through Klarna and Stripe opens on Klarna (Alan, 2026-10-14).
    door = Column(Text, nullable=True)
    # 0 = the thank-you screens don't ask for a Google review (already left
    # one, a repeat customer...). NULL = ask, the default (Alan, 2026-10-15).
    ask_review = Column(Integer, nullable=True)
    # When the invoice is due, YYYY-MM-DD. NULL = due upon receipt, the
    # default (Alan, 2026-10-15: "keep it simple").
    due_date = Column(Text, nullable=True)
    # Friendly reminders texted for this unpaid bill (Alan, 2026-10-30).
    reminder_count = Column(Integer, nullable=True)
    reminded_at = Column(Text, nullable=True)
    # A bank payment that started and hasn't cleared yet, and its Checkout
    # session. The bill stays open but can't be paid a second time (2026-12-13: paid by bank, was told nothing came through, paid by card).
    bank_pending_at = Column(Text, nullable=True)
    bank_pending_session = Column(Text, nullable=True)


class Booking(Base):
    """Our own booking invite, in place of the Google Calendar one (Alan,
    2026-10-14). One per lead: sending again updates it and keeps the link.
    The page reads "held" until a deposit (or full) payment on the lead is
    paid, then "confirmed"; that is worked out when it's opened, so nothing
    has to remember to flip it."""
    __tablename__ = "bookings"
    __table_args__ = (Index("idx_bookings_lead", "lead_id"),)

    token = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    date = Column(Text, nullable=False)                 # YYYY-MM-DD, the day we're aiming for
    tier = Column(Text, nullable=False)
    color = Column(Text, default="")
    notes = Column(Text, default="")
    total_cents = Column(Integer, nullable=False, default=0)
    status = Column(Text, default="held", nullable=False)  # held | cancelled
    created_at = Column(Text, default="")
    sent_at = Column(Text, nullable=True)
    sent_by = Column(Text, default="")
    sent_count = Column(Integer, nullable=True)
    first_viewed_at = Column(Text, nullable=True)
    last_viewed_at = Column(Text, nullable=True)
    view_count = Column(Integer, nullable=True)
    # The job on Alan's own Google Calendar, for operations. The customer is
    # never a guest on it (Alan, 2026-10-14: "just on my end").
    google_event_id = Column(Text, nullable=True)
    # 1 = the invite also offers Klarna for the whole job beside the $250
    # (Alan, 2026-10-15). NULL = deposit only.
    klarna = Column(Integer, nullable=True)
    # A discount on the package (Alan, 2026-10-15). price_cents is the
    # package before it; total_cents is what they pay, after it. NULL/0 on
    # older bookings = no discount.
    price_cents = Column(Integer, nullable=True)
    discount_cents = Column(Integer, nullable=True)
    discount_label = Column(Text, default="")
    # Repairs agreed on the phone, one line each: [{name, qty, unit_price}]
    # (Alan, 2026-10-15). Added on top of the package after any discount.
    repairs_json = Column(Text, nullable=True)
    repairs_cents = Column(Integer, nullable=True)
    # A discount on the repairs alone (Alan, 2026-10-15).
    repairs_discount_cents = Column(Integer, nullable=True)
    repairs_discount_label = Column(Text, default="")
    # Other services booked with the fence, [{name, price}] (Alan, 2026-10-16).
    services_json = Column(Text, nullable=True)
    services_cents = Column(Integer, nullable=True)
    # Two packages still open, picked on the day (Alan, 2026-11-02: "choosing
    # between essential and signature… signature and legacy"). tier is the
    # higher one, tier_or the other; total_or_cents is the job at tier_or.
    tier_or = Column(Text, default="")
    total_or_cents = Column(Integer, nullable=True)
    # The day we last wrote to Google Calendar (2026-12-02). A Google event on
    # another day was moved there by hand, so the booking follows it; one
    # still on this day means our own change hasn't reached Google yet.
    google_synced_date = Column(Text, nullable=True)


class ReferralCode(Base):
    """A customer's own referral code, as in estimate.sterlingfencetx.com/r/VAL27
    (Alan, 2026-10-15: the old link went to a page that didn't exist). One
    per lead, made the first time their thank-you screens open."""
    __tablename__ = "referral_codes"
    __table_args__ = (Index("idx_referral_codes_lead", "lead_id"),)

    code = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    created_at = Column(Text, default="")


class ReferralClaim(Base):
    """A friend who came in through someone's referral link: who sent them,
    and the lead it made. $100 off for the friend; the referrer's $100 is
    owed once the friend's job is done."""
    __tablename__ = "referral_claims"
    __table_args__ = (Index("idx_referral_claims_referrer", "referrer_lead_id"),)

    id = Column(Text, primary_key=True)
    code = Column(Text, nullable=False)
    referrer_lead_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=True)
    name = Column(Text, default="")
    phone = Column(Text, default="")
    address = Column(Text, default="")
    created_at = Column(Text, default="")


class GoogleReview(Base):
    """One Google review of Sterling, as pulled from the listing. The
    proposal shows the five-star ones; `hidden` lets the office pull one
    off the page without deleting what Google said."""
    __tablename__ = "google_reviews"

    id = Column(Text, primary_key=True)                 # Google's review id
    author = Column(Text, default="")
    author_photo = Column(Text, default="")
    rating = Column(Integer, default=0)
    text = Column(Text, default="")
    relative = Column(Text, default="")                 # "2 months ago", as Google says it
    reviewed_at = Column(Text, default="")              # ISO, when Google gives it
    link = Column(Text, default="")
    photos = Column(Text, default="[]")                 # JSON list of the photos they attached
    hidden = Column(Boolean, default=False, nullable=False)
    fetched_at = Column(Text, default="")


class CustomerPayment(Base):
    """Money a customer paid us through Stripe. Not `payments`: that table
    is crew payroll. One row per Stripe Checkout session, written by the
    webhook (or by the after page when the webhook is late), never twice."""
    __tablename__ = "customer_payments"
    __table_args__ = (Index("idx_customer_payments_lead", "lead_id"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    pay_link_token = Column(Text, nullable=True)
    kind = Column(Text, nullable=False)
    amount_cents = Column(Integer, nullable=False)
    currency = Column(Text, default="usd")
    method = Column(Text, default="")                   # card | klarna | affirm | ...
    stripe_session_id = Column(Text, unique=True, nullable=True)
    stripe_payment_intent_id = Column(Text, nullable=True)
    stripe_event_id = Column(Text, nullable=True)
    receipt_url = Column(Text, default="")
    created_at = Column(Text, default="")
    # Phase 2A (2026-12-02): refunds/disputes recorded from Stripe events.
    # '' = paid, as every row before this was.
    status = Column(Text, default="")
    refunded_cents = Column(Integer, default=0)
    refunded_at = Column(Text, default="")
    stripe_charge_id = Column(Text, default="")


class BankItem(Base):
    """One bank login connected through Plaid, read-only ("Where the money
    went", Alan, 2026-10-17). The access token is Fernet-encrypted with the
    same helper the QuickBooks tokens use; `cursor` is where the last
    /transactions/sync stopped."""
    __tablename__ = "bank_items"

    id = Column(Text, primary_key=True)
    item_id = Column(Text, unique=True, nullable=False)   # Plaid's item_id
    institution_name = Column(Text, default="")
    access_token_enc = Column(Text, nullable=False)
    cursor = Column(Text, default="")
    created_at = Column(Text, default="")
    last_synced_at = Column(Text, default="")
    error = Column(Text, default="")                      # last sync error, in plain words; empty = fine


class BankAccount(Base):
    """A checking, savings or card account under a connected bank, with the
    balance as of the last sync."""
    __tablename__ = "bank_accounts"
    __table_args__ = (Index("idx_bank_accounts_item", "item_id"),)

    account_id = Column(Text, primary_key=True)           # Plaid's account_id
    item_id = Column(Text, nullable=False)                # Plaid's item_id
    name = Column(Text, default="")
    mask = Column(Text, default="")                       # last 4
    type = Column(Text, default="")                       # depository | credit | loan ...
    subtype = Column(Text, default="")
    current_balance = Column(Float, nullable=True)
    available_balance = Column(Float, nullable=True)
    updated_at = Column(Text, default="")


class BankTransaction(Base):
    """One bank or card line from Plaid. `amount` keeps Plaid's sign:
    positive = money out, negative = money in. `category` is ours (the list
    in services/bank.py), set by a rule, by Claude, or by hand."""
    __tablename__ = "bank_transactions"
    __table_args__ = (
        Index("idx_bank_tx_date", "date"),
        Index("idx_bank_tx_account", "account_id"),
    )

    transaction_id = Column(Text, primary_key=True)       # Plaid's, unique
    account_id = Column(Text, nullable=False)
    date = Column(Text, default="")                       # YYYY-MM-DD, posted
    authorized_date = Column(Text, default="")
    name = Column(Text, default="")
    merchant_name = Column(Text, default="")
    amount = Column(Float, nullable=False, default=0)
    pending = Column(Boolean, default=False, nullable=False)
    plaid_category = Column(Text, default="")             # personal_finance_category "PRIMARY/DETAILED"
    category = Column(Text, nullable=True)                # ours; NULL = not sorted yet
    category_source = Column(Text, default="")            # rule | claude | manual
    confidence = Column(Float, nullable=True)
    reviewed = Column(Boolean, default=False, nullable=False)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class BankRule(Base):
    """"Always put this one under that": a lowercased piece of the merchant
    or description, matched as a substring, and the category it means.
    Made when a fix is saved with "remember"."""
    __tablename__ = "bank_rules"

    id = Column(Text, primary_key=True)
    match = Column(Text, unique=True, nullable=False)
    category = Column(Text, nullable=False)
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


class FixJob(Base):
    """A small job to go back for (Alan, 2026-10-27): pick up the leftover
    wood at a customer's house, screw the decorative pieces back on, a gallon
    more of stain on the inside. Lives on the Project Manager calendar's
    "Jobs to fix" list until it's put on a day, then shows on that day as a
    placeholder next to the real jobs. Not a crew day on a Company Cam job:
    nothing here touches crew_json, pay or progress."""
    __tablename__ = "fix_jobs"
    __table_args__ = (Index("idx_fix_jobs_date", "date"), Index("idx_fix_jobs_lead", "lead_id"))

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, default="")        # the customer, when it's one of ours
    name = Column(Text, default="")           # who / where, as typed or the customer's name
    description = Column(Text, default="")    # what to do there
    date = Column(Text, default="")           # "YYYY-MM-DD", or "" while it waits on the list
    username = Column(Text, default="")       # who's going, or ""
    done_at = Column(Text, default="")
    done_by = Column(Text, default="")
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


# ── Phase 2A/2B sales + money foundation (2026-12-02) ─────────────────────
# New tables only (create_all makes them); the columns this phase adds to
# existing tables are in _PHASE2_COLUMNS below. Nothing here is read by any
# live screen yet. services/sale_lifecycle.py is the only writer of the sale
# tables; services/sales_outbox.py the only writer of sales_outbox.

class Sale(Base):
    """One won sale per genuine project/opportunity (never per contact: a
    repeat customer's second job is a second row). The original booked value
    and original close date never change after insert; later approved work is
    a SaleAdjustment, money is SalePayment, bills are SaleInvoice."""
    __tablename__ = "sales"
    __table_args__ = (Index("idx_sales_lead", "lead_id"),)

    id = Column(Text, primary_key=True)
    sale_key = Column(Text, unique=True, nullable=False)   # "sale:<lead_id>:<project_seq>"
    lead_id = Column(Text, nullable=False)
    project_seq = Column(Integer, default=1)
    estimate_id = Column(Text, default="")
    status = Column(Text, default="won")                  # won | cancelled
    won_method = Column(Text, default="")                 # deposit | full | override | final_payment
    won_at = Column(Text, default="")                     # original closing date (immutable)
    won_recorded_by = Column(Text, default="")            # who/what recorded it (payment:stripe, username)
    closed_by = Column(Text, default="")                  # closing credit (username); '' = unknown, never guessed
    closed_by_source = Column(Text, default="")
    original_value_cents = Column(Integer, default=0)     # booked value on the close date (immutable)
    value_source = Column(Text, default="")               # pay_link_job_total | full_payment | estimate_closed_price | override | unknown
    current_value_cents = Column(Integer, default=0)      # original + approved change orders
    override_by = Column(Text, default="")
    override_reason = Column(Text, default="")
    override_at = Column(Text, default="")
    override_payment_info = Column(Text, default="")
    first_verified_payment_at = Column(Text, default="")
    deposit_verified_at = Column(Text, default="")
    meta_status = Column(Text, default="")                # '' | awaiting_payment | eligible | queued
    meta_event_key = Column(Text, default="")
    ops_handoff_at = Column(Text, default="")
    cancelled_at = Column(Text, default="")
    cancelled_by = Column(Text, default="")
    cancel_reason = Column(Text, default="")
    # Phase 2D (2026-12-02): derived money kept apart from the booked value
    # (original_value_cents). Recomputed by sale_lifecycle._refresh, never
    # typed in: final_invoiced = what the job was billed once a final
    # invoice exists (deposit credits not counted twice); collected = verified
    # payments minus refunds.
    final_invoiced_value_cents = Column(Integer, default=0)
    collected_revenue_cents = Column(Integer, default=0)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class SalePayment(Base):
    """One row per real-world payment (durable identity in payment_key:
    stripe_session:<id>, qb_deposit_invoice:<id>, qb_invoice:<id>,
    offline:<uuid>...). Allocated to a sale, or sale_id NULL + a review item
    when it can't be matched. Never deduplicated on amount."""
    __tablename__ = "sale_payments"
    __table_args__ = (Index("idx_sale_payments_sale", "sale_id"), Index("idx_sale_payments_lead", "lead_id"))

    id = Column(Text, primary_key=True)
    payment_key = Column(Text, unique=True, nullable=False)
    sale_id = Column(Text, nullable=True)
    lead_id = Column(Text, default="")
    source = Column(Text, default="")                     # stripe | quickbooks | offline
    kind = Column(Text, default="")                       # deposit | full | balance | extra
    method = Column(Text, default="")
    # verified | pending | failed | unverified | review | refunded |
    # partially_refunded | disputed | dispute_lost
    status = Column(Text, default="verified")
    amount_cents = Column(Integer, default=0)             # service money, tips excluded
    refunded_cents = Column(Integer, default=0)
    tax_cents = Column(Integer, nullable=True)            # NULL = not known from the source
    fee_cents = Column(Integer, nullable=True)            # processor fee, NULL = not known
    settled_at = Column(Text, default="")
    recorded_by = Column(Text, default="")
    verified_by = Column(Text, default="")
    customer_payment_id = Column(Text, default="")        # the Stripe/offline ledger row, when there is one
    stripe_session_id = Column(Text, default="")
    stripe_payment_intent_id = Column(Text, default="")
    stripe_charge_id = Column(Text, default="")
    qb_invoice_id = Column(Text, default="")
    qb_payment_id = Column(Text, default="")
    detail = Column(Text, default="{}")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class SalePaymentAlias(Base):
    """Explicit cross-system identity: another key that names the SAME
    underlying payment (a Stripe payment intent, the QuickBooks payment that
    mirrors a Stripe charge...). Only written from durable ids or by a person
    resolving a review item, never inferred from equal amounts."""
    __tablename__ = "sale_payment_aliases"

    alias_key = Column(Text, primary_key=True)
    payment_id = Column(Text, nullable=False)
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


class SaleAdjustment(Base):
    """Approved change to a sale after the close: change_order (extra repairs
    sold), invoice_reconciliation (final invoice differs), discount, credit,
    cancellation. Signed cents. The sale's original value is never edited."""
    __tablename__ = "sale_adjustments"
    __table_args__ = (Index("idx_sale_adjustments_sale", "sale_id"),)

    id = Column(Text, primary_key=True)
    adj_key = Column(Text, unique=True, nullable=False)
    sale_id = Column(Text, nullable=False)
    kind = Column(Text, nullable=False)
    amount_cents = Column(Integer, default=0)
    reason = Column(Text, default="")
    actor = Column(Text, default="")
    effective_at = Column(Text, default="")
    created_at = Column(Text, default="")


class SaleInvoice(Base):
    """A bill tied to a sale (deposit, final, additional work). amount_cents
    is the bill's gross total; deposit_credit_cents is a deposit already paid
    and shown as a credit on it, so it is never counted as a second payment."""
    __tablename__ = "sale_invoices"
    __table_args__ = (Index("idx_sale_invoices_sale", "sale_id"),)

    id = Column(Text, primary_key=True)
    invoice_key = Column(Text, unique=True, nullable=False)  # qb:<id> | paylink:<token>
    sale_id = Column(Text, nullable=True)
    lead_id = Column(Text, default="")
    source = Column(Text, default="")
    kind = Column(Text, default="final")                     # deposit | final | additional
    amount_cents = Column(Integer, default=0)
    tax_cents = Column(Integer, nullable=True)
    deposit_credit_cents = Column(Integer, default=0)
    issued_at = Column(Text, default="")
    status = Column(Text, default="open")                    # open | partial | paid | void
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class PaymentReviewItem(Base):
    """Money facts a person must look at: unmatched or ambiguous payments,
    refunds, disputes, failed payments, overrides still waiting for money,
    GHL stage conflicts. One open row per dedupe_key."""
    __tablename__ = "payment_review_items"
    __table_args__ = (Index("idx_payment_review_status", "status"),)

    id = Column(Text, primary_key=True)
    dedupe_key = Column(Text, unique=True, nullable=False)
    kind = Column(Text, nullable=False)
    lead_id = Column(Text, default="")
    sale_id = Column(Text, default="")
    payment_key = Column(Text, default="")
    detail = Column(Text, default="{}")
    status = Column(Text, default="open")                    # open | resolved
    resolution = Column(Text, default="")
    resolved_by = Column(Text, default="")
    resolved_at = Column(Text, default="")
    created_at = Column(Text, default="")


class SalesOutbox(Base):
    """Durable queue for external side effects of the sales lifecycle (GHL
    opportunity stage/status/value, Meta purchase). The local fact is
    committed first; a failed or replayed send never loses or duplicates
    it. Nothing is sent unless its sales_flags switch is on."""
    __tablename__ = "sales_outbox"
    __table_args__ = (Index("idx_sales_outbox_status", "status", "next_attempt_at"),)

    id = Column(Text, primary_key=True)
    idempotency_key = Column(Text, unique=True, nullable=False)
    kind = Column(Text, nullable=False)                      # ghl_opportunity_sync | meta_purchase
    lead_id = Column(Text, default="")
    sale_id = Column(Text, default="")
    payload = Column(Text, default="{}")
    sent_payload = Column(Text, default="")
    status = Column(Text, default="pending")                 # pending | sent | failed | dead
    attempts = Column(Integer, default=0)
    last_error = Column(Text, default="")
    next_attempt_at = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")
    sent_at = Column(Text, default="")


class ContactRestriction(Base):
    """An explicit customer communication restriction ("don't contact me until
    Monday", "texts only"). Send-level: blocked touches are recorded and
    skipped, the campaign calendar never moves (brief v2 §9). An ordinary
    callback is NOT a restriction."""
    __tablename__ = "contact_restrictions"
    __table_args__ = (Index("idx_contact_restrictions_lead", "lead_id"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    kind = Column(Text, default="no_contact_until")          # no_contact_until | channel_only | needs_review
    channels = Column(Text, default="all")                   # all | sms | email | call (comma list)
    starts_at = Column(Text, default="")
    until = Column(Text, default="")
    reason = Column(Text, default="")
    source = Column(Text, default="")
    status = Column(Text, default="active")                  # active | cancelled | needs_review
    reconnect_task_id = Column(Text, default="")             # the agreed human reconnect (first touch after)
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


class SalesPromotion(Base):
    """Promotion Manager (handoff 2026-12-05 §7): the one place an offer the
    follow-ups may speak lives. Each row is an immutable version; a change
    is a new version. Wording comes only from clauses_json (the exact
    owner-approved sentence per place it is spoken). A follow-up resolves
    the offer right before it goes out and snapshots what it said."""
    __tablename__ = "sales_promotions"
    __table_args__ = (Index("idx_sales_promotions_promo", "promo_id"),)

    id = Column(Text, primary_key=True)                      # this version
    promo_id = Column(Text, nullable=False)                  # stable across versions
    version = Column(Integer, default=1)
    name = Column(Text, default="")
    benefit = Column(Text, default="")
    conditions = Column(Text, default="")                    # booking conditions, plain words
    scope = Column(Text, default="")                         # products / packages covered
    eligible_json = Column(Text, default="[]")               # lead/project types; [] = all
    starts_at = Column(Text, default="")                     # ISO, Houston midnight as UTC
    ends_at = Column(Text, default="")                       # ISO, exclusive
    clauses_json = Column(Text, default="{}")                # {clause_key: exact approved sentence}
    status = Column(Text, default="draft")                   # draft | scheduled | active | expired | retired
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    history_json = Column(Text, default="[]")                # [{at, by, what}]
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")


# ── Sales desk (2026-12-26): the VA work queue ──────────────────────────
# New tables only; every one is written only behind a sales_flags switch that
# ships off. See services/sales_desk.py and docs/sales-command-center.md.

class SalesTaskEvent(Base):
    """Append-only history of one call-back task: created, attempted,
    rescheduled, reassigned, completed, cancelled, missed_alert. The task row
    holds where it stands now; this holds how it got there."""
    __tablename__ = "sales_task_events"
    __table_args__ = (Index("idx_sales_task_events_task", "task_id"),
                      Index("idx_sales_task_events_lead", "lead_id", "at"))

    id = Column(Text, primary_key=True)
    task_id = Column(Text, nullable=False)
    lead_id = Column(Text, default="")
    event = Column(Text, nullable=False)
    actor = Column(Text, default="")                     # users.username | system
    at = Column(Text, default="")                        # ISO UTC
    detail_json = Column(Text, default="{}")
    idempotency_key = Column(Text, unique=True, nullable=True)


class SalesWorkClaim(Base):
    """Who is working a customer right now. One row per customer, so two
    people can never hold the same one; a lease, so a closed laptop gives
    the customer back on its own."""
    __tablename__ = "sales_work_claims"

    lead_id = Column(Text, primary_key=True)
    username = Column(Text, default="")
    claimed_at = Column(Text, default="")
    expires_at = Column(Text, default="")


class SalesCallOutcome(Base):
    """How one sales call ended, and what happens next. One per call; the
    client_key makes a double tap or a retry the same row."""
    __tablename__ = "sales_call_outcomes"
    __table_args__ = (Index("idx_sales_call_outcomes_lead", "lead_id", "at"),
                      Index("idx_sales_call_outcomes_at", "at"))

    id = Column(Text, primary_key=True)
    client_key = Column(Text, unique=True, nullable=True)
    lead_id = Column(Text, nullable=False)
    outcome = Column(Text, nullable=False)
    objection = Column(Text, default="")                 # price | spouse | color | timing | other
    note = Column(Text, default="")
    next_action = Column(Text, default="")
    next_due_at = Column(Text, default="")               # ISO UTC; "" = nothing to wait for
    detail_json = Column(Text, default="{}")
    disposition_id = Column(Text, default="")            # the call_dispositions row it also wrote
    actor = Column(Text, default="")
    at = Column(Text, default="")


class EstimatePresentation(Base):
    """An estimate walked through with the customer live, or a try at it.
    status 'presented' is somebody saying "I went over it with them"; it is
    never set from a call's length or from the estimate being sent."""
    __tablename__ = "estimate_presentations"
    __table_args__ = (Index("idx_estimate_presentations_lead", "lead_id", "at"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    estimate_id = Column(Text, default="")
    quote_version = Column(Text, default="")             # the sent_at of the quote presented
    status = Column(Text, default="attempted")           # attempted | presented
    steps_json = Column(Text, default="{}")              # {step: "done" | reason it wasn't}
    actor = Column(Text, default="")
    at = Column(Text, default="")
    outcome_id = Column(Text, default="")


class SalesReplyHold(Base):
    """The customer wrote back: automatic messages wait until a person says
    what happens next. One open hold per customer."""
    __tablename__ = "sales_reply_holds"
    __table_args__ = (
        Index("uq_sales_reply_holds_open", "lead_id", unique=True,
              sqlite_where=text("status <> 'resolved'"), postgresql_where=text("status <> 'resolved'")),
    )

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    status = Column(Text, default="open")                # open | waiting_on_us | resolved
    channel = Column(Text, default="")                   # sms | email
    message_ref = Column(Text, default="")
    opened_at = Column(Text, default="")
    last_message_at = Column(Text, default="")
    owner = Column(Text, default="")
    resolution = Column(Text, default="")
    note = Column(Text, default="")
    resolved_by = Column(Text, default="")
    resolved_at = Column(Text, default="")


# ── Follow-up rep calls and bringing back old quotes (2026-12-28) ───────
# See services/va_calls.py, services/reactivation.py. New tables only.

class VaCall(Base):
    """One call for the follow-up rep, tied to one follow-up that really went
    out. id = "<run_id>:<slot>", so the same follow-up can never make two."""
    __tablename__ = "va_calls"
    __table_args__ = (Index("idx_va_calls_status", "status"), Index("idx_va_calls_lead", "lead_id"))

    id = Column(Text, primary_key=True)
    run_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    slot = Column(Integer, nullable=False)               # follow-up number, 1 to 27
    mandatory = Column(Boolean, default=False)
    event_id = Column(Text, default="")                  # the followup_events row that made it
    task_id = Column(Text, default="")                   # the engine's own call task (#2, #12)
    touched_at = Column(Text, default="")                # when the follow-up went out
    late_at = Column(Text, default="")
    expires_at = Column(Text, default="")
    status = Column(Text, default="open")                # open | checking | review | done | missed | expired | superseded | canceled
    outcome = Column(Text, default="")                   # answered | voicemail | no_answer | why it closed
    dialed_at = Column(Text, default="")                 # the Call button; not proof of a call
    dialed_by = Column(Text, default="")
    dial_id = Column(Text, default="")                   # the phone system's call id: the proof
    called_at = Column(Text, default="")
    called_by = Column(Text, default="")
    ai_state = Column(Text, default="")                  # "" | waiting | read | none (never came)
    transfer = Column(Text, default="")                  # rep_said_yes | asked_callback
    created_at = Column(Text, default="")
    closed_at = Column(Text, default="")


class CallAttempt(Base):
    """What GoHighLevel says about one phone call (answered, no answer, how
    long, who dialed). Until this, only recorded calls kept any of it."""
    __tablename__ = "call_attempts"
    __table_args__ = (Index("idx_call_attempts_lead", "lead_id", "at"),)

    id = Column(Text, primary_key=True)                  # GHL message id = call_recordings.ghl_call_id
    lead_id = Column(Text, nullable=False)
    at = Column(Text, default="")
    direction = Column(Text, default="")
    status = Column(Text, default="")                    # as GHL sent it, lower case
    seconds = Column(Integer, default=0)
    ghl_user_id = Column(Text, default="")
    updated_at = Column(Text, default="")


class ReactivationBatch(Base):
    """A list of old quotes an admin looked at, and (only then) approved."""
    __tablename__ = "reactivation_batches"

    id = Column(Text, primary_key=True)
    status = Column(Text, default="preview")             # preview | approving | done
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    leads_json = Column(Text, default="[]")              # [{lead_id, starts_at}]
    counts_json = Column(Text, default="{}")
    result_json = Column(Text, default="{}")


class VideoLink(Base):
    """Follow-up #6 (2026-12-05): one anonymous code per customer per send of
    the process video. The text carries /difference?v=<code>; the code is
    not a name, phone or address. Nothing creates these until the engine is
    wired and switched on."""
    __tablename__ = "video_links"
    __table_args__ = (Index("idx_video_links_lead", "lead_id"),)

    code = Column(Text, primary_key=True)
    lead_id = Column(Text, default="")
    run_id = Column(Text, default="")
    slot = Column(Integer, default=6)
    asset_version = Column(Text, default="")
    created_at = Column(Text, default="")


class VideoEvent(Base):
    """What happened on the video page for one code: open (page loaded, not
    proof of watching), play, p25/p50/p75/p100. One row per code+event;
    link-preview robots and team devices are never counted as the customer."""
    __tablename__ = "video_events"
    __table_args__ = (Index("idx_video_events_code", "code"),)

    id = Column(Text, primary_key=True)
    code = Column(Text, nullable=False)
    lead_id = Column(Text, default="")
    event = Column(Text, nullable=False)
    asset_version = Column(Text, default="")
    team = Column(Text, default="")                          # a team member opened it (not counted)
    at = Column(Text, default="")


# ── Phase 2D (2026-12-02): estimate history + project examples ─────────────
# Both tables are written only behind sales_flags switches that ship off
# (estimate_versions_on / estimate_corrections_on; project examples are only
# ever added by staff by hand). No production data is imported.

class EstimateVersion(Base):
    """A frozen snapshot of an estimate every time it is saved, recalculated,
    edited or (re)sent: the inputs, sides, square feet, the three package
    prices, who and why. Append-only; the live estimate row is never read
    back from here (services/estimate_quality.py)."""
    __tablename__ = "estimate_versions"
    __table_args__ = (
        Index("idx_estimate_versions_estimate", "estimate_id"),
        Index("idx_estimate_versions_lead", "lead_id"),
    )

    id = Column(Text, primary_key=True)
    estimate_id = Column(Text, nullable=False)
    lead_id = Column(Text, nullable=False)
    version_no = Column(Integer, default=1)                  # 1, 2, 3... per estimate
    reason = Column(Text, default="")                        # saved | breakdown_edited | sent | correction | manual
    actor = Column(Text, default="")
    status_at_snapshot = Column(Text, default="")            # the estimate's status when snapped
    inputs_json = Column(Text, default="{}")
    sides_json = Column(Text, default="[]")
    sqft = Column(Float, default=0.0)
    tiers_json = Column(Text, default="{}")                  # {essential, signature, legacy}
    estimate_low = Column(Float, default=0.0)
    estimate_high = Column(Float, default=0.0)
    address = Column(Text, default="")
    note = Column(Text, default="")
    created_at = Column(Text, default="")


class ProjectExample(Base):
    """Content piggy bank: one finished job described in PUBLIC-SAFE terms
    only (area, never street; a price band, never the price). Nothing is
    ever shown to a customer or a template unless approved_for_public.
    Each *_source column says whether its fact was 'recorded' (from the job
    record) or is 'unknown'; nothing is guessed."""
    __tablename__ = "project_examples"
    __table_args__ = (Index("idx_project_examples_public", "approved_for_public"),)

    id = Column(Text, primary_key=True)
    job_id = Column(Text, default="")                        # scheduled_jobs.id / company_cam_jobs.id link (internal)
    lead_id = Column(Text, default="")                       # internal link only, never returned publicly
    neighbourhood = Column(Text, default="")
    city = Column(Text, default="")
    zip_code = Column(Text, default="")
    wood_type = Column(Text, default="")
    fence_age = Column(Text, default="")
    stain_color = Column(Text, default="")
    stain_brand = Column(Text, default="")
    package = Column(Text, default="")                       # essential | signature | legacy
    scope = Column(Text, default="")                         # e.g. "all inside + street side"
    sqft = Column(Float, nullable=True)
    price_band = Column(Text, default="")                    # e.g. "$1,500-$2,000"; shown only with a flag
    completed_on = Column(Text, default="")                  # YYYY-MM-DD
    repairs = Column(Text, default="")
    assets_json = Column(Text, default="[]")                 # [{kind: photo|video, ref: "..."}]
    facts_source_json = Column(Text, default="{}")           # {field: recorded|unknown}
    approved_for_public = Column(Boolean, default=False)
    approved_by = Column(Text, default="")
    approved_at = Column(Text, default="")
    created_by = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


def init_db():
    global _engine, _SessionLocal
    settings = get_settings()
    db_url = settings.database_url

    engine_kwargs: dict = {"echo": False}

    # Connection: Supabase's SESSION-mode pooler (port 5432, IPv4 Shared
    # Pooler). This is what Supabase recommends for persistent long-running
    # backends like ours — gives us proper prepared-statement caching,
    # working LISTEN/NOTIFY, and no transaction-mode footguns (e.g. holding
    # a connection through a time.sleep no longer monopolizes a backend
    # slot via multiplexing surprises).
    #
    # 20 baseline + 40 overflow = 60 concurrent app sessions. Comfortably
    # within Supabase Pro's 200-client session-pooler limit. Sized to
    # cover anyio's 40-thread default plus background loops.
    engine_kwargs["pool_size"] = 20
    engine_kwargs["max_overflow"] = 40
    engine_kwargs["pool_pre_ping"] = True
    engine_kwargs["pool_recycle"] = 300   # 5 min recycle keeps stale connections out of rotation
    engine_kwargs["pool_timeout"] = 20    # tolerate a short burst rather than 500ing immediately
    _engine = create_engine(db_url, **engine_kwargs)

    # Auto-create any missing tables (safe — does nothing for existing tables)
    Base.metadata.create_all(bind=_engine)

    _run_migrations()

    _SessionLocal = sessionmaker(bind=_engine)

    # Data backfills run after sessions exist — _run_migrations() is DDL only.
    # Both are batched and capped so a cold boot can't outrun the healthcheck.
    _backfill_lead_identity_keys()
    _backfill_employee_identity_keys()
    _backfill_call_intent_call_at()


def _run_migrations():
    """Idempotent ALTER TABLE migrations for columns added after initial schema."""
    inspector = inspect(_engine)
    # HOA phase 2 (2026-12-21): new HOA-only columns. Text/no-default-side-effects;
    # the residential tables are untouched.
    for _tbl, _cols in (("hoa_outreach_events", ("mime_message_id", "send_outcome", "provider_response", "reconciled_at")),
                        ("hoa_contacts", ("mailbox_validation", "mailbox_validated_at", "mailbox_validation_source"))):
        if inspector.has_table(_tbl):
            _have = {c["name"] for c in inspector.get_columns(_tbl)}
            for _col in _cols:
                if _col not in _have:
                    _dflt = "'unknown'" if _col == "mailbox_validation" else "''"
                    with _engine.begin() as conn:
                        conn.execute(text(f"ALTER TABLE {_tbl} ADD COLUMN {_col} TEXT DEFAULT {_dflt}"))
    if inspector.has_table("google_reviews"):
        grc = {c["name"] for c in inspector.get_columns("google_reviews")}
        if "photos" not in grc:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE google_reviews ADD COLUMN photos TEXT DEFAULT '[]'"))
            logger.info("Migration: added google_reviews.photos")
    if inspector.has_table("pay_links"):
        pl = {c["name"] for c in inspector.get_columns("pay_links")}
        with _engine.begin() as conn:
            if "job_tier" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN job_tier TEXT"))
            if "job_total_cents" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN job_total_cents INTEGER"))
            if "items" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN items TEXT"))
            if "credit_cents" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN credit_cents INTEGER"))
            if "no_financing" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN no_financing INTEGER"))
            if "checkout_started_at" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN checkout_started_at TEXT"))
            for col, typ in (("reminder_count", "INTEGER"), ("reminded_at", "TEXT")):
                if col not in pl:
                    conn.execute(text(f"ALTER TABLE pay_links ADD COLUMN {col} {typ}"))
            if "stuck_alerted_at" not in pl:
                conn.execute(text("ALTER TABLE pay_links ADD COLUMN stuck_alerted_at TEXT"))
            for col, typ in (("first_viewed_at", "TEXT"), ("last_viewed_at", "TEXT"), ("view_count", "INTEGER"), ("option_id", "TEXT"),
                             ("after_first_viewed_at", "TEXT"), ("after_last_viewed_at", "TEXT"),
                             ("after_view_count", "INTEGER"), ("after_furthest", "TEXT"), ("door", "TEXT"),
                             ("ask_review", "INTEGER"), ("due_date", "TEXT"),
                             ("bank_pending_at", "TEXT"), ("bank_pending_session", "TEXT")):
                if col not in pl:
                    conn.execute(text(f"ALTER TABLE pay_links ADD COLUMN {col} {typ}"))
    if inspector.has_table("fence_scope_versions"):
        fv = {c["name"] for c in inspector.get_columns("fence_scope_versions")}
        with _engine.begin() as conn:
            blob_type = "BYTEA" if _engine.dialect.name == "postgresql" else "BLOB"
            for col, typ in (("source_image", blob_type), ("source_mime", "TEXT DEFAULT ''"),
                             ("ai_image", blob_type), ("ai_mime", "TEXT DEFAULT ''")):
                if col not in fv:
                    conn.execute(text(f"ALTER TABLE fence_scope_versions ADD COLUMN {col} {typ}"))
    if inspector.has_table("documents"):
        dc = {c["name"] for c in inspector.get_columns("documents")}
        with _engine.begin() as conn:
            if "category" not in dc:
                conn.execute(text("ALTER TABLE documents ADD COLUMN category TEXT DEFAULT 'other'"))
            if "blurb" not in dc:
                conn.execute(text("ALTER TABLE documents ADD COLUMN blurb TEXT DEFAULT ''"))
    if inspector.has_table("bookings"):
        bk = {c["name"] for c in inspector.get_columns("bookings")}
        for col, ddl in (("tier_or", "TEXT DEFAULT ''"), ("total_or_cents", "INTEGER"), ("google_synced_date", "TEXT")):
            if col not in bk:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE bookings ADD COLUMN {col} {ddl}"))
                logger.info(f"Migration: added bookings.{col}")
        if "google_event_id" not in bk:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE bookings ADD COLUMN google_event_id TEXT"))
        if "klarna" not in bk:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE bookings ADD COLUMN klarna INTEGER"))
        with _engine.begin() as conn:
            for col, typ in (("price_cents", "INTEGER"), ("discount_cents", "INTEGER"), ("discount_label", "TEXT DEFAULT ''"),
                             ("repairs_json", "TEXT"), ("repairs_cents", "INTEGER"),
                             ("repairs_discount_cents", "INTEGER"), ("repairs_discount_label", "TEXT DEFAULT ''"),
                             ("services_json", "TEXT"), ("services_cents", "INTEGER")):
                if col not in bk:
                    conn.execute(text(f"ALTER TABLE bookings ADD COLUMN {col} {typ}"))
    if inspector.has_table("proposals"):
        pr = {c["name"] for c in inspector.get_columns("proposals")}
        if "extended_until" not in pr:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE proposals ADD COLUMN extended_until TEXT"))
    existing = {c["name"] for c in inspector.get_columns("leads")}

    if "pipeline_version" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN pipeline_version TEXT NOT NULL DEFAULT 'v1'"))
        logger.info("Migration: added leads.pipeline_version (backfilled all rows to 'v1')")

    if "price_uplift_pct" not in existing:
        # Every lead that exists today keeps today's prices (0).
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN price_uplift_pct DOUBLE PRECISION DEFAULT 0"))
        logger.info("Migration: added leads.price_uplift_pct (existing leads = 0, today's prices)")

    if "starred" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN starred BOOLEAN NOT NULL DEFAULT FALSE"))
        logger.info("Migration: added leads.starred (backfilled all rows to FALSE)")

    if "ghl_pipeline_stage_id" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN ghl_pipeline_stage_id TEXT DEFAULT ''"))
        logger.info("Migration: added leads.ghl_pipeline_stage_id")

    if "estimator_status" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN estimator_status TEXT DEFAULT ''"))
        logger.info("Migration: added leads.estimator_status")

    if "estimator_notes" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN estimator_notes TEXT DEFAULT ''"))
        logger.info("Migration: added leads.estimator_notes")

    if "daily_task_status" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN daily_task_status TEXT DEFAULT ''"))
        logger.info("Migration: added leads.daily_task_status")

    if "deposit_paid_method" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN deposit_paid_method TEXT DEFAULT ''"))
        logger.info("Migration: added leads.deposit_paid_method")

    if "precall_done" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN precall_done BOOLEAN DEFAULT FALSE"))
        logger.info("Migration: added leads.precall_done")

    if "proposal_last_viewed_at" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN proposal_last_viewed_at TEXT"))
            # Backfill from proposal_viewed_at — existing 'viewed' leads keep their existing timestamp
            conn.execute(text("UPDATE leads SET proposal_last_viewed_at = proposal_viewed_at WHERE proposal_viewed_at IS NOT NULL"))
        logger.info("Migration: added leads.proposal_last_viewed_at (backfilled from proposal_viewed_at)")

    if "proposal_view_count" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN proposal_view_count INTEGER DEFAULT 0"))
            # Existing already-viewed leads count as 1 view (we don't have history for older ones)
            conn.execute(text("UPDATE leads SET proposal_view_count = 1 WHERE proposal_viewed_at IS NOT NULL"))
        logger.info("Migration: added leads.proposal_view_count (backfilled to 1 for already-viewed leads)")

    proposal_cols = {c["name"] for c in inspector.get_columns("proposals")}
    if "last_viewed_at" not in proposal_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE proposals ADD COLUMN last_viewed_at TEXT"))
            conn.execute(text("UPDATE proposals SET last_viewed_at = first_viewed_at WHERE first_viewed_at IS NOT NULL"))
        logger.info("Migration: added proposals.last_viewed_at (backfilled from first_viewed_at)")

    if "view_count" not in proposal_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE proposals ADD COLUMN view_count INTEGER DEFAULT 0"))
            conn.execute(text("UPDATE proposals SET view_count = 1 WHERE first_viewed_at IS NOT NULL"))
        logger.info("Migration: added proposals.view_count (backfilled to 1 for already-viewed proposals)")

    # Proposal header brand override. "" = default (Sterling Fence Staining +
    # sides-of-fence list); "brick" = Sterling Brick Staining, no sides list.
    if "header_variant" not in proposal_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE proposals ADD COLUMN header_variant TEXT DEFAULT ''"))
        logger.info("Migration: added proposals.header_variant")

    # Sequential proposal number (SF-<year>-<seq>). Assigned on send; seq is
    # the running counter (starts at 4435 — 4434 jobs predate numbering).
    if "proposal_seq" not in proposal_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE proposals ADD COLUMN proposal_seq INTEGER"))
        logger.info("Migration: added proposals.proposal_seq")

    # Google-Maps measurement screenshot fields on leads (single image,
    # replaceable). BYTEA on Postgres, BLOB on SQLite.
    if "measurement_image_data" not in existing:
        blob_type = "BYTEA" if _engine.dialect.name == "postgresql" else "BLOB"
        with _engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN measurement_image_data {blob_type}"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN measurement_filename TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN measurement_mime TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN measurement_uploaded_at TEXT"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN measurement_uploaded_by TEXT DEFAULT ''"))
        logger.info("Migration: added leads.measurement_* fields")

    # Fence Staining Scope tool — VA-traced blue/red markup over an aerial
    # screenshot, sent to the customer before the estimate.
    if "fence_scope_source_image" not in existing:
        blob_type = "BYTEA" if _engine.dialect.name == "postgresql" else "BLOB"
        with _engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN fence_scope_source_image {blob_type}"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN has_fence_scope_source BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_source_mime TEXT DEFAULT ''"))
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN fence_scope_export_image {blob_type}"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN has_fence_scope_export BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_export_mime TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_segments_json TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_updated_at TEXT"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_updated_by TEXT DEFAULT ''"))
        logger.info("Migration: added leads.fence_scope_* fields")

    if "fence_scope_rotation" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_rotation INTEGER NOT NULL DEFAULT 0"))
        logger.info("Migration: added leads.fence_scope_rotation")

    if "fence_scope_mirrored" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_mirrored BOOLEAN NOT NULL DEFAULT FALSE"))
        logger.info("Migration: added leads.fence_scope_mirrored")

    if "fence_scope_enhanced" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_enhanced BOOLEAN NOT NULL DEFAULT FALSE"))
        logger.info("Migration: added leads.fence_scope_enhanced")

    if "fence_scope_ai_image" not in existing:
        blob_type = "BYTEA" if _engine.dialect.name == "postgresql" else "BLOB"
        with _engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN fence_scope_ai_image {blob_type}"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN has_fence_scope_ai BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_ai_mime TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_ai_meta TEXT DEFAULT ''"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_ai_generated_at TEXT"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_use_ai BOOLEAN NOT NULL DEFAULT FALSE"))
        logger.info("Migration: added leads.fence_scope_ai_* fields")

    if "fence_scope_drawing_no" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_drawing_no INTEGER"))

    if "fence_scope_share_token" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_share_token TEXT"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_sent_at TEXT"))
        logger.info("Migration: added leads.fence_scope_share_token")

    if "fence_scope_mms_image" not in existing:
        blob_type = "BYTEA" if _engine.dialect.name == "postgresql" else "BLOB"
        with _engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE leads ADD COLUMN fence_scope_mms_image {blob_type}"))
            conn.execute(text("ALTER TABLE leads ADD COLUMN fence_scope_mms_mime TEXT DEFAULT ''"))
        logger.info("Migration: added leads.fence_scope_mms_*")

    sms_queue_cols = {c["name"] for c in inspector.get_columns("sms_queue")}
    if "send_before" not in sms_queue_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE sms_queue ADD COLUMN send_before TEXT"))
    if "apply_tag" not in sms_queue_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE sms_queue ADD COLUMN apply_tag BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE sms_queue ADD COLUMN also_email BOOLEAN NOT NULL DEFAULT FALSE"))
            conn.execute(text("ALTER TABLE sms_queue ADD COLUMN estimate_id TEXT DEFAULT ''"))
        logger.info("Migration: added sms_queue.apply_tag / also_email / estimate_id")

    message_cols = {c["name"] for c in inspector.get_columns("messages")}
    if "attachments_json" not in message_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE messages ADD COLUMN attachments_json TEXT DEFAULT '[]'"))
        logger.info("Migration: added messages.attachments_json")
    if "email_checked_at" not in message_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE messages ADD COLUMN email_checked_at TEXT DEFAULT ''"))
        logger.info("Migration: added messages.email_checked_at")

    measurement_cols = {c["name"] for c in inspector.get_columns("lead_measurements")}
    if "estimate_id" not in measurement_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE lead_measurements ADD COLUMN estimate_id TEXT"))
        logger.info("Migration: added lead_measurements.estimate_id")
    if "purpose" not in measurement_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE lead_measurements ADD COLUMN purpose TEXT DEFAULT ''"))
        logger.info("Migration: added lead_measurements.purpose")

    scan_cols = {c["name"] for c in inspector.get_columns("objection_scans")}
    if "kind" not in scan_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE objection_scans ADD COLUMN kind TEXT DEFAULT 'live'"))
        logger.info("Migration: added objection_scans.kind")

    if inspector.has_table("contacts"):
        contact_cols = {c["name"] for c in inspector.get_columns("contacts")}
        for col in ("channel", "ad_campaign", "ad_campaign_id", "ad_set", "ad_set_id", "ad_name", "ad_id"):
            if col not in contact_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE contacts ADD COLUMN {col} TEXT DEFAULT ''"))
                logger.info(f"Migration: added contacts.{col}")
        if "dnd_sms" not in contact_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE contacts ADD COLUMN dnd_sms BOOLEAN DEFAULT FALSE"))
                conn.execute(text("ALTER TABLE contacts ADD COLUMN dnd_note TEXT DEFAULT ''"))
            logger.info("Migration: added contacts.dnd_sms / dnd_note")

    estimate_cols = {c["name"] for c in inspector.get_columns("estimates")}
    if "correction_pending" not in estimate_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE estimates ADD COLUMN correction_pending BOOLEAN DEFAULT FALSE"))
        logger.info("Migration: added estimates.correction_pending")

    # Per-estimate freeform label (local-only — never pushed to GHL)
    if "label" not in estimate_cols:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE estimates ADD COLUMN label TEXT DEFAULT ''"))
        logger.info("Migration: added estimates.label")

    # Call-script library: single-row → multi-row upgrade (add name + order).
    if inspector.has_table("call_scripts"):
        cs_cols = {c["name"] for c in inspector.get_columns("call_scripts")}
        if "name" not in cs_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_scripts ADD COLUMN name TEXT DEFAULT ''"))
                # Name the pre-existing single script so it shows in the dropdown.
                conn.execute(text("UPDATE call_scripts SET name = 'Main Script' WHERE (name IS NULL OR name = '')"))
            logger.info("Migration: added call_scripts.name (backfilled 'Main Script')")
        if "sort_order" not in cs_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_scripts ADD COLUMN sort_order INTEGER DEFAULT 0"))
            logger.info("Migration: added call_scripts.sort_order")

    if inspector.has_table("call_analyses"):
        ca_cols = {c["name"] for c in inspector.get_columns("call_analyses")}
        for new_col, ddl in [
            ("summary_one_line", "ALTER TABLE call_analyses ADD COLUMN summary_one_line TEXT DEFAULT ''"),
            ("stage_evaluation", "ALTER TABLE call_analyses ADD COLUMN stage_evaluation TEXT DEFAULT '[]'"),
            ("boundary_violations", "ALTER TABLE call_analyses ADD COLUMN boundary_violations TEXT DEFAULT '[]'"),
            ("what_went_well", "ALTER TABLE call_analyses ADD COLUMN what_went_well TEXT DEFAULT ''"),
            ("next_action", "ALTER TABLE call_analyses ADD COLUMN next_action TEXT DEFAULT ''"),
        ]:
            if new_col not in ca_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added call_analyses.{new_col}")

    if inspector.has_table("content_items"):
        ci_cols = {c["name"] for c in inspector.get_columns("content_items")}
        for col, ddl in (("customer_name", "TEXT DEFAULT ''"), ("address", "TEXT DEFAULT ''"),
                         ("package", "TEXT DEFAULT ''"), ("color", "TEXT DEFAULT ''"), ("sold_for", "REAL")):
            if col not in ci_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE content_items ADD COLUMN {col} {ddl}"))
                logger.info(f"Migration: added content_items.{col}")

    if inspector.has_table("call_recordings"):
        call_rec_cols = {c["name"] for c in inspector.get_columns("call_recordings")}
        if "recorded_by" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_recordings ADD COLUMN recorded_by TEXT DEFAULT ''"))
            logger.info("Migration: added call_recordings.recorded_by")
        if "is_archived" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_recordings ADD COLUMN is_archived BOOLEAN DEFAULT FALSE"))
            logger.info("Migration: added call_recordings.is_archived")
        if "archived_at" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_recordings ADD COLUMN archived_at TEXT"))
            logger.info("Migration: added call_recordings.archived_at")
        if "is_favorite" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_recordings ADD COLUMN is_favorite BOOLEAN DEFAULT FALSE"))
            logger.info("Migration: added call_recordings.is_favorite")
        if "notes" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_recordings ADD COLUMN notes TEXT DEFAULT ''"))
            logger.info("Migration: added call_recordings.notes")
        pass
    if inspector.has_table("company_cam_jobs"):
        cc_cols = {c["name"] for c in inspector.get_columns("company_cam_jobs")}
        # Added 2026-10-08. create_all only builds columns when it creates the
        # table, so an existing company_cam_jobs needs these explicitly.
        for col, ddl in (
            ("final_price_cents", "INTEGER DEFAULT 0"),
            ("color_plan_json", "TEXT DEFAULT '[]'"),
            ("actual_sqft", "DOUBLE PRECISION DEFAULT 0"),
            ("stain_gallons_used", "DOUBLE PRECISION DEFAULT 0"),
            ("stain_gallons_bought", "DOUBLE PRECISION DEFAULT 0"),
            ("bleach_gallons_used", "DOUBLE PRECISION DEFAULT 0"),
            ("final_color", "TEXT DEFAULT ''"),
            ("cleaner_checklist_json", "TEXT DEFAULT '[]'"),
            ("stainer_checklist_json", "TEXT DEFAULT '[]'"),
            ("neighbor_first_name", "TEXT DEFAULT ''"),
            ("neighbor_last_name", "TEXT DEFAULT ''"),
            ("neighbor_phone", "TEXT DEFAULT ''"),
            ("neighbor_project", "TEXT DEFAULT ''"),
            ("final_stain_id", "TEXT DEFAULT ''"),
            ("previously_stained", "TEXT DEFAULT ''"),
            ("wood_type", "TEXT DEFAULT ''"),
            ("almost_done_how", "TEXT DEFAULT ''"),
            ("color_all_sides", "TEXT DEFAULT ''"),
            ("repairs_json", "TEXT DEFAULT ''"),
            ("repair_notes", "TEXT DEFAULT ''"),
            ("pickets_marked_at", "TEXT DEFAULT ''"),
            ("pickets_marked_by", "TEXT DEFAULT ''"),
            ("extras_json", "TEXT DEFAULT ''"),
            ("neighbor_status", "TEXT DEFAULT ''"),
            ("bleach_gallons_to_bring", "DOUBLE PRECISION DEFAULT 0"),
            ("crew_json", "TEXT DEFAULT '[]'"),
            ("neighbor_sent_at", "TEXT DEFAULT ''"),
            ("extras_confirmed_at", "TEXT DEFAULT ''"),
            ("extras_confirmed_by", "TEXT DEFAULT ''"),
            ("measure_feet", "DOUBLE PRECISION DEFAULT 0"),
            ("measure_height", "DOUBLE PRECISION DEFAULT 0"),
            ("measure_confirmed_at", "TEXT DEFAULT ''"),
            ("measure_confirmed_by", "TEXT DEFAULT ''"),
            ("runs_json", "TEXT DEFAULT '[]'"),
            ("runs_verified_at", "TEXT DEFAULT ''"),
            ("runs_verified_by", "TEXT DEFAULT ''"),
            ("runs_finish_confirmed_at", "TEXT DEFAULT ''"),
            ("runs_finish_confirmed_by", "TEXT DEFAULT ''"),
            ("runs_sides_basis", "TEXT DEFAULT ''"),
            ("extra_stains_json", "TEXT DEFAULT '[]'"),
            ("completed_at", "TEXT DEFAULT ''"),
            ("completed_by", "TEXT DEFAULT ''"),
            ("no_cleaning", "BOOLEAN DEFAULT FALSE"),
            ("materials_logged_at", "TEXT DEFAULT ''"),
            ("stain_cost", "DOUBLE PRECISION DEFAULT 0"),
            ("bleach_cost", "DOUBLE PRECISION DEFAULT 0"),
            # Pressure washing (Alan, 2026-10-19).
            ("pw_services_json", "TEXT DEFAULT '[]'"),
            ("pw_custom_json", "TEXT DEFAULT '{}'"),
            ("pw_notes_json", "TEXT DEFAULT '{}'"),
            ("pw_finished_how", "TEXT DEFAULT ''"),
            ("pw_bleach_gallons", "DOUBLE PRECISION DEFAULT 0"),
            ("briefing", "TEXT DEFAULT ''"),
            ("closed_at", "TEXT DEFAULT ''"),
            ("closed_by", "TEXT DEFAULT ''"),
            ("closed_how", "TEXT DEFAULT ''"),
            # Taken off the Invoice Queue by hand (Alan, 2026-12-16).
            ("queue_removed_at", "TEXT DEFAULT ''"),
            ("queue_removed_by", "TEXT DEFAULT ''"),
            # The picket length the cleaner measured (Alan, 2026-10-27).
            ("picket_length_ft", "DOUBLE PRECISION DEFAULT 0"),
        ):
            if col not in cc_cols:
                t = ddl.replace("DOUBLE PRECISION", "REAL") if _engine.dialect.name != "postgresql" else ddl
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE company_cam_jobs ADD COLUMN {col} {t}"))
                logger.info(f"Migration: added company_cam_jobs.{col}")

    if inspector.has_table("company_cam_photos"):
        ccp_cols = {c["name"] for c in inspector.get_columns("company_cam_photos")}
        for col in ("note_by", "note_at", "taken_at"):
            if col not in ccp_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE company_cam_photos ADD COLUMN {col} TEXT DEFAULT ''"))
                logger.info(f"Migration: added company_cam_photos.{col}")
        if "customer_hidden" not in ccp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE company_cam_photos ADD COLUMN customer_hidden BOOLEAN NOT NULL DEFAULT FALSE"))
            logger.info("Migration: added company_cam_photos.customer_hidden")
        if "customer_shown" not in ccp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE company_cam_photos ADD COLUMN customer_shown BOOLEAN NOT NULL DEFAULT FALSE"))
            logger.info("Migration: added company_cam_photos.customer_shown")
        if "customer_crop" not in ccp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE company_cam_photos ADD COLUMN customer_crop TEXT DEFAULT ''"))
            logger.info("Migration: added company_cam_photos.customer_crop")
        if "uploaded_sub" not in ccp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE company_cam_photos ADD COLUMN uploaded_sub TEXT DEFAULT ''"))
            logger.info("Migration: added company_cam_photos.uploaded_sub")
        if "time_typed" not in ccp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE company_cam_photos ADD COLUMN time_typed BOOLEAN NOT NULL DEFAULT FALSE"))
            logger.info("Migration: added company_cam_photos.time_typed")

    if inspector.has_table("job_visits"):
        jv_cols = {c["name"] for c in inspector.get_columns("job_visits")}
        if "left_typed" not in jv_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE job_visits ADD COLUMN left_typed BOOLEAN NOT NULL DEFAULT FALSE"))
            logger.info("Migration: added job_visits.left_typed")

    if inspector.has_table("call_recordings"):
        call_rec_cols = {c["name"] for c in inspector.get_columns("call_recordings")}
        if "is_voicemail" not in call_rec_cols:
            with _engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE call_recordings ADD COLUMN is_voicemail BOOLEAN DEFAULT FALSE"
                ))
            logger.info("Migration: added call_recordings.is_voicemail")
            # Classify the back catalogue in the same breath. New recordings
            # are flagged as they transcribe, but 3,098 transcripts already
            # existed and 39% of them are voicemails — leaving those as FALSE
            # would keep overstating conversations indefinitely, and only on
            # historical data, which is the hardest kind of wrong to notice.
            #
            # Postgres only: SQLite has no regex operator, and the dev/test
            # databases have no back catalogue to repair.
            if _engine.dialect.name == "postgresql":
                try:
                    from services.voicemail import OPENING_CHARS, SQL_VOICEMAIL_PATTERN

                    with _engine.begin() as conn:
                        res = conn.execute(
                            text(
                                "UPDATE call_recordings r SET is_voicemail = TRUE "
                                "WHERE EXISTS (SELECT 1 FROM call_transcripts t "
                                "  WHERE t.recording_id = r.id "
                                f"   AND LEFT(COALESCE(t.full_text, ''), {int(OPENING_CHARS)}) ~* :pat)"
                            ),
                            {"pat": SQL_VOICEMAIL_PATTERN},
                        )
                    logger.info(f"Migration: flagged {res.rowcount} historical voicemails")
                except Exception as e:
                    # A failed backfill must not block boot. The column is
                    # there and new calls classify correctly either way.
                    logger.error(f"Migration: voicemail backfill failed: {e}")

    if inspector.has_table("estimator_recordings"):
        er_cols = {c["name"] for c in inspector.get_columns("estimator_recordings")}
        if "audio_url" not in er_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE estimator_recordings ADD COLUMN audio_url TEXT DEFAULT ''"))
            logger.info("Migration: added estimator_recordings.audio_url")
        if "storage_path" not in er_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE estimator_recordings ADD COLUMN storage_path TEXT DEFAULT ''"))
            logger.info("Migration: added estimator_recordings.storage_path")

    if inspector.has_table("estimator_photos"):
        ep_cols = {c["name"] for c in inspector.get_columns("estimator_photos")}
        if "media_url" not in ep_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE estimator_photos ADD COLUMN media_url TEXT DEFAULT ''"))
            logger.info("Migration: added estimator_photos.media_url")
        if "storage_path" not in ep_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE estimator_photos ADD COLUMN storage_path TEXT DEFAULT ''"))
            logger.info("Migration: added estimator_photos.storage_path")

    if inspector.has_table("users"):
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "employee_id" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN employee_id TEXT DEFAULT ''"))
            logger.info("Migration: added users.employee_id (links worker logins to Employee rows)")
        if "disabled" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN disabled BOOLEAN DEFAULT FALSE"))
            logger.info("Migration: added users.disabled (archived/offboarded accounts blocked from login)")
        for col, ddl in (("phone", "TEXT DEFAULT ''"), ("alert_channel", "TEXT DEFAULT 'whatsapp'"),
                         ("ghl_user_id", "TEXT DEFAULT ''"), ("ghl_contact_id", "TEXT DEFAULT ''"),
                         ("hourly_rate", "DOUBLE PRECISION DEFAULT 0" if _engine.dialect.name == "postgresql" else "REAL DEFAULT 0")):
            if col not in user_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))
                logger.info(f"Migration: added users.{col}")

    if "on_call_shifts" in inspector.get_table_names() and \
            "reminded_at" not in {c["name"] for c in inspector.get_columns("on_call_shifts")}:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE on_call_shifts ADD COLUMN reminded_at TEXT DEFAULT ''"))
        logger.info("Migration: added on_call_shifts.reminded_at")

    for col in ("oncall_to", "oncall_at", "first_call_at", "first_call_by", "oncall_late_at",
                "callback_at", "callback_note", "callback_source", "callback_alerted_at", "callback_owner",
                "added_by"):
        if col not in existing:
            with _engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE leads ADD COLUMN {col} TEXT DEFAULT ''"))
            logger.info(f"Migration: added leads.{col}")

    # leads.lead_source — marketing attribution. Default "ad" since virtually
    # all incoming leads are paid ads; admin overrides on lead detail.
    if "lead_source" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN lead_source TEXT DEFAULT 'ad'"))
            conn.execute(text("UPDATE leads SET lead_source = 'ad' WHERE lead_source IS NULL OR lead_source = ''"))
        logger.info("Migration: added leads.lead_source (backfilled to 'ad')")

    # Follow-up engine routing columns.
    if "delivery_method" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN delivery_method TEXT DEFAULT 'unknown'"))
        logger.info("Migration: added leads.delivery_method")
    if "do_not_contact" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN do_not_contact BOOLEAN DEFAULT FALSE"))
        logger.info("Migration: added leads.do_not_contact")
    if "last_send_failure" not in existing:
        with _engine.begin() as conn:
            conn.execute(text("ALTER TABLE leads ADD COLUMN last_send_failure TEXT DEFAULT ''"))
        logger.info("Migration: added leads.last_send_failure")

    # Deposit flow (T1.B, 2026-06-07). Six columns to support the
    # $250-down-to-schedule anti-cancellation gate. Idempotent.
    for new_col, ddl in [
        ("deposit_status", "ALTER TABLE leads ADD COLUMN deposit_status TEXT DEFAULT ''"),
        ("deposit_amount", "ALTER TABLE leads ADD COLUMN deposit_amount NUMERIC(10,2) DEFAULT 0"),
        ("deposit_invoice_sent_at", "ALTER TABLE leads ADD COLUMN deposit_invoice_sent_at TEXT"),
        ("deposit_paid_at", "ALTER TABLE leads ADD COLUMN deposit_paid_at TEXT"),
        ("deposit_payment_link", "ALTER TABLE leads ADD COLUMN deposit_payment_link TEXT DEFAULT ''"),
        ("deposit_qb_invoice_id", "ALTER TABLE leads ADD COLUMN deposit_qb_invoice_id TEXT DEFAULT ''"),
        # Sprint 3 T3.A (2026-06-07) — geocoding columns for route clustering.
        ("lat", "ALTER TABLE leads ADD COLUMN lat DOUBLE PRECISION DEFAULT 0"),
        ("lng", "ALTER TABLE leads ADD COLUMN lng DOUBLE PRECISION DEFAULT 0"),
        ("geocoded_at", "ALTER TABLE leads ADD COLUMN geocoded_at TEXT"),
    ]:
        if new_col not in existing:
            with _engine.begin() as conn:
                conn.execute(text(ddl))
            logger.info(f"Migration: added leads.{new_col}")

    # ScheduledJob: materials_cost, payment fields, QuickBooks invoice link
    if inspector.has_table("scheduled_jobs"):
        sj_cols = {c["name"] for c in inspector.get_columns("scheduled_jobs")}
        for new_col, ddl in [
            ("materials_cost", "ALTER TABLE scheduled_jobs ADD COLUMN materials_cost NUMERIC(10,2) DEFAULT 0"),
            ("materials_notes", "ALTER TABLE scheduled_jobs ADD COLUMN materials_notes TEXT DEFAULT ''"),
            ("payment_status", "ALTER TABLE scheduled_jobs ADD COLUMN payment_status TEXT DEFAULT 'unpaid'"),
            ("amount_collected", "ALTER TABLE scheduled_jobs ADD COLUMN amount_collected NUMERIC(10,2) DEFAULT 0"),
            ("payment_method", "ALTER TABLE scheduled_jobs ADD COLUMN payment_method TEXT DEFAULT ''"),
            ("bnpl_vendor", "ALTER TABLE scheduled_jobs ADD COLUMN bnpl_vendor TEXT DEFAULT ''"),
            ("paid_at", "ALTER TABLE scheduled_jobs ADD COLUMN paid_at TEXT"),
            ("paid_marked_by", "ALTER TABLE scheduled_jobs ADD COLUMN paid_marked_by TEXT DEFAULT ''"),
            ("qb_invoice_id", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_id TEXT DEFAULT ''"),
            ("qb_invoice_url", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_url TEXT DEFAULT ''"),
            ("qb_invoice_status", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_status TEXT DEFAULT ''"),
            ("qb_invoice_amount", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_amount NUMERIC(10,2) DEFAULT 0"),
            ("qb_invoice_sent_at", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_sent_at TEXT"),
            ("qb_invoice_paid_at", "ALTER TABLE scheduled_jobs ADD COLUMN qb_invoice_paid_at TEXT"),
            ("started_at", "ALTER TABLE scheduled_jobs ADD COLUMN started_at TEXT"),
            ("completed_at", "ALTER TABLE scheduled_jobs ADD COLUMN completed_at TEXT"),
            ("started_by", "ALTER TABLE scheduled_jobs ADD COLUMN started_by TEXT DEFAULT ''"),
            ("completed_by", "ALTER TABLE scheduled_jobs ADD COLUMN completed_by TEXT DEFAULT ''"),
            ("lat", "ALTER TABLE scheduled_jobs ADD COLUMN lat DOUBLE PRECISION DEFAULT 0"),
            ("lng", "ALTER TABLE scheduled_jobs ADD COLUMN lng DOUBLE PRECISION DEFAULT 0"),
            ("bleach_gallons", "ALTER TABLE scheduled_jobs ADD COLUMN bleach_gallons NUMERIC(10,2) DEFAULT 0"),
            ("worker_notes", "ALTER TABLE scheduled_jobs ADD COLUMN worker_notes TEXT DEFAULT ''"),
            ("customer_notes", "ALTER TABLE scheduled_jobs ADD COLUMN customer_notes TEXT DEFAULT ''"),
            ("closed_price_plus_tax", "ALTER TABLE scheduled_jobs ADD COLUMN closed_price_plus_tax BOOLEAN DEFAULT TRUE"),
            ("custom_proposal_url", "ALTER TABLE scheduled_jobs ADD COLUMN custom_proposal_url TEXT DEFAULT ''"),
            ("fence_sides_override", "ALTER TABLE scheduled_jobs ADD COLUMN fence_sides_override TEXT DEFAULT ''"),
            ("additional_sides_text", "ALTER TABLE scheduled_jobs ADD COLUMN additional_sides_text TEXT DEFAULT ''"),
            ("google_event_html_link", "ALTER TABLE scheduled_jobs ADD COLUMN google_event_html_link TEXT DEFAULT ''"),
            ("stain_gallons_used", "ALTER TABLE scheduled_jobs ADD COLUMN stain_gallons_used NUMERIC(10,2) DEFAULT 0"),
            ("inspection_notes", "ALTER TABLE scheduled_jobs ADD COLUMN inspection_notes TEXT DEFAULT ''"),
            ("color_gallons", "ALTER TABLE scheduled_jobs ADD COLUMN color_gallons TEXT DEFAULT ''"),
            ("customer_question_notes", "ALTER TABLE scheduled_jobs ADD COLUMN customer_question_notes TEXT DEFAULT ''"),
            ("division", "ALTER TABLE scheduled_jobs ADD COLUMN division TEXT NOT NULL DEFAULT 'fence'"),
            ("internal_job_date", "ALTER TABLE scheduled_jobs ADD COLUMN internal_job_date TEXT DEFAULT ''"),
            ("internal_arrival_time", "ALTER TABLE scheduled_jobs ADD COLUMN internal_arrival_time TEXT DEFAULT ''"),
            ("internal_duration_hours", "ALTER TABLE scheduled_jobs ADD COLUMN internal_duration_hours NUMERIC(10,2) DEFAULT 0"),
            ("pm_private_notes", "ALTER TABLE scheduled_jobs ADD COLUMN pm_private_notes TEXT DEFAULT ''"),
            ("services_json", "ALTER TABLE scheduled_jobs ADD COLUMN services_json TEXT DEFAULT '[]'"),
            ("sides_custom_text", "ALTER TABLE scheduled_jobs ADD COLUMN sides_custom_text TEXT DEFAULT ''"),
            ("job_label", "ALTER TABLE scheduled_jobs ADD COLUMN job_label TEXT DEFAULT ''"),
        ]:
            if new_col not in sj_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added scheduled_jobs.{new_col}")

    # Division split (fence | brick) on leads — existing rows backfill to 'fence'.
    if inspector.has_table("leads"):
        lead_cols = {c["name"] for c in inspector.get_columns("leads")}
        if "division" not in lead_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE leads ADD COLUMN division TEXT NOT NULL DEFAULT 'fence'"))
            logger.info("Migration: added leads.division")

    # JobPhoto per-service before/after columns
    if inspector.has_table("job_photos"):
        jp_cols = {c["name"] for c in inspector.get_columns("job_photos")}
        for new_col, ddl in [
            ("job_task_id", "ALTER TABLE job_photos ADD COLUMN job_task_id TEXT DEFAULT ''"),
            ("phase",       "ALTER TABLE job_photos ADD COLUMN phase TEXT DEFAULT ''"),
        ]:
            if new_col not in jp_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added job_photos.{new_col}")

    # User.see_all_jobs — manager capability (worker view, all jobs)
    if inspector.has_table("users"):
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "no_clock_in" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN no_clock_in BOOLEAN DEFAULT FALSE"))
        if "spanish" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN spanish BOOLEAN DEFAULT FALSE"))
        for new_col, ddl in (
            ("day_rate", "ALTER TABLE users ADD COLUMN day_rate FLOAT DEFAULT 0"),
            ("day_hours", "ALTER TABLE users ADD COLUMN day_hours TEXT DEFAULT ''"),
        ):
            if new_col not in user_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added users.{new_col}")
        if "see_all_jobs" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN see_all_jobs BOOLEAN DEFAULT FALSE"))
            logger.info("Migration: added users.see_all_jobs")
        if "permissions" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN permissions TEXT DEFAULT '{}'"))
            logger.info("Migration: added users.permissions")

    # TaskAllocation.flat_pay_amount — pay-for-performance override
    if inspector.has_table("task_allocations"):
        ta_cols = {c["name"] for c in inspector.get_columns("task_allocations")}
        if "flat_pay_amount" not in ta_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE task_allocations ADD COLUMN flat_pay_amount NUMERIC(10,2) DEFAULT 0"))
            logger.info("Migration: added task_allocations.flat_pay_amount")

    # QuickBooks Payroll Elite linkage columns on Employee
    if inspector.has_table("employees"):
        emp_cols = {c["name"] for c in inspector.get_columns("employees")}
        for new_col, ddl in [
            ("qb_employee_id",  "ALTER TABLE employees ADD COLUMN qb_employee_id TEXT DEFAULT ''"),
            ("qb_time_user_id", "ALTER TABLE employees ADD COLUMN qb_time_user_id TEXT DEFAULT ''"),
            ("qb_synced_at",    "ALTER TABLE employees ADD COLUMN qb_synced_at TEXT DEFAULT ''"),
            ("crew_token",      "ALTER TABLE employees ADD COLUMN crew_token TEXT DEFAULT ''"),
        ]:
            if new_col not in emp_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added employees.{new_col}")

    # SOP V2 columns — section labels, branching, reference data
    if inspector.has_table("sop_templates"):
        st_cols = {c["name"] for c in inspector.get_columns("sop_templates")}
        for new_col, ddl in [
            ("reference_data", "ALTER TABLE sop_templates ADD COLUMN reference_data TEXT DEFAULT '[]'"),
            ("branches", "ALTER TABLE sop_templates ADD COLUMN branches TEXT DEFAULT '[]'"),
        ]:
            if new_col not in st_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added sop_templates.{new_col}")

    if inspector.has_table("sop_template_steps"):
        sts_cols = {c["name"] for c in inspector.get_columns("sop_template_steps")}
        for new_col, ddl in [
            ("section_name", "ALTER TABLE sop_template_steps ADD COLUMN section_name TEXT DEFAULT ''"),
            ("branch_key", "ALTER TABLE sop_template_steps ADD COLUMN branch_key TEXT DEFAULT ''"),
            ("photo_min_count", "ALTER TABLE sop_template_steps ADD COLUMN photo_min_count INTEGER DEFAULT 0"),
            ("kind", "ALTER TABLE sop_template_steps ADD COLUMN kind TEXT DEFAULT 'checkbox'"),
            ("config_json", "ALTER TABLE sop_template_steps ADD COLUMN config_json TEXT DEFAULT '{}'"),
        ]:
            if new_col not in sts_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added sop_template_steps.{new_col}")
        # Backfill photo_min_count from existing photo_required boolean so
        # already-published templates keep working without admin re-saving.
        if "photo_min_count" in sts_cols or True:  # always run; UPDATE is a no-op if values match
            try:
                with _engine.begin() as conn:
                    conn.execute(text(
                        "UPDATE sop_template_steps SET photo_min_count = 1 "
                        "WHERE (photo_min_count IS NULL OR photo_min_count = 0) "
                        "AND photo_required IS TRUE"
                    ))
            except Exception:
                # SQLite uses 1/0 for booleans; tolerate the syntax difference
                try:
                    with _engine.begin() as conn:
                        conn.execute(text(
                            "UPDATE sop_template_steps SET photo_min_count = 1 "
                            "WHERE (photo_min_count IS NULL OR photo_min_count = 0) "
                            "AND photo_required = 1"
                        ))
                except Exception as e:
                    logger.warning(f"photo_min_count backfill skipped: {e}")

    if inspector.has_table("sop_run_photos"):
        srp_cols = {c["name"] for c in inspector.get_columns("sop_run_photos")}
        if "photo_kind" not in srp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE sop_run_photos ADD COLUMN photo_kind TEXT DEFAULT 'general'"))
            logger.info("Migration: added sop_run_photos.photo_kind")

    if inspector.has_table("sop_runs"):
        sr_cols = {c["name"] for c in inspector.get_columns("sop_runs")}
        for new_col, ddl in [
            ("reference_data_snapshot", "ALTER TABLE sop_runs ADD COLUMN reference_data_snapshot TEXT DEFAULT '[]'"),
            ("branches_snapshot", "ALTER TABLE sop_runs ADD COLUMN branches_snapshot TEXT DEFAULT '[]'"),
            ("selected_branch", "ALTER TABLE sop_runs ADD COLUMN selected_branch TEXT DEFAULT ''"),
        ]:
            if new_col not in sr_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added sop_runs.{new_col}")

    # ProposalPage — storage_path lets us serve images from Supabase
    # Storage CDN instead of pulling BLOBs through the DB on every view.
    if inspector.has_table("proposal_pages"):
        pp_cols = {c["name"] for c in inspector.get_columns("proposal_pages")}
        if "storage_path" not in pp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE proposal_pages ADD COLUMN storage_path TEXT DEFAULT ''"))
            logger.info("Migration: added proposal_pages.storage_path")

    # FollowUpSequence — send-window + timezone for P1 Sterling Estimate Sent
    if inspector.has_table("followup_sequences"):
        fs_cols = {c["name"] for c in inspector.get_columns("followup_sequences")}
        for new_col, ddl in [
            ("send_window_start_hour", "ALTER TABLE followup_sequences ADD COLUMN send_window_start_hour INTEGER DEFAULT 8"),
            ("send_window_end_hour", "ALTER TABLE followup_sequences ADD COLUMN send_window_end_hour INTEGER DEFAULT 20"),
            ("timezone", "ALTER TABLE followup_sequences ADD COLUMN timezone TEXT DEFAULT 'America/Chicago'"),
        ]:
            if new_col not in fs_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added followup_sequences.{new_col}")

    # TaskFollowUp — all-day flag (do it any time that day, no set time).
    if inspector.has_table("task_follow_ups"):
        tfu_cols = {c["name"] for c in inspector.get_columns("task_follow_ups")}
        if "all_day" not in tfu_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE task_follow_ups ADD COLUMN all_day BOOLEAN DEFAULT FALSE"))
            logger.info("Migration: added task_follow_ups.all_day")

    # FollowUpStep — wait_kind, per-step window, action_kind, tag_value,
    # branch_field, variants. Required for the GHL-style workflow editor.
    if inspector.has_table("followup_steps"):
        fst_cols = {c["name"] for c in inspector.get_columns("followup_steps")}
        for new_col, ddl in [
            ("wait_kind", "ALTER TABLE followup_steps ADD COLUMN wait_kind TEXT DEFAULT 'hours'"),
            ("window_start_hour", "ALTER TABLE followup_steps ADD COLUMN window_start_hour INTEGER"),
            ("window_start_minute", "ALTER TABLE followup_steps ADD COLUMN window_start_minute INTEGER DEFAULT 0"),
            ("window_end_hour", "ALTER TABLE followup_steps ADD COLUMN window_end_hour INTEGER"),
            ("window_end_minute", "ALTER TABLE followup_steps ADD COLUMN window_end_minute INTEGER DEFAULT 0"),
            ("action_kind", "ALTER TABLE followup_steps ADD COLUMN action_kind TEXT DEFAULT 'send_message'"),
            ("tag_value", "ALTER TABLE followup_steps ADD COLUMN tag_value TEXT DEFAULT ''"),
            ("column_value", "ALTER TABLE followup_steps ADD COLUMN column_value TEXT DEFAULT ''"),
            ("branch_field", "ALTER TABLE followup_steps ADD COLUMN branch_field TEXT DEFAULT ''"),
            ("variants", "ALTER TABLE followup_steps ADD COLUMN variants TEXT DEFAULT '{}'"),
            ("attachment_url", "ALTER TABLE followup_steps ADD COLUMN attachment_url TEXT DEFAULT ''"),
        ]:
            if new_col not in fst_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added followup_steps.{new_col}")

    # Egress fix: existence flags for every LargeBinary column whose to_dict()
    # used to do `bool(self.blob_field)`. That pattern forces SQLAlchemy to
    # load the full BLOB from Postgres every time the row is serialized,
    # which turned routine dashboard refreshes into massive egress events.
    # Each flag column is cheap to read; octet_length() backfill is cheap
    # too because it only reads the TOAST pointer length, not the bytes.
    _blob_flag_migrations = [
        ("call_recordings", "has_recording_data", "recording_data"),
        ("leads", "has_measurement_image", "measurement_image_data"),
        ("employees", "has_w9_file", "w9_file_data"),
        ("call_reviews", "has_audio_data", "audio_data"),
        ("reimbursements", "has_receipt_data", "receipt_data"),
    ]
    for tbl, flag, blob in _blob_flag_migrations:
        if inspector.has_table(tbl):
            cols = {c["name"] for c in inspector.get_columns(tbl)}
            if flag not in cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {tbl} ADD COLUMN {flag} BOOLEAN NOT NULL DEFAULT FALSE"))
                    conn.execute(text(
                        f"UPDATE {tbl} SET {flag} = TRUE "
                        f"WHERE {blob} IS NOT NULL AND octet_length({blob}) > 0"
                    ))
                logger.info(f"Migration: added {tbl}.{flag} (egress fix) and backfilled")

    # Manual sale amount on closed-won call dispositions (Hit List "revenue
    # closed today" figure). Idempotent.
    if inspector.has_table("call_dispositions"):
        cd_cols = {c["name"] for c in inspector.get_columns("call_dispositions")}
        if "sale_amount" not in cd_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_dispositions ADD COLUMN sale_amount FLOAT"))
            logger.info("Migration: added call_dispositions.sale_amount")

    # WrappedCache table — Base.metadata.create_all() above handles initial
    # creation, but if the table existed in an older shape we'd add columns
    # here. Currently no incremental columns to add.
    if inspector.has_table("wrapped_cache"):
        wc_cols = {c["name"] for c in inspector.get_columns("wrapped_cache")}
        for new_col, ddl in [
            ("claude_input_tokens", "ALTER TABLE wrapped_cache ADD COLUMN claude_input_tokens INTEGER DEFAULT 0"),
            ("claude_output_tokens", "ALTER TABLE wrapped_cache ADD COLUMN claude_output_tokens INTEGER DEFAULT 0"),
        ]:
            if new_col not in wc_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added wrapped_cache.{new_col}")

    # QuickBooksToken — last_webhook_received_at (W4, 2026-06-08). Bumped
    # whenever Intuit posts a signature-verified webhook so the Accounting
    # page can render a "webhook is healthy" pill. Empty = never received.
    if inspector.has_table("quickbooks_tokens"):
        qb_cols = {c["name"] for c in inspector.get_columns("quickbooks_tokens")}
        if "last_webhook_received_at" not in qb_cols:
            with _engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE quickbooks_tokens ADD COLUMN last_webhook_received_at TEXT DEFAULT ''"
                ))
            logger.info("Migration: added quickbooks_tokens.last_webhook_received_at")

    # Training simulator — audio_segments_json (Phase 5). Per-turn audio
    # segments uploaded to Supabase Storage; this column holds the URL +
    # metadata list. Empty default lets older sessions render without audio.
    if inspector.has_table("training_sessions"):
        ts_cols = {c["name"] for c in inspector.get_columns("training_sessions")}
        if "audio_segments_json" not in ts_cols:
            with _engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE training_sessions ADD COLUMN audio_segments_json TEXT DEFAULT '[]'"
                ))
            logger.info("Migration: added training_sessions.audio_segments_json")
        # is_baseline (2026-06-12): marks an Alan-handled grill call as the
        # gold standard. Used by the grader to show reps "where they should be."
        if "is_baseline" not in ts_cols:
            with _engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE training_sessions ADD COLUMN is_baseline BOOLEAN DEFAULT FALSE NOT NULL"
                ))
            logger.info("Migration: added training_sessions.is_baseline")

    # Exterior painting AI estimate columns on leads. Add-on columns
    # for the photo-based stucco/brick exterior estimator. Idempotent.
    for col_name, ddl in [
        ("exterior_capture_token", "ALTER TABLE leads ADD COLUMN exterior_capture_token TEXT DEFAULT ''"),
        ("exterior_photos_json", "ALTER TABLE leads ADD COLUMN exterior_photos_json TEXT DEFAULT '[]'"),
        ("exterior_estimate_json", "ALTER TABLE leads ADD COLUMN exterior_estimate_json TEXT DEFAULT '{}'"),
        ("exterior_activity_json", "ALTER TABLE leads ADD COLUMN exterior_activity_json TEXT DEFAULT '{}'"),
    ]:
        if col_name not in existing:
            with _engine.begin() as conn:
                conn.execute(text(ddl))
            logger.info(f"Migration: added leads.{col_name}")

    # FenceScope guided video-estimate capture columns on leads (see
    # fencescope.md). Token + activity timeline; the submissions themselves
    # live in the auto-created video_estimate_submissions table. Idempotent.
    for col_name, ddl in [
        ("video_capture_token", "ALTER TABLE leads ADD COLUMN video_capture_token TEXT DEFAULT ''"),
        ("video_capture_activity_json", "ALTER TABLE leads ADD COLUMN video_capture_activity_json TEXT DEFAULT '{}'"),
    ]:
        if col_name not in existing:
            with _engine.begin() as conn:
                conn.execute(text(ddl))
            logger.info(f"Migration: added leads.{col_name}")

    # Stain inventory reshape. Two earlier cuts tried to model the physical
    # stock — first container_count × gallons_per_container, then one row per
    # container in stain_containers. Both lost to the way the count actually
    # happens: Alan walks the storage unit and writes one gallon figure per
    # colour. So the number lives on stain_inventory.gallons and the container
    # machinery is gone. Safe to drop outright — none of these tables ever held
    # a row.
    if inspector.has_table("stain_inventory"):
        si_cols = {c["name"] for c in inspector.get_columns("stain_inventory")}
        for dead_col in ("container_count", "gallons_per_container"):
            if dead_col in si_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE stain_inventory DROP COLUMN {dead_col}"))
                logger.info(f"Migration: dropped stain_inventory.{dead_col}")
        if "gallons" not in si_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE stain_inventory ADD COLUMN gallons FLOAT DEFAULT 0"))
            logger.info("Migration: added stain_inventory.gallons")

    if inspector.has_table("stain_containers"):
        with _engine.begin() as conn:
            conn.execute(text("DROP TABLE stain_containers"))
        logger.info("Migration: dropped stain_containers (gallons now live on stain_inventory)")

    # Per-account job title, shown in place of the role label.
    if inspector.has_table("users"):
        user_cols = {c["name"] for c in inspector.get_columns("users")}
        if "job_title" not in user_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE users ADD COLUMN job_title TEXT DEFAULT ''"))
            logger.info("Migration: added users.job_title")

    # Sales receipts (payment links) now land in the same mirror as invoices,
    # so every existing row needs stamping as the invoice it is.
    if inspector.has_table("quickbooks_invoices"):
        qb_cols = {c["name"] for c in inspector.get_columns("quickbooks_invoices")}
        if "txn_type" not in qb_cols:
            with _engine.begin() as conn:
                conn.execute(text(
                    "ALTER TABLE quickbooks_invoices ADD COLUMN txn_type TEXT DEFAULT 'invoice'"
                ))
                conn.execute(text(
                    "UPDATE quickbooks_invoices SET txn_type = 'invoice' WHERE txn_type IS NULL"
                ))
            logger.info("Migration: added quickbooks_invoices.txn_type")

    # Fence photos gained a completion date and a share-the-phone flag after
    # the table shipped, so existing deploys need the columns added.
    if inspector.has_table("fence_photos"):
        fp_cols = {c["name"] for c in inspector.get_columns("fence_photos")}
        if "completed_on" not in fp_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE fence_photos ADD COLUMN completed_on TEXT DEFAULT ''"))
            logger.info("Migration: added fence_photos.completed_on")
        if "share_phone" not in fp_cols:
            bool_default = "FALSE" if _engine.dialect.name == "postgresql" else "0"
            with _engine.begin() as conn:
                conn.execute(text(
                    f"ALTER TABLE fence_photos ADD COLUMN share_phone BOOLEAN DEFAULT {bool_default}"
                ))
            logger.info("Migration: added fence_photos.share_phone")

    if inspector.has_table("stain_movements"):
        sm_cols = {c["name"] for c in inspector.get_columns("stain_movements")}
        if "container_id" in sm_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE stain_movements DROP COLUMN container_id"))
            logger.info("Migration: dropped stain_movements.container_id")
        if "previous_gallons" not in sm_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE stain_movements ADD COLUMN previous_gallons FLOAT DEFAULT 0"))
            logger.info("Migration: added stain_movements.previous_gallons")
        for col, ddl in (("lead_id", "TEXT DEFAULT ''"), ("unit_cost", "FLOAT DEFAULT 0")):
            if col not in sm_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE stain_movements ADD COLUMN {col} {ddl}"))
                logger.info(f"Migration: added stain_movements.{col}")

    if inspector.has_table("stain_inventory"):
        si_cols = {c["name"] for c in inspector.get_columns("stain_inventory")}
        for col, ddl in (("avg_cost", "FLOAT DEFAULT 0"), ("last_counted_at", "TEXT DEFAULT ''")):
            if col not in si_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE stain_inventory ADD COLUMN {col} {ddl}"))
                logger.info(f"Migration: added stain_inventory.{col}")

    # ── Identity spine ────────────────────────────────────────────────
    # Lookup keys so a spoken or typed name resolves to a stable id instead of
    # being matched on free text. See services/identity.py.
    if inspector.has_table("leads"):
        lead_cols = {c["name"] for c in inspector.get_columns("leads")}
        for col, ddl in (
            ("name_key", "ALTER TABLE leads ADD COLUMN name_key TEXT DEFAULT ''"),
            ("phonetic_key", "ALTER TABLE leads ADD COLUMN phonetic_key TEXT DEFAULT ''"),
            ("phone_key", "ALTER TABLE leads ADD COLUMN phone_key TEXT DEFAULT ''"),
            ("identity_aliases", "ALTER TABLE leads ADD COLUMN identity_aliases TEXT DEFAULT '[]'"),
            ("duplicate_of", "ALTER TABLE leads ADD COLUMN duplicate_of TEXT DEFAULT ''"),
            ("calls_checked_at", "ALTER TABLE leads ADD COLUMN calls_checked_at TEXT DEFAULT ''"),
            ("messages_checked_at", "ALTER TABLE leads ADD COLUMN messages_checked_at TEXT DEFAULT ''"),
        ):
            if col not in lead_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added leads.{col}")

    if inspector.has_table("scheduled_jobs"):
        sj_cols = {c["name"] for c in inspector.get_columns("scheduled_jobs")}
        for col in ("started_by_user_id", "completed_by_user_id"):
            if col not in sj_cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE scheduled_jobs ADD COLUMN {col} TEXT DEFAULT ''"))
                logger.info(f"Migration: added scheduled_jobs.{col}")

    # When the call happened, so the list headlines the latest CALL rather
    # than the latest READ. Backfilled from call_recordings in init_db().
    if inspector.has_table("call_intents"):
        ci_cols = {c["name"] for c in inspector.get_columns("call_intents")}
        if "call_at" not in ci_cols:
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_intents ADD COLUMN call_at TEXT DEFAULT ''"))
            logger.info("Migration: added call_intents.call_at")
        if "package_wanted" not in ci_cols:
            # No default: NULL marks a read from before the question existed,
            # so recent calls get read again (services/call_poller.py).
            with _engine.begin() as conn:
                conn.execute(text("ALTER TABLE call_intents ADD COLUMN package_wanted TEXT"))
            logger.info("Migration: added call_intents.package_wanted")

    # The written brief behind each read. Rows without one are re-read by
    # the drains, so adding the column is what triggers the backfill.
    for table in ("call_intents", "thread_intents"):
        if inspector.has_table(table):
            cols = {c["name"] for c in inspector.get_columns(table)}
            if "brief" not in cols:
                with _engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN brief TEXT DEFAULT ''"))
                logger.info(f"Migration: added {table}.brief")

    if inspector.has_table("employees"):
        emp_cols = {c["name"] for c in inspector.get_columns("employees")}
        for col, ddl in (
            ("identity_aliases", "ALTER TABLE employees ADD COLUMN identity_aliases TEXT DEFAULT '[]'"),
            ("phonetic_key", "ALTER TABLE employees ADD COLUMN phonetic_key TEXT DEFAULT ''"),
            ("preferred_language", "ALTER TABLE employees ADD COLUMN preferred_language TEXT DEFAULT 'en'"),
            ("language_override", "ALTER TABLE employees ADD COLUMN language_override TEXT DEFAULT '{}'"),
        ):
            if col not in emp_cols:
                with _engine.begin() as conn:
                    conn.execute(text(ddl))
                logger.info(f"Migration: added employees.{col}")


# Capped so a cold boot can't outrun Railway's 30s healthcheck. Whatever is
# left is picked up on the next boot, and services/identity.py recomputes a
# missing key on read — so a slow or interrupted backfill degrades to
    _migrate_sales_sprint(inspector)


# Sales-infrastructure sprint, 2026-12-01 (docs/audits/sprint-72h-plan-2026-12-01.md
# §2, M1-M9). Additive only: every default keeps today's behaviour, nothing is
# dropped, renamed or rewritten. sales_audit_log (M9) is a new table, so
# create_all() makes it; this only adds columns + indexes to existing tables.
_SALES_SPRINT_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "leads": (                                           # M1
        ("sales_stage", "TEXT DEFAULT ''"),
        ("sales_stage_at", "TEXT DEFAULT ''"),
        ("closed_reason", "TEXT DEFAULT ''"),
        ("sales_owner", "TEXT DEFAULT 'ghl'"),
        ("deal_owner", "TEXT DEFAULT ''"),
        ("claimed_by", "TEXT DEFAULT ''"),
        ("claimed_at", "TEXT DEFAULT ''"),
        ("meta_lead_id", "TEXT DEFAULT ''"),
        ("won_value", "{real}"),
    ),
    "users": (                                           # M2
        ("closer", "BOOLEAN DEFAULT {false}"),
        ("followup_specialist", "BOOLEAN DEFAULT {false}"),
        ("availability", "TEXT DEFAULT 'off'"),
        ("availability_at", "TEXT DEFAULT ''"),
    ),
    "followup_sequences": (                              # M3 (version already exists)
        ("family", "TEXT DEFAULT ''"),
        ("version", "INTEGER DEFAULT 1"),
    ),
    "followup_steps": (                                  # M4
        ("day_offset", "{real}"),
        ("kind", "TEXT DEFAULT ''"),
        ("approved_at", "TEXT DEFAULT ''"),
        ("approved_by", "TEXT DEFAULT ''"),
        ("enabled", "BOOLEAN DEFAULT {true}"),
    ),
    "followup_runs": (                                   # M5
        ("family", "TEXT DEFAULT ''"),
        ("anchor_at", "TEXT DEFAULT ''"),
        ("classification", "INTEGER"),
        ("deferred_until", "TEXT DEFAULT ''"),
        ("deferral_reason", "TEXT DEFAULT ''"),
        ("cohort", "TEXT DEFAULT ''"),
        ("mode", "TEXT DEFAULT 'live'"),
    ),
    "followup_events": (                                 # M6
        ("idempotency_key", "TEXT"),
        ("outcome", "TEXT DEFAULT ''"),
    ),
    "task_follow_ups": (                                 # M7
        ("kind", "TEXT DEFAULT 'manual'"),
        ("assigned_to", "TEXT DEFAULT ''"),
        ("run_id", "TEXT DEFAULT ''"),
        ("step_index", "INTEGER"),
        ("outcome", "TEXT DEFAULT ''"),
        ("due_end", "TEXT DEFAULT ''"),                  # sales desk 2026-12-26
    ),
    "messages": (                                        # M8
        ("delivery_status", "TEXT DEFAULT ''"),
        ("provider_id", "TEXT DEFAULT ''"),
    ),
}

# Partial unique indexes. Same SQL on SQLite (3.8+) and Postgres. Names match
# the Index() declarations on the models, so a fresh create_all() database
# and an ALTERed production one end up identical.
_SALES_SPRINT_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("followup_runs", "uq_followup_runs_active_family",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_followup_runs_active_family "
     "ON followup_runs (lead_id, family) "
     "WHERE family <> '' AND status IN ('active','deferred')"),
    ("followup_events", "uq_followup_events_idempotency_key",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_followup_events_idempotency_key "
     "ON followup_events (idempotency_key)"),
    ("task_follow_ups", "uq_task_follow_ups_pending_kind",
     "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_follow_ups_pending_kind "
     "ON task_follow_ups (lead_id, kind) WHERE status = 'pending'"),
    ("sales_audit_log", "idx_sales_audit_log_lead",
     "CREATE INDEX IF NOT EXISTS idx_sales_audit_log_lead ON sales_audit_log (lead_id)"),
)

# Phase 2A/2B (2026-12-02): additive columns on existing tables, same
# pattern and same idempotent loop as the sprint columns above. Every default
# keeps today's behaviour. The new tables (sales, sale_payments, ...) come
# from create_all().
_PHASE2_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "leads": (
        ("closed_by", "TEXT DEFAULT ''"),            # closing credit (who got the yes), never guessed
        ("first_contact_by", "TEXT DEFAULT ''"),     # first human contact (username)
        ("seq_a_anchor_at", "TEXT DEFAULT ''"),      # Sequence A anchor = initial inquiry (prep, unused)
        ("seq_b_anchor_at", "TEXT DEFAULT ''"),      # Sequence B anchor = FIRST successful presentation
        ("sales_opp_id", "TEXT DEFAULT ''"),         # the Sterling Sales opportunity id
    ),
    "estimates": (
        ("prepared_by", "TEXT DEFAULT ''"),
        ("sent_by", "TEXT DEFAULT ''"),
    ),
    "customer_payments": (
        ("status", "TEXT DEFAULT ''"),               # '' = paid (today); refunded | partially_refunded | disputed
        ("refunded_cents", "INTEGER DEFAULT 0"),
        ("refunded_at", "TEXT DEFAULT ''"),
        ("stripe_charge_id", "TEXT DEFAULT ''"),
    ),
    # Phase 2D (2026-12-02): value separation on the sale.
    "sales": (
        ("final_invoiced_value_cents", "INTEGER DEFAULT 0"),
        ("collected_revenue_cents", "INTEGER DEFAULT 0"),
    ),
}


def _migrate_sales_sprint(inspector=None) -> None:
    """Idempotent: safe to run on every boot, any number of times."""
    if inspector is None:
        inspector = inspect(_engine)
    pg = _engine.dialect.name == "postgresql"
    subs = {
        "true": "TRUE" if pg else "1",
        "false": "FALSE" if pg else "0",
        "real": "DOUBLE PRECISION" if pg else "REAL",
    }
    for table, cols in list(_SALES_SPRINT_COLUMNS.items()) + list(_PHASE2_COLUMNS.items()):
        if not inspector.has_table(table):
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        for col, ddl in cols:
            if col in have:
                continue
            with _engine.begin() as conn:
                if _engine.dialect.name == "postgresql":
                    # Never queue behind the old container's open transaction
                    # long enough to miss the deploy health check.
                    conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {ddl.format(**subs)}"))
            logger.info(f"Migration: added {table}.{col}")
    for table, name, ddl in _SALES_SPRINT_INDEXES:
        if not inspector.has_table(table):
            continue
        # A unique index can't build over rows that already break it (e.g. two
        # pending task_follow_ups on one lead from an old race). Log and carry
        # on rather than block boot; the app keeps working without the index.
        try:
            with _engine.begin() as conn:
                conn.execute(text(ddl))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Migration: index {name} not created: {e}")

# "slightly slower", never to "customer can't be found".
_IDENTITY_BACKFILL_BATCH = 500
_IDENTITY_BACKFILL_MAX_PER_BOOT = 5000


# ── Identity keys stay in step automatically ──────────────────────────
# Lead and Employee names are written from many places — the GHL webhook, the
# 5-minute poller, the lead editor, the crew admin. Stamping the lookup keys at
# each call site means the next one added silently skips it, and a lead whose
# key is stale is a customer the resolver cannot find. A mapper listener is the
# one place that cannot be forgotten.
#
# Imports only services.name_match, which imports nothing from the app, so
# there is no cycle back through database.py.
from sqlalchemy import event as _sa_event  # noqa: E402


def _stamp_lead(mapper, connection, target) -> None:
    del mapper, connection
    from services.name_match import name_key, phonetic_key, phone_key
    name = target.contact_name or ""
    # "-" rather than "" for a nameless lead: an empty key would make the
    # backfill re-select the same row forever.
    target.name_key = name_key(name) or "-"
    target.phonetic_key = phonetic_key(name)
    target.phone_key = phone_key(target.contact_phone or "")


def _stamp_employee(mapper, connection, target) -> None:
    del mapper, connection
    from services.name_match import phonetic_key
    display = (target.display_name
               or f"{target.first_name or ''} {target.last_name or ''}").strip()
    target.phonetic_key = phonetic_key(display) or "-"


for _model, _fn in ((Lead, _stamp_lead), (Employee, _stamp_employee)):
    _sa_event.listen(_model, "before_insert", _fn)
    _sa_event.listen(_model, "before_update", _fn)


def _stamp_new_pricing(mapper, connection, target) -> None:
    """New-customer pricing is decided once, when the lead row is first
    written: every path that creates a lead (webhook, poller, contact mirror,
    a lead added by hand) goes through here. See services/new_pricing.py."""
    del mapper
    if target.price_uplift_pct:
        return
    try:
        from services.new_pricing import uplift_for_new_lead
        target.price_uplift_pct = uplift_for_new_lead(connection, target)
    except Exception as e:  # noqa: BLE001 — a lead must never fail to save over pricing
        logger.warning(f"New-customer pricing check skipped: {e}")
        target.price_uplift_pct = 0.0


# After _stamp_lead, so phone_key is already set.
_sa_event.listen(Lead, "before_insert", _stamp_new_pricing)


def _backfill_call_intent_call_at() -> None:
    """Stamp call_at on intent rows written before the column existed.

    The list wants the customer's LATEST call, and the backlog reads newest
    calls first, so "latest row written" is the OLDEST call for anyone with
    several. One portable UPDATE from the recording's own timestamp; a no-op
    once every row carries it.
    """
    if _SessionLocal is None:
        return
    db = _SessionLocal()
    try:
        n = db.execute(text(
            "UPDATE call_intents SET call_at = COALESCE("
            "(SELECT created_at FROM call_recordings "
            " WHERE call_recordings.id = call_intents.recording_id), '') "
            "WHERE call_at IS NULL OR call_at = ''"
        )).rowcount
        db.commit()
        if n:
            logger.info(f"Backfill: stamped call_at on {n} call_intents row(s)")
    except Exception as e:
        db.rollback()
        logger.warning(f"call_intents.call_at backfill skipped: {e}")
    finally:
        db.close()


def _backfill_lead_identity_keys() -> None:
    from services.name_match import name_key, phonetic_key, phone_key
    session = _SessionLocal()
    try:
        done = 0
        while done < _IDENTITY_BACKFILL_MAX_PER_BOOT:
            rows = (
                session.query(Lead)
                .filter((Lead.name_key == "") | (Lead.name_key.is_(None)))
                .limit(_IDENTITY_BACKFILL_BATCH)
                .all()
            )
            if not rows:
                break
            for lead in rows:
                name = lead.contact_name or ""
                # A nameless lead would re-select forever on `name_key == ""`.
                # Park it on a sentinel so the loop terminates.
                lead.name_key = name_key(name) or "-"
                lead.phonetic_key = phonetic_key(name)
                lead.phone_key = phone_key(lead.contact_phone or "")
            session.commit()
            done += len(rows)
            if len(rows) < _IDENTITY_BACKFILL_BATCH:
                break
        if done:
            logger.info(f"Migration: stamped identity keys on {done} leads")
    except Exception as e:
        session.rollback()
        # Never block boot on this — the lazy recompute covers the gap.
        logger.warning(f"Lead identity backfill deferred: {e}")
    finally:
        session.close()


def _backfill_employee_identity_keys() -> None:
    from services.name_match import phonetic_key
    session = _SessionLocal()
    try:
        rows = (
            session.query(Employee)
            .filter((Employee.phonetic_key == "") | (Employee.phonetic_key.is_(None)))
            .limit(_IDENTITY_BACKFILL_BATCH)
            .all()
        )
        for emp in rows:
            display = (emp.display_name or f"{emp.first_name or ''} {emp.last_name or ''}").strip()
            emp.phonetic_key = phonetic_key(display) or "-"
        if rows:
            session.commit()
            logger.info(f"Migration: stamped identity keys on {len(rows)} employees")
    except Exception as e:
        session.rollback()
        logger.warning(f"Employee identity backfill deferred: {e}")
    finally:
        session.close()


def get_db() -> Session:
    if _SessionLocal is None:
        init_db()
    return _SessionLocal()
