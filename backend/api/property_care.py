"""Property Care routes (brief 2026-12-12, Part A: nothing reaches a customer).

Cleaner (on the Company Cam job, behind the property_care_crew_on switch):
  GET  /api/company-cam/{lead_id}/inspection
  PUT  /api/company-cam/{lead_id}/inspection          save the ticks
  POST /api/company-cam/{lead_id}/inspection/submit   check photos, text Alan once

Office (see_prices):
  GET   /api/property-care                  the board
  GET   /api/property-care/{id}             the pricing screen
  PATCH /api/property-care/{id}             sizes, costs, price changes, text, close
  GET   /api/property-care/price-guide      A&T's price list
  PUT   /api/property-care/price-guide      (owner) change it
  POST  /api/property-care/calc             the Pricing page calculator
  PUT   /api/property-care/crew-switch      (owner) show the cleaners the boxes
"""
from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.auth import get_current_user, require_admin
from api.company_cam import _actor, _photo_dict, _sees_all, crew_guard
from config import get_settings
from database import CompanyCamPhoto, Lead, SystemConfig, get_db
from property_care_models import PropertyInspection
from services import property_care as pc
from services.followup_copy import first_name

logger = logging.getLogger(__name__)
router = APIRouter()

MESSAGE_MAX = 640


def _office(user: dict = Depends(get_current_user)) -> dict:
    from api.permissions import require_perm
    require_perm("see_prices")(user)
    return user


def _row(db, lead_id: str) -> PropertyInspection | None:
    return db.query(PropertyInspection).filter(PropertyInspection.lead_id == lead_id).first()


def _log(row: PropertyInspection, actor: str, what: str) -> None:
    try:
        log = json.loads(row.log_json or "[]")
    except ValueError:
        log = []
    log.append({"at": pc.now_iso(), "by": actor, "what": what})
    row.log_json = json.dumps(log[-100:])


def _photo_counts(db, lead_id: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for (sec,) in db.query(CompanyCamPhoto.section).filter(
            CompanyCamPhoto.lead_id == lead_id, CompanyCamPhoto.section.like(f"{pc.PHOTO_PREFIX}%")).all():
        key = sec[len(pc.PHOTO_PREFIX):]
        out[key] = out.get(key, 0) + 1
    return out


def _crew_state(db, lead_id: str, row: PropertyInspection | None, user: dict) -> dict:
    on = pc.crew_on(db)
    return {
        "on": on,
        # The office always sees it (to try it); the crew only once it's on.
        "visible": on or _sees_all(user),
        "services": pc.SERVICES,
        "picked": pc.services_of(row) if row else [],
        "no_extra": bool(row.no_extra) if row else False,
        "cant_reason": (row.cant_reason or "") if row else "",
        "status": row.status if row else "draft",
        "submitted_at": (row.submitted_at or "") if row else "",
        "photo_counts": _photo_counts(db, lead_id),
    }


# ── The cleaner ────────────────────────────────────────────────────────────

class InspectionBody(BaseModel):
    services: list[str] | None = None
    no_extra: bool | None = None
    cant_reason: str | None = None


@router.get("/company-cam/{lead_id}/inspection", dependencies=[Depends(crew_guard)])
def get_inspection(lead_id: str, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        return _crew_state(db, lead_id, _row(db, lead_id), user)
    finally:
        db.close()


def _visible_or_403(db, user: dict) -> None:
    if not (pc.crew_on(db) or _sees_all(user)):
        raise HTTPException(403, "Not turned on yet")


@router.put("/company-cam/{lead_id}/inspection", dependencies=[Depends(crew_guard)])
def save_inspection(lead_id: str, body: InspectionBody, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        _visible_or_403(db, user)
        if not db.query(Lead.id).filter(Lead.id == lead_id).first():
            raise HTTPException(404, "Lead not found")
        row = _row(db, lead_id)
        if not row:
            row = PropertyInspection(id=uuid.uuid4().hex, lead_id=lead_id, status="draft",
                                     created_at=pc.now_iso())
            db.add(row)
        if row.status == "closed":
            raise HTTPException(409, "The office closed this one")
        if body.services is not None:
            picked = [k for k in pc.SERVICE_KEYS if k in set(body.services)]
            row.services_json = json.dumps(picked)
            if picked:
                row.no_extra = 0
        if body.no_extra is not None:
            row.no_extra = 1 if body.no_extra else 0
            if body.no_extra:
                row.services_json = "[]"
        if body.cant_reason is not None:
            row.cant_reason = body.cant_reason.strip()[:500]
        row.updated_at = pc.now_iso()
        db.commit()
        return _crew_state(db, lead_id, row, user)
    finally:
        db.close()


def _send_alert(db, row: PropertyInspection, lead: Lead) -> None:
    """Alan's "price this" text, once per inspection. Marked before sending,
    so a retry or a double tap can't send two."""
    n = len(pc.services_of(row))
    if row.alert_sent_at or not n:
        return
    row.alert_sent_at = pc.now_iso()
    db.commit()
    url = f"{get_settings().frontend_url.rstrip('/')}/property-care/{row.id}"
    try:
        from services.after_pay_hooks import alert_alan
        alert_alan(pc.alert_text(lead.contact_name or "A customer", lead.address or "", n, url))
        row.alert_status = "sent"
    except Exception as e:  # noqa: BLE001 — the board still shows it
        logger.warning("property care alert failed: %s", e)
        row.alert_status = "failed"
    db.commit()


@router.post("/company-cam/{lead_id}/inspection/submit", dependencies=[Depends(crew_guard)])
def submit_inspection(lead_id: str, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        _visible_or_403(db, user)
        row = _row(db, lead_id)
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not row or not lead:
            raise HTTPException(400, "Tick what could use a cleaning, or \"No additional cleaning needed\"")
        if row.status == "closed":
            raise HTTPException(409, "The office closed this one")
        picked = pc.services_of(row)
        if not picked and not row.no_extra and not row.cant_reason:
            raise HTTPException(400, "Tick what could use a cleaning, or \"No additional cleaning needed\"")
        # Every ticked box needs a photo that actually reached us.
        counts = _photo_counts(db, lead_id)
        missing = [pc.LABELS[k] for k in picked if not counts.get(k)]
        if missing:
            raise HTTPException(400, "Add a photo for: " + ", ".join(missing))
        first = row.status != "submitted"
        row.status = "submitted"
        row.submitted_at = row.submitted_at or pc.now_iso()
        row.submitted_by = _actor(user)
        if not first:
            row.revision = (row.revision or 0) + 1
        if not row.message:
            row.message = pc.default_message(first_name(lead.contact_name or ""))
        _log(row, _actor(user), "submitted" if first else "re-submitted")
        row.updated_at = pc.now_iso()
        db.commit()
        _send_alert(db, row, lead)
        return _crew_state(db, lead_id, row, user)
    finally:
        db.close()


# ── The office ─────────────────────────────────────────────────────────────

def _summary(db, row: PropertyInspection, lead: Lead | None, guide: dict) -> dict:
    lines = pc.priced_lines(row, guide)
    offered = [ln for ln in lines if not ln["excluded"]]
    total = sum(ln["final_cents"] or 0 for ln in offered) if offered and all(ln["final_cents"] for ln in offered) else None
    return {
        "id": row.id, "lead_id": row.lead_id,
        "name": (lead.contact_name if lead else "") or "",
        "address": (lead.address if lead else "") or "",
        "lane": pc.lane(row, lines),
        "status": row.status,
        "services": [{"key": k, "label": pc.LABELS[k]} for k in pc.services_of(row)],
        "photo_counts": _photo_counts(db, row.lead_id),
        "total_cents": total,
        "submitted_at": row.submitted_at or "", "submitted_by": row.submitted_by or "",
        "cant_reason": row.cant_reason or "", "no_extra": bool(row.no_extra),
        "alert_status": row.alert_status or "",
        "revision": row.revision or 0,
        "updated_at": row.updated_at or "",
    }


@router.get("/property-care")
def board(user: dict = Depends(_office)):
    db = get_db()
    try:
        guide = pc.load_guide(db)
        rows = db.query(PropertyInspection).order_by(PropertyInspection.submitted_at.desc()).all()
        leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_([r.lead_id for r in rows])).all()} if rows else {}
        items = [_summary(db, r, leads.get(r.lead_id), guide) for r in rows]
        return {"lanes": pc.LANES, "items": items, "crew_on": pc.crew_on(db)}
    finally:
        db.close()


@router.get("/property-care/price-guide")
def get_guide(user: dict = Depends(_office)):
    db = get_db()
    try:
        return {"guide": pc.load_guide(db), "services": pc.SERVICES, "metrics": pc.METRICS,
                "history": pc.guide_history(db)[:10]}
    finally:
        db.close()


@router.put("/property-care/price-guide")
def put_guide(body: dict, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        try:
            g = pc.save_guide(db, body, _actor(user))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"guide": g, "history": pc.guide_history(db)[:10]}
    finally:
        db.close()


class CalcBody(BaseModel):
    service: str
    metrics: dict = {}
    cost_cents: int | None = None
    override_cents: int | None = None
    override_reason: str = "test"


@router.post("/property-care/calc")
def calc(body: CalcBody, user: dict = Depends(_office)):
    """A test price on the Pricing page. Not a quote, saves nothing."""
    if body.service not in pc.SERVICE_KEYS:
        raise HTTPException(400, "Unknown service")
    db = get_db()
    try:
        return pc.price_line(body.service, body.model_dump(), pc.load_guide(db))
    finally:
        db.close()


class SwitchBody(BaseModel):
    on: bool


@router.put("/property-care/crew-switch")
def crew_switch(body: SwitchBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        SystemConfig.set(db, pc.CREW_SWITCH, "on" if body.on else "off")
        return {"crew_on": pc.crew_on(db)}
    finally:
        db.close()


def _detail(db, row: PropertyInspection) -> dict:
    lead = db.query(Lead).filter(Lead.id == row.lead_id).first()
    guide = pc.load_guide(db)
    photos: dict[str, list[dict]] = {}
    for p in (db.query(CompanyCamPhoto)
              .filter(CompanyCamPhoto.lead_id == row.lead_id, CompanyCamPhoto.section.like(f"{pc.PHOTO_PREFIX}%"))
              .order_by(CompanyCamPhoto.section, CompanyCamPhoto.seq).all()):
        photos.setdefault(p.section[len(pc.PHOTO_PREFIX):], []).append(_photo_dict(p))
    out = _summary(db, row, lead, guide)
    lines = pc.priced_lines(row, guide)
    out.update({
        "phone": (lead.contact_phone if lead else "") or "",
        "lines": lines,
        "photos": photos,
        "message": row.message or pc.default_message(first_name((lead.contact_name if lead else "") or "")),
        "metrics": pc.METRICS,
        "guide": guide,
        "close_reason": row.close_reason or "",
        "log": list(reversed(json.loads(row.log_json or "[]")))[:30],
        "can_send": False,   # Part B
    })
    return out


@router.get("/property-care/{inspection_id}")
def detail(inspection_id: str, user: dict = Depends(_office)):
    db = get_db()
    try:
        row = db.query(PropertyInspection).filter(PropertyInspection.id == inspection_id).first()
        if not row:
            raise HTTPException(404, "Not found")
        return _detail(db, row)
    finally:
        db.close()


class LinePatch(BaseModel):
    metrics: dict | None = None
    source: str | None = None
    cost_cents: int | None = None
    cost_note: str | None = None
    override_cents: int | None = None
    override_reason: str | None = None
    excluded: bool | None = None
    exclude_reason: str | None = None
    clear_override: bool = False
    clear_cost: bool = False


class DetailPatch(BaseModel):
    lines: dict[str, LinePatch] | None = None
    message: str | None = None
    close_reason: str | None = None
    reopen: bool = False


@router.patch("/property-care/{inspection_id}")
def patch(inspection_id: str, body: DetailPatch, user: dict = Depends(_office)):
    db = get_db()
    try:
        row = db.query(PropertyInspection).filter(PropertyInspection.id == inspection_id).first()
        if not row:
            raise HTTPException(404, "Not found")
        actor = _actor(user)
        if body.lines:
            lines = pc.lines_of(row)
            picked = set(pc.services_of(row))
            for svc, lp in body.lines.items():
                if svc not in picked:
                    raise HTTPException(400, f"{svc} isn't on this inspection")
                cur = dict(lines.get(svc) or {})
                data = lp.model_dump(exclude_none=True)
                for neg in ("cost_cents", "override_cents"):
                    if neg in data and data[neg] < 0:
                        raise HTTPException(400, "Amounts can't be negative")
                if data.pop("clear_override", False):
                    cur.pop("override_cents", None)
                    cur.pop("override_reason", None)
                if data.pop("clear_cost", False):
                    cur.pop("cost_cents", None)
                if "metrics" in data:
                    allowed = {m["key"] for m in pc.METRICS[svc]}
                    cur["metrics"] = {k: v for k, v in {**(cur.get("metrics") or {}), **data.pop("metrics")}.items()
                                      if k in allowed}
                if "excluded" in data and data["excluded"] and not (data.get("exclude_reason") or cur.get("exclude_reason")):
                    raise HTTPException(400, "Say why it's left off")
                if "override_cents" in data:
                    _log(row, actor, f"{pc.LABELS[svc]}: price set to ${data['override_cents'] / 100:,.2f}")
                cur.update(data)
                lines[svc] = cur
            row.lines_json = json.dumps(lines)
        if body.message is not None:
            msg = body.message.strip()
            if not msg:
                raise HTTPException(400, "The text can't be empty")
            if len(msg) > MESSAGE_MAX:
                raise HTTPException(400, f"Keep the text under {MESSAGE_MAX} characters")
            row.message = msg
        if body.close_reason is not None:
            if not body.close_reason.strip():
                raise HTTPException(400, "Say why it's closed")
            row.status = "closed"
            row.close_reason = body.close_reason.strip()[:300]
            _log(row, actor, f"closed: {row.close_reason}")
        if body.reopen and row.status == "closed":
            row.status = "submitted" if row.submitted_at else "draft"
            row.close_reason = ""
            _log(row, actor, "reopened")
        row.updated_at = pc.now_iso()
        db.commit()
        return _detail(db, row)
    finally:
        db.close()
