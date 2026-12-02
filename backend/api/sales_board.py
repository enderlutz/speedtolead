"""Sales board API (sprint 2026-12-01, WS-BE3).

GET  /api/sales-board                 five columns, counts, money, cards
POST /api/leads/{lead_id}/sales-stage {to, reason, override?}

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


@router.post("/leads/{lead_id}/sales-stage")
def set_sales_stage(lead_id: str, body: SalesStageBody, user: dict = Depends(require_staff)):
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            raise HTTPException(404, "Lead not found")
        if not (lead.sales_stage or ""):
            raise HTTPException(409, "This lead is not on the sales board yet; its stage is read-only here.")
        to = (body.to or "").strip()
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
