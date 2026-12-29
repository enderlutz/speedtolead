"""
Leads CRUD API.
"""
from __future__ import annotations
import uuid
import json
import logging
from datetime import datetime, timezone
from fastapi import APIRouter, HTTPException, Query, Depends, UploadFile, File, BackgroundTasks
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy.orm import defer
from database import get_db, Lead, Estimate, Message, Proposal, GhlFieldMapping, ScheduledJob, EstimatorVisit, JobAssignment, Employee, QuickbooksInvoice, LeadMeasurement
from sqlalchemy import func, or_
from services.estimator import calculate_estimate, parse_priority, determine_kanban_column
from services.activity_log import log_event
from services.email_fix import clean_email, valid_email
from services.service_area import service_area_for_zip
from api.permissions import require_perm
from services.ghl import get_conversations, get_conversation_messages, get_contact, update_opportunity_stage, upsert_contact, add_contact_note, delete_contact_note, get_opportunity, update_contact_custom_fields, update_contact_core_fields


# Custom-field estimate inputs that get mirrored to GHL on every lead save.
# `our_field_name` (left) must match what's set in the GHL Field Mapping
# settings UI. If a mapping is missing, that field silently stays in our DB
# only — admin can map it from Settings later.
# Note: zip_code and address aren't here — they live on GHL's NATIVE contact
# (postalCode / address1), not as custom fields, so they're pushed via the
# core-field helper below.
SYNC_FIELDS_TO_GHL = ("fence_height", "fence_age", "previously_stained", "service_timeline", "linear_feet", "additional_notes")


def _push_estimate_inputs_to_ghl(db, lead: Lead, form_data: dict) -> None:
    """Push the estimate-input fields back to GHL custom fields after a
    dashboard save. Best-effort — never fails the save itself.

    Logs WHY a push gets skipped (no contact_id / no mappings / unmapped
    field / empty value) so silent failures show up in Railway logs."""
    if not lead.ghl_contact_id:
        logging.getLogger(__name__).info(f"GHL push skipped for {lead.id}: no ghl_contact_id")
        return
    log = logging.getLogger(__name__)
    try:
        mappings = db.query(GhlFieldMapping).filter(
            GhlFieldMapping.our_field_name.in_(SYNC_FIELDS_TO_GHL)
        ).all()
        if not mappings:
            log.warning(f"GHL push skipped for {lead.id}: no GhlFieldMapping rows for {SYNC_FIELDS_TO_GHL} — admin needs to map these in Settings → GHL Fields")
            return
        mapped_names = {m.our_field_name for m in mappings if m.ghl_field_id}
        push: dict[str, str] = {}
        skipped: list[str] = []
        for m in mappings:
            if not m.our_field_name or not m.ghl_field_id:
                continue
            v = form_data.get(m.our_field_name)
            if v is None or v == "":
                skipped.append(f"{m.our_field_name}=empty")
                continue
            push[m.ghl_field_id] = str(v)
        unmapped = [f for f in SYNC_FIELDS_TO_GHL if f not in mapped_names]
        if unmapped:
            log.warning(f"GHL push for {lead.id}: these fields have no mapping and won't sync: {unmapped} — map them in Settings → GHL Fields")
        if push:
            ok = update_contact_custom_fields(lead.ghl_contact_id, push, location_id=lead.ghl_location_id or None)
            log.info(f"GHL push for {lead.id}: {'ok' if ok else 'FAILED'}, pushed={list(push.keys())}, skipped={skipped}")
        else:
            log.info(f"GHL push for {lead.id}: nothing to push, skipped={skipped}")
    except Exception as e:
        log.warning(f"GHL custom-field push for {lead.id} failed (non-fatal): {e}")
from api.auth import get_current_user, require_staff, require_admin
from api.divisions import get_division
from config import get_settings

router = APIRouter()
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_note_timestamp() -> str:
    """Friendly timestamp for GHL notes — central time, e.g. 'May 3, 2026 4:15pm'."""
    return datetime.now(timezone.utc).strftime("%B %d, %Y %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _add_badge_note(lead: Lead, badge_label: str, va_name: str, extra: str = "") -> str | None:
    """Append a GHL contact note recording a VA badge action. Returns the
    GHL note ID so the caller can store it on the lead and delete the note
    later if the badge is cleared. Best-effort — failures never raise."""
    if not lead.ghl_contact_id:
        return None
    body = f"{badge_label} — {va_name or 'Team'}, {_format_note_timestamp()}"
    if extra:
        body = f"{body}. {extra}"
    try:
        return add_contact_note(lead.ghl_contact_id, body, lead.ghl_location_id or None)
    except Exception as e:
        logger.warning(f"Badge GHL note failed for lead {lead.id}: {e}")
        return None


def _store_badge_note_id(form_data: dict, badge: str, note_id: str | None) -> None:
    """Stash the GHL note ID alongside the badge so we can delete the right
    note when the badge is cleared. Lives in form_data so no schema migration
    is needed; underscore prefix marks it as system-managed."""
    if note_id:
        form_data[f"_{badge}_note_id"] = note_id


class ColumnUpdate(BaseModel):
    kanban_column: str


class FormDataUpdate(BaseModel):
    form_data: dict
    # When set, recalc targets this specific estimate instead of "the latest
    # pending one." Used by the multi-estimate switcher on the lead detail
    # page so editing an old estimate doesn't accidentally hit a different
    # row. Estimate must belong to this lead and not be cancelled.
    estimate_id: str | None = None


class ContactUpdate(BaseModel):
    contact_name: str | None = None
    contact_phone: str | None = None
    contact_email: str | None = None
    address: str | None = None
    zip_code: str | None = None
    lead_source: str | None = None    # ad | referral | google_my_business | repeat_customer | other


class StageUpdate(BaseModel):
    stage_id: str


class ExportToV2(BaseModel):
    stage_id: str | None = None  # defaults to "New Lead" stage on the new pipeline


class BulkExportToV2(BaseModel):
    lead_ids: list[str]
    stage_id: str | None = None


# New GHL pipeline default landing stage ("New Lead")
V2_DEFAULT_STAGE_ID = "e77fa568-8dd1-4f66-83c3-fa70dbd4d570"


@router.get("/leads")
def list_leads(
    status: str | None = Query(None),
    kanban_column: str | None = Query(None),
    search: str | None = Query(None),
    location: str | None = Query(None),
    pipeline_version: str | None = Query(None),
    include_archived: bool = Query(False),
    division: str = Depends(get_division),
):
    db = get_db()
    try:
        # Defer the screenshot blob — to_dict() only flags whether it exists.
        q = db.query(Lead).options(defer(Lead.measurement_image_data))
        # Division scope (fence | brick) — the active dashboard division.
        q = q.filter(Lead.division == division)
        if status:
            q = q.filter(Lead.status == status)
        elif not include_archived:
            q = q.filter(Lead.status != "archived")
        if kanban_column:
            q = q.filter(Lead.kanban_column == kanban_column)
        if location:
            q = q.filter(Lead.location_label == location)
        if pipeline_version:
            q = q.filter(Lead.pipeline_version == pipeline_version)
        if search:
            pattern = f"%{search}%"
            q = q.filter(
                Lead.contact_name.ilike(pattern)
                | Lead.contact_phone.ilike(pattern)
                | Lead.address.ilike(pattern)
            )

        leads = q.order_by(Lead.created_at.desc()).all()
        return [lead.to_dict() for lead in leads]
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Autocomplete endpoints — lightweight, used by <CustomerSearchInput>
# ---------------------------------------------------------------------------
#
# These return minimal payloads (no BLOBs, no form_data, no estimates)
# so typeahead can fire on every keystroke without hammering the
# database. Used anywhere admin/VA picks a customer (reimbursements,
# time-log task allocations, manual sequence enrollment, etc.).

def _lean_lead_row(lead: Lead) -> dict:
    return {
        "id": lead.id,
        "contact_name": lead.contact_name or "",
        "contact_phone": lead.contact_phone or "",
        "contact_email": lead.contact_email or "",
        "address": lead.address or "",
        "zip_code": lead.zip_code or "",
        "status": lead.status or "",
        "kanban_column": lead.kanban_column or "",
        "location_label": lead.location_label or "",
    }


@router.get("/leads/search")
def search_leads(
    q: str = Query("", min_length=0, max_length=80),
    limit: int = Query(10, ge=1, le=25),
    include_archived: bool = Query(False),
):
    """Typeahead search for customer picker UIs. Matches name, phone,
    email, address (ilike substring on each). Returns at most `limit`
    rows ordered by most-recently-updated first so freshly-touched
    customers float to the top."""
    db = get_db()
    try:
        query = (
            db.query(Lead)
            .options(defer(Lead.measurement_image_data))
        )
        if not include_archived:
            query = query.filter(Lead.status != "archived")
        q = (q or "").strip()
        if q:
            pattern = f"%{q}%"
            query = query.filter(
                Lead.contact_name.ilike(pattern)
                | Lead.contact_phone.ilike(pattern)
                | Lead.contact_email.ilike(pattern)
                | Lead.address.ilike(pattern)
            )
        rows = (
            query.order_by(Lead.updated_at.desc().nullslast())
            .limit(limit)
            .all()
        )
        return {"results": [_lean_lead_row(l) for l in rows]}
    finally:
        db.close()


@router.get("/leads/recent")
def recent_leads(limit: int = Query(10, ge=1, le=25)):
    """Empty-state dropdown for the customer picker. Shows the most
    recently-updated leads so admin gets one-tap pick on the customers
    they've been working with today."""
    db = get_db()
    try:
        rows = (
            db.query(Lead)
            .options(defer(Lead.measurement_image_data))
            .filter(Lead.status != "archived")
            .order_by(Lead.updated_at.desc().nullslast())
            .limit(limit)
            .all()
        )
        return {"results": [_lean_lead_row(l) for l in rows]}
    finally:
        db.close()


# ── Lead Map (Company Map) ────────────────────────────────────────────────
# Sterling V2 pipeline stage IDs (mirror of frontend V2_STAGES) needed to
# classify a lead for the map. "pre" = not estimated yet (everything before
# ESTIMATE SENT); "sent" = estimate sent. Post-estimate stages aren't mapped.
_ESTIMATE_SENT_ID = "dc3600f2-009b-4075-95fa-786823131416"
_COMPLETED_IDS = {
    "c77b052f-845c-47e9-bba2-4cdba35a94d0",  # COMPLETED JOB - HAPPY CUSTOMER
    "5f2cea8e-1f10-411b-b5fd-fa7ffa40cdcc",  # COMPLETED JOB - UNHAPPY CUSTOMER
}
_PRE_ESTIMATE_IDS = {
    "e77fa568-8dd1-4f66-83c3-fa70dbd4d570",  # New Lead
    "616087fa-4144-454e-b3d3-ff3669cb9461",  # HOT LEAD_SEND ESTIMATE
    "86fd0197-38ee-4999-bd26-4cf175aeba6b",  # Address Follow Up
    "92585169-bbc1-42c5-945d-63caf780e0b1",  # Responded to Address Follow Up
}
# Closed-deal stages. Both are mapped so the owner can plan trips around
# closed work: "not scheduled" leads still need a job booked (shown in the
# map's side panel), "scheduled" leads carry a full job card on hover.
_CLOSED_NOT_SCHEDULED_ID = "bbebbdac-0011-4253-9ed7-65522bafde02"
_CLOSED_SCHEDULED_ID = "3eed5964-573f-445e-a181-1ee28068f066"
# B (STERLING) stage IDs folded into the map grouping so v2b leads bucket
# correctly. A's single-ID constants above are unchanged (other callers use them).
from services.pipeline_stages_b import (
    ESTIMATE_SENT_STAGE_ID_B as _B_SENT, COMPLETED_HAPPY_STAGE_ID_B as _B_CH,
    COMPLETED_UNHAPPY_STAGE_ID_B as _B_CU, CLOSED_SCHEDULED_STAGE_ID_B as _B_CS,
    CLOSED_NOT_SCHEDULED_STAGE_ID_B as _B_CNS,
)
_MAP_SENT_IDS = {_ESTIMATE_SENT_ID, _B_SENT}
_MAP_COMPLETED_IDS = _COMPLETED_IDS | {_B_CH, _B_CU}
_MAP_CLOSED_SCHEDULED_IDS = {_CLOSED_SCHEDULED_ID, _B_CS}
_MAP_CLOSED_NOT_SCHEDULED_IDS = {_CLOSED_NOT_SCHEDULED_ID, _B_CNS}
_MAP_PRE_ESTIMATE_IDS = _PRE_ESTIMATE_IDS | {
    "13dd5565-5d19-4ebd-bb84-5e57fdfc848e",  # New Lead (B)
    "3883dc86-e182-4633-9308-cbcc085abc02",  # HOT LEAD (B)
    "b382eea2-670c-4d3f-b2a1-a6053ce6e412",  # ESTIMATE SCHEDULED (B)
    "a17b60c4-ea92-4703-bdb2-d7de1661ba1a",  # No response to scheduling (B)
    "43a325dd-76ba-4aaf-aba1-f950ac2dd187",  # Address Follow Up (B)
    "a7f4039b-0425-492e-a50b-30bf37ad432f",  # Responded To ADDRESS Follow Up (B)
}
_MAP_GEOCODE_CAP = 30  # geocode at most N uncoordinated leads per request


def _in_home_region(lat, lng) -> bool:
    """Roughly within Texas. Cached coords outside this (e.g. an old New Jersey
    mis-geocode) are treated as invalid so they get re-geocoded."""
    return (
        lat is not None and lng is not None
        and 25.5 <= float(lat) <= 36.6 and -106.7 <= float(lng) <= -93.4
    )


@router.get("/maps-key")
def maps_browser_key(user: dict = Depends(require_staff)):
    """Just the browser Maps key, for any page that embeds a map.

    `/leads-map` also returns it, but that endpoint loads every v2 lead,
    lazily geocodes a capped batch and computes ZIP stats — far too much
    work (and geocoding quota) to spend on reading one string every time a
    lead page opens.
    """
    del user
    settings = get_settings()
    browser = (settings.google_maps_browser_key or "").strip()
    server = (settings.google_maps_api_key or "").strip()
    # Which key we fell back to, so a blank map can be diagnosed without
    # anyone reading the key itself. GOOGLE_MAPS_API_KEY is documented as
    # server-side only (config.py) — geocoding from our IP. Handing that to
    # a browser is the usual reason Google rejects it and the map stays grey,
    # and the fix is a separate GOOGLE_MAPS_BROWSER_KEY with HTTP-referrer
    # restrictions rather than loosening the server key.
    return {
        "maps_api_key": browser or server,
        "key_source": "browser_key" if browser else ("server_key" if server else "none"),
    }


@router.get("/maps-key/selftest")
def maps_key_selftest(user: dict = Depends(require_staff)):
    """Ask Google which Maps APIs this key is actually allowed to use.

    The three APIs here are enabled and billed separately, so the map
    rendering fine says nothing about whether a capture will work. Rather
    than guessing from a failed capture, this calls each one with a throwaway
    request and hands back Google's own words.

    Reports status and message per API, never the key.
    """
    del user
    settings = get_settings()
    server = (settings.google_maps_api_key or "").strip()
    browser = (settings.google_maps_browser_key or "").strip()

    checks: dict[str, dict] = {}

    def _probe(label: str, url: str, key: str, expect_image: bool) -> None:
        if not key:
            checks[label] = {"ok": False, "detail": "no key configured"}
            return
        try:
            import httpx
            with httpx.Client(timeout=15.0) as client:
                r = client.get(url)
            if expect_image:
                ctype = r.headers.get("content-type", "")
                ok = r.status_code == 200 and "image" in ctype and bool(r.content)
                checks[label] = {
                    "ok": ok,
                    "http": r.status_code,
                    # Google explains the refusal in the body on a 4xx.
                    "detail": "" if ok else (r.text or f"HTTP {r.status_code}")[:300],
                }
            else:
                body = r.json() if r.content else {}
                gstatus = str(body.get("status") or "")
                ok = r.status_code == 200 and gstatus == "OK"
                checks[label] = {
                    "ok": ok,
                    "http": r.status_code,
                    "google_status": gstatus,
                    "detail": "" if ok else str(body.get("error_message") or gstatus)[:300],
                }
        except Exception as e:
            checks[label] = {"ok": False, "detail": f"could not reach Google: {e}"[:300]}

    # Static Maps — what the Capture button needs, called from the server.
    _probe(
        "maps_static",
        "https://maps.googleapis.com/maps/api/staticmap"
        "?center=29.7604,-95.3698&zoom=18&size=100x100&maptype=satellite"
        f"&key={server or browser}",
        server or browser,
        expect_image=True,
    )
    # Geocoding — the auto-locate and the address search box.
    _probe(
        "geocoding",
        "https://maps.googleapis.com/maps/api/geocode/json"
        f"?address=1600+Amphitheatre+Parkway+Mountain+View+CA&key={browser or server}",
        browser or server,
        expect_image=False,
    )

    return {
        "key_source": "browser_key" if browser else ("server_key" if server else "none"),
        "has_separate_browser_key": bool(browser),
        "checks": checks,
        # Maps JavaScript API can only be verified in a browser — Google
        # rejects it via window.gm_authFailure, which the frontend hooks.
        "note": "Maps JavaScript API is checked in the browser, not here.",
    }


@router.get("/leads-map")
def lead_map(date: str | None = None, skip_geocode: bool = False, user: dict = Depends(require_staff)):
    """Data for the Company/Lead Map.
    - leads: every not-yet-estimated lead (colored by stage) plus estimate-sent
      leads, each with cached coords — ALWAYS returned so pins show before a
      day is picked. Un-geocoded leads are geocoded lazily (capped) + cached.
    - route_dates: days that have estimator estimates (populates the day dropdown).
    - stops: only when `date` is given — the estimator's visits for that date
      (red numbered pins + right-side list), in visiting order.
    Leads already shown as a stop are excluded so they aren't double-pinned."""
    from sqlalchemy import func
    settings = get_settings()
    # The Lead Map geocodes with the browser key (the one with Geocoding API
    # enabled), independent of the server GOOGLE_MAPS_API_KEY.
    map_key = settings.google_maps_browser_key or settings.google_maps_api_key
    db = get_db()
    try:
        # Days that have estimates → the dropdown options. Only today + future
        # (Central time) so the picker isn't cluttered with past routes.
        from zoneinfo import ZoneInfo
        today_ct = datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
        date_rows = (
            db.query(EstimatorVisit.visit_date, func.count(EstimatorVisit.id))
            .filter(EstimatorVisit.status != "canceled")
            .filter(EstimatorVisit.visit_date >= today_ct)
            .group_by(EstimatorVisit.visit_date)
            .order_by(EstimatorVisit.visit_date)
            .all()
        )
        route_dates = [{"date": d, "count": c} for d, c in date_rows if d]

        from services.geocoder import geocode_address

        # Stops for the picked day (if any). Geocode any stop missing coords
        # (older visits created before geocoding worked) and cache on the row.
        stops = []
        stop_lead_ids: set[str] = set()
        if date:
            visits = (
                db.query(EstimatorVisit)
                .filter(EstimatorVisit.visit_date == date, EstimatorVisit.status != "canceled")
                .order_by(EstimatorVisit.visit_order)
                .all()
            )
            for v in visits:
                if not _in_home_region(v.lat, v.lng) and (v.address or "").strip():
                    try:
                        geo = geocode_address(v.address, api_key=map_key)
                        if geo and geo.get("lat") and geo.get("lng"):
                            v.lat = float(geo["lat"])
                            v.lng = float(geo["lng"])
                            db.commit()
                    except Exception as e:
                        logger.warning(f"Map stop geocode failed for visit {v.id}: {e}")
            stop_lead_ids = {v.lead_id for v in visits if v.lead_id}
            stops = [{
                "lead_id": v.lead_id or "",
                "visit_order": v.visit_order or 0,
                "customer_name": v.customer_name or "",
                "address": v.address or "",
                "start_time": v.start_time or "",
                "lat": v.lat,
                "lng": v.lng,
            } for v in visits]

        # Paid customers, from the QuickBooks invoice mirror. A lead counts as a
        # paying customer once any invoice assigned to it has money paid against
        # it (paid OR partial). Summed per lead so a pin can show total paid.
        paid_rows = (
            db.query(QuickbooksInvoice.lead_id, func.sum(QuickbooksInvoice.amount_paid))
            .filter(QuickbooksInvoice.lead_id.isnot(None))
            .filter(QuickbooksInvoice.amount_paid > 0)
            .group_by(QuickbooksInvoice.lead_id)
            .all()
        )
        paid_by_lead: dict[str, float] = {lid: float(amt or 0) for lid, amt in paid_rows if lid}

        # Candidate leads: pre-estimate (incl. blank/unknown stage) + estimate-sent.
        # is_test.isnot(True) also keeps rows where is_test is NULL.
        rows = (
            db.query(Lead)
            .filter(Lead.pipeline_version.in_(["v2", "v2b"]), Lead.is_test.isnot(True))
            .all()
        )
        geocoded = 0            # geocode attempts this request
        geocode_ok = 0          # attempts that returned coords
        candidates = 0          # leads in a mappable stage with an address
        leads_out = []
        for lead in rows:
            if lead.id in stop_lead_ids:
                continue
            sid = lead.ghl_pipeline_stage_id or ""
            is_paid = lead.id in paid_by_lead
            if sid in _MAP_SENT_IDS:
                group = "sent"
            elif sid in _MAP_COMPLETED_IDS:
                group = "completed"
            elif sid in _MAP_CLOSED_SCHEDULED_IDS:
                group = "closed_scheduled"
            elif sid in _MAP_CLOSED_NOT_SCHEDULED_IDS:
                group = "closed_unscheduled"
            elif sid in _MAP_PRE_ESTIMATE_IDS or sid == "":
                group = "pre"
            elif is_paid:
                group = "other"   # keep paying customers on the map whatever stage they're in
            else:
                continue  # other post-estimate stage, not paid — not on this map
            if not (lead.address or "").strip():
                continue
            candidates += 1
            # Geocode when coords are missing OR outside Texas (a stale bad
            # geocode). Skipped during a backfill's live refresh (capped).
            if not _in_home_region(lead.lat, lead.lng) and not skip_geocode and geocoded < _MAP_GEOCODE_CAP:
                try:
                    geo = geocode_address(lead.address, lead.zip_code or "", api_key=map_key)
                    if geo and geo.get("lat") and geo.get("lng"):
                        lead.lat = float(geo["lat"])
                        lead.lng = float(geo["lng"])
                        db.commit()
                        geocode_ok += 1
                    geocoded += 1
                except Exception as e:
                    logger.warning(f"Map geocode for lead {lead.id} failed: {e}")
            if not _in_home_region(lead.lat, lead.lng):
                continue  # no/invalid coords — skip (warms up or stays hidden)
            leads_out.append({
                "id": lead.id,
                "contact_name": lead.contact_name or "",
                "address": lead.address or "",
                "lat": lead.lat,
                "lng": lead.lng,
                "stage_id": sid,
                "group": group,
                "pipeline_version": lead.pipeline_version or "",
                "paid": is_paid,
                "paid_amount": round(paid_by_lead.get(lead.id, 0)) if is_paid else 0,
            })

        # Signature-tier price for estimate-sent pins (shown on hover). Batch
        # the latest estimate per lead; round up to whole dollars like the
        # proposal (math.ceil), matching what the customer was quoted.
        sent_ids = [l["id"] for l in leads_out if l["group"] == "sent"]
        if sent_ids:
            import math
            sig: dict[str, int] = {}
            ests = (
                db.query(Estimate)
                .filter(Estimate.lead_id.in_(sent_ids))
                .order_by(Estimate.created_at.desc())
                .all()
            )
            for e in ests:
                if e.lead_id in sig:
                    continue  # first seen = latest (ordered desc)
                try:
                    tiers = json.loads(e.tiers) if isinstance(e.tiers, str) else (e.tiers or {})
                    s = float(tiers.get("signature") or 0)
                except (ValueError, TypeError):
                    s = 0
                if s > 0:
                    sig[e.lead_id] = math.ceil(s)
            for l in leads_out:
                if l["group"] == "sent" and l["id"] in sig:
                    l["signature_price"] = sig[l["id"]]

        # Full job card for Closed & Scheduled pins (shown on hover). Batch the
        # scheduled job per lead (latest, non-cancelled) plus its crew names.
        sched_ids = [l["id"] for l in leads_out if l["group"] == "closed_scheduled"]
        if sched_ids:
            job_by_lead: dict[str, ScheduledJob] = {}
            jobs = (
                db.query(ScheduledJob)
                .filter(ScheduledJob.lead_id.in_(sched_ids))
                .filter(ScheduledJob.status != "cancelled")
                .order_by(ScheduledJob.job_date.desc())
                .all()
            )
            for j in jobs:
                if j.lead_id not in job_by_lead:
                    job_by_lead[j.lead_id] = j  # first seen = latest date
            # Crew names, one query across all those jobs.
            crew_by_job: dict[str, list[str]] = {}
            job_ids = [j.id for j in job_by_lead.values()]
            if job_ids:
                assigns = (
                    db.query(JobAssignment.scheduled_job_id, Employee.display_name,
                             Employee.first_name, Employee.last_name)
                    .join(Employee, Employee.id == JobAssignment.employee_id)
                    .filter(JobAssignment.scheduled_job_id.in_(job_ids))
                    .all()
                )
                for job_id, disp, first, last in assigns:
                    name = (disp or f"{first or ''} {last or ''}").strip()
                    if name:
                        crew_by_job.setdefault(job_id, []).append(name)
            for l in leads_out:
                if l["group"] != "closed_scheduled":
                    continue
                j = job_by_lead.get(l["id"])
                if not j:
                    continue
                try:
                    price = float(j.closed_price or 0)
                except (ValueError, TypeError):
                    price = 0
                l["schedule"] = {
                    "job_date": j.job_date or "",
                    "arrival_time": j.arrival_time or "",
                    "package_tier": j.package_tier or "",
                    "color_choice": j.color_choice or "",
                    "closed_price": price,
                    "crew": crew_by_job.get(j.id, []),
                }

        # ZIP-code leaderboard: which ZIPs have produced the most paying
        # customers (and total revenue). Aggregated across ALL paid leads —
        # including any not pinned above (missing coords / v1) — so the ranking
        # is complete even when a pin can't render.
        zip_stats: list[dict] = []
        if paid_by_lead:
            zips = dict(
                db.query(Lead.id, Lead.zip_code)
                .filter(Lead.id.in_(list(paid_by_lead.keys())))
                .all()
            )
            from collections import defaultdict
            zc: dict[str, dict] = defaultdict(lambda: {"customers": 0, "total_paid": 0.0})
            for lid, amt in paid_by_lead.items():
                z = (zips.get(lid) or "").strip()[:5]
                if not z:
                    continue
                zc[z]["customers"] += 1
                zc[z]["total_paid"] += amt
            zip_stats = sorted(
                ({"zip": z, "customers": v["customers"], "total_paid": round(v["total_paid"])}
                 for z, v in zc.items()),
                key=lambda r: (-r["customers"], -r["total_paid"]),
            )

        return {
            "date": date or "",
            "maps_api_key": settings.google_maps_browser_key or settings.google_maps_api_key or "",
            "route_dates": route_dates,
            "stops": stops,
            "leads": leads_out,
            "paid_customers": len(paid_by_lead),
            "zip_stats": zip_stats,
            # Diagnostics — helps explain an empty map (0 pins).
            "diag": {
                "v2_rows": len(rows),
                "candidates": candidates,       # mappable stage + has address
                "returned": len(leads_out),     # ended up with coords
                "geocode_attempts": geocoded,
                "geocode_ok": geocode_ok,
                "has_key": bool(settings.google_maps_api_key or settings.google_maps_browser_key),
            },
        }
    finally:
        db.close()


# One-time background geocode of every mappable lead, so the whole map fills
# in one pass instead of 30-per-refresh. Progress is polled via -status.
_map_backfill = {"running": False, "total": 0, "done": 0, "ok": 0}


def _run_map_backfill(force: bool = False, limit: int | None = None):
    from services.geocoder import geocode_address
    map_key = get_settings().google_maps_browser_key or get_settings().google_maps_api_key
    db = get_db()
    try:
        rows = (
            db.query(Lead)
            .filter(Lead.pipeline_version.in_(["v2", "v2b"]), Lead.is_test.isnot(True))
            .all()
        )
        todo = []
        for lead in rows:
            sid = lead.ghl_pipeline_stage_id or ""
            mappable = (
                sid == _ESTIMATE_SENT_ID
                or sid in _COMPLETED_IDS
                or sid == _CLOSED_SCHEDULED_ID
                or sid == _CLOSED_NOT_SCHEDULED_ID
                or sid in _PRE_ESTIMATE_IDS
                or sid == ""
            )
            if not mappable or not (lead.address or "").strip():
                continue
            if not force and _in_home_region(lead.lat, lead.lng):
                continue  # already has valid Texas coords (force re-does all)
            todo.append(lead)
        # Newest leads first so fresh arrivals pin within one cycle even when a
        # backlog exists; limit caps how many we geocode per pass (auto loop).
        todo.sort(key=lambda l: l.created_at or "", reverse=True)
        if limit is not None:
            todo = todo[:limit]
        _map_backfill.update(total=len(todo), done=0, ok=0)
        for lead in todo:
            try:
                geo = geocode_address(lead.address, lead.zip_code or "", api_key=map_key)
                if geo and geo.get("lat") and geo.get("lng"):
                    lead.lat = float(geo["lat"])
                    lead.lng = float(geo["lng"])
                    db.commit()
                    _map_backfill["ok"] += 1
            except Exception as e:
                logger.warning(f"Backfill geocode failed for lead {lead.id}: {e}")
            _map_backfill["done"] += 1
    finally:
        db.close()
        _map_backfill["running"] = False


def auto_geocode_new_leads(limit: int = 150):
    """Periodic auto-pin: geocode any mappable lead still missing coords so new
    leads show on the map WITHOUT a manual re-sync. force=False means leads that
    already have valid coords are skipped, so steady state only touches new
    arrivals (newest first, capped per pass). Skips when a manual 'Re-geocode
    all' is already running to avoid double geocoding. Best-effort — the loop
    wrapper logs any error."""
    if _map_backfill["running"]:
        return
    _map_backfill.update(running=True, total=0, done=0, ok=0)
    _run_map_backfill(force=False, limit=limit)  # its finally clears running


@router.post("/leads-map/backfill")
def start_map_backfill(background_tasks: BackgroundTasks, force: bool = False, user: dict = Depends(require_staff)):
    """Kick off a background geocode of un-mapped leads (idempotent while
    running). force=true re-geocodes EVERY mappable lead, not just missing/
    out-of-region ones. Poll /leads-map/backfill-status for progress."""
    if _map_backfill["running"]:
        return {"status": "already_running", **_map_backfill}
    _map_backfill.update(running=True, total=0, done=0, ok=0)
    background_tasks.add_task(_run_map_backfill, force)
    return {"status": "started"}


@router.get("/leads-map/backfill-status")
def map_backfill_status(user: dict = Depends(require_staff)):
    return dict(_map_backfill)


_DEPOSIT_CENTS = 40000      # more than this paid = the whole job was paid, not just the $250


def _done_signals(db, ids) -> tuple[set, dict, dict]:
    """(leads with after photos, lead -> booked day, lead -> money paid in cents).
    Money is the largest single source (QuickBooks, Stripe/hand-marked, sale
    payments), never the sum, so one payment seen twice can't look like two."""
    from database import Booking, CompanyCamPhoto, CustomerPayment, QuickbooksInvoice, SalePayment
    from services.sale_lifecycle import COUNTED
    ids = list(ids)
    after: set = set()
    booked: dict = {}
    by_src: dict = {}

    def add(src, lid, cents):
        if lid:
            by_src.setdefault(lid, {}).setdefault(src, 0)
            by_src[lid][src] += int(cents or 0)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        after |= {r[0] for r in db.query(CompanyCamPhoto.lead_id).filter(
            CompanyCamPhoto.lead_id.in_(chunk), CompanyCamPhoto.section == "stain_after").distinct()}
        for b in db.query(Booking.lead_id, Booking.date).filter(Booking.lead_id.in_(chunk), Booking.status != "cancelled"):
            booked[b[0]] = max(booked.get(b[0], ""), b[1] or "")
        for lid, amt in db.query(QuickbooksInvoice.lead_id, QuickbooksInvoice.amount_paid).filter(
                QuickbooksInvoice.lead_id.in_(chunk), QuickbooksInvoice.amount_paid > 0):
            add("qb", lid, round(float(amt or 0) * 100))
        for lid, c in db.query(CustomerPayment.lead_id, CustomerPayment.amount_cents).filter(
                CustomerPayment.lead_id.in_(chunk), CustomerPayment.amount_cents > 0):
            add("cp", lid, c)
        for lid, c, r in db.query(SalePayment.lead_id, SalePayment.amount_cents, SalePayment.refunded_cents).filter(
                SalePayment.lead_id.in_(chunk), SalePayment.status.in_(COUNTED)):
            add("sp", lid, int(c or 0) - min(int(r or 0), int(c or 0)))
    return after, booked, {lid: max(v.values()) for lid, v in by_src.items()}


@router.get("/closed-jobs-map")
def closed_jobs_map(user: dict = Depends(require_staff)):
    """Closed jobs map (Alan, 2026-12-08): only customers who paid — the $250
    or the whole job — from any money source (sale_lifecycle.paid_lead_ids).
    Each pin says where the job stands (Alan, 2026-12-13: "paid needs a day
    doesn't make sense, those are completed jobs"):
      done   a job marked completed or its last date passed; after photos in;
             or the whole job paid (more than the deposit) with no day still ahead
      paid   paid, the job not done yet (a day ahead, or no day yet)
    Coords come from the lead, then the job; a few missing ones are geocoded
    per request (capped) and cached on the lead."""
    from zoneinfo import ZoneInfo
    from services.sale_lifecycle import paid_lead_ids
    from services.geocoder import geocode_address
    settings = get_settings()
    map_key = settings.google_maps_browser_key or settings.google_maps_api_key
    today = datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    db = get_db()
    try:
        ids = paid_lead_ids(db)
        leads = (db.query(Lead).filter(Lead.id.in_(ids), Lead.is_test.isnot(True)).all()) if ids else []
        jobs_by_lead: dict[str, list] = {}
        if ids:
            for j in (db.query(ScheduledJob)
                      .filter(ScheduledJob.lead_id.in_(ids), ScheduledJob.status != "cancelled").all()):
                jobs_by_lead.setdefault(j.lead_id, []).append(j)
        after, booked, paid_cents = _done_signals(db, ids)
        geocoded = 0
        missing = 0
        out = []
        for lead in leads:
            jobs = jobs_by_lead.get(lead.id, [])
            dates = sorted(((j.internal_job_date or j.job_date) or "") for j in jobs)
            last = dates[-1] if dates else ""
            booked_day = booked.get(lead.id, "")
            ahead = (last and last >= today) or (booked_day and booked_day >= today)
            if (any((j.status or "") == "completed" for j in jobs) or (last and last < today)
                    or lead.id in after
                    or (not ahead and paid_cents.get(lead.id, 0) > _DEPOSIT_CENTS)):
                group = "done"
            else:
                group = "paid"
            if not last and booked_day:
                dates, last = [booked_day], booked_day
            lat, lng = lead.lat, lead.lng
            if not _in_home_region(lat, lng):
                jl = next((j for j in jobs if _in_home_region(j.lat, j.lng)), None)
                if jl:
                    lat, lng = jl.lat, jl.lng
            if not _in_home_region(lat, lng) and (lead.address or "").strip() and geocoded < _MAP_GEOCODE_CAP:
                geocoded += 1
                try:
                    geo = geocode_address(lead.address, lead.zip_code or "", api_key=map_key)
                    if geo and geo.get("lat") and geo.get("lng"):
                        lead.lat, lead.lng = float(geo["lat"]), float(geo["lng"])
                        db.commit()
                        lat, lng = lead.lat, lead.lng
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"Closed-jobs map geocode for lead {lead.id} failed: {e}")
            if not _in_home_region(lat, lng):
                missing += 1
                continue
            upcoming = [d for d in dates if d >= today]
            out.append({
                "id": lead.id,
                "contact_name": lead.contact_name or "",
                "address": lead.address or "",
                "lat": lat,
                "lng": lng,
                "group": group,
                "job_date": (upcoming[0] if upcoming and group == "paid" else last),
            })
        return {"jobs": out, "paid_total": len(leads), "no_location": missing,
                "maps_api_key": map_key or ""}
    finally:
        db.close()


def _same_day_deliveries(db, lead_id: str) -> dict:
    """Return delivery state only, keyed by estimate and exact proposal link."""
    from database import SmsQueue

    rows = db.query(
        SmsQueue.estimate_id, SmsQueue.proposal_url, SmsQueue.status,
        SmsQueue.send_at, SmsQueue.sent_at,
    ).filter(SmsQueue.lead_id == lead_id, SmsQueue.send_before.isnot(None)).all()
    return {(m.estimate_id, m.proposal_url): {
        "status": m.status, "send_at": m.send_at, "sent_at": m.sent_at,
    } for m in rows}


@router.get("/leads/{lead_id}")
def get_lead(lead_id: str):
    db = get_db()
    try:
        lead = (
            db.query(Lead)
            .options(defer(Lead.measurement_image_data))
            .filter(Lead.id == lead_id)
            .first()
        )
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        # Mark as viewed on first open
        if not lead.viewed_at:
            lead.viewed_at = _now()
            db.commit()

        estimates = (
            db.query(Estimate)
            .filter(Estimate.lead_id == lead_id)
            .order_by(Estimate.created_at.desc())
            .all()
        )

        # Batch-fetch proposals for all estimates
        est_ids = [e.id for e in estimates]
        proposals = []
        if est_ids:
            proposals = db.query(Proposal).options(defer(Proposal.pdf_data)).filter(
                Proposal.estimate_id.in_(est_ids)
            ).order_by(Proposal.created_at).all()
        prop_map = {p.estimate_id: p.to_dict() for p in proposals}
        deliveries = _same_day_deliveries(db, lead_id) if proposals else {}

        est_list = []
        for e in estimates:
            ed = e.to_dict()
            prop = prop_map.get(e.id)
            if prop:
                ed["proposal_token"] = prop["token"]
                ed["proposal_status"] = prop["status"]
                ed["proposal_viewed_at"] = prop["first_viewed_at"]
                if deliveries:
                    from config import proposal_link
                    delivery = deliveries.get((e.id, proposal_link(prop["token"], lead.division)))
                    if delivery:
                        ed["same_day_sms"] = delivery
            est_list.append(ed)

        # A new or changed address is checked with Google the first time the
        # page opens (once per address), so a typo is caught before anyone
        # measures the wrong house (2026-12-18).
        try:
            from services import address_check
            if address_check.needs_check(lead):
                address_check.check(db, lead)
        except Exception:  # noqa: BLE001 - never break the page
            db.rollback()
            logger.exception("address check on open failed for %s", lead.id)

        result = lead.to_dict()
        result["estimates"] = est_list
        result["area"] = service_area_for_zip(lead.zip_code)

        # "Estimated in Person" — auto-detected from estimator activity (photos/
        # videos, recordings, or notes on this lead), with a manual override
        # that wins. form_data.estimated_in_person: bool = explicit override;
        # absent = fall back to auto-detection.
        from database import EstimatorPhoto, EstimatorRecording
        has_activity = bool(
            (lead.estimator_notes or "").strip()
            or db.query(EstimatorPhoto.id).filter(EstimatorPhoto.lead_id == lead_id).first()
            or db.query(EstimatorRecording.id).filter(EstimatorRecording.lead_id == lead_id).first()
        )
        fd = result.get("form_data")
        if isinstance(fd, str):
            try:
                fd = json.loads(fd or "{}")
            except (TypeError, ValueError):
                fd = {}
        if not isinstance(fd, dict):
            fd = {}
        manual = fd.get("estimated_in_person")
        result["estimated_in_person_auto"] = has_activity
        result["estimated_in_person"] = manual if isinstance(manual, bool) else has_activity

        # When the fence scope was first texted to the customer. The lead's
        # own stamp is wiped whenever the scope is redrawn, but each archived
        # version keeps the send time it had, so "was a scope ever sent"
        # needs both. Drives the "Scope sent" step of the customer journey.
        from database import FenceScopeVersion
        stamps = [lead.fence_scope_sent_at] + [
            r[0] for r in db.query(FenceScopeVersion.sent_at)
            .filter(FenceScopeVersion.lead_id == lead.id,
                    FenceScopeVersion.sent_at.isnot(None)).all()
        ]
        stamps = sorted(s for s in stamps if s)
        result["fence_scope_first_sent_at"] = stamps[0] if stamps else None
        # The latest, for a customer who came back: the journey restarts at
        # their new form fill, so "scope sent" means sent since then.
        result["fence_scope_last_sent_at"] = stamps[-1] if stamps else None

        # When they came in, and how many times. A refill restarts the
        # journey (services/intake.py), and the page needs to say so.
        try:
            from services.intake import intake_summary
            result["intake"] = intake_summary(db, lead)
        except Exception:
            logger.exception("intake summary failed for %s", lead.id)
            result["intake"] = None

        # Where they came from: website, which Facebook ad, called in…
        try:
            from database import Contact
            from services.lead_channel import LABELS, lead_channel
            crow = db.query(Contact).filter(Contact.lead_id == lead.id).first()
            ch = lead_channel(lead.lead_source, crow.channel if crow else "")
            result["source"] = {
                "channel": ch,
                "label": LABELS.get(ch, ch.replace("_", " ").title()),
                "campaign": (crow.ad_campaign or "") if crow else "",
                "ad_set": (crow.ad_set or "") if crow else "",
                "ad": (crow.ad_name or "") if crow else "",
            }
        except Exception:
            logger.exception("lead source failed for %s", lead.id)
            result["source"] = None

        # Where the job is, from Company Cam — read only, so opening a lead
        # never creates a Company Cam record. Drives the job row of the
        # customer journey: colour chosen, getting cleaned, getting stained.
        from database import CompanyCamJob, CompanyCamPhoto
        from sqlalchemy import func as _f
        photos = dict(
            db.query(CompanyCamPhoto.section, _f.count(CompanyCamPhoto.id))
            .filter(CompanyCamPhoto.lead_id == lead.id)
            .group_by(CompanyCamPhoto.section).all()
        )
        cc = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead.id).first()
        plan = []
        if cc:
            try:
                plan = json.loads(cc.color_plan_json or "[]") or []
            except (ValueError, TypeError):
                plan = []
        # The booking, the start, the finish and the invoice, from where they
        # live now (Alan, 2026-10-16): our booking invite, the crew's first
        # job photo, their "Job done" tap, and the Stripe pay links. The old
        # scheduled_jobs row is still read by the page as a fallback.
        from database import Booking, PayLink
        first_photo = (
            db.query(_f.min(CompanyCamPhoto.uploaded_at))
            .filter(CompanyCamPhoto.lead_id == lead.id,
                    CompanyCamPhoto.section != "fence_scope",
                    CompanyCamPhoto.uploaded_at != "")
            .scalar()
        )
        booking = (db.query(Booking).filter(Booking.lead_id == lead.id, Booking.status != "cancelled")
                   .order_by(Booking.created_at.desc()).first())
        links = db.query(PayLink).filter(PayLink.lead_id == lead.id).all()
        reserved = any(l.kind in ("deposit", "full") and l.status == "paid" for l in links)
        final = [l for l in links if l.kind in ("balance", "full", "done") and l.status != "void"]
        result["job_progress"] = {
            "photos": {k: int(v) for k, v in photos.items()},
            "color_rows": len(plan),
            "color_confirmed": sum(1 for r in plan if r.get("status") == "confirmed" and r.get("colors")),
            "final_color": (cc.final_color or "") if cc else "",
            "booking_date": booking.date if booking and booking.sent_at else "",
            "reserved": reserved,
            "started_at": first_photo or "",
            "completed_at": (cc.completed_at or "") if cc else "",
            "invoiced": bool(final),
            "invoice_paid": any(l.status == "paid" and l.kind in ("balance", "full", "done") for l in final),
        }

        # Since the estimate went out: are the follow-ups running, how many
        # automated texts went, how many calls were tried. Never blocks the
        # page — a failure here just leaves the block off.
        try:
            from services.followup_status import after_estimate
            result["after_estimate"] = after_estimate(db, lead)
        except Exception:
            logger.exception("after-estimate summary failed for %s", lead.id)
            result["after_estimate"] = None
        try:
            from services.followup_status import discovery_call
            result["discovery_call"] = discovery_call(db, lead)
        except Exception:
            logger.exception("discovery-call check failed for %s", lead.id)
            result["discovery_call"] = None
        return result
    finally:
        db.close()


@router.get("/leads/{lead_id}/nearby-jobs")
def get_nearby_jobs(
    lead_id: str,
    days: int = Query(14, ge=1, le=90),
    user: dict = Depends(get_current_user),
):
    """Sprint 3 T3.B — return scheduled jobs that would be route-stacked
    if this lead were booked. Two-tier ranking via services/geo.py:
    same ZIP first, then within ~15 mi.

    Window: today through `days` days ahead. Cancelled jobs excluded.

    Lazy-geocodes the lead's address on first call when no coords are
    saved — same pattern ScheduledJob uses. Falls back gracefully when
    geocoding is unavailable so the endpoint never breaks the page."""
    del user
    from services.geo import cluster_nearby_jobs
    from datetime import date as date_cls, timedelta

    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")

        # Lazy geocode — only fires when coords are missing AND address
        # is present. Best-effort: if geocoding fails we proceed with
        # zero coords; ZIP-match still works so same-ZIP jobs still
        # show up, distance just renders as null in the UI.
        if (not lead.lat or not lead.lng) and (lead.address or "").strip():
            try:
                from services.geocoder import geocode_address
                geo = geocode_address(lead.address, lead.zip_code or "")
                if geo and geo.get("lat") and geo.get("lng"):
                    lead.lat = float(geo["lat"])
                    lead.lng = float(geo["lng"])
                    lead.geocoded_at = datetime.now(timezone.utc).isoformat()
                    # If ZIP was missing on the lead but the geocoder
                    # discovered it from the formatted address, fill it
                    # in so future nearby-jobs calls hit ZIP tier 1.
                    if not (lead.zip_code or "").strip() and geo.get("zip_code"):
                        lead.zip_code = geo["zip_code"]
                    db.commit()
            except Exception as e:
                logger.warning(f"Lazy geocode for lead {lead_id} failed: {e}")

        today = date_cls.today().isoformat()
        end = (date_cls.today() + timedelta(days=days)).isoformat()

        # Candidate set: every non-cancelled job from today through the
        # window end. Small enough volume (~10/wk × 2 wk window = ~20
        # rows typical) that we don't need pagination.
        candidates = (
            db.query(ScheduledJob)
            .filter(ScheduledJob.job_date >= today)
            .filter(ScheduledJob.job_date <= end)
            .filter(ScheduledJob.status != "cancelled")
            .all()
        )

        nearby = cluster_nearby_jobs(
            target_lat=float(lead.lat or 0),
            target_lng=float(lead.lng or 0),
            target_zip=lead.zip_code or "",
            candidate_jobs=candidates,
        )

        return {
            "target": {
                "lead_id": lead.id,
                "zip_code": lead.zip_code or "",
                "lat": float(lead.lat or 0),
                "lng": float(lead.lng or 0),
                "address": lead.address or "",
            },
            "window_days": days,
            "nearby_jobs": nearby,
        }
    finally:
        db.close()


@router.post("/leads/{lead_id}/archive")
def archive_lead(lead_id: str):
    """Archive a lead — hides from kanban but keeps all data."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead.status = "archived"
        lead.kanban_column = "archived"
        lead.updated_at = _now()
        db.commit()
        log_event(lead_id, "lead_archived", f"Archived: {lead.contact_name}")
        return lead.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/unarchive")
def unarchive_lead(lead_id: str):
    """Restore an archived lead back to new_lead column."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead.status = "new"
        lead.kanban_column = "new_lead"
        lead.updated_at = _now()
        db.commit()
        return lead.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class StarredUpdate(BaseModel):
    starred: bool


@router.post("/leads/{lead_id}/starred")
def set_lead_starred(lead_id: str, body: StarredUpdate, user: dict = Depends(require_staff)):
    """Toggle a lead's 'top priority' star. Any staff member (incl. VAs) can
    click it right on the Hit List. Visual flag only (does not reorder any queue)."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead.starred = bool(body.starred)
        lead.updated_at = _now()
        db.commit()
        log_event(lead_id, "lead_starred", f"{'Starred' if body.starred else 'Unstarred'}: {lead.contact_name}")
        return lead.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class AddressCheckAction(BaseModel):
    action: str   # "use" = take Google's address, "keep" = what's on file is right


@router.post("/leads/{lead_id}/address-check")
def address_check_action(lead_id: str, body: AddressCheckAction, user: dict = Depends(require_staff)):
    """The lead page's "Did they mean ...?" box (Alan, 2026-12-18). "use" puts
    Google's address on the lead and the GHL contact and keeps what was typed;
    "keep" says the address on file is right and stops asking."""
    from services import address_check
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        actor = user.get("name") or user.get("sub") or "office"
        if body.action == "use":
            try:
                address_check.use_suggestion(db, lead, actor)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        elif body.action == "keep":
            address_check.keep_typed(db, lead, actor)
        else:
            raise HTTPException(status_code=400, detail="action is use or keep")
        lead.updated_at = _now()
        db.commit()
        log_event(lead_id, "address_check", f"{body.action} by {actor}: {lead.address} {lead.zip_code or ''}".strip())
        return lead.to_dict()
    finally:
        db.close()


@router.put("/leads/{lead_id}/column")
def update_kanban_column(lead_id: str, body: ColumnUpdate):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        lead.kanban_column = body.kanban_column
        lead.updated_at = _now()
        db.commit()
        return lead.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.put("/leads/{lead_id}/stage")
def update_pipeline_stage(lead_id: str, body: StageUpdate, user: dict = Depends(get_current_user)):
    """Update the v2 pipeline stage for a lead. Pushes back to GHL when the
    lead has a valid opportunity ID (i.e., was sourced from the new GHL account).
    Returns ghl_sync_status so the UI can surface rate-limit retries."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        lead.ghl_pipeline_stage_id = body.stage_id
        # A real stage change clears any dashboard-only Daily Task List overlay
        # (e.g. "waiting for updated estimate" no longer applies).
        lead.daily_task_status = ""
        lead.updated_at = _now()
        db.commit()

        # Mirror to GHL only if the opportunity belongs to the active account.
        # Exported v1 leads have ghl_opportunity_id cleared (old account creds dead).
        ghl_sync_status: str = "skipped_no_opportunity"
        if lead.ghl_opportunity_id:
            try:
                ok = update_opportunity_stage(lead.ghl_opportunity_id, body.stage_id, lead.ghl_location_id or None)
                ghl_sync_status = "synced" if ok else "deferred_rate_limit"
                if not ok:
                    logger.warning(f"GHL stage push for {lead_id} failed after retries — local saved, GHL will lag")
            except Exception as e:
                ghl_sync_status = "failed"
                logger.warning(f"Stage update saved locally but GHL push failed for {lead_id}: {e}")

        log_event(lead_id, "stage_changed", f"Stage → {body.stage_id}")
        # Audit trail for the Daily Task List owner-avatars + Activity tab.
        try:
            from services.pipeline_stages import STAGE_NAME_BY_ID
            from services.lead_activity import record_activity
            stage_name = STAGE_NAME_BY_ID.get(body.stage_id, "another stage")
            record_activity(lead_id, user, "stage_changed", f"Moved to {stage_name}")
        except Exception:
            pass
        out = lead.to_dict()
        out["ghl_sync_status"] = ghl_sync_status
        return out
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/export-to-v2/bulk")
def bulk_export_to_v2(body: BulkExportToV2):
    """Export many v1 leads to v2 in one shot. Continues past individual failures
    and reports per-lead success/failure so the user knows exactly what happened."""
    db = get_db()
    settings = get_settings()
    new_location_id = settings.ghl_location_id
    if not new_location_id:
        raise HTTPException(status_code=500, detail="GHL_LOCATION_ID not configured")

    target_stage = body.stage_id or V2_DEFAULT_STAGE_ID
    succeeded: list[str] = []
    failed: list[dict] = []

    try:
        for lead_id in body.lead_ids:
            lead = db.query(Lead).filter(Lead.id == lead_id).first()
            if not lead:
                failed.append({"lead_id": lead_id, "reason": "not found"})
                continue
            if lead.pipeline_version == "v2":
                failed.append({"lead_id": lead_id, "reason": "already on new pipeline"})
                continue

            new_contact_id = upsert_contact(
                location_id=new_location_id,
                name=lead.contact_name or "",
                phone=lead.contact_phone or "",
                email=lead.contact_email or "",
                address=lead.address or "",
                zip_code=lead.zip_code or "",
            )
            if not new_contact_id:
                failed.append({"lead_id": lead_id, "reason": "GHL upsert failed (missing phone/email?)", "name": lead.contact_name})
                continue

            lead.ghl_contact_id = new_contact_id
            lead.ghl_location_id = new_location_id
            lead.pipeline_version = "v2"
            lead.ghl_pipeline_stage_id = target_stage
            lead.ghl_opportunity_id = ""
            lead.updated_at = _now()
            db.commit()
            succeeded.append(lead_id)
            log_event(lead_id, "exported_to_v2",
                      f"Bulk-exported to new pipeline at stage {target_stage}; contact upserted as {new_contact_id}")

        return {"succeeded": succeeded, "failed": failed, "total": len(body.lead_ids)}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/export-to-v2")
def export_to_v2(lead_id: str, body: ExportToV2):
    """Move a v1 lead onto the new pipeline. Upserts the contact into the new
    GHL account so subsequent SMS/notes go to a contact the new account knows
    about — without this, send_sms would call the new account's API with the
    old account's contact ID and silently fail."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if lead.pipeline_version == "v2":
            raise HTTPException(status_code=400, detail="Lead is already on the new pipeline")

        settings = get_settings()
        new_location_id = settings.ghl_location_id
        if not new_location_id:
            raise HTTPException(status_code=500, detail="GHL_LOCATION_ID not configured")

        new_contact_id = upsert_contact(
            location_id=new_location_id,
            name=lead.contact_name or "",
            phone=lead.contact_phone or "",
            email=lead.contact_email or "",
            address=lead.address or "",
            zip_code=lead.zip_code or "",
        )
        if not new_contact_id:
            raise HTTPException(
                status_code=502,
                detail="Could not register contact in the new GHL account. Check that the contact has a phone or email, then try again.",
            )

        lead.ghl_contact_id = new_contact_id
        lead.ghl_location_id = new_location_id
        lead.pipeline_version = "v2"
        lead.ghl_pipeline_stage_id = body.stage_id or V2_DEFAULT_STAGE_ID
        # Old-account opportunity ID is invalid in the new account — clear it
        # so the kanban drag handler doesn't try to push updates to a dead opp.
        lead.ghl_opportunity_id = ""
        lead.updated_at = _now()
        db.commit()

        log_event(lead_id, "exported_to_v2",
                  f"Exported to new pipeline at stage {lead.ghl_pipeline_stage_id}; contact upserted as {new_contact_id}")
        return lead.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


class CustomerPricingUpdate(BaseModel):
    on: bool


# form_data flag: this lead's 10% was switched on by hand (an old customer),
# so it can be switched off again. Without it, a lead on the 10% is a new
# customer and stays locked on it.
BY_HAND_KEY = "customer_pricing_by_hand"


@router.put("/leads/{lead_id}/new-customer-pricing")
def set_new_customer_pricing(lead_id: str, body: CustomerPricingUpdate, user: dict = Depends(require_admin)):
    """Put one customer on (or off) new-customer pricing by hand (Alan,
    2026-11-20: an old customer who should get the 10% pricing too). New leads still get it automatically
    (services/new_pricing.py); this is the override for anyone already in the
    system. On = the current setting's percent (10 if the setting is off).

    Then the latest unsent estimate is recalculated the normal Save &
    Recalculate way, or, when every estimate was already sent, a fresh unsent
    one is started at the new price. Estimates already sent stay as they are."""
    from services.new_pricing import DEFAULT_PERCENT, percent_setting
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        before = float(lead.price_uplift_pct or 0)
        fd = lead.to_dict()["form_data"]
        # New customers who got it automatically are locked on it (Alan,
        # 2026-11-20: "they all got to be on the 10% pricing... we don't want
        # to bring their pricing down"). Only a by-hand switch can be undone.
        if not body.on and before > 0 and not fd.get(BY_HAND_KEY):
            raise HTTPException(status_code=400, detail="New customers stay on the 10% pricing. It can't be removed.")
        pct = (percent_setting(db) or DEFAULT_PERCENT) if body.on else 0.0
        if body.on and before > 0:
            pct = before  # already on (by hand or as a new customer): keep it
        if pct == before:
            return {"price_uplift_pct": pct, "changed": False}
        if body.on:
            fd[BY_HAND_KEY] = True
        else:
            fd.pop(BY_HAND_KEY, None)
        lead.form_data = json.dumps(fd)
        lead.price_uplift_pct = pct
        lead.updated_at = _now()
        db.commit()
    finally:
        db.close()

    who = user.get("name") or user.get("sub") or "Team"
    log_event(lead_id, "new_customer_pricing_on" if pct else "new_customer_pricing_off",
              f"{who} turned new-customer pricing {'on (+' + format(pct, 'g') + '%)' if pct else 'off'} by hand",
              {"before": before, "after": pct, "by": who})
    # Re-price with the new multiplier. The switch already saved, so a lead
    # with nothing to price (no form answers) still keeps the setting.
    try:
        update_form_data(lead_id, FormDataUpdate(form_data={}), user)
        recalculated = True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"New-customer pricing recalc for {lead_id} failed: {e}")
        recalculated = False
    return {"price_uplift_pct": pct, "changed": True, "recalculated": recalculated}


@router.put("/leads/{lead_id}/form-data")
def update_form_data(lead_id: str, body: FormDataUpdate, user: dict = Depends(get_current_user)):
    """Update lead form data and recalculate estimate."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        # Merge form data
        existing_fd = lead.to_dict()["form_data"]
        prev_confidence = str(existing_fd.get("confidence", ""))
        merged = {**existing_fd, **body.form_data}
        # Keep the customer's own height answer before the estimator's value
        # replaces it (Alan, 2026-11-13: a 6.5 ft fence went out at 6 ft), so
        # the estimator always shows what they said.
        said = str(existing_fd.get("fence_height") or "").strip()
        if "customer_fence_height" not in existing_fd and said and not said.lower().startswith(("didn", "not sure")):
            merged["customer_fence_height"] = said
        new_confidence = str(merged.get("confidence", ""))
        confidence_became_low = (new_confidence == "60" and prev_confidence != "60")

        zip_code = body.form_data.get("zip_code") or lead.zip_code or ""

        # Recalculate estimate
        from services.new_pricing import multiplier
        low, high, breakdown, meta = calculate_estimate(lead.service_type, merged, zip_code, multiplier(lead))
        priority = meta.get("priority") or parse_priority(str(merged.get("service_timeline", "")))
        approval_status = meta.get("approval_status", "red")
        approval_reason = meta.get("approval_reason", "")
        kanban_col = determine_kanban_column(
            {**merged, "address": lead.address}, approval_status, zip_code, approval_reason
        )

        # Update lead
        lead.form_data = json.dumps(merged)
        lead.priority = priority
        lead.kanban_column = kanban_col
        lead.status = "estimated" if low > 0 else lead.status
        lead.updated_at = _now()
        if body.form_data.get("zip_code"):
            lead.zip_code = body.form_data["zip_code"]
        if body.form_data.get("address"):
            lead.address = body.form_data["address"]

        # Update or create estimate. With multi-estimate support, the caller
        # can pin to a specific estimate via body.estimate_id; otherwise we
        # fall back to the legacy "latest pending or create new" path.
        estimate = None
        if body.estimate_id:
            estimate = (
                db.query(Estimate)
                .filter(Estimate.id == body.estimate_id, Estimate.lead_id == lead_id)
                .first()
            )
            if not estimate:
                raise HTTPException(status_code=404, detail="Estimate not found on this lead")
            if estimate.status == "sent":
                raise HTTPException(
                    status_code=400,
                    detail="This estimate has already been sent. Cancel it first or click 'New estimate' to start a fresh one.",
                )
        else:
            estimate = (
                db.query(Estimate)
                .filter(Estimate.lead_id == lead_id, Estimate.status == "pending")
                .order_by(Estimate.created_at.desc())
                .first()
            )

        now = _now()
        # When this estimate was last saved, for an estimate that's never
        # sent (Company Cam names it "Not sent · saved Oct 15").
        meta = {**meta, "saved_at": now}
        if estimate:
            estimate.inputs = json.dumps({**merged, **{f"_{k}": v for k, v in meta.items()}})
            estimate.breakdown = json.dumps(breakdown)
            estimate.estimate_low = low
            estimate.estimate_high = high
            estimate.tiers = json.dumps(meta.get("tiers", {}))
            estimate.approval_status = approval_status
            estimate.approval_reason = meta.get("approval_reason", "")
        else:
            import uuid
            estimate = Estimate(
                id=str(uuid.uuid4()),
                lead_id=lead_id,
                service_type=lead.service_type,
                status="pending",
                inputs=json.dumps({**merged, **{f"_{k}": v for k, v in meta.items()}}),
                breakdown=json.dumps(breakdown),
                estimate_low=low,
                estimate_high=high,
                tiers=json.dumps(meta.get("tiers", {})),
                approval_status=approval_status,
                approval_reason=meta.get("approval_reason", ""),
                created_at=now,
            )
            db.add(estimate)

        db.commit()

        # Phase 2D: version history (only with estimate_versions_on, or an
        # open estimate correction). Never raises, never changes the estimate.
        from services.estimate_quality import snapshot_if_on
        snapshot_if_on(db, estimate, actor=(user.get("sub") if isinstance(user, dict) else "") or "",
                       reason="saved")

        # A booked job's traced runs follow a scope change: a side added
        # inside/outside counts that side again, a side taken off stops counting.
        if "fence_sides" in body.form_data:
            try:
                from api.company_cam import sync_runs_to_sides
                from database import CompanyCamJob
                cj = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead_id).first()
                if cj and sync_runs_to_sides(db, cj, lead):
                    db.commit()
            except Exception:
                logger.exception("runs follow sides failed for %s", lead_id)
                db.rollback()

        # Phase 4: mirror estimate-input fields back to GHL custom fields
        _push_estimate_inputs_to_ghl(db, lead, merged)

        # Mirror zip_code (and address if present in form) to GHL's native
        # contact fields — these aren't custom fields in GHL so they don't
        # go through the field-mapping system. Pushed unconditionally when
        # the form carries the value (PUT is idempotent, so re-pushing the
        # same value is harmless).
        if lead.ghl_contact_id:
            core_push: dict[str, str] = {}
            form_zip = (body.form_data.get("zip_code") or "").strip()
            form_addr = (body.form_data.get("address") or "").strip()
            if form_zip:
                core_push["zip_code"] = form_zip
            if form_addr:
                core_push["address"] = form_addr
            if core_push:
                try:
                    ok = update_contact_core_fields(
                        lead.ghl_contact_id,
                        location_id=lead.ghl_location_id or None,
                        **core_push,
                    )
                    logger.info(f"GHL core push (zip/addr) for {lead.id}: {'ok' if ok else 'FAILED'}, fields={list(core_push.keys())}")
                except Exception as e:
                    logger.warning(f"GHL core-field push (zip/addr) for {lead.id} failed (non-fatal): {e}")

        log_event(lead_id, "estimate_recalculated",
                  f"Recalculated: ${low:.0f} | {approval_status}",
                  {"tiers": meta.get("tiers", {}), "approval_status": approval_status})

        if confidence_became_low:
            confidence_note = merged.get("confidence_note", "")
            extra = f"Reason: {confidence_note}" if confidence_note else ""
            note_id = _add_badge_note(lead, "Not Confident", user.get("name", "Team"), extra)
            if note_id:
                _store_badge_note_id(merged, "not_confident", note_id)
                lead.form_data = json.dumps(merged)
                db.commit()

        # Notify Alan if VA is not confident
        if "not confident" in approval_reason.lower():
            try:
                from config import get_settings
                settings = get_settings()
                confidence_note = merged.get("confidence_note", "")
                msg = (
                    f"VA not confident: {lead.contact_name} — {lead.address or 'No address'}\n"
                    f"Reason: {confidence_note or 'No reason given'}\n"
                    f"View: {settings.frontend_url}/leads/{lead_id}"
                )
                if settings.owner_ghl_contact_id:
                    from services.ghl import send_sms
                    send_sms(settings.owner_ghl_contact_id, msg)
                    log_event(lead_id, "not_confident_alert", f"Alan notified: {confidence_note}")
            except Exception as e:
                logger.error(f"Failed to notify Alan about not-confident lead: {e}")

        result = lead.to_dict()
        result["estimate"] = estimate.to_dict()
        return result

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Failed to update form data for {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# ─── Multi-estimate: create another pending estimate on a lead ─────────
# "New estimate". Nearly always the same house: the scope of work
# changed, or the first estimate was off, so a fresh one is started from the
# latest estimate's inputs (sent or pending) rather than blank.

@router.post("/leads/{lead_id}/estimates/new")
def create_new_estimate(lead_id: str, user: dict = Depends(get_current_user)):
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        # Clone inputs from the most recent estimate so the VA can tweak from
        # there, rather than starting blank. Falls back to lead.form_data if
        # there are no prior estimates.
        latest = (
            db.query(Estimate)
            .filter(Estimate.lead_id == lead_id)
            .order_by(Estimate.created_at.desc())
            .first()
        )

        if latest:
            seed_inputs = latest.inputs or "{}"
            seed_breakdown = latest.breakdown or "[]"
            seed_low = latest.estimate_low or 0.0
            seed_high = latest.estimate_high or 0.0
            seed_tiers = latest.tiers or "{}"
            seed_approval_status = latest.approval_status or "red"
            seed_approval_reason = latest.approval_reason or ""
        else:
            # Bootstrap from the lead's form_data
            seed_inputs = lead.form_data or "{}"
            seed_breakdown = "[]"
            seed_low = 0.0
            seed_high = 0.0
            seed_tiers = "{}"
            seed_approval_status = "red"
            seed_approval_reason = "No prior estimate to clone from"

        new = Estimate(
            id=str(uuid.uuid4()),
            lead_id=lead_id,
            service_type=lead.service_type,
            status="pending",
            inputs=seed_inputs,
            breakdown=seed_breakdown,
            estimate_low=seed_low,
            estimate_high=seed_high,
            tiers=seed_tiers,
            approval_status=seed_approval_status,
            approval_reason=seed_approval_reason,
            created_at=_now(),
        )
        db.add(new)
        db.commit()
        log_event(lead_id, "estimate_created", "New estimate slot created (multi-estimate)")
        return new.to_dict()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/ask-address")
def ask_for_address(lead_id: str, user: dict = Depends(get_current_user)):
    """Send SMS to customer asking for address, notify Alan, move to no_address column."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if lead.pipeline_version == "v1":
            raise HTTPException(
                status_code=400,
                detail="This lead is on the legacy GHL pipeline. Export it to the new pipeline before sending — the old GHL account is no longer reachable for SMS.",
            )

        # The Ask-for-Address button's ONLY external effect is the GHL tag —
        # GHL's own automations handle the customer messaging from there. We
        # deliberately send no SMS (to the customer or Alan) and write no GHL
        # notes of our own, so the dashboard never oversteps their automations.
        # Sterling Leads A gets exactly "asking-for-address"; B (STERLING)
        # leads use their own tag (exact lowercase spelling) so Alan's
        # B-side address automation fires instead.
        #
        # The tag is the button's whole job, so if it doesn't land we say so
        # and leave the lead un-asked — it used to report "Tagged" and lock
        # the button even when GHL had refused.
        # Sales sprint (WS-BE3): a dashboard-owned lead never gets the GHL tag
        # (it would start GHL's P03). It moves to info_needed instead, which
        # enrolls the dashboard's Sequence A to ask for the address.
        if (lead.sales_owner or "ghl") == "dashboard":
            from services.sales_stage import mark_info_needed
            actor = (user or {}).get("sub") or (user or {}).get("name") or "staff"
            moved = mark_info_needed(db, lead, actor=actor, reason="asked for address")
            lead.kanban_column = "no_address"
            existing_fd = lead.to_dict()["form_data"]
            existing_fd["address_action"] = "asked_for_address"
            existing_fd["address_asked_at"] = _now()
            existing_fd["address_asked_by"] = (user or {}).get("name") or (user or {}).get("sub") or ""
            lead.form_data = json.dumps(existing_fd)
            lead.updated_at = _now()
            db.commit()
            log_event(lead_id, "address_requested",
                      "Asked for address (dashboard follow-up, no GHL tag)"
                      + ("" if moved else f" — stage stayed {lead.sales_stage or 'blank'}"))
            return {"status": "ok", "tagged": False, "tag": "", "sales_stage": lead.sales_stage}

        if not lead.ghl_contact_id:
            raise HTTPException(status_code=400, detail="This lead has no GHL contact, so there's nothing to tag.")
        addr_tag = "asking for address sterling" if lead.pipeline_version == "v2b" else "asking-for-address"
        try:
            from services.ghl import add_contact_tag
            tagged = add_contact_tag(lead.ghl_contact_id, addr_tag, lead.ghl_location_id or None)
        except Exception as e:
            logger.warning(f"{addr_tag} tag failed for lead {lead_id}: {e}")
            tagged = False
        if not tagged:
            raise HTTPException(status_code=502, detail=f"GHL didn't accept the '{addr_tag}' tag. Nothing was changed — try again.")

        # Local dashboard state only (nothing here touches GHL): move to the
        # Asking-for-Address column and remember the button was pressed so it
        # shows "Asked" and can't re-fire the automation.
        lead.kanban_column = "no_address"
        existing_fd = lead.to_dict()["form_data"]
        existing_fd["address_action"] = "asked_for_address"
        # When and who, so the lead page can say "following up since …".
        existing_fd["address_asked_at"] = _now()
        existing_fd["address_asked_by"] = (user or {}).get("name") or (user or {}).get("sub") or ""
        lead.form_data = json.dumps(existing_fd)
        lead.updated_at = _now()
        db.commit()

        log_event(lead_id, "address_requested", f"'{addr_tag}' tag added for {lead.contact_name}")
        return {"status": "ok", "tagged": True, "tag": addr_tag}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/new-build")
def new_build(lead_id: str, user: dict = Depends(get_current_user)):
    """Send SMS for new build (can't measure from satellite), notify Alan."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if lead.pipeline_version == "v1":
            raise HTTPException(
                status_code=400,
                detail="This lead is on the legacy GHL pipeline. Export it to the new pipeline before sending — the old GHL account is no longer reachable for SMS.",
            )

        from config import get_settings
        from services.ghl import send_sms
        settings = get_settings()

        first_name = (lead.contact_name or "").split()[0].title() if lead.contact_name else "there"

        # SMS to customer
        customer_msg = (
            f"Hey {first_name}! Google Earth hasn't updated your property yet (new construction). "
            f"Could you send us a few photos of your fence, or we can schedule a quick visit to measure?"
        )
        sms_sent = False
        if lead.ghl_contact_id:
            sms_sent = send_sms(lead.ghl_contact_id, customer_msg, lead.ghl_location_id or None)

        # SMS to Alan
        if settings.owner_ghl_contact_id:
            alan_msg = (
                f"New build — can't measure: {lead.contact_name or 'Unknown'}\n"
                f"View: {settings.frontend_url}/leads/{lead.id}"
            )
            send_sms(settings.owner_ghl_contact_id, alan_msg)

        # Move to no_address + tag
        lead.kanban_column = "no_address"
        existing_fd = lead.to_dict()["form_data"]
        existing_fd["address_action"] = "new_build"
        lead.form_data = json.dumps(existing_fd)
        lead.updated_at = _now()
        db.commit()

        log_event(lead_id, "new_build", f"New build SMS sent to {lead.contact_name}")
        note_id = _add_badge_note(lead, "New Build", user.get("name", "Team"))
        if note_id:
            _store_badge_note_id(existing_fd, "new_build", note_id)
            lead.form_data = json.dumps(existing_fd)
            db.commit()

        return {"status": "ok", "sms_sent": sms_sent}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


DECLINE_REASON_PRESETS = {
    "too_expensive": "Too Expensive / Over Budget",
    "competitor": "Went with a Competitor",
    "diy": "Decided to DIY",
    "postponed": "Postponed (Try Again Later)",
    "ghosted": "Customer Ghosted After Estimate",
    "not_interested": "No Longer Interested",
    "bad_timing": "Bad Timing (Weather, Season)",
    "unclear": "Reason Unclear / Customer Didn't Say",
    "other": "Other",
}


class DeclineReasonsBody(BaseModel):
    reasons: list[str]  # preset keys, in rank order (index 0 = top reason)
    other_text: str = ""


@router.get("/leads/{lead_id}/objections")
def list_objections(lead_id: str, user: dict = Depends(get_current_user)):
    """Objections the scanner found for this customer, oldest first. Removed
    ones are left out."""
    from database import LeadObjection
    from services.objections import CATEGORIES
    db = get_db()
    try:
        rows = (
            db.query(LeadObjection)
            .filter(LeadObjection.lead_id == lead_id, LeadObjection.removed_at.is_(None))
            .order_by(LeadObjection.said_at)
            .all()
        )
        return {
            "objections": [r.to_dict() for r in rows],
            "categories": {k: {"label": v[0], "winnable": v[1]} for k, v in CATEGORIES.items()},
        }
    finally:
        db.close()


@router.post("/leads/{lead_id}/objections/scan")
def scan_objections(lead_id: str, user: dict = Depends(get_current_user)):
    """Read this customer's whole history now. The background scanner only
    reads conversations from after it went live, so this is how an older
    customer gets scanned. Each text and call is still read only once."""
    from services.objections import scan_lead
    settings = get_settings()
    if not settings.anthropic_api_key:
        raise HTTPException(status_code=503, detail="AI is not configured on the server")
    db = get_db()
    try:
        return scan_lead(db, lead_id)
    except Exception as e:
        db.rollback()
        logger.exception("manual objection scan failed")
        raise HTTPException(status_code=502, detail=f"Scan failed: {e}")
    finally:
        db.close()


@router.delete("/leads/{lead_id}/objections/{objection_id}")
def remove_objection(lead_id: str, objection_id: str, user: dict = Depends(get_current_user)):
    """A rep removes a wrong tag. Kept as removed, so a rescan won't add it back."""
    from database import LeadObjection
    db = get_db()
    try:
        row = db.query(LeadObjection).filter(
            LeadObjection.id == objection_id, LeadObjection.lead_id == lead_id).first()
        if not row:
            raise HTTPException(status_code=404, detail="Objection not found")
        row.removed_at = _now()
        row.removed_by = (user or {}).get("name") or (user or {}).get("sub") or ""
        db.commit()
        return {"ok": True}
    finally:
        db.close()


class GoogleReviewBody(BaseModel):
    left: bool


@router.put("/leads/{lead_id}/google-review")
def set_google_review(lead_id: str, body: GoogleReviewBody, user: dict = Depends(get_current_user)):
    """Mark whether the customer left a Google review — the last step of the
    customer journey. Nothing in the app can see Google reviews, so a person
    marks it.

    Deliberately not routed through PUT /form-data: that endpoint re-prices
    the latest pending estimate (and creates one when none is pending), which
    must never happen because somebody ticked a box about a review."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        fd = lead.to_dict()["form_data"]
        if body.left:
            fd["google_review_left_at"] = fd.get("google_review_left_at") or _now()
            fd["google_review_marked_by"] = (user or {}).get("name") or (user or {}).get("sub") or ""
        else:
            fd.pop("google_review_left_at", None)
            fd.pop("google_review_marked_by", None)
        lead.form_data = json.dumps(fd)
        lead.updated_at = _now()
        db.commit()
        return {"google_review_left_at": fd.get("google_review_left_at")}
    finally:
        db.close()


@router.post("/leads/{lead_id}/decline-reasons")
def set_decline_reasons(lead_id: str, body: DeclineReasonsBody, user: dict = Depends(get_current_user)):
    """Capture WHY a deal was lost. Multi-select with rank order. The first
    reason in the list is the primary; subsequent are secondary/tertiary.
    Writes a contextual GHL note for owner-side history."""
    # Validate reasons
    for r in body.reasons:
        if r not in DECLINE_REASON_PRESETS:
            raise HTTPException(status_code=400, detail=f"Unknown reason: {r}")
    if "other" in body.reasons and not body.other_text.strip():
        raise HTTPException(status_code=400, detail="Please describe the 'Other' reason")

    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        existing_fd = lead.to_dict()["form_data"]
        existing_fd["decline_reasons"] = body.reasons
        existing_fd["decline_other_text"] = body.other_text.strip() if "other" in body.reasons else ""
        existing_fd["declined_at"] = _now()
        existing_fd.pop("decline_skipped", None)

        # Compose the GHL note: numbered rank order
        labeled = []
        for i, r in enumerate(body.reasons, 1):
            label = DECLINE_REASON_PRESETS[r]
            if r == "other" and body.other_text.strip():
                label = f"Other: {body.other_text.strip()}"
            labeled.append(f"{i}) {label}")
        note_body = f"Declined: {' | '.join(labeled)} — {user.get('name', 'Team')}, {_format_note_timestamp()}"

        old_note_id = existing_fd.pop("_decline_reasons_note_id", None)
        if old_note_id and lead.ghl_contact_id:
            try:
                delete_contact_note(lead.ghl_contact_id, old_note_id, lead.ghl_location_id or None)
            except Exception:
                pass

        if lead.ghl_contact_id:
            try:
                new_note_id = add_contact_note(lead.ghl_contact_id, note_body, lead.ghl_location_id or None)
                if new_note_id:
                    existing_fd["_decline_reasons_note_id"] = new_note_id
            except Exception as e:
                logger.warning(f"Decline-reasons GHL note failed for lead {lead.id}: {e}")

        lead.form_data = json.dumps(existing_fd)
        lead.updated_at = _now()
        db.commit()

        # The lost event. Until now this capture wrote nothing but a mutable
        # JSON blob and a GHL note, so the lost-reason report had to load
        # every lead and json.loads it — and only 4 leads in history had one
        # recorded at all. Reasons stay rank-ordered: index 0 is primary.
        try:
            from services import sales_events
            sales_events.record(
                sales_events.LOST, lead.id, user,
                detail={
                    "reasons": body.reasons,
                    "primary_reason": (body.reasons[0] if body.reasons else ""),
                    "other_text": existing_fd.get("decline_other_text", ""),
                },
                occurred_at=existing_fd.get("declined_at"),
                # One lost record per lead. Re-ranking the reasons corrects
                # the same loss rather than creating a second one.
                dedupe_key=f"lost:{lead.id}",
            )
        except Exception:
            logger.exception("Could not record lost funnel event (non-fatal)")

        try:
            from services.event_bus import publish
            publish("lead_updated", {"lead_id": lead.id})
        except Exception:
            pass

        return {"status": "ok", "reasons": body.reasons}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/{lead_id}/decline-skipped")
def skip_decline_reasons(lead_id: str, user: dict = Depends(get_current_user)):
    """Mark the decline-reasons modal as skipped so the auto-popup doesn't
    nag the VA every time they open the lead. Manual button stays available."""
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        existing_fd = lead.to_dict()["form_data"]
        existing_fd["decline_skipped"] = True
        lead.form_data = json.dumps(existing_fd)
        db.commit()
        return {"status": "ok"}
    finally:
        db.close()


# NOTE: deliberately NOT under /leads/{...}. The dynamic /leads/{lead_id}
# route is declared earlier in this file and will swallow any /leads/<x>
# request, returning 404 "Lead not found" — which is what was breaking the
# decline-reasons modal (empty preset list, so the picker looked blank).
@router.get("/lead-decline-reason-presets")
def get_decline_reason_presets():
    """Frontend uses this to render the picker without hardcoding labels."""
    return [{"key": k, "label": v} for k, v in DECLINE_REASON_PRESETS.items()]


@router.post("/leads/{lead_id}/resync-stage")
def resync_stage_from_ghl(lead_id: str, user: dict = Depends(get_current_user)):
    """One-shot manual stage re-sync. Fetches the lead's current opportunity
    directly from GHL and overwrites our ghl_pipeline_stage_id. Useful when
    the 60s poller missed a transition (rate limit, transient error, etc.)."""
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if not lead.ghl_opportunity_id:
            raise HTTPException(status_code=400, detail="Lead has no GHL opportunity ID — can't fetch from GHL")

        opp = get_opportunity(lead.ghl_opportunity_id, lead.ghl_location_id or None)
        if not opp:
            raise HTTPException(status_code=502, detail="GHL didn't return the opportunity. The contact or opportunity may have been deleted in GHL.")

        ghl_stage_id = opp.get("pipelineStageId") or opp.get("stage_id") or ""
        if not ghl_stage_id:
            raise HTTPException(status_code=502, detail="GHL opportunity has no pipelineStageId in the response")

        old_stage = lead.ghl_pipeline_stage_id
        if old_stage == ghl_stage_id:
            return {"status": "ok", "changed": False, "stage_id": ghl_stage_id}

        lead.ghl_pipeline_stage_id = ghl_stage_id
        lead.updated_at = _now()
        db.commit()

        try:
            from services.event_bus import publish
            publish("lead_updated", {"lead_id": lead.id})
        except Exception:
            pass

        return {"status": "ok", "changed": True, "stage_id": ghl_stage_id, "previous_stage_id": old_stage}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.post("/leads/backfill-dashboard-link-notes")
def backfill_dashboard_link_notes(
    pipeline_version: str = Query("v2"),
    user: dict = Depends(get_current_user),
):
    """One-shot backfill: pin a Dashboard hyperlink note to the GHL contact
    for every lead that doesn't have one yet. Idempotent — leads with the
    `_dashboard_link_pinned` flag in form_data are skipped, so re-running
    won't create duplicates."""
    import time as _time
    del user  # auth only
    settings = get_settings()
    db = get_db()
    try:
        q = db.query(Lead).filter(
            Lead.pipeline_version == pipeline_version,
            Lead.ghl_contact_id != "",
            Lead.ghl_contact_id.isnot(None),
            Lead.is_test.is_(False),
            Lead.status != "archived",
        )
        leads = q.all()

        succeeded = 0
        failed = 0
        skipped = 0
        first = True
        for lead in leads:
            fd = lead.to_dict()["form_data"]
            if fd.get("_dashboard_link_pinned"):
                skipped += 1
                continue
            # Throttle to stay well under GHL's ~100 req / 10s rate limit.
            # add_contact_note also retries on 429 internally as a safety net.
            if not first:
                _time.sleep(0.25)
            first = False
            link = f"{settings.frontend_url}/leads/{lead.id}"
            try:
                note_id = add_contact_note(
                    lead.ghl_contact_id,
                    f"Dashboard link: {link}",
                    lead.ghl_location_id or None,
                )
                if note_id:
                    fd["_dashboard_link_pinned"] = True
                    fd["_dashboard_link_note_id"] = note_id
                    lead.form_data = json.dumps(fd)
                    db.commit()
                    succeeded += 1
                else:
                    failed += 1
            except Exception as e:
                logger.warning(f"Backfill note failed for lead {lead.id}: {e}")
                db.rollback()
                failed += 1

        return {
            "total": len(leads),
            "succeeded": succeeded,
            "failed": failed,
            "skipped": skipped,
        }
    finally:
        db.close()


class ClearBadgeBody(BaseModel):
    badge: str  # "asked_for_address" | "new_build" | "not_confident"


_BADGE_LABELS = {
    "asked_for_address": "Asked for Address",
    "new_build": "New Build",
    "not_confident": "Not Confident",
}


@router.post("/leads/{lead_id}/clear-badge")
def clear_badge(lead_id: str, body: ClearBadgeBody, user: dict = Depends(get_current_user)):
    """Remove a badge from the lead. Also deletes the corresponding note
    from GHL so the contact history matches the dashboard. (Older badges
    set before note-ID tracking landed will silently leave the GHL note
    behind — there's no way to identify which one to delete.)"""
    del user  # only here to enforce auth
    if body.badge not in _BADGE_LABELS:
        raise HTTPException(status_code=400, detail="Unknown badge")

    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        existing_fd = lead.to_dict()["form_data"]
        if body.badge in ("asked_for_address", "new_build"):
            if existing_fd.get("address_action") != body.badge:
                return {"status": "ok", "noop": True}
            existing_fd["address_action"] = ""
        else:  # not_confident
            if str(existing_fd.get("confidence", "")) != "60":
                return {"status": "ok", "noop": True}
            existing_fd["confidence"] = "100"

        # Delete the GHL note we created when the badge was set
        note_id_key = f"_{body.badge}_note_id"
        ghl_note_id = existing_fd.pop(note_id_key, None)
        if ghl_note_id and lead.ghl_contact_id:
            try:
                delete_contact_note(lead.ghl_contact_id, ghl_note_id, lead.ghl_location_id or None)
            except Exception as e:
                logger.warning(f"GHL note delete failed for lead {lead.id}: {e}")

        lead.form_data = json.dumps(existing_fd)
        lead.updated_at = _now()
        db.commit()

        try:
            from services.event_bus import publish
            publish("lead_updated", {"lead_id": lead.id})
        except Exception:
            pass

        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.put("/leads/{lead_id}/contact")
def update_contact(lead_id: str, body: ContactUpdate, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        # Track which fields are being changed so we only push deltas to GHL
        # (avoids resetting fields the VA didn't touch).
        ghl_push: dict[str, str | None] = {}

        if body.contact_name is not None and body.contact_name != lead.contact_name:
            ghl_push["name"] = body.contact_name
            lead.contact_name = body.contact_name
        if body.contact_phone is not None and body.contact_phone != lead.contact_phone:
            ghl_push["phone"] = body.contact_phone
            lead.contact_phone = body.contact_phone
        if body.contact_email is not None:
            email = clean_email(body.contact_email)      # "gmailcom" -> "gmail.com" before it's saved or sent to GHL
            if email != (lead.contact_email or ""):
                ghl_push["email"] = email
                lead.contact_email = email
        if body.address is not None and body.address != lead.address:
            ghl_push["address"] = body.address
            lead.address = body.address
        if body.zip_code is not None and body.zip_code != lead.zip_code:
            ghl_push["zip_code"] = body.zip_code
            lead.zip_code = body.zip_code
        # Only validated when it is actually CHANGING. The edit form posts
        # every field including the lead's current source, and 513 leads
        # carry "contact_mirror" — written by services/contact_mirror.py:131
        # and not in the allow-list — so echoing back an untouched value
        # rejected the whole save. Michelle Stout could not have an email
        # added for that reason, and nor could a fifth of the customer base.
        #
        # Validating only real changes also means a provenance value added
        # later can never break saving on the leads that already carry it.
        if body.lead_source is not None and body.lead_source != (lead.lead_source or ""):
            valid = ("ad", "referral", "google_my_business", "repeat_customer", "yard_sign", "other")
            if body.lead_source not in valid:
                raise HTTPException(status_code=400, detail=f"lead_source must be one of {valid}")
            lead.lead_source = body.lead_source

        lead.updated_at = _now()
        db.commit()

        # Mirror core contact edits back to GHL — best-effort, never blocks
        # the save. lead_source is dashboard-only so it's not pushed.
        if ghl_push and lead.ghl_contact_id:
            try:
                update_contact_core_fields(
                    lead.ghl_contact_id,
                    location_id=lead.ghl_location_id or None,
                    **ghl_push,
                )
            except Exception as e:
                logger.warning(f"GHL core-field push for {lead.id} failed (non-fatal): {e}")

        email = lead.contact_email or ""
        if "email" in ghl_push and email and email != (body.contact_email or "").strip():
            log_event(lead.id, "email_typo_fixed", f"{(body.contact_email or '').strip()[:120]} -> {email[:120]}")
        # email_ok False: saved as typed, but it can't work (the page says so).
        return {**lead.to_dict(), "email_ok": not email or valid_email(email)}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# GHL system/status messages to filter out (case-insensitive substring match)
_GHL_SYSTEM_PHRASES = [
    "opportunity created", "opportunity moved", "opportunity stage",
    "pipeline stage", "status changed", "workflow", "automation",
    "contact created", "contact updated", "tag added", "tag removed",
    "appointment scheduled", "appointment confirmed", "appointment cancelled",
    "invoice", "payment received", "form submitted",
]


def _is_system_message(body: str) -> bool:
    """Return True if the message looks like a GHL system/status update."""
    if not body or not body.strip():
        return True
    lower = body.lower().strip()
    return any(phrase in lower for phrase in _GHL_SYSTEM_PHRASES)


@router.post("/leads/{lead_id}/check-response")
def check_response(lead_id: str):
    """Fetch latest inbound messages from GHL for this lead."""
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        if lead.pipeline_version == "v1":
            raise HTTPException(
                status_code=400,
                detail="Messages won't load — the old GHL account is no longer reachable. Export this lead to the new pipeline to enable message sync.",
            )

        if not lead.ghl_contact_id:
            return {"messages": [], "note": "No GHL contact ID"}

        convos = get_conversations(lead.ghl_contact_id, lead.ghl_location_id or None)
        new_messages = []

        for convo in convos:
            convo_id = convo.get("id", "")
            if not convo_id:
                continue
            msgs = get_conversation_messages(convo_id, lead.ghl_location_id or None)
            for m in msgs:
                ghl_id = m.get("id", "")
                if ghl_id:
                    existing = db.query(Message).filter(Message.ghl_message_id == ghl_id).first()
                    if existing:
                        continue

                direction = "inbound" if m.get("direction") == "inbound" else "outbound"
                body = m.get("body") or m.get("message") or ""
                if _is_system_message(body):
                    continue
                msg_obj = Message(
                    id=str(uuid.uuid4()),
                    ghl_contact_id=lead.ghl_contact_id,
                    lead_id=lead.id,
                    direction=direction,
                    body=body,
                    message_type=m.get("messageType", "SMS"),
                    ghl_message_id=ghl_id,
                    created_at=m.get("dateAdded") or _now(),
                )
                db.add(msg_obj)
                new_messages.append({"direction": direction, "body": body})

                if direction == "inbound":
                    lead.customer_responded = True
                    lead.customer_response_text = body

        lead.updated_at = _now()
        db.commit()

        return {"new_count": len(new_messages), "messages": new_messages}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"Check response failed for {lead_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.get("/leads/{lead_id}/messages")
def get_messages(lead_id: str):
    """Get stored message history for a lead."""
    db = get_db()
    try:
        messages = (
            db.query(Message)
            .filter(Message.lead_id == lead_id)
            .order_by(Message.created_at.desc())
            .limit(50)
            .all()
        )
        return [{
            "id": m.id,
            "direction": m.direction,
            "body": m.body,
            "message_type": m.message_type,
            "created_at": m.created_at,
        } for m in messages if not _is_system_message(m.body)]
    finally:
        db.close()


@router.post("/leads/backfill-tags")
def backfill_tags():
    """Scan GHL tags: archive leads that were sent estimates before this dashboard existed."""
    db = get_db()
    try:
        leads = (
            db.query(Lead)
            .filter(Lead.ghl_contact_id.isnot(None), Lead.ghl_contact_id != "")
            .filter(Lead.status != "archived")
            .filter(Lead.kanban_column != "estimate_sent")  # don't touch ones we sent from dashboard
            .all()
        )

        archived_count = 0
        checked = 0

        for lead in leads:
            try:
                contact = get_contact(lead.ghl_contact_id, lead.ghl_location_id or None)
                if not contact:
                    continue
                checked += 1

                tags = [t.lower().strip() for t in (contact.get("tags") or [])]
                if "estimate_sent" in tags or "estimate sent" in tags:
                    lead.status = "archived"
                    lead.kanban_column = "archived"
                    lead.updated_at = _now()
                    archived_count += 1
                    logger.info(f"Backfill: archived {lead.contact_name} (old estimate_sent tag)")

            except Exception as e:
                logger.error(f"Backfill: failed for {lead.id}: {e}")

        db.commit()
        return {"checked": checked, "archived": archived_count, "total_leads": len(leads)}

    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


# ─── Measurement screenshot (Google Maps) ────────────────────────────────
# Uploaded by the VA when the in-app satellite view can't see the house (a
# new build Google hasn't photographed, a surveyor's PDF). Since 2026-10-08
# an upload is one more photo in the lead's list, beside the captures, and
# the legacy single-image columns on `leads` keep mirroring the newest.

MAX_MEASUREMENT_BYTES = 15 * 1024 * 1024  # 15 MB


def _current_estimate_id(db, lead_id: str) -> str | None:
    """The estimate a new photo belongs to: the lead's newest. "New
    estimate" makes a newer one, and photos taken after that are for it.
    Alan, 2026-10-08: every photo tagged to its estimate."""
    row = (
        db.query(Estimate.id)
        .filter(Estimate.lead_id == lead_id)
        .order_by(Estimate.created_at.desc())
        .first()
    )
    return row[0] if row else None


def _estimate_labels(db, lead_id: str, rows: list) -> dict:
    """"Estimate 1", "Estimate 2"… for each photo, by the estimate's place in
    the lead's history. A photo with no tag (taken before tagging existed) is
    placed by time: the newest estimate that existed when it was taken."""
    ests = (
        db.query(Estimate.id, Estimate.created_at)
        .filter(Estimate.lead_id == lead_id)
        .order_by(Estimate.created_at.asc())
        .all()
    )
    seq_of = {e_id: i + 1 for i, (e_id, _) in enumerate(ests)}
    out = {}
    for r in rows:
        n = seq_of.get(r.estimate_id)
        if n is None and ests:
            before = [i + 1 for i, (_, at) in enumerate(ests) if (at or "") <= (r.created_at or "")]
            n = before[-1] if before else 1
        out[r.id] = n
    return out


def _of_purpose(purpose: str = ""):
    """Measurements for the estimator ("") or the office's job check ("job").
    Rows written before the split have no purpose: they are the estimator's."""
    if purpose == "job":
        return LeadMeasurement.purpose == "job"
    return or_(LeadMeasurement.purpose.is_(None), LeadMeasurement.purpose != "job")


@router.post("/leads/{lead_id}/measurement")
async def upload_measurement(
    lead_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    data = await file.read()
    if len(data) > MAX_MEASUREMENT_BYTES:
        raise HTTPException(status_code=400, detail="File too large (max 15MB)")
    if not file.content_type or not (
        file.content_type.startswith("image/") or file.content_type == "application/pdf"
    ):
        raise HTTPException(status_code=400, detail="Only image or PDF files are allowed")

    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        stamp = _now()
        actor = (user or {}).get("sub") or ""
        lead.measurement_image_data = data
        lead.has_measurement_image = True  # avoids loading BLOB in to_dict() egress hot path
        lead.measurement_filename = file.filename or "measurement"
        lead.measurement_mime = file.content_type or "image/png"
        lead.measurement_uploaded_at = stamp
        # "username" is not a JWT claim — it is "sub" — so this recorded an
        # empty string on every upload since it shipped.
        lead.measurement_uploaded_by = actor
        lead.updated_at = stamp

        # One more photo in the list, beside the satellite captures.
        top = (
            db.query(func.max(LeadMeasurement.seq))
            .filter(LeadMeasurement.lead_id == lead_id, _of_purpose(""))
            .scalar()
        ) or 0
        shot = LeadMeasurement(
            id=str(uuid.uuid4()),
            lead_id=lead_id,
            seq=int(top) + 1,
            image_data=data,
            has_image=True,
            mime=lead.measurement_mime,
            source="upload",
            estimate_id=_current_estimate_id(db, lead_id),
            created_at=stamp,
            created_by=actor,
        )
        db.add(shot)
        db.commit()
        log_event(lead.id, "measurement_uploaded",
                  f"Measurement screenshot uploaded by {actor or 'unknown'} (photo {shot.seq})",
                  {"seq": shot.seq, "source": "upload"})
        return {
            "measurement_uploaded": True,
            "measurement_id": shot.id,
            "seq": shot.seq,
            "label": f"Photo {shot.seq}",
            "measurement_filename": lead.measurement_filename,
            "measurement_uploaded_at": lead.measurement_uploaded_at,
            "measurement_uploaded_by": lead.measurement_uploaded_by,
        }
    finally:
        db.close()


class CapturePath(BaseModel):
    """One traced run, to be drawn onto the captured image."""
    # Six hex digits, no "#". Validated before it reaches the URL.
    color: str = "f59e0b"
    closed: bool = False
    points: list[dict] = []


class SatelliteCaptureBody(BaseModel):
    """What the embedded satellite map is looking at when Capture is pressed."""
    lat: float
    lng: float
    # May be fractional: the map has a fine zoom (Alan, 2026-10-08 — Google's
    # own control jumped a whole level, "too far in or too far out").
    zoom: float = 20
    # Degrees clockwise the VA turned the view; 0 is north-up. Static Maps is
    # north-up only, so the server turns and crops the image to match.
    rotation: float = 0
    # 640x640 at scale=2 is the largest the standard Static Maps tier serves,
    # giving a 1280px image — enough to trace a fence on.
    size: str = "640x640"
    scale: int = 2
    # Fill the fence-scope source as well, which is the whole point: one
    # press should leave the VA ready to draw the scope.
    also_scope: bool = True
    # "job": the office's final measurement for the crew's square footage
    # (Company Cam). Kept apart from the estimator's photos and linear feet.
    purpose: str = ""
    # Footage traced in THIS view, not the job total — the backend sums the
    # views to get the total.
    linear_feet: float | None = None
    # Re-shoot an existing photo instead of adding one, so re-framing a run
    # you already measured doesn't count its footage twice.
    replace_id: str | None = None
    # The measured runs, so the saved photo shows the lines that were traced
    # rather than a bare aerial. The interactive map's polylines are browser
    # overlays and cannot be in the image — Static Maps has to redraw them.
    paths: list[CapturePath] = []
    # The house being measured. A VA pans and zooms while tracing, so the
    # image centre stops being the property — and an aerial of a street of
    # near-identical roofs cannot be matched back to a customer without it.
    pin: dict | None = None


def _is_hex6(v: str) -> bool:
    """Six hex digits. Done by hand because `re` is not imported here."""
    return len(v or "") == 6 and all(c in "0123456789abcdefABCDEF" for c in v)


def _marker_param(pin: dict | None) -> str:
    """Static Maps `markers=` for the property itself.

    Google's default red teardrop, which is what everyone already reads as
    "this one". Drawn after the paths in the URL so it sits above the traced
    lines rather than under them.
    """
    if not pin:
        return ""
    try:
        lat = float(pin.get("lat"))
        lng = float(pin.get("lng"))
    except (TypeError, ValueError, AttributeError):
        return ""
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return ""
    return f"&markers=color:red|{lat:.6f},{lng:.6f}"


def _path_params(paths: list[CapturePath]) -> str:
    """Static Maps `path=` arguments for the traced runs.

    Google draws these server-side at the same centre and zoom as the image,
    so the line lands exactly where it was traced. Colours match the
    on-screen runs, which is the whole point — Alan reads the different
    colours to tell one side of the fence from another.
    """
    out: list[str] = []
    for path in paths or []:
        pts = []
        for p in path.points or []:
            try:
                lat = float(p.get("lat"))
                lng = float(p.get("lng"))
            except (TypeError, ValueError, AttributeError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                continue
            # 6dp is ~11cm — far finer than the imagery, and keeps the URL
            # short enough to stay inside Google's 16k limit.
            pts.append(f"{lat:.6f},{lng:.6f}")
        if len(pts) < 2:
            continue
        if path.closed and len(pts) > 2:
            pts.append(pts[0])
        color = path.color if _is_hex6(path.color) else "f59e0b"
        # ff suffix = fully opaque. weight 4 reads clearly at scale=2 without
        # covering the fence line underneath it.
        out.append(f"&path=color:0x{color}ff|weight:4|" + "|".join(pts))
    return "".join(out)


def _fetch_static_map(url_for, server_key: str, browser_key: str, lead_id: str) -> bytes:
    """Fetch one Static Maps image, trying each key we hold.

    The server key is tried first: it is the one meant for server-to-server
    calls and is normally unrestricted. But the two keys can live on
    different Cloud projects with different billing, and when the server
    key's project is unbilled Google refuses it outright — which is exactly
    what happened here, while the interactive map carried on working because
    it uses the browser key.

    So rather than failing, fall back. The browser key's project is
    demonstrably billed, because the map renders from it. It may also carry
    an HTTP-referrer restriction, which a server call cannot satisfy — that
    was the stated reason for never trying it, but it was an assumption, and
    it costs one request to find out. If both are refused the error names
    both attempts, so the fix goes to the right project.
    """
    import httpx

    attempts: list[tuple[str, str]] = []
    tried: set[str] = set()
    for label, key in (("server key", server_key), ("browser key", browser_key)):
        if not key or key in tried:
            continue
        tried.add(key)
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(url_for(key))
        except Exception as e:
            attempts.append((label, f"could not reach Google: {e}"))
            continue
        if resp.status_code == 200 and resp.content:
            ctype = resp.headers.get("content-type", "")
            if "image" in ctype:
                if label != "server key":
                    logger.warning(
                        f"Satellite capture for lead {lead_id} fell back to the "
                        f"{label} — the server key was refused."
                    )
                return resp.content
            # A 200 that isn't an image is Google's "sorry" PNG-less page.
            attempts.append((label, (resp.text or "")[:160] or f"200 but {ctype or 'no type'}"))
            continue
        # Google puts the real reason in the body on a 4xx; surface it,
        # because "capture failed" with no cause is unactionable.
        attempts.append((label, (resp.text or "")[:160] or f"HTTP {resp.status_code}"))

    detail = "; ".join(f"{label}: {why}" for label, why in attempts) or "no key configured"
    raise HTTPException(status_code=502, detail=f"Google Maps refused the capture — {detail}")


def _turn_and_crop(png: bytes, rotation: float, frame_w: int, frame_h: int, density: float) -> bytes:
    """Turn a north-up Static Maps image clockwise by `rotation` degrees and
    crop it to the framed view.

    The on-screen map is a CSS transform of Google's north-up map (see
    SatelliteMeasureCard), so the saved photo is made the same way: turn the
    image about its centre, then keep the centre `frame * density` pixels.
    `density` is image pixels per on-screen pixel; the fetch is sized so it
    lands between 0.7 and 2, and so that the crop never reaches the empty
    corners a turn leaves behind. No resampling beyond the turn itself — the
    photo is kept at the pixels Google sent.
    """
    from io import BytesIO
    from PIL import Image

    img = Image.open(BytesIO(png)).convert("RGB")
    if abs(rotation) >= 0.01:
        img = img.rotate(-rotation, resample=Image.BICUBIC)   # PIL turns anticlockwise
    cw = max(1, min(img.width, round(frame_w * density)))
    ch = max(1, min(img.height, round(frame_h * density)))
    x0 = round(img.width / 2 - cw / 2)
    y0 = round(img.height / 2 - ch / 2)
    out = BytesIO()
    img.crop((x0, y0, x0 + cw, y0 + ch)).save(out, format="PNG")
    return out.getvalue()


@router.post("/leads/{lead_id}/measurement/capture")
def capture_satellite_measurement(
    lead_id: str,
    body: SatelliteCaptureBody,
    user: dict = Depends(get_current_user),
):
    """Grab the satellite view the VA is looking at, server-side.

    Replaces: open maps.google.com in a new tab, find the house, screenshot,
    save to disk, come back, pick the file, upload — then do it again for the
    fence scope. One press now does all of it.

    Why the image is fetched here instead of screenshotting the map in the
    browser: Google serves its map tiles cross-origin, so drawing that map
    into a <canvas> taints it and `toDataURL()` throws. The interactive map
    is therefore only for *finding and framing* the property; the pixels come
    from the Static Maps API at the exact centre and zoom the VA framed,
    which is what makes "what I see is what I get" hold.

    Prefers the server key (`google_maps_api_key`) because this is a
    server-to-server call, but falls back to the browser key when Google
    refuses the first one — see _fetch_static_map for why.
    """
    settings = get_settings()
    server_key = (settings.google_maps_api_key or "").strip()
    browser_key = (settings.google_maps_browser_key or "").strip()
    if not (server_key or browser_key):
        raise HTTPException(status_code=503, detail="No Google Maps API key configured")

    import math

    requested_zoom = float(body.zoom)
    rotation = float(body.rotation or 0) % 360
    w, _, h = (body.size or "").partition("x")
    if not (w.isdigit() and h.isdigit() and 2 <= len(w) <= 4 and 2 <= len(h) <= 4):
        raise HTTPException(status_code=400, detail="size must look like 640x640")
    frame_w, frame_h = int(w), int(h)

    path_args = _path_params(body.paths)
    pin_arg = _marker_param(body.pin)

    # A whole-number zoom with the view north-up is the plain case: ask
    # Google for exactly that, at the on-screen size, so what was framed is
    # what is saved.
    #
    # Clamp to what Static Maps accepts, so a bad client value fails here
    # with a clear message instead of as an opaque 400 from Google.
    # Google's docs give "21+" for Static Maps, and its satellite basemap only
    # allows zooming as far as imagery actually exists for that spot — so the
    # interactive map's own ceiling is the real ceiling, and ours must not be
    # the binding one. Clamping at 21 silently captured a wider, less detailed
    # view than the VA framed whenever they zoomed past it. 22 is the
    # practical limit for aerial coverage; the value used is returned so a
    # clamp is visible instead of silent.
    #
    # A turned view or a fractional zoom can't be asked for — Static Maps is
    # north-up and whole zooms only — so fetch the largest north-up image at
    # the highest whole zoom that still covers the framed view (its diagonal,
    # when turned), then turn and crop it here. See _turn_and_crop.
    plain = abs(rotation) < 0.01 and abs(requested_zoom - round(requested_zoom)) < 0.001
    if plain:
        zoom = max(1, min(22, int(round(requested_zoom))))
        scale = 2 if int(body.scale) >= 2 else 1
        size = body.size
    else:
        right_angle = min(rotation % 90, 90 - rotation % 90) < 0.01
        need = max(frame_w, frame_h) * (1 if right_angle else math.sqrt(2))
        # 640 logical px at whole zoom Z span 640 * 2^(requested - Z) px of
        # the framed view.
        zoom = max(1, min(22, math.floor(requested_zoom - math.log2(need / 640))))
        scale = 2
        size = "640x640"

    def _static_url(k: str) -> str:
        return (
            "https://maps.googleapis.com/maps/api/staticmap"
            f"?center={body.lat},{body.lng}&zoom={zoom}&size={size}"
            f"&scale={scale}&maptype=satellite&format=png{path_args}{pin_arg}&key={k}"
        )

    # Google caps the Static Maps URL at 16384 characters. Drop the lines
    # rather than lose the photo — a bare aerial is still usable, a 400 is
    # not. Only reachable with hundreds of traced points.
    if len(_static_url("x" * 40)) > 16384:
        logger.warning(
            f"Satellite capture for lead {lead_id}: path args too long "
            f"({len(path_args)} chars), capturing without the traced lines."
        )
        path_args = ""

    data = _fetch_static_map(_static_url, server_key, browser_key, lead_id)
    if not plain:
        # scale=2 at whole zoom Z is one image px per logical px at Z+1.
        density = 2 ** (zoom + 1 - requested_zoom)
        data = _turn_and_crop(data, rotation, frame_w, frame_h, density)

    # What goes back and into the log: whole numbers stay whole.
    zoom_out = zoom if plain else round(requested_zoom, 2)
    requested_out = int(round(requested_zoom)) if plain else round(requested_zoom, 2)
    zoom_label = f"{zoom_out:g}"

    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        actor = (user or {}).get("sub") or ""
        stamp = _now()
        feet = (
            round(float(body.linear_feet))
            if body.linear_feet is not None and body.linear_feet > 0
            else None
        )

        job_purpose = "job" if body.purpose == "job" else ""
        # Append a numbered photo, or replace one when re-capturing the same
        # view. Re-measuring a run you already shot must not add its footage
        # to the total a second time.
        existing = None
        if body.replace_id:
            existing = (
                db.query(LeadMeasurement)
                .filter(LeadMeasurement.id == body.replace_id,
                        LeadMeasurement.lead_id == lead_id)
                .first()
            )
            if existing is None:
                raise HTTPException(status_code=404, detail="That photo no longer exists")

        if existing is not None:
            shot = existing
        else:
            # Highest seq so far + 1. Not a row count — deletes leave gaps on
            # purpose, so "Photo 3" keeps meaning the same photo.
            top = (
                db.query(func.max(LeadMeasurement.seq))
                .filter(LeadMeasurement.lead_id == lead_id, _of_purpose(job_purpose))
                .scalar()
            ) or 0
            shot = LeadMeasurement(
                id=str(uuid.uuid4()),
                lead_id=lead_id,
                seq=int(top) + 1,
                created_at=stamp,
                created_by=actor,
                purpose=job_purpose,
            )
            db.add(shot)

        shot.image_data = data
        shot.has_image = True
        shot.mime = "image/png"
        shot.linear_feet = feet
        shot.center_lat = body.lat
        shot.center_lng = body.lng
        shot.zoom = zoom if plain else int(round(requested_zoom))
        shot.source = "satellite_capture"
        if not shot.estimate_id and not job_purpose:
            shot.estimate_id = _current_estimate_id(db, lead_id)

        # A job check stops here: it never touches the estimator's picture,
        # the fence scope or the lead's linear feet.
        if job_purpose:
            db.flush()
            jt = db.query(func.sum(LeadMeasurement.linear_feet)).filter(
                LeadMeasurement.lead_id == lead_id, _of_purpose("job")).scalar()
            db.commit()
            return {
                "measurement_uploaded": True, "measurement_id": shot.id, "seq": shot.seq,
                "label": f"Photo {shot.seq}", "measurement_filename": "", "measurement_uploaded_at": stamp,
                "measurement_uploaded_by": actor, "scope_source_set": False, "linear_feet": feet,
                "total_linear_feet": round(float(jt)) if jt else None,
                "zoom": shot.zoom, "requested_zoom": requested_zoom,
            }

        # The legacy single-image columns keep mirroring the newest capture,
        # so the Measurement card and anything else reading them is unaffected.
        lead.measurement_image_data = data
        lead.has_measurement_image = True
        lead.measurement_filename = f"satellite-{shot.seq}-z{zoom_label}.png"
        lead.measurement_mime = "image/png"
        lead.measurement_uploaded_at = stamp
        lead.measurement_uploaded_by = actor

        if body.also_scope:
            lead.fence_scope_source_image = data
            lead.has_fence_scope_source = True
            lead.fence_scope_source_mime = "image/png"
            lead.fence_scope_updated_at = stamp
            lead.fence_scope_updated_by = actor

        db.flush()   # so this photo's footage counts toward the sum below

        # Linear Feet is the sum across every retained photo — measure the
        # insides in one view, the back run in another, and the estimator
        # input gets the total without anyone adding it up by hand.
        total = (
            db.query(func.sum(LeadMeasurement.linear_feet))
            .filter(LeadMeasurement.lead_id == lead_id, _of_purpose(""))
            .scalar()
        )
        total_feet = round(float(total)) if total else None
        if total_feet:
            fd = lead.to_dict()["form_data"]
            fd["linear_feet"] = str(total_feet)
            fd["linear_feet_source"] = "satellite_measure"
            lead.form_data = json.dumps(fd)

        lead.updated_at = stamp
        db.commit()

        log_event(
            lead.id, "measurement_uploaded",
            f"Satellite view captured in-app by {actor or 'unknown'} "
            f"(photo {shot.seq})"
            + (f" — measured {feet} ft, lead total {total_feet} ft" if feet else ""),
            {"lat": body.lat, "lng": body.lng, "zoom": zoom_out, "rotation": round(rotation, 1),
             "also_scope": bool(body.also_scope), "linear_feet": feet,
             "seq": shot.seq, "total_linear_feet": total_feet},
        )
        return {
            "measurement_uploaded": True,
            "measurement_id": shot.id,
            "seq": shot.seq,
            "label": f"Photo {shot.seq}",
            "measurement_filename": lead.measurement_filename,
            "measurement_uploaded_at": lead.measurement_uploaded_at,
            "measurement_uploaded_by": lead.measurement_uploaded_by,
            "scope_source_set": bool(body.also_scope),
            # This photo's footage, and the lead's running total.
            "linear_feet": feet,
            "total_linear_feet": total_feet,
            # What Google was actually asked for. If `zoom` came back lower
            # than `requested_zoom`, the saved image is wider than what was
            # on screen and the UI says so rather than hiding it.
            "zoom": zoom_out,
            "requested_zoom": requested_out,
            "rotation": round(rotation, 1),
        }
    finally:
        db.close()


@router.get("/leads/{lead_id}/measurements")
def list_measurements(lead_id: str, purpose: str = "", user: dict = Depends(get_current_user)):
    """Every measurement photo for the lead, oldest first, without the bytes.

    `total_linear_feet` is the number that belongs in Linear Feet — the sum
    of what was traced across all the views.
    """
    del user
    db = get_db()
    try:
        rows = (
            db.query(LeadMeasurement)
            .filter(LeadMeasurement.lead_id == lead_id, _of_purpose("job" if purpose == "job" else ""))
            .order_by(LeadMeasurement.seq.asc())
            .all()
        )
        total = sum(float(r.linear_feet or 0) for r in rows)
        seqs = _estimate_labels(db, lead_id, rows)
        out = []
        for r in rows:
            d = r.to_dict()
            n = seqs.get(r.id)
            d["estimate_seq"] = n
            d["estimate_label"] = f"Estimate {n}" if n else ""
            out.append(d)
        return {
            "measurements": out,
            "total_linear_feet": round(total) if total else None,
        }
    finally:
        db.close()


@router.get("/leads/{lead_id}/measurements/{measurement_id}/image")
def get_measurement_image(
    lead_id: str, measurement_id: str, user: dict = Depends(get_current_user),
):
    del user
    db = get_db()
    try:
        row = (
            db.query(LeadMeasurement)
            .filter(LeadMeasurement.id == measurement_id,
                    LeadMeasurement.lead_id == lead_id)
            .first()
        )
        if not row or not row.image_data:
            raise HTTPException(status_code=404, detail="No image on file")
        return Response(content=row.image_data, media_type=row.mime or "image/png")
    finally:
        db.close()


@router.delete("/leads/{lead_id}/measurements/{measurement_id}")
def delete_measurement_photo(
    lead_id: str, measurement_id: str, user: dict = Depends(get_current_user),
):
    """Drop one photo and re-total the lead.

    Sequence numbers are deliberately not reshuffled — "Photo 3" has to keep
    meaning the same photo after Photo 2 is deleted.
    """
    db = get_db()
    try:
        row = (
            db.query(LeadMeasurement)
            .filter(LeadMeasurement.id == measurement_id,
                    LeadMeasurement.lead_id == lead_id)
            .first()
        )
        if not row:
            raise HTTPException(status_code=404, detail="No such photo")
        seq = row.seq
        was_job = (row.purpose or "") == "job"
        db.delete(row)
        db.flush()

        total = (
            db.query(func.sum(LeadMeasurement.linear_feet))
            .filter(LeadMeasurement.lead_id == lead_id, _of_purpose("job" if was_job else ""))
            .scalar()
        )
        total_feet = round(float(total)) if total else None

        lead = None if was_job else db.query(Lead).filter(Lead.id == lead_id).first()
        if lead:
            fd = lead.to_dict()["form_data"]
            # Only ever correct a figure this flow put there. A hand-typed
            # linear_feet is the VA's number and is not ours to overwrite.
            if fd.get("linear_feet_source") == "satellite_measure":
                if total_feet:
                    fd["linear_feet"] = str(total_feet)
                else:
                    fd.pop("linear_feet", None)
                    fd.pop("linear_feet_source", None)
                lead.form_data = json.dumps(fd)
            lead.updated_at = _now()
        db.commit()

        log_event(lead_id, "measurement_deleted",
                  f"Measurement photo {seq} deleted by {(user or {}).get('sub') or 'unknown'}",
                  {"seq": seq, "total_linear_feet": total_feet})
        return {"deleted": True, "total_linear_feet": total_feet}
    finally:
        db.close()


@router.get("/leads/{lead_id}/measurement")
def get_measurement(lead_id: str, user: dict = Depends(get_current_user)):
    del user
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead or not lead.measurement_image_data:
            raise HTTPException(status_code=404, detail="No measurement on file")
        return Response(
            content=lead.measurement_image_data,
            media_type=lead.measurement_mime or "image/png",
            headers={
                "Content-Disposition": f'inline; filename="{lead.measurement_filename or "measurement.png"}"',
            },
        )
    finally:
        db.close()


@router.delete("/leads/{lead_id}/measurement")
def delete_measurement(lead_id: str, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        lead.measurement_image_data = None
        lead.has_measurement_image = False
        lead.measurement_filename = ""
        lead.measurement_mime = ""
        lead.measurement_uploaded_at = None
        lead.measurement_uploaded_by = ""
        lead.updated_at = _now()
        db.commit()
        log_event(lead.id, "measurement_deleted", f"Measurement screenshot deleted by {(user or {}).get('username') or 'unknown'}", {})
        return {"status": "ok"}
    finally:
        db.close()


# ─── Estimate history (sent estimates only, with editable label) ─────────
# Drives the "Estimate History" card on the lead detail page. Returns every
# estimate actually sent to the customer, oldest-first, with the input
# snapshot we already store on each Estimate row. Numbering is positional —
# Estimate #1 is the first one sent.

@router.get("/leads/{lead_id}/estimate-history")
def get_estimate_history(lead_id: str, user: dict = Depends(get_current_user)):
    del user
    db = get_db()
    try:
        rows = (
            db.query(Estimate)
            .filter(Estimate.lead_id == lead_id, Estimate.status.in_(["sent", "closed"]))
            .order_by(Estimate.sent_at.asc().nullslast(), Estimate.created_at.asc())
            .all()
        )
        out = []
        for i, e in enumerate(rows, start=1):
            d = e.to_dict()
            d["estimate_number"] = i
            out.append(d)
        return {"history": out}
    finally:
        db.close()


class EstimateLabelBody(BaseModel):
    label: str


@router.put("/estimates/{estimate_id}/label")
def update_estimate_label(estimate_id: str, body: EstimateLabelBody, user: dict = Depends(get_current_user)):
    """Local-only annotation. Never pushed to GHL."""
    del user
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if not est:
            raise HTTPException(status_code=404, detail="Estimate not found")
        est.label = (body.label or "").strip()
        db.commit()
        return est.to_dict()
    finally:
        db.close()


@router.post("/leads/{lead_id}/call-prep")
def generate_call_prep(lead_id: str, user: dict = Depends(require_perm("leads"))):
    """Brief the rep before they dial this customer.

    Reads the customer's whole history — texts, call transcripts, the prices we
    sent — and returns what to talk about plus three ready-to-send texts for if
    they don't pick up.

    Regenerated on every call by design: the point is that it reflects the text
    that came in ten minutes ago. Takes a few seconds.
    """
    del user
    from services import call_prep

    db = get_db()
    try:
        if not db.query(Lead.id).filter(Lead.id == lead_id).first():
            raise HTTPException(status_code=404, detail="Lead not found")
    finally:
        db.close()

    try:
        return call_prep.generate(lead_id)
    except RuntimeError as e:
        # Readable failures (no API key, malformed response, upstream down)
        # reach the rep as-is — they're the ones who have to decide whether to
        # dial anyway.
        raise HTTPException(status_code=503, detail=str(e))
    except Exception as e:
        logger.exception("Call prep failed")
        raise HTTPException(status_code=500, detail=str(e))
