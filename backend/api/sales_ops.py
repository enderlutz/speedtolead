"""Phase 2D sales endpoints (2026-12-02). Staff only. Read-only views are
always available; anything that writes is behind its sales_flags switch
(all off) unless it is staff data entry with no customer effect.

    GET  /api/sales-action-queue                 ranked "do this now" list (read-only)
    GET  /api/leads/{id}/channel-status          how we may reach them (read-only)
    POST /api/leads/{id}/channel-preference      {preference, until?, reason}   [channel_prefs_on]
    POST /api/leads/{id}/channel-preference/sync-ghl   local GHL mirror -> rows [channel_prefs_on]
    POST /api/contact-restrictions/{id}/clear                                    [channel_prefs_on]
    GET  /api/estimates/{id}/quality             pre-send warnings (read-only)
    GET  /api/estimates/{id}/versions            version history (read-only)
    POST /api/leads/{id}/estimate-correction     {note, estimate_id?}       [estimate_corrections_on]
    GET  /api/sales/{sale_id}                    one sale, values kept apart (read-only)
    GET  /api/leads/{id}/customer-lifetime       lifetime value, every lead of the customer (read-only)
    GET  /api/project-examples                   staff list (internal fields)
    GET  /api/project-examples/find              approved, public-safe fields only
    GET  /api/project-examples/candidates        finished jobs with after photos, by fence age
    POST /api/project-examples/from-job          save a job + picked photos (not approved)
    (the public picture itself is served by api/company_cam.py: /api/public/example-photo/{id}.jpg)
    POST /api/project-examples                   add one (staff data entry)
    PUT  /api/project-examples/{id}              edit (un-approves it)
    POST /api/project-examples/{id}/approve      {approved}  owner / admin only
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from api.auth import require_staff
from database import Estimate, Lead, get_db
from services import sales_flags

router = APIRouter()


def _sub(user: dict | None) -> str:
    return ((user or {}).get("sub") or "").strip()


def _require(db, key: str) -> None:
    if not sales_flags.is_on(db, key):
        raise HTTPException(404, "This isn't switched on yet")


def _lead(db, lead_id: str) -> Lead:
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None:
        raise HTTPException(404, "Lead not found")
    return lead


# ── action queue ─────────────────────────────────────────────────────────

@router.get("/sales-action-queue")
def sales_action_queue(include_blocked: bool = Query(True), limit: int = Query(300),
                       user: dict = Depends(require_staff)):
    from services import sales_action_queue as q
    db = get_db()
    try:
        rows = q.build_queue(db, include_blocked=include_blocked, limit=min(max(limit, 1), 1000))
        return {"rows": rows, "priority_order": list(q.PRIORITY_ORDER), "labels": q.TYPE_LABEL}
    finally:
        db.close()


# ── channel preferences ──────────────────────────────────────────────────

@router.get("/leads/{lead_id}/channel-status")
def lead_channel_status(lead_id: str, user: dict = Depends(require_staff)):
    from database import ContactRestriction
    from services.contact_restrictions import channel_status
    db = get_db()
    try:
        lead = _lead(db, lead_id)
        rows = (db.query(ContactRestriction).filter(ContactRestriction.lead_id == lead.id)
                .order_by(ContactRestriction.created_at.desc()).all())
        return {"status": channel_status(db, lead),
                "restrictions": [{"id": r.id, "kind": r.kind, "channels": r.channels, "until": r.until,
                                  "status": r.status, "source": r.source, "reason": r.reason,
                                  "created_by": r.created_by, "created_at": r.created_at} for r in rows]}
    finally:
        db.close()


class PreferenceIn(BaseModel):
    preference: str
    until: str = ""
    reason: str = ""


@router.post("/leads/{lead_id}/channel-preference")
def set_channel_preference(lead_id: str, body: PreferenceIn, user: dict = Depends(require_staff)):
    from services import contact_restrictions as cr
    db = get_db()
    try:
        _require(db, sales_flags.CHANNEL_PREFS)
        lead = _lead(db, lead_id)
        try:
            row = cr.record_preference(db, lead, body.preference, actor=_sub(user), reason=body.reason,
                                       until=body.until, source="staff")
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"restriction_id": row.id, "status": cr.channel_status(db, lead)}
    finally:
        db.close()


@router.post("/leads/{lead_id}/channel-preference/sync-ghl")
def sync_ghl_preferences(lead_id: str, user: dict = Depends(require_staff)):
    from services import contact_restrictions as cr
    db = get_db()
    try:
        _require(db, sales_flags.CHANNEL_PREFS)
        lead = _lead(db, lead_id)
        return cr.sync_from_ghl_mirror(db, lead, actor=_sub(user) or "ghl_mirror")
    finally:
        db.close()


@router.post("/contact-restrictions/{restriction_id}/clear")
def clear_restriction(restriction_id: str, user: dict = Depends(require_staff)):
    from services import contact_restrictions as cr
    db = get_db()
    try:
        _require(db, sales_flags.CHANNEL_PREFS)
        if not cr.clear_preference(db, restriction_id, actor=_sub(user)):
            raise HTTPException(404, "No active restriction with that id")
        return {"ok": True}
    finally:
        db.close()


# ── estimate quality, versions, corrections ──────────────────────────────

@router.get("/estimates/{estimate_id}/quality")
def estimate_quality(estimate_id: str, user: dict = Depends(require_staff)):
    from services import estimate_quality as eq
    db = get_db()
    try:
        est = db.query(Estimate).filter(Estimate.id == estimate_id).first()
        if est is None:
            raise HTTPException(404, "Estimate not found")
        warnings = eq.quality_checks(db, est)
        return {"warnings": warnings, "blocking": eq.blocking(db, warnings),
                "block_on": sales_flags.is_on(db, sales_flags.ESTIMATE_QUALITY_BLOCK)}
    finally:
        db.close()


@router.get("/estimates/{estimate_id}/versions")
def estimate_versions(estimate_id: str, user: dict = Depends(require_staff)):
    from services import estimate_quality as eq
    db = get_db()
    try:
        return {"versions": eq.versions(db, estimate_id=estimate_id)}
    finally:
        db.close()


class CorrectionIn(BaseModel):
    note: str
    estimate_id: str = ""


@router.post("/leads/{lead_id}/estimate-correction")
def open_estimate_correction(lead_id: str, body: CorrectionIn, user: dict = Depends(require_staff)):
    from services import estimate_quality as eq
    db = get_db()
    try:
        _require(db, sales_flags.ESTIMATE_CORRECTIONS)
        lead = _lead(db, lead_id)
        try:
            task = eq.open_correction(db, lead, actor=_sub(user), note=body.note, estimate_id=body.estimate_id)
        except eq.CorrectionError as e:
            raise HTTPException(400, str(e)) from e
        return {"task": task.to_dict()}
    finally:
        db.close()


# ── sale values ──────────────────────────────────────────────────────────

@router.get("/sales/{sale_id}")
def get_sale(sale_id: str, user: dict = Depends(require_staff)):
    from services import sale_lifecycle as sl
    db = get_db()
    try:
        sale = sl._sale(db, sale_id)
        if sale is None:
            raise HTTPException(404, "Sale not found")
        lead = db.query(Lead).filter(Lead.id == sale.lead_id).first()
        return {"sale": sl.sale_dict(db, sale),
                "customer_lifetime": sl.customer_lifetime_value(db, lead) if lead else None}
    finally:
        db.close()


@router.get("/leads/{lead_id}/customer-lifetime")
def customer_lifetime(lead_id: str, user: dict = Depends(require_staff)):
    from services import sale_lifecycle as sl
    db = get_db()
    try:
        return sl.customer_lifetime_value(db, _lead(db, lead_id))
    finally:
        db.close()


# ── project examples ─────────────────────────────────────────────────────

class ExampleIn(BaseModel):
    job_id: str | None = None
    lead_id: str | None = None
    neighbourhood: str | None = None
    city: str | None = None
    zip_code: str | None = None
    wood_type: str | None = None
    fence_age: str | None = None
    stain_color: str | None = None
    stain_brand: str | None = None
    package: str | None = None
    scope: str | None = None
    sqft: float | None = None
    price_band: str | None = None
    completed_on: str | None = None
    repairs: str | None = None
    assets: list[dict] | None = None
    sources: dict | None = None


def _example_data(body: ExampleIn) -> dict:
    return {k: v for k, v in body.model_dump().items() if v is not None}


@router.get("/project-examples")
def list_examples(approved: str = Query(""), user: dict = Depends(require_staff)):
    from database import ProjectExample
    from services import project_examples as pe
    db = get_db()
    try:
        q = db.query(ProjectExample)
        if approved in ("1", "true"):
            q = q.filter(ProjectExample.approved_for_public.is_(True))
        elif approved in ("0", "false"):
            q = q.filter(ProjectExample.approved_for_public.is_(False))
        return {"examples": [pe.staff_dict(r) for r in q.order_by(ProjectExample.created_at.desc()).all()]}
    finally:
        db.close()


@router.get("/project-examples/find")
def find_examples(zip: str = Query(""), package: str = Query(""), color: str = Query(""), wood: str = Query(""),
                  limit: int = Query(3), user: dict = Depends(require_staff)):
    from services import project_examples as pe
    db = get_db()
    try:
        found = pe.find_examples(db, near_zip=zip or None, package=package or None, color=color or None,
                                 wood=wood or None, limit=min(max(limit, 1), 20))
        return {"examples": found, "lines": [pe.render_example(x) for x in found]}
    finally:
        db.close()


@router.get("/project-examples/candidates")
def example_candidates(user: dict = Depends(require_staff)):
    """The piggy bank screen: finished jobs with after photos, by fence age."""
    from services import project_examples as pe
    db = get_db()
    try:
        return pe.candidates(db)
    finally:
        db.close()


class JobColorIn(BaseModel):
    lead_id: str
    color: str


@router.post("/project-examples/job-color")
def piggy_job_color(body: JobColorIn, user: dict = Depends(require_staff)):
    """Fix the color name of a finished job from the piggy bank. Owner or admin."""
    from services import project_examples as pe
    from services import sale_lifecycle as sl
    db = get_db()
    try:
        if not ((user or {}).get("role") == "admin" or sl.can_override(db, _sub(user))):
            raise HTTPException(403, "Only the owner or an admin can change a job's color.")
        try:
            return {"color": pe.set_job_color(db, body.lead_id, body.color, actor=_sub(user))}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class JobAgeIn(BaseModel):
    lead_id: str
    fence_age: str


@router.post("/project-examples/job-age")
def piggy_job_age(body: JobAgeIn, user: dict = Depends(require_staff)):
    """Fix a customer's fence age from the piggy bank: their form answer,
    every estimate's fence age and their piggy bank entry. Owner or admin."""
    from services import project_examples as pe
    from services import sale_lifecycle as sl
    db = get_db()
    try:
        if not ((user or {}).get("role") == "admin" or sl.can_override(db, _sub(user))):
            raise HTTPException(403, "Only the owner or an admin can change a fence age.")
        try:
            return pe.set_job_age(db, body.lead_id, body.fence_age, actor=_sub(user))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class FromJobIn(BaseModel):
    lead_id: str
    photos: list[str]


@router.post("/project-examples/from-job")
def example_from_job(body: FromJobIn, user: dict = Depends(require_staff)):
    """Save one finished job into the piggy bank (not approved yet)."""
    from services import project_examples as pe
    db = get_db()
    try:
        try:
            row = pe.add_from_job(db, body.lead_id, body.photos, actor=_sub(user))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return pe.staff_dict(row)
    finally:
        db.close()


@router.delete("/project-examples/{example_id}")
def remove_example(example_id: str, user: dict = Depends(require_staff)):
    from services import project_examples as pe
    db = get_db()
    try:
        if not pe.remove(db, example_id):
            raise HTTPException(404, "Example not found")
        return {"ok": True}
    finally:
        db.close()


@router.get("/project-examples/photo/{photo_id}/thumb")
def example_photo_thumb(photo_id: str, user: dict = Depends(require_staff)):
    """A small preview of a job photo, for picking on the piggy bank screen."""
    from fastapi import Response
    from api.company_cam import make_thumb
    from database import CompanyCamPhoto
    db = get_db()
    try:
        p = db.query(CompanyCamPhoto).filter(CompanyCamPhoto.id == photo_id).first()
        if p is None or not p.image_data:
            raise HTTPException(404, "No image stored for this photo")
        data = make_thumb(p.image_data) or p.image_data
        return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
    finally:
        db.close()


@router.post("/project-examples")
def add_example(body: ExampleIn, user: dict = Depends(require_staff)):
    from services import project_examples as pe
    db = get_db()
    try:
        try:
            row = pe.upsert(db, _example_data(body), actor=_sub(user))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return pe.staff_dict(row)
    finally:
        db.close()


@router.put("/project-examples/{example_id}")
def edit_example(example_id: str, body: ExampleIn, user: dict = Depends(require_staff)):
    from database import ProjectExample
    from services import project_examples as pe
    db = get_db()
    try:
        if db.query(ProjectExample.id).filter(ProjectExample.id == example_id).first() is None:
            raise HTTPException(404, "Example not found")
        try:
            row = pe.upsert(db, _example_data(body), actor=_sub(user), example_id=example_id)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return pe.staff_dict(row)
    finally:
        db.close()


class ApproveIn(BaseModel):
    approved: bool = True


@router.post("/project-examples/{example_id}/approve")
def approve_example(example_id: str, body: ApproveIn, user: dict = Depends(require_staff)):
    from services import project_examples as pe
    from services import sale_lifecycle as sl
    db = get_db()
    try:
        if not ((user or {}).get("role") == "admin" or sl.can_override(db, _sub(user))):
            raise HTTPException(403, "Only the owner or an admin can make an example public.")
        try:
            row = pe.approve(db, example_id, actor=_sub(user), approved=body.approved)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return pe.staff_dict(row)
    finally:
        db.close()
