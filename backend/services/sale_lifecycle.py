"""One sale lifecycle for every way money or an override closes a job
(Phase 2A, 2026-12-02; owner brief v2 §3-§5).

Two doors to Closed Won, and only two:
  1. verified money: a paid Stripe deposit/full link (card or cleared ACH), a
     paid QuickBooks deposit invoice, or an offline deposit (Zelle, cash,
     check...) verified by someone allowed to verify offline money;
  2. an authorized manual override (reason + confirmed job value), which
     never fabricates a deposit, a payment date or collected money.
Pending ACH, failed payments, booking invites, verbal yeses and estimate
"closes" never close a sale.

Identity
  sale      one per genuine project/opportunity: "sale:<lead_id>:<seq>".
            A repeat customer's next job is the next seq, never an overwrite.
  payment   one SalePayment per real payment, keyed by a durable id from its
            source (stripe_session:<id>, qb_deposit_invoice:<id>,
            qb_invoice:<id>, offline:<uuid>). Extra durable ids are aliases.
            Replays and out-of-order events land on the same row. Two
            payments are never merged because the amounts match: an
            ambiguous one goes to the review queue.
  invoice   one SaleInvoice per bill: qb:<id> | paylink:<token>.

Money is derived, never typed in twice: original booked value (immutable),
approved change orders, current confirmed value, invoiced (deposit credits
not double counted), gross payments, refunds, net collected, outstanding,
and per-customer lifetime totals. See financials() and customer_lifetime().

External side effects (GHL opportunity value/stage/status, a Meta purchase)
are only ever queued in the sales outbox (services/sales_outbox.py), whose
sender is off unless its switches are on.

Every public function takes the caller's session and commits unless told
not to; none of them raises into a payment path (callers wrap them).
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

DEPOSIT_KINDS = ("deposit", "full")
COLLECT_KINDS = ("deposit", "full", "balance", "extra")
# Money that arrived (refunds are subtracted separately).
COUNTED = ("verified", "refunded", "partially_refunded", "disputed", "dispute_lost")
SALES_TASK_KINDS = ("new_lead", "closer_handback", "promised_callback", "followup_touch")

# Permissions (system_config, comma-separated usernames). Defaults are the
# brief's recommendation, pending owner approval: overrides = owner only;
# offline money = owner + Amy (olga). Never "every admin".
OVERRIDE_USERS_KEY = "sales_override_users"
OVERRIDE_USERS_DEFAULT = "alanbonner"
OFFLINE_VERIFIERS_KEY = "offline_payment_verifiers"
OFFLINE_VERIFIERS_DEFAULT = "alanbonner,olga"


class NotAllowed(Exception):
    """The actor may not do this. Nothing was written."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _cents(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# ── permissions ──────────────────────────────────────────────────────────

def _users(db, key: str, default: str) -> set[str]:
    from database import SystemConfig
    try:
        raw = SystemConfig.get(db, key, default)
    except Exception:  # noqa: BLE001 - unreadable = the safe default
        raw = default
    return {u.strip().lower() for u in str(raw if raw is not None else default).split(",") if u.strip()}


def can_override(db, username: str) -> bool:
    return bool(username) and username.strip().lower() in _users(db, OVERRIDE_USERS_KEY, OVERRIDE_USERS_DEFAULT)


def can_verify_offline(db, username: str) -> bool:
    return bool(username) and username.strip().lower() in _users(db, OFFLINE_VERIFIERS_KEY, OFFLINE_VERIFIERS_DEFAULT)


# ── small helpers ────────────────────────────────────────────────────────

def _audit(db, lead_id: str, *, actor: str, event: str, from_value: str = "", to_value: str = "",
           reason: str = "") -> None:
    from database import SalesAuditLog
    db.add(SalesAuditLog(id=str(uuid.uuid4()), lead_id=lead_id or "", actor=actor or "", event=event,
                         from_value=from_value or "", to_value=to_value or "", reason=(reason or "")[:500],
                         at=_now()))


def review(db, kind: str, dedupe_key: str, *, lead_id: str = "", sale_id: str = "",
           payment_key: str = "", detail: dict | None = None):
    """Open a review item once per dedupe_key. Returns the row."""
    from database import PaymentReviewItem
    row = db.query(PaymentReviewItem).filter(PaymentReviewItem.dedupe_key == dedupe_key).first()
    if row is not None:
        return row
    row = PaymentReviewItem(id=str(uuid.uuid4()), dedupe_key=dedupe_key, kind=kind, lead_id=lead_id or "",
                            sale_id=sale_id or "", payment_key=payment_key or "",
                            detail=json.dumps(detail or {}, default=str), status="open", created_at=_now())
    db.add(row)
    db.flush()
    return row


def get_payment(db, key: str):
    """A payment by its key or any alias."""
    from database import SalePayment, SalePaymentAlias
    if not key:
        return None
    row = db.query(SalePayment).filter(SalePayment.payment_key == key).first()
    if row is not None:
        return row
    alias = db.query(SalePaymentAlias).filter(SalePaymentAlias.alias_key == key).first()
    if alias is not None:
        return db.query(SalePayment).filter(SalePayment.id == alias.payment_id).first()
    return None


def add_alias(db, alias_key: str, payment, *, by: str = "system") -> bool:
    """Record that alias_key names the same underlying payment. False when
    the key already belongs to a different payment (left alone + review)."""
    from database import SalePaymentAlias
    if not alias_key or payment is None or alias_key == payment.payment_key:
        return False
    other = get_payment(db, alias_key)
    if other is not None:
        if other.id != payment.id:
            review(db, "payment_identity_conflict", f"alias_conflict:{alias_key}:{payment.id}",
                   lead_id=payment.lead_id, payment_key=payment.payment_key,
                   detail={"alias": alias_key, "already_on": other.payment_key})
        return False
    db.add(SalePaymentAlias(alias_key=alias_key, payment_id=payment.id, created_by=by, created_at=_now()))
    db.flush()
    return True


def lead_sales(db, lead_id: str, *, include_cancelled: bool = False) -> list:
    from database import Sale
    q = db.query(Sale).filter(Sale.lead_id == lead_id)
    if not include_cancelled:
        q = q.filter(Sale.status != "cancelled")
    return sorted(q.all(), key=lambda s: (s.project_seq or 0))


def _payments(db, sale_id: str) -> list:
    from database import SalePayment
    return db.query(SalePayment).filter(SalePayment.sale_id == sale_id).all()


# ── the numbers ──────────────────────────────────────────────────────────

def financials(db, sale) -> dict:
    """Every money measure for one sale, in cents, derived from the ledgers."""
    from database import SaleAdjustment, SaleInvoice
    adjs = db.query(SaleAdjustment).filter(SaleAdjustment.sale_id == sale.id).all()
    change = sum(_cents(a.amount_cents) for a in adjs if a.kind in ("change_order", "invoice_reconciliation"))
    reductions = sum(abs(_cents(a.amount_cents)) for a in adjs if a.kind in ("discount", "credit"))
    invs = [i for i in db.query(SaleInvoice).filter(SaleInvoice.sale_id == sale.id).all() if i.status != "void"]
    invoiced = sum(_cents(i.amount_cents) - _cents(i.deposit_credit_cents) for i in invs)
    pays = [p for p in _payments(db, sale.id) if p.status in COUNTED]
    gross = sum(_cents(p.amount_cents) for p in pays)
    refunds = sum(min(_cents(p.refunded_cents), _cents(p.amount_cents)) for p in pays)
    deposit = sum(_cents(p.amount_cents) - min(_cents(p.refunded_cents), _cents(p.amount_cents))
                  for p in pays if p.kind == "deposit")
    tax_known = [p for p in pays if p.tax_cents is not None]
    fee_known = [p for p in pays if p.fee_cents is not None]
    current = _cents(sale.original_value_cents) + change
    net = gross - refunds
    owed = current - reductions - net
    cancelled = sale.status == "cancelled"
    has_final = any(i.kind == "final" for i in invs)
    # The job as billed: a final invoice's gross total (it may show the
    # deposit as a credit) or, for balance-only bills, every bill net of
    # credits, whichever is larger, so the deposit is never counted twice
    # and never dropped.
    billed_gross = sum(_cents(i.amount_cents) for i in invs if i.kind in ("final", "additional"))
    final_invoiced = max(invoiced, billed_gross) if has_final else 0
    return {
        "sale_key": sale.sale_key,
        "status": sale.status,
        # Phase 2D value separation: three numbers that never overwrite
        # each other. booked = the price at booking (immutable), final
        # invoiced = what the job was billed once a final invoice exists
        # (change orders included, deposit credits not double counted),
        # collected = verified payments minus refunds.
        "booked_value_cents": _cents(sale.original_value_cents),
        "final_invoiced_value_cents": final_invoiced,
        "has_final_invoice": has_final,
        "collected_revenue_cents": net,
        "original_value_cents": _cents(sale.original_value_cents),
        "original_won_at": sale.won_at or "",
        "change_orders_cents": change,
        "current_value_cents": current,
        "credits_discounts_cents": reductions,
        "invoiced_cents": invoiced,
        "deposit_collected_cents": deposit,
        "gross_payments_cents": gross,
        "refunds_cents": refunds,
        "net_collected_cents": net,
        "outstanding_cents": 0 if cancelled else max(0, owed),
        "overpaid_cents": max(0, -owed),
        "tax_cents": sum(_cents(p.tax_cents) for p in tax_known) if tax_known else None,
        "fees_cents": sum(_cents(p.fee_cents) for p in fee_known) if fee_known else None,
        "has_verified_payment": bool(pays),
    }


def deal_value_cents(sale) -> int:
    """The one number a sold job carries on the dashboard AND on its GHL
    card (Alan 2026-12-10: "like a mirror"): the final invoice total once
    one exists, else the booked price plus change orders."""
    final = _cents(getattr(sale, "final_invoiced_value_cents", 0))
    return final if final > 0 else _cents(sale.current_value_cents)


def _refresh(db, sale) -> dict:
    """Recompute the stored current value; queue a GHL value sync when it
    moved, and push the deal value to GHL right away when it changed.
    Returns financials()."""
    before = deal_value_cents(sale)
    fin = financials(db, sale)
    if _cents(sale.current_value_cents) != fin["current_value_cents"]:
        sale.current_value_cents = fin["current_value_cents"]
        sale.updated_at = _now()
        _queue_ghl(db, sale.lead_id, reason="value_changed")
    # Phase 2D: stored copies of the derived values (never typed in).
    if _cents(getattr(sale, "final_invoiced_value_cents", 0)) != fin["final_invoiced_value_cents"]:
        sale.final_invoiced_value_cents = fin["final_invoiced_value_cents"]
        sale.updated_at = _now()
    if _cents(getattr(sale, "collected_revenue_cents", 0)) != fin["collected_revenue_cents"]:
        sale.collected_revenue_cents = fin["collected_revenue_cents"]
        sale.updated_at = _now()
    if deal_value_cents(sale) != before and sale.status != "cancelled":
        _mirror_value(db, sale.lead_id)
    return fin


def _mirror_value(db, lead_id: str) -> None:
    try:
        from database import Lead
        from services import sales_outbox
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is not None:
            sales_outbox.push_value_now(db, lead)
    except Exception as e:  # noqa: BLE001 - a GHL hiccup never touches the money
        logger.warning("sale_lifecycle: GHL value mirror failed for %s: %s", lead_id, e)


def is_settled(db, sale) -> bool:
    """Paid out: a final (full/balance) payment in and nothing owed."""
    fin = financials(db, sale)
    finals = [p for p in _payments(db, sale.id) if p.status in COUNTED and p.kind in ("full", "balance")]
    return bool(finals) and fin["outstanding_cents"] <= 0


def customer_lifetime(db, lead_ids) -> dict:
    """Lifetime booked / current / invoiced / net collected across a
    customer's distinct sales (derived, never stored)."""
    from database import Sale
    ids = [i for i in ([lead_ids] if isinstance(lead_ids, str) else list(lead_ids or [])) if i]
    sales = db.query(Sale).filter(Sale.lead_id.in_(ids)).all() if ids else []
    out = {"sales": 0, "cancelled_sales": 0, "booked_original_cents": 0, "current_value_cents": 0,
           "invoiced_cents": 0, "net_collected_cents": 0, "outstanding_cents": 0,
           "final_invoiced_value_cents": 0}
    for s in sales:
        fin = financials(db, s)
        if s.status == "cancelled":
            out["cancelled_sales"] += 1
        else:
            out["sales"] += 1
            out["booked_original_cents"] += fin["original_value_cents"]
            out["current_value_cents"] += fin["current_value_cents"]
            out["outstanding_cents"] += fin["outstanding_cents"]
            out["final_invoiced_value_cents"] += fin["final_invoiced_value_cents"]
        out["invoiced_cents"] += fin["invoiced_cents"]
        out["net_collected_cents"] += fin["net_collected_cents"]
    out["booked_value_cents"] = out["booked_original_cents"]
    out["collected_revenue_cents"] = out["net_collected_cents"]
    return out


def customer_lead_ids(db, lead) -> list[str]:
    """Every lead row that is the same customer: same GHL contact, same
    phone (last 10 digits) or same email. Exact matches only, never names."""
    from database import Lead
    if lead is None:
        return []
    ids = {lead.id}
    conds = []
    if (getattr(lead, "ghl_contact_id", "") or "").strip():
        conds.append(Lead.ghl_contact_id == lead.ghl_contact_id)
    if (getattr(lead, "phone_key", "") or "").strip():
        conds.append(Lead.phone_key == lead.phone_key)
    email = (getattr(lead, "contact_email", "") or "").strip().lower()
    if email:
        from sqlalchemy import func
        conds.append(func.lower(Lead.contact_email) == email)
    if conds:
        from sqlalchemy import or_
        ids |= {r[0] for r in db.query(Lead.id).filter(or_(*conds)).all()}
    return sorted(ids)


def customer_lifetime_value(db, lead) -> dict:
    """Lifetime value across ALL of a customer's sales and projects, on
    every lead row that is the same person (customer_lead_ids). Booked,
    final invoiced and collected are kept apart; derived, never stored."""
    ids = customer_lead_ids(db, lead)
    return {**customer_lifetime(db, ids), "lead_ids": ids}


# ── paid? (for the send gate) ────────────────────────────────────────────

def has_recorded_money(db, lead, now_iso: str = "") -> bool:
    """True when ANY money from this customer is on record anywhere: a sale
    payment (verified or still waiting for an offline verifier), a Stripe or
    hand-marked payment, a lead deposit (QuickBooks or hand-marked), a paid
    QuickBooks invoice, or a job marked paid. Deliberately broad: it is what
    keeps paying customers out of sales outreach (brief v2 §3/§12)."""
    from database import (SalePayment, CustomerPayment, PayLink, QuickbooksInvoice, ScheduledJob, Sale)
    lid = getattr(lead, "id", "") or ""
    if not lid:
        return False

    def _by(v) -> bool:
        return not now_iso or not v or str(v) <= now_iso

    if (getattr(lead, "deposit_status", "") or "") == "paid" and _by(getattr(lead, "deposit_paid_at", "")):
        return True
    if getattr(lead, "deposit_paid_at", None) and _by(lead.deposit_paid_at):
        return True
    for (st, at) in db.query(SalePayment.status, SalePayment.settled_at).filter(SalePayment.lead_id == lid).all():
        if st in COUNTED + ("unverified",) and _by(at):
            return True
    if db.query(Sale.id).filter(Sale.lead_id == lid, Sale.status != "cancelled",
                                Sale.first_verified_payment_at != "").first() is not None:
        return True
    for (at,) in db.query(CustomerPayment.created_at).filter(CustomerPayment.lead_id == lid,
                                                             CustomerPayment.amount_cents > 0).all():
        if _by(at):
            return True
    for (at,) in db.query(PayLink.paid_at).filter(PayLink.lead_id == lid, PayLink.kind.in_(COLLECT_KINDS),
                                                  (PayLink.status == "paid")
                                                  | (PayLink.paid_at.isnot(None) & (PayLink.paid_at != ""))).all():
        if _by(at):
            return True
    for (d,) in db.query(QuickbooksInvoice.txn_date).filter(QuickbooksInvoice.lead_id == lid,
                                                            QuickbooksInvoice.amount_paid > 0).all():
        if not now_iso or not d or str(d)[:10] <= now_iso[:10]:
            return True
    for (at,) in db.query(ScheduledJob.paid_at).filter(ScheduledJob.lead_id == lid,
                                                       ScheduledJob.payment_status == "paid").all():
        if _by(at):
            return True
    return False


def paid_lead_ids(db) -> set[str]:
    """Every lead with money on record: the same sources as
    has_recorded_money (no date cut-off), in a handful of bulk queries
    instead of a dozen per lead. Used by the Closed jobs map (Alan,
    2026-12-08: "anybody that's closed a job and paid $250, or jobs that
    we've already got paid for")."""
    from database import (Lead, SalePayment, CustomerPayment, PayLink, QuickbooksInvoice, ScheduledJob, Sale)
    ids: set[str] = set()

    def add(q) -> None:
        ids.update(r[0] for r in q.all() if r[0])

    add(db.query(Lead.id).filter((Lead.deposit_status == "paid")
                                 | (Lead.deposit_paid_at.isnot(None) & (Lead.deposit_paid_at != ""))))
    add(db.query(SalePayment.lead_id).filter(SalePayment.status.in_(COUNTED + ("unverified",))))
    add(db.query(Sale.lead_id).filter(Sale.status != "cancelled", Sale.first_verified_payment_at != ""))
    add(db.query(CustomerPayment.lead_id).filter(CustomerPayment.amount_cents > 0))
    add(db.query(PayLink.lead_id).filter(PayLink.kind.in_(COLLECT_KINDS),
                                         (PayLink.status == "paid")
                                         | (PayLink.paid_at.isnot(None) & (PayLink.paid_at != ""))))
    add(db.query(QuickbooksInvoice.lead_id).filter(QuickbooksInvoice.amount_paid > 0))
    add(db.query(ScheduledJob.lead_id).filter(ScheduledJob.payment_status == "paid"))
    return ids


def has_open_sale(db, lead) -> bool:
    """A won sale (any door, override included) that isn't cancelled."""
    lid = getattr(lead, "id", "") or ""
    return bool(lid) and bool(lead_sales(db, lid))


# ── sale creation + the Won side effects ─────────────────────────────────

def _latest_estimate_price_cents(db, lead_id: str) -> tuple[int, str]:
    from database import Estimate
    ests = db.query(Estimate).filter(Estimate.lead_id == lead_id).all()
    ests.sort(key=lambda e: e.created_at or "", reverse=True)
    for e in ests:
        if e.status == "closed" and float(e.closed_price or 0) > 0:
            return int(round(float(e.closed_price) * 100)), e.id
    return 0, ""


def _create_sale(db, lead, *, method: str, value_cents: int, value_source: str, actor: str,
                 closed_by: str = "", closed_by_source: str = "", estimate_id: str = "",
                 won_at: str = ""):
    from database import Sale
    seq = max([s.project_seq or 0 for s in lead_sales(db, lead.id, include_cancelled=True)] or [0]) + 1
    now = _now()
    sale = Sale(id=str(uuid.uuid4()), sale_key=f"sale:{lead.id}:{seq}", lead_id=lead.id, project_seq=seq,
                estimate_id=estimate_id or "", status="won", won_method=method, won_at=won_at or now,
                won_recorded_by=actor or "", closed_by=closed_by or "", closed_by_source=closed_by_source or "",
                original_value_cents=int(value_cents or 0), value_source=value_source,
                current_value_cents=int(value_cents or 0), created_at=now, updated_at=now)
    db.add(sale)
    db.flush()
    if not value_cents:
        review(db, "missing_job_value", f"missing_job_value:{sale.sale_key}", lead_id=lead.id,
               sale_id=sale.id, detail={"won_method": method,
                                        "note": "Won with no confirmed job value on record; enter it, never guess."})
    return sale


def _queue_ghl(db, lead_id: str, *, reason: str) -> None:
    try:
        from database import Lead
        from services import sales_outbox
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is not None:
            sales_outbox.enqueue_opportunity_sync(db, lead, reason=reason)
    except Exception as e:  # noqa: BLE001 - a queue hiccup never touches the money
        logger.warning("sale_lifecycle: GHL sync queue failed for %s: %s", lead_id, e)


def _meta_resolve(db, sale) -> None:
    """Meta purchase eligibility, once per sale. Overrides wait for real
    money (owner decision pending); a later verified deposit makes the
    FIRST and only purchase event eligible. Queued only with meta_capi_on."""
    if sale.meta_status in ("eligible", "queued", "historical"):
        return
    if not sale.first_verified_payment_at:
        sale.meta_status = "awaiting_payment"
        return
    sale.meta_status = "eligible"
    sale.meta_event_key = f"meta:purchase:{sale.sale_key}"
    try:
        from services import sales_flags, sales_outbox
        if sales_flags.is_on(db, sales_flags.META_CAPI):
            if sales_outbox.enqueue_meta_purchase(db, sale):
                sale.meta_status = "queued"
    except Exception as e:  # noqa: BLE001
        logger.warning("sale_lifecycle: meta queue failed for %s: %s", sale.sale_key, e)


def _cancel_sales_tasks(db, lead_id: str, outcome: str) -> int:
    from database import TaskFollowUp
    n = 0
    for t in (db.query(TaskFollowUp)
              .filter(TaskFollowUp.lead_id == lead_id, TaskFollowUp.status == "pending",
                      TaskFollowUp.kind.in_(SALES_TASK_KINDS)).all()):
        t.status = "cancelled"
        t.outcome = outcome
        t.completed_at = _now()
        n += 1
    return n


def _stop_campaigns(db, lead) -> None:
    from database import FollowUpRun
    open_runs = (db.query(FollowUpRun.id)
                 .filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family != "",
                         FollowUpRun.status.in_(("active", "deferred"))).first())
    if open_runs is None:
        return
    try:
        from services import followup_engine
        followup_engine.stop_runs(db, lead, "won")
    except Exception as e:  # noqa: BLE001
        logger.warning("sale_lifecycle: stop_runs failed for %s: %s", lead.id, e)


def _write_booked_event(db, sale) -> None:
    """The BOOKED half of sales_events (source app), once per sale."""
    from database import SalesEvent
    key = f"sale:{sale.sale_key}"
    if db.query(SalesEvent.id).filter(SalesEvent.dedupe_key == key).first() is not None:
        return
    db.add(SalesEvent(id=str(uuid.uuid4()), lead_id=sale.lead_id, event_type="won",
                      actor_sub=sale.closed_by or "", actor_name="", value_cents=_cents(sale.original_value_cents),
                      detail_json=json.dumps({"sale_key": sale.sale_key, "won_method": sale.won_method,
                                              "value_source": sale.value_source,
                                              "recorded_by": sale.won_recorded_by}),
                      occurred_at=sale.won_at, source="app", dedupe_key=key, created_at=_now()))


def _on_won(db, lead, sale, *, actor: str, override: bool) -> None:
    """What a NEW sale does, both doors, in one order (brief §3 downstream)."""
    from services import sales_stage
    # 1. Dashboard sales state (the 5/6-stage board keeps its existing gate:
    #    leads already on the board or owned by the dashboard).
    if (lead.sales_stage or "") != "won" and ((lead.sales_stage or "") or sales_stage.is_dashboard_owned(lead)):
        sales_stage.transition(db, lead, "won", actor=actor, reason=f"sale {sale.sale_key} ({sale.won_method})",
                               via_payment=not override, override=override, commit=False)
    if sale.closed_by and not (lead.closed_by or ""):
        lead.closed_by = sale.closed_by
    # 2. Stop this opportunity's sales campaigns + close its sales tasks.
    _stop_campaigns(db, lead)
    _cancel_sales_tasks(db, lead.id, "won")
    # 3. The record: audit + booked ledger + ops hand-off marker.
    _audit(db, lead.id, actor=actor, event="sale_won", to_value=sale.sale_key,
           reason=f"{sale.won_method} value={sale.original_value_cents} source={sale.value_source}")
    _write_booked_event(db, sale)
    sale.ops_handoff_at = sale.ops_handoff_at or _now()
    # 4. Meta eligibility (queued only with meta_capi_on) + GHL mirror.
    _meta_resolve(db, sale)
    _queue_ghl(db, lead.id, reason="won")


# ── payments ─────────────────────────────────────────────────────────────

def _ctx(payment) -> dict:
    try:
        return json.loads(payment.detail or "{}") or {}
    except ValueError:
        return {}


def _legacy_sale(db, lead):
    """A lead whose deposit was paid before this lifecycle existed has no
    sale row. Build it from the recorded facts only (deposit date + amount,
    the estimate's closed price), never fires Won side effects or Meta."""
    from database import CustomerPayment, SalePayment
    if lead_sales(db, lead.id, include_cancelled=True):
        return None
    if not ((lead.deposit_status or "") == "paid" or lead.deposit_paid_at):
        return None
    value, est_id = _latest_estimate_price_cents(db, lead.id)
    sale = _create_sale(db, lead, method="deposit", value_cents=value,
                        value_source="estimate_closed_price" if value else "unknown", actor="legacy_record",
                        closed_by_source="legacy (before the sale lifecycle)", estimate_id=est_id,
                        won_at=lead.deposit_paid_at or _now())
    sale.meta_status = "historical"   # no Meta backfill, ever
    sale.ops_handoff_at = sale.won_at
    cp = (db.query(CustomerPayment).filter(CustomerPayment.lead_id == lead.id, CustomerPayment.kind == "deposit")
          .order_by(CustomerPayment.created_at.asc()).first())
    if cp is not None and cp.stripe_session_id:
        key, amt, at = f"stripe_session:{cp.stripe_session_id}", _cents(cp.amount_cents), cp.created_at
    elif cp is not None:
        key, amt, at = f"customer_payment:{cp.id}", _cents(cp.amount_cents), cp.created_at
    else:
        key, amt, at = f"legacy_deposit:{lead.id}", int(round(float(lead.deposit_amount or 0) * 100)), lead.deposit_paid_at
    if get_payment(db, key) is None and amt > 0:
        db.add(SalePayment(id=str(uuid.uuid4()), payment_key=key, sale_id=sale.id, lead_id=lead.id,
                           source="legacy", kind="deposit", method=lead.deposit_paid_method or "", status="verified",
                           amount_cents=amt, settled_at=at or "", recorded_by="legacy_record",
                           customer_payment_id=(cp.id if cp is not None else ""), detail="{}",
                           created_at=_now(), updated_at=_now()))
        sale.first_verified_payment_at = at or _now()
        sale.deposit_verified_at = at or _now()
        db.flush()
    return sale


def _allocate(db, lead, payment, *, actor: str) -> dict:
    """Put a verified payment on the right sale; Won on a new sale."""
    ctx = _ctx(payment)
    now = _now()
    sales = lead_sales(db, lead.id)
    latest = sales[-1] if sales else None
    if payment.kind in DEPOSIT_KINDS:
        attach = None
        if not ctx.get("new_project") and latest is not None:
            has_money = any(p.status in COUNTED for p in _payments(db, latest.id))
            if not has_money:
                attach = latest                    # deposit after an override
            elif not is_settled(db, latest):
                # A second deposit on a job that already has money: a double
                # payment, a cross-system copy, or a new project. A person
                # decides; nothing is counted until then.
                payment.status = "review"
                review(db, "ambiguous_deposit", f"ambiguous:{payment.payment_key}", lead_id=lead.id,
                       sale_id=latest.id, payment_key=payment.payment_key,
                       detail={"amount_cents": payment.amount_cents, "source": payment.source,
                               "open_sale": latest.sale_key,
                               "note": "Second deposit on an open sale: same payment in another system, "
                                       "a double payment, or a new project?"})
                return {"result": "review", "sale_key": latest.sale_key}
        if attach is not None:
            payment.sale_id = attach.id
            attach.first_verified_payment_at = attach.first_verified_payment_at or (payment.settled_at or now)
            if payment.kind == "deposit":
                attach.deposit_verified_at = attach.deposit_verified_at or (payment.settled_at or now)
            attach.updated_at = now
            _audit(db, lead.id, actor=actor, event="sale_payment", to_value=attach.sale_key,
                   reason=f"{payment.kind} {payment.amount_cents} after override ({payment.payment_key})")
            _meta_resolve(db, attach)
            if ctx.get("invoice_amount_cents"):
                _invoice_for_payment(db, lead, attach, payment, ctx)
            _refresh(db, attach)
            return {"result": "attached", "sale_key": attach.sale_key, "new_sale": False}
        value = _cents(ctx.get("job_value_cents"))
        source = "pay_link_job_total" if value else ""
        if not value and payment.kind == "full":
            value, source = _cents(payment.amount_cents), "full_payment"
        est_id = ctx.get("estimate_id", "")
        if not value:
            value, est2 = _latest_estimate_price_cents(db, lead.id)
            source = "estimate_closed_price" if value else "unknown"
            est_id = est_id or est2
        sale = _create_sale(db, lead, method=payment.kind, value_cents=value, value_source=source,
                            actor=actor, closed_by=ctx.get("closed_by", ""),
                            closed_by_source=ctx.get("closed_by_source", "") or ("given" if ctx.get("closed_by") else "unknown"),
                            estimate_id=est_id, won_at=payment.settled_at or now)
        payment.sale_id = sale.id
        sale.first_verified_payment_at = payment.settled_at or now
        if payment.kind == "deposit":
            sale.deposit_verified_at = payment.settled_at or now
        db.flush()
        if ctx.get("invoice_amount_cents"):
            _invoice_for_payment(db, lead, sale, payment, ctx)
        _on_won(db, lead, sale, actor=actor, override=False)
        _refresh(db, sale)
        return {"result": "won", "sale_key": sale.sale_key, "new_sale": True}

    # balance / extra: the open job's money.
    final_won = _final_payment_won_on(db) and _is_final_invoice_payment(payment, ctx)
    open_sales = [s for s in sales if not is_settled(db, s)]
    if final_won and len(open_sales) > 1:
        # Phase 2D: more than one open project could own this final bill.
        # A person picks; nothing is guessed or counted until then.
        payment.status = "review"
        review(db, "ambiguous_final_payment", f"ambiguous_final:{payment.payment_key}", lead_id=lead.id,
               payment_key=payment.payment_key,
               detail={"amount_cents": payment.amount_cents, "source": payment.source,
                       "open_sales": [s.sale_key for s in open_sales],
                       "note": "A final invoice was paid and more than one open job could own it."})
        return {"result": "review"}
    target = next((s for s in reversed(sales) if not is_settled(db, s)), None) or latest
    if target is None:
        target = _legacy_sale(db, lead)
    if target is None and final_won:
        return _won_from_final_payment(db, lead, payment, ctx, actor=actor)
    if target is None:
        review(db, "unmatched_payment", f"unmatched:{payment.payment_key}", lead_id=lead.id,
               payment_key=payment.payment_key,
               detail={"kind": payment.kind, "amount_cents": payment.amount_cents, "source": payment.source,
                       "note": "Money with no sale to put it on. Never allocated to an unrelated job."})
        return {"result": "unmatched"}
    payment.sale_id = target.id
    target.updated_at = now
    _audit(db, lead.id, actor=actor, event="sale_payment", to_value=target.sale_key,
           reason=f"{payment.kind} {payment.amount_cents} ({payment.payment_key})")
    if ctx.get("invoice_amount_cents"):
        _invoice_for_payment(db, lead, target, payment, ctx)
    fin = _refresh(db, target)
    if fin["overpaid_cents"] > 0:
        review(db, "overpayment_or_double_count", f"overpaid:{target.sale_key}:{fin['net_collected_cents']}",
               lead_id=lead.id, sale_id=target.id, payment_key=payment.payment_key,
               detail={"overpaid_cents": fin["overpaid_cents"],
                       "note": "Collected more than the job's value: an unrecorded change order, a deposit "
                               "counted twice, or a real overpayment."})
    return {"result": "allocated", "sale_key": target.sale_key, "new_sale": False}


def _final_payment_won_on(db) -> bool:
    try:
        from services import sales_flags
        return sales_flags.is_on(db, sales_flags.FINAL_PAYMENT_WON)
    except Exception:  # noqa: BLE001 - unreadable = off
        return False


def _is_final_invoice_payment(payment, ctx) -> bool:
    """A verified payment of a FINAL job invoice: a Stripe balance link, a
    paid QuickBooks job invoice, or a verified job marked paid."""
    return (payment.kind == "balance" and (ctx.get("invoice_kind") or "") == "final"
            and payment.status == "verified")


def _candidate_projects(db, lead, ctx) -> list[str]:
    """Jobs on the lead this payment could belong to. A payment that names
    its job has exactly one."""
    if ctx.get("job_id"):
        return [str(ctx["job_id"])]
    from database import ScheduledJob
    return [j.id for j in db.query(ScheduledJob).filter(ScheduledJob.lead_id == lead.id,
                                                        ScheduledJob.status != "cancelled").all()]


def _won_from_final_payment(db, lead, payment, ctx, *, actor: str) -> dict:
    """Phase 2D (sales_flags final_payment_won_on): a verified final invoice
    paid on a project that was never marked Won (no deposit, no override)
    closes it Won now, once. No deposit row is invented; the payment stays a
    balance payment. Two or more possible projects -> review, never a guess."""
    projects = _candidate_projects(db, lead, ctx)
    if len(projects) > 1:
        payment.status = "review"
        review(db, "ambiguous_final_payment", f"ambiguous_final:{payment.payment_key}", lead_id=lead.id,
               payment_key=payment.payment_key,
               detail={"amount_cents": payment.amount_cents, "source": payment.source, "jobs": projects,
                       "note": "A final invoice was paid with no sale on record and the lead has more "
                               "than one job. Which project is it?"})
        return {"result": "review"}
    value = _cents(ctx.get("job_value_cents"))
    source = "pay_link_job_total" if value else ""
    if not value and _cents(ctx.get("invoice_amount_cents")):
        value, source = _cents(ctx.get("invoice_amount_cents")), "final_invoice_total"
    est_id = ctx.get("estimate_id", "")
    if not value:
        value, est2 = _latest_estimate_price_cents(db, lead.id)
        source = "estimate_closed_price" if value else ""
        est_id = est_id or est2
    if not value:
        value, source = _cents(payment.amount_cents), "final_payment_amount"
    now = _now()
    sale = _create_sale(db, lead, method="final_payment", value_cents=value, value_source=source,
                        actor=actor, closed_by=ctx.get("closed_by", ""),
                        closed_by_source=ctx.get("closed_by_source", "") or ("given" if ctx.get("closed_by") else "unknown"),
                        estimate_id=est_id, won_at=payment.settled_at or now)
    payment.sale_id = sale.id
    sale.first_verified_payment_at = payment.settled_at or now
    db.flush()
    if ctx.get("invoice_amount_cents"):
        _invoice_for_payment(db, lead, sale, payment, ctx)
    _on_won(db, lead, sale, actor=actor, override=False)
    _refresh(db, sale)
    return {"result": "won", "sale_key": sale.sale_key, "new_sale": True, "won_method": "final_payment"}


def _invoice_for_payment(db, lead, sale, payment, ctx) -> None:
    due = _cents(ctx.get("invoice_amount_cents")) - _cents(ctx.get("deposit_credit_cents"))
    record_invoice(db, lead, ctx.get("invoice_key") or f"payment:{payment.payment_key}",
                   kind=ctx.get("invoice_kind") or ("deposit" if payment.kind == "deposit" else "final"),
                   amount_cents=_cents(ctx.get("invoice_amount_cents")),
                   deposit_credit_cents=_cents(ctx.get("deposit_credit_cents")),
                   status="paid" if _cents(payment.amount_cents) >= due else "partial",
                   sale=sale, source=payment.source, commit=False)


def record_payment(db, lead, *, source: str, payment_key: str, kind: str, amount_cents: int,
                   status: str = "verified", method: str = "", actor: str = "", verified_by: str = "",
                   settled_at: str = "", aliases=(), customer_payment_id: str = "",
                   stripe_session_id: str = "", stripe_payment_intent_id: str = "", stripe_charge_id: str = "",
                   qb_invoice_id: str = "", qb_payment_id: str = "", job_value_cents: int | None = None,
                   estimate_id: str = "", new_project: bool = False, closed_by: str = "",
                   closed_by_source: str = "", tax_cents: int | None = None, fee_cents: int | None = None,
                   invoice_key: str = "", invoice_kind: str = "", invoice_amount_cents: int | None = None,
                   deposit_credit_cents: int = 0, amount_is_running_total: bool = False,
                   job_id: str = "", commit: bool = True) -> dict:
    """Record one payment, idempotently, and close/allocate on verification.

    status: verified (money in) | pending (ACH started) | failed |
    unverified (an offline payment keyed in by someone who may not verify).
    amount_is_running_total: the key names a bill whose paid total only
    grows (a QuickBooks invoice seen through its balance); the amount is
    updated, never added twice."""
    from database import SalePayment
    if lead is None or not payment_key:
        return {"result": "ignored"}
    kind = (kind or "").lower()
    keys = [payment_key] + [a for a in (aliases or ()) if a]
    existing = next((p for p in (get_payment(db, k) for k in keys) if p is not None), None)
    now = _now()
    if existing is not None:
        for k in keys:
            add_alias(db, k, existing, by=actor or "system")
        for attr, val in (("stripe_payment_intent_id", stripe_payment_intent_id),
                          ("stripe_charge_id", stripe_charge_id), ("qb_payment_id", qb_payment_id),
                          ("customer_payment_id", customer_payment_id)):
            if val and not getattr(existing, attr):
                setattr(existing, attr, val)
        out = {"result": "duplicate", "payment_key": existing.payment_key}
        if amount_is_running_total and status == "verified" and existing.status in COUNTED \
                and _cents(amount_cents) > _cents(existing.amount_cents):
            existing.amount_cents = _cents(amount_cents)
            existing.updated_at = now
            if existing.sale_id:
                from database import Sale
                sale = db.query(Sale).filter(Sale.id == existing.sale_id).first()
                if sale is not None:
                    ctx = _ctx(existing)
                    if ctx.get("invoice_amount_cents"):
                        _invoice_for_payment(db, lead, sale, existing, ctx)
                    _refresh(db, sale)
            out = {"result": "amount_updated", "payment_key": existing.payment_key}
        elif status == "verified" and existing.status in ("pending", "unverified", "failed"):
            existing.status = "verified"
            existing.verified_by = verified_by or existing.verified_by
            existing.settled_at = settled_at or now
            existing.updated_at = now
            out = {**_allocate(db, lead, existing, actor=actor or "system"), "payment_key": existing.payment_key}
        elif status == "failed" and existing.status == "pending":
            existing.status = "failed"
            existing.updated_at = now
            review(db, "failed_payment", f"failed:{existing.payment_key}", lead_id=lead.id,
                   payment_key=existing.payment_key, detail={"amount_cents": existing.amount_cents})
            out = {"result": "failed", "payment_key": existing.payment_key}
        if commit:
            db.commit()
        return out

    ctx = {"job_value_cents": job_value_cents, "estimate_id": estimate_id, "new_project": bool(new_project),
           "closed_by": closed_by, "closed_by_source": closed_by_source, "invoice_key": invoice_key,
           "invoice_kind": invoice_kind, "invoice_amount_cents": invoice_amount_cents,
           "deposit_credit_cents": deposit_credit_cents, "job_id": job_id or ""}
    payment = SalePayment(
        id=str(uuid.uuid4()), payment_key=payment_key, sale_id=None, lead_id=lead.id, source=source, kind=kind,
        method=method or "", status=status, amount_cents=_cents(amount_cents), refunded_cents=0,
        tax_cents=tax_cents, fee_cents=fee_cents, settled_at=(settled_at or now) if status == "verified" else "",
        recorded_by=actor or "", verified_by=verified_by if status == "verified" else "",
        customer_payment_id=customer_payment_id or "", stripe_session_id=stripe_session_id or "",
        stripe_payment_intent_id=stripe_payment_intent_id or "", stripe_charge_id=stripe_charge_id or "",
        qb_invoice_id=qb_invoice_id or "", qb_payment_id=qb_payment_id or "",
        detail=json.dumps(ctx, default=str), created_at=now, updated_at=now)
    db.add(payment)
    db.flush()
    for a in aliases or ():
        add_alias(db, a, payment, by=actor or "system")
    _audit(db, lead.id, actor=actor or "system", event="payment_recorded", to_value=payment_key,
           reason=f"{source} {kind} {amount_cents} {status}")
    if status == "verified" and kind in COLLECT_KINDS:
        out = _allocate(db, lead, payment, actor=actor or source or "system")
    elif status == "unverified":
        review(db, "offline_needs_verification", f"verify:{payment_key}", lead_id=lead.id,
               payment_key=payment_key, detail={"kind": kind, "amount_cents": amount_cents, "method": method,
                                                "keyed_in_by": actor,
                                                "note": "Offline money keyed in by someone who can't verify it. "
                                                        "Not counted as a sale until verified."})
        out = {"result": "unverified"}
    elif status == "failed":
        review(db, "failed_payment", f"failed:{payment_key}", lead_id=lead.id, payment_key=payment_key,
               detail={"amount_cents": amount_cents})
        out = {"result": "failed"}
    else:
        out = {"result": status}
    out["payment_key"] = payment_key
    if commit:
        db.commit()
    return out


def verify_payment(db, payment_key: str, *, actor: str, commit: bool = True) -> dict:
    """An authorized person verifies offline money that was keyed in by
    someone else. Raises NotAllowed (nothing written) otherwise."""
    if not can_verify_offline(db, actor):
        raise NotAllowed("You can't verify offline payments.")
    from database import Lead
    p = get_payment(db, payment_key)
    if p is None:
        raise ValueError("No such payment")
    if p.status != "unverified":
        return {"result": "unchanged", "status": p.status}
    lead = db.query(Lead).filter(Lead.id == p.lead_id).first()
    p.status = "verified"
    p.verified_by = actor
    p.settled_at = p.settled_at or _now()
    p.updated_at = _now()
    out = _allocate(db, lead, p, actor=actor)
    resolve_review(db, f"verify:{payment_key}", actor=actor, resolution="verified", commit=False)
    if commit:
        db.commit()
    return out


def record_offline_payment(db, lead, *, actor: str, method: str, amount_cents: int, kind: str = "deposit",
                           reference: str = "", job_value_cents: int | None = None, closed_by: str = "",
                           payment_key: str = "", commit: bool = True) -> dict:
    """Zelle / cash / check / other, verified by an allowed person: same
    result as a Stripe deposit. Raises NotAllowed for anyone else (nothing
    written; the caller can still use the old unverified bookkeeping)."""
    if not can_verify_offline(db, actor):
        raise NotAllowed("You can't verify offline payments.")
    if _cents(amount_cents) <= 0:
        raise ValueError("Amount must be more than $0")
    if payment_key:
        key = payment_key
    elif (reference or "").strip():
        key = f"offline:{lead.id}:{reference.strip()}"     # the check number / Zelle confirmation
    else:
        key = f"offline:{uuid.uuid4()}"
    return record_payment(db, lead, source="offline", payment_key=key, kind=kind, amount_cents=amount_cents,
                          status="verified", method=(method or "offline").lower(), actor=actor, verified_by=actor,
                          job_value_cents=job_value_cents, closed_by=closed_by,
                          closed_by_source="given" if closed_by else "", commit=commit)


# ── QuickBooks + job payment entry points ────────────────────────────────

def record_qb_deposit(db, lead, *, invoice_id: str, payment_id: str = "", commit: bool = True) -> dict:
    """A paid $250 QuickBooks deposit invoice (webhook Invoice or Payment
    event, or the 3 AM reconcile). Keyed by the invoice so the Invoice and
    the Payment event for the same money land on one payment, in any order."""
    if lead is None or not invoice_id:
        return {"result": "ignored"}
    amount = int(round(float(lead.deposit_amount or 0) * 100)) or 25000
    return record_payment(db, lead, source="quickbooks", payment_key=f"qb_deposit_invoice:{invoice_id}",
                          aliases=[f"qb_payment:{payment_id}"] if payment_id else [], kind="deposit",
                          amount_cents=amount, status="verified", method="quickbooks", actor="payment:quickbooks",
                          verified_by="quickbooks", settled_at=lead.deposit_paid_at or "", qb_invoice_id=invoice_id,
                          qb_payment_id=payment_id or "", invoice_key=f"qb:{invoice_id}", invoice_kind="deposit",
                          invoice_amount_cents=amount, commit=commit)


def record_job_payment(db, job, *, actor_sub: str = "", commit: bool = True) -> dict:
    """A job marked paid: a QuickBooks job invoice paid (webhook/reconcile)
    or a person marking the job paid by hand. The job's collected total is a
    running total on one payment row per invoice (or per job), so a
    redelivered event or a partial-then-full sequence never counts twice."""
    from database import Lead
    lead = db.query(Lead).filter(Lead.id == job.lead_id).first() if job and job.lead_id else None
    if lead is None:
        return {"result": "ignored"}
    amount = int(round(float(job.amount_collected or 0) * 100))
    if amount <= 0:
        return {"result": "ignored"}
    if job.qb_invoice_id:
        key, source = f"qb_invoice:{job.qb_invoice_id}", "quickbooks"
        status, actor, verified_by = "verified", "payment:quickbooks", "quickbooks"
    else:
        key, source = f"job_paid:{job.id}", "offline"
        ok = can_verify_offline(db, actor_sub)
        status, actor, verified_by = ("verified" if ok else "unverified"), (actor_sub or "staff"), (actor_sub if ok else "")
    inv_total = int(round(float(job.qb_invoice_amount or 0) * 100)) if job.qb_invoice_id else 0
    out = record_payment(db, lead, source=source, payment_key=key, kind="balance", amount_cents=amount,
                         status=status, method=job.payment_method or "", actor=actor, verified_by=verified_by,
                         settled_at=job.paid_at or "", qb_invoice_id=job.qb_invoice_id or "",
                         amount_is_running_total=True, invoice_key=f"qb:{job.qb_invoice_id}" if inv_total else "",
                         invoice_kind="final", invoice_amount_cents=inv_total or None, job_id=job.id,
                         commit=commit)
    return out


# ── override ─────────────────────────────────────────────────────────────

def record_override(db, lead, *, actor: str, reason: str, job_value_cents: int, payment_info: str = "",
                    closed_by: str = "", new_project: bool = False, commit: bool = True) -> dict:
    """Authorized manual Closed Won. Records actor, time, reason and the
    confirmed full job value. Never writes a payment, a deposit date or
    collected money. Idempotent per open sale: a second override on the same
    open sale changes nothing."""
    if not can_override(db, actor):
        raise NotAllowed("Only the owner can override Closed Won.")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("An override needs a reason.")
    if _cents(job_value_cents) <= 0:
        raise ValueError("An override needs the confirmed full job value.")
    sales = lead_sales(db, lead.id)
    if sales and not new_project and not is_settled(db, sales[-1]):
        return {"result": "already_won", "sale_key": sales[-1].sale_key}
    sale = _create_sale(db, lead, method="override", value_cents=_cents(job_value_cents), value_source="override",
                        actor=actor, closed_by=closed_by, closed_by_source="given" if closed_by else "unknown")
    now = _now()
    sale.override_by, sale.override_reason, sale.override_at = actor, reason[:500], now
    sale.override_payment_info = (payment_info or "")[:500]
    _on_won(db, lead, sale, actor=actor, override=True)
    review(db, "override_awaiting_payment", f"override_unpaid:{sale.sale_key}", lead_id=lead.id, sale_id=sale.id,
           detail={"by": actor, "reason": reason, "job_value_cents": job_value_cents,
                   "note": "Won by override with no verified money yet."})
    if commit:
        db.commit()
    return {"result": "won", "sale_key": sale.sale_key, "new_sale": True}


# ── changes after the sale ───────────────────────────────────────────────

def _sale(db, sale_or_id):
    from database import Sale
    if sale_or_id is None:
        return None
    if isinstance(sale_or_id, str):
        return db.query(Sale).filter((Sale.id == sale_or_id) | (Sale.sale_key == sale_or_id)).first()
    return sale_or_id


def record_change_order(db, sale, amount_cents: int, *, reason: str, actor: str, key: str = "",
                        kind: str = "change_order", commit: bool = True) -> dict:
    """Approved additional work (or discount/credit) after the sale. The
    original booked value never changes. Idempotent on key."""
    from database import SaleAdjustment
    sale = _sale(db, sale)
    if sale is None:
        raise ValueError("No such sale")
    if kind not in ("change_order", "discount", "credit"):
        raise ValueError("kind is change_order, discount or credit")
    key = key or f"{kind}:{sale.sale_key}:{uuid.uuid4()}"
    if db.query(SaleAdjustment.id).filter(SaleAdjustment.adj_key == key).first() is not None:
        return {"result": "duplicate", **financials(db, sale)}
    db.add(SaleAdjustment(id=str(uuid.uuid4()), adj_key=key, sale_id=sale.id, kind=kind,
                          amount_cents=int(amount_cents), reason=(reason or "")[:500], actor=actor or "",
                          effective_at=_now(), created_at=_now()))
    db.flush()
    _audit(db, sale.lead_id, actor=actor, event="sale_adjustment", to_value=sale.sale_key,
           reason=f"{kind} {amount_cents}: {reason}")
    fin = _refresh(db, sale)
    if commit:
        db.commit()
    return {"result": "recorded", **fin}


def record_invoice(db, lead, invoice_key: str, *, kind: str, amount_cents: int, deposit_credit_cents: int = 0,
                   tax_cents: int | None = None, issued_at: str = "", status: str = "open", sale=None,
                   source: str = "", commit: bool = True) -> dict:
    """A bill for a job (idempotent on invoice_key). Invoice creation is not
    cash. A paid bill that brings the invoiced total above the job's value
    raises the current value (audited reconciliation); a lower one is left
    for review, never silently lowered."""
    from database import SaleInvoice, SaleAdjustment
    sale = _sale(db, sale)
    if sale is None and lead is not None:
        open_sales = [s for s in lead_sales(db, lead.id) if not is_settled(db, s)]
        sale = open_sales[-1] if open_sales else None
    row = db.query(SaleInvoice).filter(SaleInvoice.invoice_key == invoice_key).first()
    now = _now()
    if row is None:
        row = SaleInvoice(id=str(uuid.uuid4()), invoice_key=invoice_key, sale_id=sale.id if sale else None,
                          lead_id=getattr(lead, "id", "") or (sale.lead_id if sale else ""), source=source, kind=kind,
                          amount_cents=_cents(amount_cents), tax_cents=tax_cents,
                          deposit_credit_cents=_cents(deposit_credit_cents), issued_at=issued_at or now,
                          status=status, created_at=now, updated_at=now)
        db.add(row)
    else:
        row.amount_cents = _cents(amount_cents) or row.amount_cents
        row.deposit_credit_cents = _cents(deposit_credit_cents) or row.deposit_credit_cents
        if status:
            row.status = status
        if sale is not None and not row.sale_id:
            row.sale_id = sale.id
        row.updated_at = now
    db.flush()
    if sale is None:
        review(db, "unmatched_invoice", f"unmatched_invoice:{invoice_key}", lead_id=getattr(lead, "id", ""),
               detail={"amount_cents": amount_cents, "note": "Invoice with no sale; not allocated to any job."})
        if commit:
            db.commit()
        return {"result": "unmatched"}
    fin = financials(db, sale)
    if row.status == "paid" and fin["invoiced_cents"] > fin["current_value_cents"]:
        delta = fin["invoiced_cents"] - fin["current_value_cents"]
        key = f"recon:{invoice_key}:{fin['invoiced_cents']}"
        if db.query(SaleAdjustment.id).filter(SaleAdjustment.adj_key == key).first() is None:
            db.add(SaleAdjustment(id=str(uuid.uuid4()), adj_key=key, sale_id=sale.id, kind="invoice_reconciliation",
                                  amount_cents=delta, reason=f"Invoiced total {fin['invoiced_cents']} above job value",
                                  actor="system", effective_at=now, created_at=now))
            db.flush()
    elif row.status == "paid" and kind == "final" and fin["invoiced_cents"] < fin["current_value_cents"]:
        review(db, "invoiced_below_value", f"under_invoiced:{sale.sale_key}:{fin['invoiced_cents']}",
               lead_id=sale.lead_id, sale_id=sale.id,
               detail={"invoiced_cents": fin["invoiced_cents"], "current_value_cents": fin["current_value_cents"]})
    fin = _refresh(db, sale)
    if commit:
        db.commit()
    return {"result": "recorded", **fin}


# ── refunds, disputes, cancellation ──────────────────────────────────────

def _mirror_customer_payment(db, p) -> None:
    from database import CustomerPayment
    if not p.customer_payment_id:
        return
    cp = db.query(CustomerPayment).filter(CustomerPayment.id == p.customer_payment_id).first()
    if cp is None:
        return
    cp.refunded_cents = _cents(p.refunded_cents)
    cp.status = p.status if p.status != "verified" else ""
    if p.refunded_cents and not cp.refunded_at:
        cp.refunded_at = _now()
    if p.stripe_charge_id and not cp.stripe_charge_id:
        cp.stripe_charge_id = p.stripe_charge_id


def record_refund(db, *, payment_key: str, refunded_total_cents: int, event_key: str = "",
                  charge_id: str = "", actor: str = "stripe", commit: bool = True) -> dict:
    """A refund (absolute refunded total, so replays and out-of-order events
    are harmless). Net collected drops, a review task opens, the sale stays
    Won and no sales outreach restarts."""
    p = get_payment(db, payment_key) or (get_payment(db, f"stripe_charge:{charge_id}") if charge_id else None)
    if p is None:
        review(db, "unmatched_refund", f"unmatched_refund:{event_key or payment_key}",
               payment_key=payment_key, detail={"refunded_total_cents": refunded_total_cents,
                                                "charge_id": charge_id})
        if commit:
            db.commit()
        return {"result": "unmatched"}
    if charge_id:
        if not p.stripe_charge_id:
            p.stripe_charge_id = charge_id
        add_alias(db, f"stripe_charge:{charge_id}", p, by=actor)
    total = max(_cents(p.refunded_cents), min(_cents(refunded_total_cents), _cents(p.amount_cents)))
    changed = total != _cents(p.refunded_cents)
    p.refunded_cents = total
    if p.status not in ("disputed", "dispute_lost") and total > 0:
        p.status = "refunded" if total >= _cents(p.amount_cents) else "partially_refunded"
    p.updated_at = _now()
    _mirror_customer_payment(db, p)
    if changed:
        _audit(db, p.lead_id, actor=actor, event="payment_refunded", to_value=p.payment_key, reason=str(total))
    review(db, "refund", f"refund:{p.payment_key}:{total}", lead_id=p.lead_id, sale_id=p.sale_id or "",
           payment_key=p.payment_key,
           detail={"refunded_total_cents": total, "amount_cents": p.amount_cents, "kind": p.kind,
                   "note": "Refunded. The sale stays Won until someone with the right cancels it."})
    if p.sale_id:
        sale = _sale(db, p.sale_id)
        if sale is not None:
            _refresh(db, sale)
    if commit:
        db.commit()
    return {"result": "refunded", "refunded_cents": total, "status": p.status}


def record_dispute(db, *, payment_key: str, dispute_id: str, dispute_status: str, amount_cents: int = 0,
                   charge_id: str = "", commit: bool = True) -> dict:
    """charge.dispute.*: open = disputed (money on hold), closed won = back
    to normal, closed lost = the amount is gone (counted as refunded)."""
    p = get_payment(db, payment_key) or (get_payment(db, f"stripe_charge:{charge_id}") if charge_id else None)
    if p is None:
        review(db, "unmatched_dispute", f"unmatched_dispute:{dispute_id}:{dispute_status}",
               payment_key=payment_key, detail={"dispute_id": dispute_id, "status": dispute_status})
        if commit:
            db.commit()
        return {"result": "unmatched"}
    st = (dispute_status or "").lower()
    if st == "won":
        p.status = "verified" if not p.refunded_cents else (
            "refunded" if p.refunded_cents >= p.amount_cents else "partially_refunded")
    elif st == "lost":
        p.status = "dispute_lost"
        p.refunded_cents = max(_cents(p.refunded_cents), min(_cents(p.amount_cents),
                                                             _cents(amount_cents) or _cents(p.amount_cents)))
    else:
        p.status = "disputed"
    p.updated_at = _now()
    _mirror_customer_payment(db, p)
    review(db, "dispute", f"dispute:{dispute_id}:{st}", lead_id=p.lead_id, sale_id=p.sale_id or "",
           payment_key=p.payment_key, detail={"dispute_id": dispute_id, "status": st, "amount_cents": amount_cents})
    if p.sale_id:
        sale = _sale(db, p.sale_id)
        if sale is not None:
            _refresh(db, sale)
    if commit:
        db.commit()
    return {"result": "dispute_" + (st or "open"), "status": p.status}


def cancel_sale(db, sale, *, actor: str, reason: str, commit: bool = True) -> dict:
    """Cancel a won job: authorized + audited. The original sale and every
    payment stay; refunds are their own records."""
    if not can_override(db, actor):
        raise NotAllowed("Only the owner can cancel a won sale.")
    sale = _sale(db, sale)
    if sale is None:
        raise ValueError("No such sale")
    if not (reason or "").strip():
        raise ValueError("Cancelling a sale needs a reason.")
    if sale.status == "cancelled":
        return {"result": "already_cancelled"}
    from database import Lead
    now = _now()
    sale.status = "cancelled"
    sale.cancelled_at, sale.cancelled_by, sale.cancel_reason = now, actor, reason.strip()[:500]
    sale.updated_at = now
    _audit(db, sale.lead_id, actor=actor, event="sale_cancelled", to_value=sale.sale_key, reason=reason)
    lead = db.query(Lead).filter(Lead.id == sale.lead_id).first()
    if lead is not None and (lead.sales_stage or "") == "won" and not lead_sales(db, lead.id):
        from services import sales_stage
        sales_stage.transition(db, lead, "closed", actor=actor, reason="cancelled_after_sale", override=True,
                               commit=False)
    fin = financials(db, sale)
    if fin["net_collected_cents"] > 0:
        review(db, "cancelled_with_money", f"cancelled_money:{sale.sale_key}", lead_id=sale.lead_id,
               sale_id=sale.id, detail={"net_collected_cents": fin["net_collected_cents"],
                                        "note": "Cancelled job still holds money: refund or keep, decide."})
    if commit:
        db.commit()
    return {"result": "cancelled", **fin}


def resolve_review(db, dedupe_key: str, *, actor: str, resolution: str, commit: bool = True) -> bool:
    from database import PaymentReviewItem
    row = db.query(PaymentReviewItem).filter(PaymentReviewItem.dedupe_key == dedupe_key).first()
    if row is None or row.status == "resolved":
        return False
    row.status, row.resolution, row.resolved_by, row.resolved_at = "resolved", resolution[:500], actor, _now()
    if commit:
        db.commit()
    return True


def resolve_ambiguous_payment(db, payment_key: str, *, action: str, actor: str, same_as: str = "",
                              commit: bool = True) -> dict:
    """A person decides an ambiguous payment: 'same_as' another payment key
    (explicit cross-system mapping, not counted twice), 'separate' money on
    the open sale, or a 'new_project' (its own sale)."""
    if not can_verify_offline(db, actor):
        raise NotAllowed("You can't resolve payment reviews.")
    from database import Lead
    p = get_payment(db, payment_key)
    if p is None or p.status != "review":
        raise ValueError("No payment waiting for review under that key")
    lead = db.query(Lead).filter(Lead.id == p.lead_id).first()
    if action == "same_as":
        other = get_payment(db, same_as)
        if other is None or other.id == p.id:
            raise ValueError("same_as must name another recorded payment")
        p.status = "duplicate"          # not counted anywhere (not in COUNTED)
        p.sale_id = other.sale_id
        ctx = _ctx(p)
        ctx["duplicate_of"] = other.payment_key
        p.detail = json.dumps(ctx, default=str)
        out = {"result": "mapped", "same_as": other.payment_key}
    elif action in ("separate", "new_project"):
        p.status = "verified"
        ctx = _ctx(p)
        if action == "new_project":
            ctx["new_project"] = True
            p.detail = json.dumps(ctx, default=str)
            out = _allocate(db, lead, p, actor=actor)
        else:
            sales = lead_sales(db, lead.id)
            p.sale_id = sales[-1].id if sales else None
            out = {"result": "allocated", "sale_key": sales[-1].sale_key if sales else ""}
            if sales:
                _refresh(db, sales[-1])
    else:
        raise ValueError("action is same_as, separate or new_project")
    resolve_review(db, f"ambiguous:{payment_key}", actor=actor, resolution=action, commit=False)
    if commit:
        db.commit()
    return out


# ── read models ──────────────────────────────────────────────────────────

def sale_dict(db, sale) -> dict:
    fin = financials(db, sale)
    return {**fin, "id": sale.id, "lead_id": sale.lead_id, "project_seq": sale.project_seq,
            "won_method": sale.won_method, "won_recorded_by": sale.won_recorded_by, "closed_by": sale.closed_by,
            "closed_by_source": sale.closed_by_source, "value_source": sale.value_source,
            "override_by": sale.override_by, "override_reason": sale.override_reason,
            "override_at": sale.override_at, "deposit_verified_at": sale.deposit_verified_at,
            "first_verified_payment_at": sale.first_verified_payment_at, "meta_status": sale.meta_status,
            "cancelled_at": sale.cancelled_at, "cancel_reason": sale.cancel_reason}
