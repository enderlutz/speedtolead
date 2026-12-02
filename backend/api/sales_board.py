"""Sales board API (sprint 2026-12-01, WS-BE3; Phase 2A/2B 2026-12-02).

GET  /api/sales-board                 six columns, counts, money, cards
POST /api/leads/{lead_id}/sales-stage {to, reason, override?}
Phase 2A sale lifecycle (services/sale_lifecycle.py):
POST /api/leads/{lead_id}/won-override      {reason, job_value, payment_info?, closed_by?}  owner-only (config)
POST /api/leads/{lead_id}/offline-payment   {method, amount, kind?, reference?, job_value?, closed_by?}
POST /api/sale-payments/verify              {payment_key}
POST /api/sale-payments/resolve             {payment_key, action, same_as?}
GET  /api/leads/{lead_id}/sales             sales, money measures, customer lifetime
POST /api/sales/{sale_id}/change-orders     {amount, reason, kind?}
POST /api/sales/{sale_id}/cancel            {reason}  owner-only (config)
GET  /api/payment-review                    open review items

Only leads with a sales_stage are on the board; a lead whose sales_stage is
blank is read-only here. WON is reached through a payment
(after_pay_hooks.on_paid); the manual endpoint allows it only as an admin
override.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

import clock
from api.auth import require_staff
from database import get_db, Lead, Estimate, FollowUpRun
from services import sales_stage as ss
from services import pipeline_stages as ps
from services import sale_lifecycle as sl

router = APIRouter()
logger = logging.getLogger(__name__)

CARD_LIMIT = 50


def _brand_of(lead) -> str:
    if (lead.division or "") == "brick":
        return "brick"
    if (lead.pipeline_version or "") == "v2b":
        return "sterling_b"
    return "sterling"


def _days_in_stage(at: str, now: datetime) -> int | None:
    dt = clock.parse_iso(at)
    if dt is None:
        return None
    return max(0, (now - dt).days)


def _signatures(db, lead_ids: list[str]) -> dict[str, float]:
    """lead id -> Signature price of its newest sent estimate (else newest)."""
    out: dict[str, tuple] = {}
    for i in range(0, len(lead_ids), 500):
        chunk = lead_ids[i:i + 500]
        for e in db.query(Estimate).filter(Estimate.lead_id.in_(chunk)).all():
            try:
                tiers = json.loads(e.tiers) if isinstance(e.tiers, str) else (e.tiers or {})
                sig = float((tiers or {}).get("signature") or 0)
            except (ValueError, TypeError):
                sig = 0.0
            if sig <= 0:
                continue
            key = (e.status in ("sent", "closed"), e.sent_at or "", e.created_at or "")
            if e.lead_id not in out or key > out[e.lead_id][0]:
                out[e.lead_id] = (key, sig)
    return {k: v[1] for k, v in out.items()}


def _next_steps(db, lead_ids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not lead_ids:
        return out
    runs = (db.query(FollowUpRun)
            .filter(FollowUpRun.lead_id.in_(lead_ids),
                    FollowUpRun.status.in_(("active", "deferred")),
                    FollowUpRun.test_mode.is_(False))
            .all())
    for r in runs:
        due = r.deferred_until if r.status == "deferred" and r.deferred_until else (r.next_due_at or "")
        cur = out.get(r.lead_id)
        if cur is None or (due and (not cur["due_at"] or due < cur["due_at"])):
            out[r.lead_id] = {"family": r.family or "", "step": r.current_step or 0,
                              "due_at": due, "status": r.status}
    return out


@router.get("/sales-board")
def sales_board(owner: str = Query(""), brand: str = Query(""), user: dict = Depends(require_staff)):
    """owner: 'dashboard' | 'ghl' filters who follows the lead up; any other
    value filters the closer (deal_owner, else claimed_by). brand: sterling |
    sterling_b | brick."""
    db = get_db()
    try:
        now = clock.now_utc()
        q = db.query(Lead).filter(Lead.sales_stage.in_(ss.STAGES))
        q = q.filter((Lead.is_test.is_(False)) | (Lead.is_test.is_(None)))
        owner = (owner or "").strip()
        if owner in ("dashboard", "ghl"):
            q = q.filter(Lead.sales_owner == owner)
        elif owner:
            q = q.filter((Lead.deal_owner == owner) | ((Lead.deal_owner == "") & (Lead.claimed_by == owner)))
        leads = q.all()
        brand = (brand or "").strip().lower()
        if brand:
            leads = [l for l in leads if _brand_of(l) == brand]

        by_stage: dict[str, list] = {s: [] for s in ss.STAGES}
        for l in leads:
            by_stage[l.sales_stage].append(l)
        sigs = _signatures(db, [l.id for l in leads])

        columns = []
        for stage in ss.STAGES:
            rows = sorted(by_stage[stage], key=lambda l: l.sales_stage_at or "", reverse=True)
            shown = rows[:CARD_LIMIT]
            steps = _next_steps(db, [l.id for l in shown])
            cards = [{
                "id": l.id,
                "name": l.contact_name or "",
                "address": l.address or "",
                "owner": l.deal_owner or l.claimed_by or "",
                "sales_owner": l.sales_owner or "ghl",
                "brand": _brand_of(l),
                "days_in_stage": _days_in_stage(l.sales_stage_at or "", now),
                "sales_stage_at": l.sales_stage_at or "",
                "closed_reason": (l.closed_reason or "") if stage == "closed" else "",
                "signature_value": round(sigs.get(l.id, 0.0), 2),
                "next_followup": steps.get(l.id),
            } for l in shown]
            columns.append({
                "stage": stage,
                "public_stage": ps.PUBLIC_STAGE_NAME.get(stage, stage),
                "ghl_status": ps.ghl_status_for(stage),
                "count": len(rows),
                "signature_total": round(sum(sigs.get(l.id, 0.0) for l in rows), 2),
                "cards": cards,
            })
        return {"columns": columns, "generated_at": datetime.now(timezone.utc).isoformat()}
    finally:
        db.close()


class SalesStageBody(BaseModel):
    to: str
    reason: str = ""
    override: bool = False
    # Phase 2A: a Won override needs the confirmed full job value.
    job_value: float | None = None
    payment_info: str = ""
    closed_by: str = ""


@router.post("/leads/{lead_id}/sales-stage")
def set_sales_stage(lead_id: str, body: SalesStageBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        if not (lead.sales_stage or ""):
            raise HTTPException(409, "This lead is not on the sales board yet; its stage is read-only here.")
        to = ps.normalize_stage(body.to) or (body.to or "").strip()
        actor = (user or {}).get("sub") or ""
        if to == "won":
            # Phase 2A: Won is never a plain stage move. It is an authorized
            # override with a reason and the confirmed job value, recorded as
            # a sale (no fabricated payment). Permission is the configured
            # override list (default owner only), not "any admin".
            return _won_override(db, lead, actor, body.reason, body.job_value, body.payment_info, body.closed_by)
        is_admin = (user or {}).get("role") == "admin"
        if body.override and not is_admin:
            raise HTTPException(403, "Only an admin can override a sales stage.")
        if to == "closed" and not (body.reason or "").strip():
            raise HTTPException(400, "Closing a lead needs a reason.")
        ok, why = ss.can_transition(lead.sales_stage, to, override=bool(body.override and is_admin))
        if not ok:
            msg = {
                "won_only_via_payment": "Won comes from the payment. An admin can override.",
                "terminal": f"{lead.sales_stage} is final. An admin can override.",
                "same_stage": f"Already {to}.",
                "unknown_stage": f"Unknown stage '{to}'.",
            }.get(why, f"Can't move from {lead.sales_stage} to {to}.")
            raise HTTPException(409 if why != "unknown_stage" else 400, msg)
        actor = (user or {}).get("sub") or (user or {}).get("name") or "staff"
        moved = ss.transition(db, lead, to, actor=actor, reason=(body.reason or "").strip(),
                              override=bool(body.override and is_admin))
        if not moved:
            raise HTTPException(409, "Stage not changed.")
        return {"id": lead.id, "sales_stage": lead.sales_stage, "sales_stage_at": lead.sales_stage_at,
                "closed_reason": lead.closed_reason or ""}
    finally:
        db.close()


# ── Phase 2A: the sale lifecycle (2026-12-02) ────────────────────────────

def _cents(dollars) -> int:
    try:
        return int(round(float(dollars or 0) * 100))
    except (TypeError, ValueError):
        return 0


def _won_override(db, lead, actor: str, reason: str, job_value, payment_info: str = "", closed_by: str = ""):
    try:
        out = sl.record_override(db, lead, actor=actor, reason=reason or "", job_value_cents=_cents(job_value),
                                 payment_info=payment_info or "", closed_by=(closed_by or "").strip())
    except sl.NotAllowed as e:
        raise HTTPException(403, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.refresh(lead)
    return {"id": lead.id, "sales_stage": lead.sales_stage, "sales_stage_at": lead.sales_stage_at, **out}


class OverrideBody(BaseModel):
    reason: str
    job_value: float
    payment_info: str = ""
    closed_by: str = ""
    new_project: bool = False


@router.post("/leads/{lead_id}/won-override")
def won_override(lead_id: str, body: OverrideBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        return _won_override(db, lead, (user or {}).get("sub") or "", body.reason, body.job_value,
                             body.payment_info, body.closed_by)
    finally:
        db.close()


class OfflinePaymentBody(BaseModel):
    method: str                      # zelle | cash | check | other
    amount: float
    kind: str = "deposit"            # deposit | full | balance | extra
    reference: str = ""              # check number / Zelle confirmation (dedupes a double tap)
    job_value: float | None = None
    closed_by: str = ""


@router.post("/leads/{lead_id}/offline-payment")
def offline_payment(lead_id: str, body: OfflinePaymentBody, user: dict = Depends(require_staff)):
    """Verified offline money (Zelle/cash/check). Only people on the
    offline_payment_verifiers list (default alanbonner, olga); anyone else
    gets 403 and nothing is written."""
    if (body.kind or "") not in sl.COLLECT_KINDS:
        raise HTTPException(400, f"kind must be one of {sl.COLLECT_KINDS}")
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        try:
            return sl.record_offline_payment(db, lead, actor=(user or {}).get("sub") or "", method=body.method,
                                             amount_cents=_cents(body.amount), kind=body.kind,
                                             reference=body.reference,
                                             job_value_cents=_cents(body.job_value) or None,
                                             closed_by=(body.closed_by or "").strip())
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class PaymentKeyBody(BaseModel):
    payment_key: str
    action: str = ""
    same_as: str = ""


@router.post("/sale-payments/verify")
def verify_sale_payment(body: PaymentKeyBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.verify_payment(db, body.payment_key, actor=(user or {}).get("sub") or "")
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(404, str(e)) from e
    finally:
        db.close()


@router.post("/sale-payments/resolve")
def resolve_sale_payment(body: PaymentKeyBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.resolve_ambiguous_payment(db, body.payment_key, action=body.action,
                                                actor=(user or {}).get("sub") or "", same_as=body.same_as)
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


@router.get("/leads/{lead_id}/sales")
def lead_sales(lead_id: str, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        sales = sl.lead_sales(db, lead_id, include_cancelled=True)
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        return {"sales": [sl.sale_dict(db, s) for s in sales], "lifetime": sl.customer_lifetime(db, [lead_id]),
                # Phase 2D: across every lead row that is the same customer.
                "customer_lifetime": sl.customer_lifetime_value(db, lead) if lead else None}
    finally:
        db.close()


class ChangeOrderBody(BaseModel):
    amount: float
    reason: str
    kind: str = "change_order"        # change_order | discount | credit


@router.post("/sales/{sale_id}/change-orders")
def add_change_order(sale_id: str, body: ChangeOrderBody, user: dict = Depends(require_staff)):
    if not (body.reason or "").strip():
        raise HTTPException(400, "Say what was sold or why.")
    db = get_db()
    try:
        # Discounts and credits lower what the customer owes: same people as
        # the Closed Won override list (sales_override_users). Change orders
        # (more work sold) stay open to all staff.
        if (body.kind or "change_order") in ("discount", "credit") and \
                not sl.can_override(db, (user or {}).get("sub") or ""):
            raise HTTPException(403, "Only the owner can give a discount or credit.")
        try:
            return sl.record_change_order(db, sale_id, _cents(body.amount), reason=body.reason,
                                          actor=(user or {}).get("sub") or "", kind=body.kind)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


class CancelSaleBody(BaseModel):
    reason: str


@router.post("/sales/{sale_id}/cancel")
def cancel_sale(sale_id: str, body: CancelSaleBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        try:
            return sl.cancel_sale(db, sale_id, actor=(user or {}).get("sub") or "", reason=body.reason)
        except sl.NotAllowed as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    finally:
        db.close()


@router.get("/payment-review")
def payment_review(status: str = Query("open"), user: dict = Depends(require_staff)):
    from database import PaymentReviewItem
    db = get_db()
    try:
        rows = (db.query(PaymentReviewItem).filter(PaymentReviewItem.status == status)
                .order_by(PaymentReviewItem.created_at.desc()).limit(500).all())
        return {"items": [{"id": r.id, "kind": r.kind, "lead_id": r.lead_id, "sale_id": r.sale_id,
                           "payment_key": r.payment_key, "detail": json.loads(r.detail or "{}"),
                           "status": r.status, "created_at": r.created_at} for r in rows]}
    finally:
        db.close()
