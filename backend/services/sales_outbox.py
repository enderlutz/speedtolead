"""Durable outbox for the sales lifecycle's external side effects
(Phase 2B, 2026-12-02; owner brief v2 §2, §4, §11).

The local fact (a stage change, a sale, a value change) is committed first;
the outbox row only says what GHL / Meta should eventually show. A failed,
crashed or replayed send can therefore never lose or duplicate the sale.

Kinds
  ghl_opportunity_sync   ONE row per lead (key "ghl_opp:<lead_id>") holding
                         the desired Sterling Sales state: stage id, native
                         status (open/won/lost/abandoned), monetary value =
                         current confirmed job value (never cash), assigned
                         user. State-based, so a retry re-sends the same
                         state and a burst of changes collapses into one.
  meta_purchase          ONE row per sale (key "meta:purchase:<sale_key>").
                         No sender exists yet: rows stay pending.

Nothing leaves this module unless sales_flags `sales_outbox_sender_on` AND
`ghl_opportunity_sync_on` are on (both default off). Only leads the
dashboard owns are ever queued for GHL.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

GHL_SYNC = "ghl_opportunity_sync"
META_PURCHASE = "meta_purchase"
MAX_ATTEMPTS = 8


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now() -> str:
    return _now_dt().isoformat()


def _value_cents(db, lead) -> int:
    """GHL monetary value: the lead's latest live sale's deal value (the
    final invoice total once billed, else booked + change orders); before a sale, the price of the package the customer
    told us on a call they want, else the Signature price presented."""
    from services import sale_lifecycle as sl
    sales = sl.lead_sales(db, lead.id)
    if sales:
        return sl.deal_value_cents(sales[-1])
    if (lead.sales_stage or "") in ("estimate_sent", "closed", "campaign_completed"):
        from services.sales_stage import presented_value
        return int(round(presented_value(db, lead.id)[0] * 100))
    return 0


def _ghl_user(db, username: str) -> str:
    if not username:
        return ""
    try:
        from database import User
        u = db.query(User).filter(User.username == username).first()
        return (getattr(u, "ghl_user_id", "") or "") if u else ""
    except Exception:  # noqa: BLE001
        return ""


def desired_state(db, lead) -> dict:
    from services import pipeline_stages as ps
    stage = lead.sales_stage or "new_lead"
    return {
        "pipeline_id": ps.sales_pipeline_id(db),
        "stage": stage,
        "stage_id": ps.sales_stage_id(db, stage),
        "status": ps.ghl_status_for(stage),
        "monetary_value": round(_value_cents(db, lead) / 100, 2),
        "assigned_to": _ghl_user(db, lead.deal_owner or ""),
        "lost_reason": (lead.closed_reason or "") if stage == "closed" else "",
    }


def enqueue_opportunity_sync(db, lead, *, reason: str = "") -> object | None:
    """Queue (or refresh) the lead's desired Sterling Sales state. Dashboard
    owned leads only. Flushes; the caller commits."""
    from database import SalesOutbox
    from services.sales_stage import is_dashboard_owned
    if not is_dashboard_owned(lead):
        return None
    state = desired_state(db, lead)
    if not state["stage_id"]:
        return None
    key = f"ghl_opp:{lead.id}"
    row = db.query(SalesOutbox).filter(SalesOutbox.idempotency_key == key).first()
    payload = json.dumps({**state, "reason": reason}, sort_keys=True)
    now = _now()
    if row is None:
        row = SalesOutbox(id=str(uuid.uuid4()), idempotency_key=key, kind=GHL_SYNC, lead_id=lead.id,
                          payload=payload, status="pending", attempts=0, next_attempt_at=now,
                          created_at=now, updated_at=now)
        db.add(row)
    else:
        last = json.loads(row.sent_payload or "{}")
        last.pop("reason", None)
        if row.status == "sent" and last == state:
            return row   # GHL already shows exactly this
        row.payload = payload
        if row.status != "pending":
            row.status = "pending"
            row.attempts = 0
        row.next_attempt_at = now
        row.updated_at = now
    db.flush()
    return row


def enqueue_meta_purchase(db, sale) -> bool:
    """Insert-once per sale. True when a row exists afterwards."""
    from database import SalesOutbox
    key = f"meta:purchase:{sale.sale_key}"
    if db.query(SalesOutbox.id).filter(SalesOutbox.idempotency_key == key).first() is not None:
        return True
    now = _now()
    db.add(SalesOutbox(id=str(uuid.uuid4()), idempotency_key=key, kind=META_PURCHASE, lead_id=sale.lead_id,
                       sale_id=sale.id, payload=json.dumps({"event_name": "Purchase", "event_id": key,
                                                            "value": round((sale.original_value_cents or 0) / 100, 2),
                                                            "currency": "USD"}),
                       status="pending", attempts=0, next_attempt_at=now, created_at=now, updated_at=now))
    db.flush()
    return True


# ── the sender (off unless both switches are on) ─────────────────────────

def sender_enabled(db) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, sales_flags.SALES_OUTBOX_SENDER)


def _send_ghl(db, row, lead) -> tuple[bool, str]:
    from services import ghl
    st = json.loads(row.payload or "{}")
    opp_id = lead.sales_opp_id or ""
    if not opp_id and (lead.pipeline_version or "") == "v3":
        opp_id = lead.ghl_opportunity_id or ""
    if not opp_id:
        # Look before creating, so a crash after a create can't make a second card.
        opp_id = ghl.find_opportunity_for_contact(lead.ghl_location_id or "", st["pipeline_id"],
                                                  lead.ghl_contact_id or "") or ""
    if not opp_id:
        if not (lead.ghl_contact_id and lead.ghl_location_id):
            return False, "no_ghl_contact"
        opp_id = ghl.create_opportunity(location_id=lead.ghl_location_id, pipeline_id=st["pipeline_id"],
                                        pipeline_stage_id=st["stage_id"], contact_id=lead.ghl_contact_id,
                                        name=lead.contact_name or "Fence staining",
                                        monetary_value=st["monetary_value"], status=st["status"]) or ""
        if not opp_id:
            return False, "create_failed"
        lead.sales_opp_id = opp_id
        db.flush()
    lead.sales_opp_id = lead.sales_opp_id or opp_id
    ok = ghl.update_opportunity(opp_id, location_id=lead.ghl_location_id or None, stage_id=st["stage_id"],
                                status=st["status"], monetary_value=st["monetary_value"],
                                assigned_to=st.get("assigned_to") or None, pipeline_id=st["pipeline_id"])
    return bool(ok), "" if ok else "update_failed"


def send_now(db, row, lead) -> bool:
    """Push one lead's Sterling Sales state to GHL right away (the lead
    page's Send with estimate_send_sales_board_on, Alan 2026-12-10). The
    lead's own A/B card is MOVED onto Sterling Sales (one card, never a
    copy); a call-in with no card gets one made there. A failure leaves the
    row pending for the sender. Flushes; the caller commits."""
    if row is None or lead is None:
        return False
    own = lead.ghl_opportunity_id or ""
    if not (lead.sales_opp_id or "") and own and (lead.pipeline_version or "") in ("v2", "v2b"):
        lead.sales_opp_id = own
    payload_sent = row.payload
    try:
        ok, err = _send_ghl(db, row, lead)
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e)[:240]
    row.attempts = (row.attempts or 0) + 1
    row.updated_at = _now()
    if ok:
        row.status, row.sent_at, row.last_error = "sent", _now(), ""
        row.sent_payload = payload_sent
        if (lead.pipeline_version or "") == "contact":
            # A call-in joins the dashboard board as before; its only card
            # is the Sterling Sales one (sales_opp_id), never an A card.
            lead.pipeline_version = "v2"
    else:
        row.last_error = err
        row.next_attempt_at = (_now_dt() + timedelta(minutes=2)).isoformat()
    db.flush()
    return ok


def push_value_now(db, lead) -> bool:
    """Write the lead's deal value (_value_cents) onto its GHL card right
    away, so GHL mirrors the dashboard (Alan 2026-12-10: a sold job carries
    the exact invoice total in both). Value only: the stage and status are
    left to the stage sync. Only with estimate_send_sales_board_on; a lead
    with no card or no value is left alone. Never raises."""
    from services import ghl, sales_flags
    try:
        if lead is None or not sales_flags.is_on(db, sales_flags.ESTIMATE_SEND_SALES_BOARD):
            return False
        opp = (lead.sales_opp_id or "") or (lead.ghl_opportunity_id or "")
        cents = _value_cents(db, lead)
        if not opp or cents <= 0:
            return False
        ok = bool(ghl.update_opportunity_value(opp, round(cents / 100, 2),
                                               location_id=getattr(lead, "ghl_location_id", None) or None))
        try:
            from services.activity_log import log_event
            log_event(lead.id, "opp_value_mirrored" if ok else "opp_value_mirror_failed",
                      f"GHL deal value {'set to' if ok else 'not set to'} ${cents / 100:,.2f}",
                      {"opportunity_id": opp, "value_cents": cents})
        except Exception:  # noqa: BLE001 - the log is a nicety
            pass
        return ok
    except Exception as e:  # noqa: BLE001
        logger.warning("push_value_now failed for %s: %s", getattr(lead, "id", "?"), e)
        return False


def process(db, *, limit: int = 50, now: datetime | None = None) -> dict:
    """Send what is due. Returns counts. With the sender switch off this
    sends nothing and touches nothing."""
    from database import SalesOutbox, Lead
    from services import sales_flags
    out = {"sent": 0, "failed": 0, "dead": 0, "skipped": 0, "enabled": False}
    if not sender_enabled(db):
        return out
    out["enabled"] = True
    ghl_on = sales_flags.is_on(db, sales_flags.GHL_OPPORTUNITY_SYNC)
    now = now or _now_dt()
    rows = (db.query(SalesOutbox)
            .filter(SalesOutbox.status.in_(("pending", "failed")),
                    SalesOutbox.next_attempt_at <= now.isoformat())
            .order_by(SalesOutbox.created_at.asc()).limit(limit).all())
    for row in rows:
        if row.kind != GHL_SYNC or not ghl_on:
            out["skipped"] += 1       # Meta has no sender yet; GHL waits for its switch
            continue
        lead = db.query(Lead).filter(Lead.id == row.lead_id).first()
        if lead is None:
            row.status, row.last_error = "dead", "lead_not_found"
            out["dead"] += 1
            continue
        payload_sent = row.payload
        try:
            ok, err = _send_ghl(db, row, lead)
        except Exception as e:  # noqa: BLE001
            ok, err = False, str(e)[:240]
        row.attempts = (row.attempts or 0) + 1
        row.updated_at = _now()
        if ok:
            row.status, row.sent_at, row.last_error = "sent", _now(), ""
            row.sent_payload = payload_sent
            out["sent"] += 1
        else:
            row.last_error = err
            if row.attempts >= MAX_ATTEMPTS:
                row.status = "dead"
                out["dead"] += 1
                from services import sale_lifecycle as sl
                sl.review(db, "ghl_sync_dead", f"ghl_dead:{row.lead_id}:{row.updated_at}", lead_id=row.lead_id,
                          detail={"error": err, "attempts": row.attempts})
            else:
                row.status = "failed"
                row.next_attempt_at = (now + timedelta(minutes=2 ** min(row.attempts, 8))).isoformat()
                out["failed"] += 1
        db.commit()
    return out


def tick() -> dict:
    """Loop entry point (own session), run every minute by main.py
    (_sales_outbox_loop, Alan 2026-12-12). Sends nothing unless both
    switches are on."""
    from database import get_db
    db = get_db()
    try:
        return process(db)
    except Exception as e:  # noqa: BLE001
        logger.warning("sales_outbox tick failed: %s", e)
        db.rollback()
        return {"error": str(e)}
    finally:
        db.close()
