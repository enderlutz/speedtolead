"""Phase 2A (2026-12-02): one sale lifecycle, payment truth, financial
separation, refunds/disputes, permissions and endpoint auth.

Numbers in test names are the owner brief v2 §15 acceptance-test numbers.
Every integration is mocked: GHL sends/tags/notes (conftest + local stubs),
Stripe (events are built as dicts, no API calls), QuickBooks (the webhook
helpers are called directly, no fetch), booking hand-off and Alan alerts.
Synthetic data only.
"""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from database import (  # noqa: E402
    Lead, Estimate, PayLink, CustomerPayment, Sale, SalePayment, SaleInvoice, SaleAdjustment,
    PaymentReviewItem, SalesOutbox, SalesEvent, SalesAuditLog, SystemConfig, ScheduledJob, FollowUpRun,
    TaskFollowUp,
)
from services import sale_lifecycle as sl  # noqa: E402
from services import eligibility  # noqa: E402

ALAN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}
OLGA = {"sub": "olga", "name": "Olga", "role": "va"}
GEO = {"sub": "Geoconda", "name": "Geoconda", "role": "va"}
CRUZ = {"sub": "CruzHanzel", "name": "Cruz", "role": "admin"}


@pytest.fixture(autouse=True)
def quiet(monkeypatch, db):
    """No booking texts, no Alan alerts, no Stripe lookups; one shared session."""
    import api.booking
    from services import after_pay_hooks as hooks
    from api import stripe_pay as sp, sales_board as sb, quickbooks as qbapi
    monkeypatch.setattr(api.booking, "on_deposit_paid", lambda lead_id: None)
    monkeypatch.setattr(hooks, "alert_alan", lambda text: None)
    monkeypatch.setattr(sp, "configured", lambda: False)
    for mod in (sp, sb, qbapi):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    import services.after_pay_hooks as aph
    monkeypatch.setattr(aph, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(qbapi, "publish", lambda *a, **k: None)
    yield


def _lead(db, **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Test Customer", contact_phone="+15555550100",
                  ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc-1", pipeline_version="v2",
                  status="sent", created_at="2026-12-01T12:00:00+00:00")
    fields.update(kw)
    lead = Lead(**fields)
    db.add(lead)
    db.commit()
    return lead


def _link(db, lead, kind="deposit", amount=25000, job_total=None, items=None, credit=None, tok=None, brand=None):
    link = PayLink(token=tok or f"t-{uuid.uuid4().hex[:10]}", lead_id=lead.id, kind=kind, amount_cents=amount,
                   status="open", job_total_cents=job_total, answers="{}", created_by="Olga",
                   items=json.dumps(items) if items else None, credit_cents=credit)
    if brand is not None:
        link.brand = brand
    db.add(link)
    db.commit()
    return link


def _stripe_pay(db, link, sid=None, pi=None, amount=None):
    from api import stripe_pay as sp
    sid = sid or f"cs_{link.token}"
    return sp._record_paid(db, link, {"id": sid, "amount_total": amount if amount is not None else link.amount_cents,
                                      "currency": "usd", "payment_intent": pi, "payment_status": "paid",
                                      "metadata": {"pay_link": link.token}}, event_id=f"evt_{sid}")


def _sales(db, lead):
    db.expire_all()
    return sl.lead_sales(db, lead.id, include_cancelled=True)


def _fin(db, lead, i=-1):
    return sl.financials(db, _sales(db, lead)[i])


def _reviews(db, kind=None):
    q = db.query(PaymentReviewItem)
    if kind:
        q = q.filter(PaymentReviewItem.kind == kind)
    return q.all()


# ── 14 / 15 / 16 / 17 / 18: the two doors ───────────────────────────────

def test_14_verified_stripe_deposit_is_one_won_sale_at_full_job_value(db):
    lead = _lead(db, sales_stage="estimate_sent", sales_owner="dashboard")
    _stripe_pay(db, _link(db, lead, job_total=250000), pi="pi_1")
    sales = _sales(db, lead)
    assert len(sales) == 1
    s = sales[0]
    assert (s.won_method, s.original_value_cents, s.current_value_cents) == ("deposit", 250000, 250000)
    assert s.value_source == "pay_link_job_total" and s.deposit_verified_at
    assert s.closed_by == "" and "pay link made by Olga" in s.closed_by_source   # never guessed
    fin = sl.financials(db, s)
    assert fin["net_collected_cents"] == 25000 and fin["outstanding_cents"] == 225000
    db.expire_all()
    assert db.get(Lead, lead.id).sales_stage == "won"
    assert db.query(SalesEvent).filter_by(event_type="won", source="app").count() == 1
    assert sl.get_payment(db, "stripe_pi:pi_1") is not None                       # durable alias


def test_15_verified_quickbooks_deposit_same_result_idempotent_in_any_event_order(db):
    from api import quickbooks as qbapi
    lead = _lead(db, sales_stage="estimate_sent", deposit_qb_invoice_id="INV-1", deposit_amount=250)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="closed", closed_price=2500.0,
                    created_at="2026-12-01T13:00:00+00:00", tiers="{}"))
    db.commit()
    qbapi._mark_deposit_paid_from_webhook(db, "INV-1", "PAY-9")      # Payment event
    qbapi._mark_deposit_paid_from_webhook(db, "INV-1", "")           # Invoice event, later
    from services import qb_reconcile
    qb_reconcile._refresh_deposit_from_invoice(db, db.get(Lead, lead.id), {"Balance": 0, "TotalAmt": 250})
    sales = _sales(db, lead)
    assert len(sales) == 1 and sales[0].original_value_cents == 250000
    assert sales[0].value_source == "estimate_closed_price"
    assert db.query(SalePayment).filter_by(lead_id=lead.id).count() == 1
    assert sl.financials(db, sales[0])["net_collected_cents"] == 25000
    assert db.get(Lead, lead.id).sales_stage == "won"


def test_16_authorized_offline_verification_records_method_and_actor(db):
    from api import sales_board as sb
    lead = _lead(db)
    out = sb.offline_payment(lead.id, sb.OfflinePaymentBody(method="zelle", amount=250, reference="ZL-1",
                                                             job_value=1800), user=OLGA)
    assert out["result"] == "won"
    p = db.query(SalePayment).filter_by(lead_id=lead.id).one()
    assert (p.method, p.verified_by, p.status, p.source) == ("zelle", "olga", "verified", "offline")
    assert _sales(db, lead)[0].original_value_cents == 180000
    # same reference again = same payment (a double tap), not a second deposit
    sb.offline_payment(lead.id, sb.OfflinePaymentBody(method="zelle", amount=250, reference="ZL-1"), user=OLGA)
    assert db.query(SalePayment).filter_by(lead_id=lead.id).count() == 1


def test_17_authorized_override_won_with_value_actor_reason_and_no_fabricated_money(db):
    from api import sales_board as sb
    lead = _lead(db, sales_stage="estimate_sent")
    out = sb.won_override(lead.id, sb.OverrideBody(reason="signed agreement, paying by check Friday",
                                                    job_value=2600), user=ALAN)
    assert out["sales_stage"] == "won" and out["result"] == "won"
    s = _sales(db, lead)[0]
    assert (s.won_method, s.override_by, s.original_value_cents) == ("override", "alanbonner", 260000)
    assert s.override_reason.startswith("signed agreement") and s.override_at
    assert s.deposit_verified_at == "" and s.first_verified_payment_at == ""
    assert db.query(SalePayment).count() == 0 and db.query(CustomerPayment).count() == 0
    lead = db.get(Lead, lead.id)
    assert not lead.deposit_paid_at and (lead.deposit_status or "") == ""
    assert sl.financials(db, s)["net_collected_cents"] == 0
    assert s.meta_status == "awaiting_payment"
    assert _reviews(db, "override_awaiting_payment")
    assert eligibility.can_send(db, lead, "sms")[1] in ("won",)     # sales outreach stops


def test_18_unauthorized_override_and_offline_verification_rejected_with_no_side_effects(db):
    from api import sales_board as sb
    lead = _lead(db, sales_stage="estimate_sent")
    before = (db.query(Sale).count(), db.query(SalePayment).count(), db.query(SalesAuditLog).count(),
              db.query(PaymentReviewItem).count())
    for who in (CRUZ, GEO, OLGA):          # an admin role is not enough; Amy can't override by default
        with pytest.raises(HTTPException) as e:
            sb.won_override(lead.id, sb.OverrideBody(reason="x", job_value=1000), user=who)
        assert e.value.status_code == 403
    for who in (CRUZ, GEO):
        with pytest.raises(HTTPException) as e:
            sb.offline_payment(lead.id, sb.OfflinePaymentBody(method="cash", amount=250), user=who)
        assert e.value.status_code == 403
    after = (db.query(Sale).count(), db.query(SalePayment).count(), db.query(SalesAuditLog).count(),
             db.query(PaymentReviewItem).count())
    assert before == after
    db.expire_all()
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"


def test_permissions_are_configurable_not_role_based(db):
    assert sl.can_override(db, "alanbonner") and not sl.can_override(db, "olga")
    assert sl.can_verify_offline(db, "olga") and not sl.can_verify_offline(db, "Geoconda")
    SystemConfig.set(db, "offline_payment_verifiers", "alanbonner, Geoconda")
    SystemConfig.set(db, "sales_override_users", "alanbonner,olga")
    db.commit()
    assert sl.can_verify_offline(db, "geoconda") and not sl.can_verify_offline(db, "olga")
    assert sl.can_override(db, "olga")


def test_hand_marked_by_a_non_verifier_is_booked_but_unverified_until_verified(db):
    """Existing 'mark paid' buttons keep working for every staff member (no
    live regression) but only a verifier's mark is a Closed Won deposit."""
    from api import stripe_pay as sp
    lead = _lead(db, sales_stage="estimate_sent")
    link = _link(db, lead, job_total=150000)
    sp.mark_pay_link_paid(link.token, sp.MarkPaidBody(how="cash"), user=GEO)
    db.expire_all()
    assert db.get(PayLink, link.token).status == "paid"                       # unchanged behaviour
    assert db.query(CustomerPayment).filter_by(lead_id=lead.id).count() == 1
    p = db.query(SalePayment).filter_by(lead_id=lead.id).one()
    assert p.status == "unverified" and p.recorded_by == "Geoconda" and not _sales(db, lead)
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"
    assert eligibility.can_send(db, db.get(Lead, lead.id), "sms")[1] == "paid"   # still protected
    with pytest.raises(sl.NotAllowed):
        sl.verify_payment(db, p.payment_key, actor="Geoconda")
    out = sl.verify_payment(db, p.payment_key, actor="olga")
    assert out["result"] == "won" and _sales(db, lead)[0].original_value_cents == 150000
    assert db.get(Lead, lead.id).sales_stage == "won"


def test_quickbooks_mark_deposit_paid_records_who_and_maps_its_own_invoice(db):
    from api import quickbooks as qbapi
    lead = _lead(db, deposit_qb_invoice_id="INV-7", deposit_amount=250, deposit_status="pending")
    out = qbapi.mark_deposit_paid(lead.id, qbapi.MarkDepositPaidBody(method="Zelle"), user=OLGA)
    assert out["status"] == "marked_paid" and out["sale"]["result"] == "won"
    p = db.query(SalePayment).filter_by(lead_id=lead.id).one()
    assert p.verified_by == "olga" and p.method == "zelle"
    # Closing that same invoice in QuickBooks later is the same money.
    qbapi._mark_deposit_paid_from_webhook(db, "INV-7", "PAY-1")
    assert db.query(SalePayment).filter_by(lead_id=lead.id).count() == 1
    assert not _reviews(db, "ambiguous_deposit")


# ── 19 / 48 / 20 / 21: replays, ordering, cross-system ───────────────────

def test_19_48_deposit_after_override_one_sale_collections_updated_first_meta_once(db):
    from api import sales_board as sb
    SystemConfig.set(db, "meta_capi_on", "true")
    db.commit()
    lead = _lead(db, sales_stage="estimate_sent")
    sb.won_override(lead.id, sb.OverrideBody(reason="repeat customer booked by phone", job_value=2000), user=ALAN)
    assert db.query(SalesOutbox).filter_by(kind="meta_purchase").count() == 0    # override: no Meta yet
    _stripe_pay(db, _link(db, lead, job_total=200000), pi="pi_ov")
    sales = _sales(db, lead)
    assert len(sales) == 1 and sales[0].won_method == "override"
    assert sales[0].deposit_verified_at and sales[0].meta_status == "queued"
    assert sl.financials(db, sales[0])["net_collected_cents"] == 25000
    assert db.query(SalesOutbox).filter_by(kind="meta_purchase").count() == 1
    assert db.query(SalesEvent).filter_by(event_type="won", source="app").count() == 1
    # replay of the same Stripe event: nothing new
    from api import stripe_pay as sp
    link = db.query(PayLink).filter_by(lead_id=lead.id).one()
    sp._record_paid(db, link, {"id": f"cs_{link.token}", "amount_total": 25000, "payment_status": "paid",
                               "metadata": {"pay_link": link.token}}, event_id="evt_again")
    assert db.query(SalesOutbox).filter_by(kind="meta_purchase").count() == 1
    assert len(_sales(db, lead)) == 1 and db.query(SalePayment).count() == 1


def test_20_duplicate_and_out_of_order_stripe_events_are_idempotent(db):
    from api import stripe_pay as sp
    lead = _lead(db)
    link = _link(db, lead, job_total=120000)
    session = {"id": "cs_ach", "amount_total": 25000, "payment_intent": "pi_ach", "payment_status": "unpaid",
               "metadata": {"pay_link": link.token, "lead_id": lead.id}}
    # ACH started: pending, never a sale
    sp._webhook_money_event("checkout.session.completed", {"id": "evt1"}, session)
    assert db.query(SalePayment).one().status == "pending" and not _sales(db, lead)
    assert eligibility.is_paid(db, db.get(Lead, lead.id)) is False
    # it clears; then the success is delivered twice and the stale 'pending' arrives last
    _stripe_pay(db, db.get(PayLink, link.token), sid="cs_ach", pi="pi_ach")
    _stripe_pay(db, db.get(PayLink, link.token), sid="cs_ach", pi="pi_ach")
    sp._webhook_money_event("checkout.session.completed", {"id": "evt1"}, session)
    assert db.query(SalePayment).count() == 1 and db.query(SalePayment).one().status == "verified"
    assert len(_sales(db, lead)) == 1 and db.query(CustomerPayment).count() == 1


def test_21_one_payment_in_stripe_and_quickbooks_needs_explicit_mapping_never_amount_matching(db):
    from api import quickbooks as qbapi
    lead = _lead(db, deposit_qb_invoice_id="INV-X", deposit_amount=250)
    _stripe_pay(db, _link(db, lead, job_total=200000), pi="pi_x")
    qbapi._mark_deposit_paid_from_webhook(db, "INV-X", "PAY-X")          # same $250, no durable link
    qb = sl.get_payment(db, "qb_deposit_invoice:INV-X")
    assert qb.status == "review" and qb.sale_id is None                   # not counted, not dropped
    assert _reviews(db, "ambiguous_deposit")
    assert len(_sales(db, lead)) == 1 and _fin(db, lead)["net_collected_cents"] == 25000
    sl.resolve_ambiguous_payment(db, "qb_deposit_invoice:INV-X", action="same_as",
                                 same_as=f"stripe_pi:pi_x", actor="alanbonner")
    assert sl.get_payment(db, "qb_deposit_invoice:INV-X").status == "duplicate"
    assert _fin(db, lead)["net_collected_cents"] == 25000 and len(_sales(db, lead)) == 1


# ── 22-28: the worked example and invoice handling ───────────────────────

def _worked_example(db, *, dashboard=True):
    lead = _lead(db, sales_stage="estimate_sent", sales_owner="dashboard" if dashboard else "ghl")
    _stripe_pay(db, _link(db, lead, job_total=250000), pi="pi_dep")                     # $2,500 sold, $250 paid
    return lead


def test_22_to_26_worked_example_original_current_collected_outstanding(db):
    lead = _worked_example(db)
    fin = _fin(db, lead)
    assert (fin["original_value_cents"], fin["current_value_cents"], fin["net_collected_cents"],
            fin["outstanding_cents"]) == (250000, 250000, 25000, 225000)                 # 22
    sale = _sales(db, lead)[0]
    sl.record_change_order(db, sale.id, 30000, reason="12 pickets + 1 post", actor="olga")
    fin = _fin(db, lead)
    assert (fin["original_value_cents"], fin["current_value_cents"], fin["outstanding_cents"]) == \
        (250000, 280000, 255000)                                                        # 23
    items = [{"name": "Signature Finish- Fence Staining", "amount": 2500}, {"name": "Repairs", "amount": 300}]
    final = _link(db, lead, kind="balance", amount=255000,
                  items=[{"name": i["name"], "amount_cents": int(i["amount"] * 100)} for i in items], credit=25000)
    sl.record_invoice(db, db.get(Lead, lead.id), f"paylink:{final.token}", kind="final", amount_cents=280000,
                      deposit_credit_cents=25000, status="open")
    fin = _fin(db, lead)
    assert fin["invoiced_cents"] == 280000                                             # 26: credit not counted twice
    assert (fin["net_collected_cents"], fin["outstanding_cents"]) == (25000, 255000)  # invoice is not cash
    _stripe_pay(db, final, pi="pi_final")
    fin = _fin(db, lead)
    assert (fin["original_value_cents"], fin["current_value_cents"], fin["net_collected_cents"],
            fin["outstanding_cents"]) == (250000, 280000, 280000, 0)                    # 24
    assert len(_sales(db, lead)) == 1                                                  # 25
    assert sl.customer_lifetime(db, [lead.id])["net_collected_cents"] == 280000
    from services import sales_outbox
    row = db.query(SalesOutbox).filter_by(idempotency_key=f"ghl_opp:{lead.id}").one()
    assert json.loads(row.payload)["monetary_value"] == 2800.0                          # GHL value, not cash
    assert json.loads(row.payload)["status"] == "won"
    assert sales_outbox.process(db)["sent"] == 0                                        # switches off


def test_booked_price_on_the_estimate_is_never_overwritten_by_collected(db):
    from services import after_pay_hooks as hooks
    lead = _lead(db)
    est = Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="closed", closed_price=2500.0,
                   created_at="2026-12-01T13:00:00+00:00", tiers="{}")
    db.add(est)
    db.add(CustomerPayment(id=str(uuid.uuid4()), lead_id=lead.id, kind="balance", amount_cents=280000,
                           created_at="2026-12-02"))
    db.commit()
    hooks.record_collected(lead.id)
    db.expire_all()
    assert db.get(Estimate, est.id).closed_price == 2500.0


def test_27_partial_invoice_payment_accurate_balance_no_premature_paid(db):
    lead = _worked_example(db)
    job = ScheduledJob(id=str(uuid.uuid4()), lead_id=lead.id, customer_name="Test Customer", address="1 St",
                       job_date="2026-12-10", status="scheduled", qb_invoice_id="QINV-1", qb_invoice_amount=2250,
                       amount_collected=1000, payment_method="quickbooks_invoice")
    db.add(job)
    db.commit()
    sl.record_job_payment(db, job)
    fin = _fin(db, lead)
    assert fin["net_collected_cents"] == 125000 and fin["outstanding_cents"] == 125000
    assert db.query(SaleInvoice).filter_by(invoice_key="qb:QINV-1").one().status == "partial"
    assert not sl.is_settled(db, _sales(db, lead)[0])
    job.amount_collected = 2250                       # the rest arrives; same invoice = running total
    db.commit()
    sl.record_job_payment(db, job)
    sl.record_job_payment(db, job)                    # redelivered
    fin = _fin(db, lead)
    assert fin["net_collected_cents"] == 250000 and fin["outstanding_cents"] == 0
    assert db.query(SalePayment).filter_by(payment_key="qb_invoice:QINV-1").one().amount_cents == 225000


def test_28_multiple_invoices_for_one_project(db):
    lead = _worked_example(db)
    final = _link(db, lead, kind="balance", amount=225000, credit=25000,
                  items=[{"name": "Signature Finish- Fence Staining", "amount_cents": 250000}])
    extra = _link(db, lead, kind="extra", amount=20000, items=[{"name": "Cedar pickets x14", "amount_cents": 20000}])
    _stripe_pay(db, final, pi="pi_b1")
    fin = _fin(db, lead)
    assert fin["invoiced_cents"] == 250000 and fin["outstanding_cents"] == 0      # deposit + final net of credit
    _stripe_pay(db, extra, pi="pi_b2")
    fin = _fin(db, lead)
    # The paid extra bill confirmed $200 more work: an audited reconciliation,
    # the original sale untouched, no second sale.
    assert fin["invoiced_cents"] == 270000 and fin["net_collected_cents"] == 270000
    assert (fin["original_value_cents"], fin["current_value_cents"], fin["outstanding_cents"]) == (250000, 270000, 0)
    assert db.query(SaleAdjustment).filter_by(kind="invoice_reconciliation").count() == 1
    assert db.query(SaleInvoice).count() == 3 and len(_sales(db, lead)) == 1


# ── 29 / 30: refunds, disputes, failures ─────────────────────────────────

def test_29_refund_adjusts_net_and_opens_review_without_reopening_outreach(db):
    from api import stripe_pay as sp
    lead = _worked_example(db)
    before_runs = db.query(FollowUpRun).count()
    charge = {"id": "ch_1", "payment_intent": "pi_dep", "amount_refunded": 25000}
    sp._webhook_money_event("charge.refunded", {"id": "evt_r1"}, charge)
    sp._webhook_money_event("charge.refunded", {"id": "evt_r1"}, charge)         # replay
    p = sl.get_payment(db, "stripe_pi:pi_dep")
    assert p.status == "refunded" and p.refunded_cents == 25000
    assert sl.get_payment(db, "stripe_charge:ch_1").id == p.id
    fin = _fin(db, lead)
    assert fin["gross_payments_cents"] == 25000 and fin["refunds_cents"] == 25000 and fin["net_collected_cents"] == 0
    assert len(_reviews(db, "refund")) == 1
    db.expire_all()
    assert db.get(Lead, lead.id).sales_stage == "won" and _sales(db, lead)[0].status == "won"
    assert db.query(FollowUpRun).count() == before_runs
    cp = db.query(CustomerPayment).filter_by(lead_id=lead.id).one()
    assert cp.refunded_cents == 25000 and cp.status == "refunded"
    # a partial refund arriving late (lower total) never un-refunds
    sp._webhook_money_event("charge.refunded", {"id": "evt_r0"}, {**charge, "amount_refunded": 10000})
    assert sl.get_payment(db, "stripe_pi:pi_dep").refunded_cents == 25000


def test_30_pending_failed_and_disputed_payments_never_make_a_false_sale(db):
    from api import stripe_pay as sp
    lead = _lead(db)
    link = _link(db, lead, job_total=150000)
    s = {"id": "cs_f", "amount_total": 25000, "payment_intent": "pi_f", "payment_status": "unpaid",
         "metadata": {"pay_link": link.token, "lead_id": lead.id}}
    sp._webhook_money_event("checkout.session.completed", {"id": "e1"}, s)
    sp._webhook_money_event("checkout.session.async_payment_failed", {"id": "e2"}, s)
    assert db.query(SalePayment).one().status == "failed" and not _sales(db, lead)
    assert _reviews(db, "failed_payment")
    assert eligibility.is_paid(db, db.get(Lead, lead.id)) is False
    # dispute on a real deposit: money on hold, no new sale, review
    lead2 = _worked_example(db)
    sp._webhook_money_event("charge.dispute.created", {"id": "e3"},
                            {"id": "dp_1", "payment_intent": "pi_dep", "charge": "ch_9", "amount": 25000,
                             "status": "needs_response"})
    assert sl.get_payment(db, "stripe_pi:pi_dep").status == "disputed"
    assert len(_sales(db, lead2)) == 1 and _reviews(db, "dispute")
    sp._webhook_money_event("charge.dispute.closed", {"id": "e4"},
                            {"id": "dp_1", "payment_intent": "pi_dep", "charge": "ch_9", "amount": 25000,
                             "status": "lost"})
    assert sl.get_payment(db, "stripe_pi:pi_dep").status == "dispute_lost"
    assert _fin(db, lead2)["net_collected_cents"] == 0


def test_cancellation_of_a_won_job_is_authorized_and_audited_and_keeps_history(db):
    from api import sales_board as sb
    lead = _worked_example(db)
    sale = _sales(db, lead)[0]
    with pytest.raises(HTTPException) as e:
        sb.cancel_sale(sale.id, sb.CancelSaleBody(reason="moving"), user=OLGA)
    assert e.value.status_code == 403 and _sales(db, lead)[0].status == "won"
    sb.cancel_sale(sale.id, sb.CancelSaleBody(reason="customer moving"), user=ALAN)
    s = _sales(db, lead)[0]
    assert s.status == "cancelled" and s.original_value_cents == 250000 and s.cancelled_by == "alanbonner"
    # Alan 2026-12-13: the $250 isn't refundable; they stay Closed Won at what they paid
    assert db.get(Lead, lead.id).sales_stage == "won"
    from api import sales_board as board
    assert board._sold_values(db, [lead.id]) == {lead.id: 250.0}
    assert db.query(SalePayment).count() == 1                          # payment history kept


# ── 31 / 32 / 40: repeat customers, lifetime, Meta once ──────────────────

def test_31_32_40_second_project_is_a_separate_sale_and_lifetime_adds_up(db):
    SystemConfig.set(db, "meta_capi_on", "true")
    db.commit()
    lead = _worked_example(db)
    sale1 = _sales(db, lead)[0]
    sl.record_change_order(db, sale1.id, 30000, reason="repairs", actor="olga")
    _stripe_pay(db, _link(db, lead, kind="balance", amount=255000), pi="pi_final")
    assert db.query(SalesOutbox).filter_by(kind="meta_purchase").count() == 1        # 40: no 2nd Purchase
    assert len(_sales(db, lead)) == 1                                                 # 40: no 2nd sale
    # A year later: a new $3,000 job paid in full.
    _stripe_pay(db, _link(db, lead, kind="full", amount=300000, job_total=300000), pi="pi_job2")
    sales = _sales(db, lead)
    assert [s.project_seq for s in sales] == [1, 2]                                    # 31
    assert sales[0].original_value_cents == 250000 and sales[0].current_value_cents == 280000
    assert sales[1].original_value_cents == 300000 and sales[1].won_method == "full"
    life = sl.customer_lifetime(db, [lead.id])
    assert (life["sales"], life["booked_original_cents"], life["net_collected_cents"]) == (2, 550000, 580000)  # 32
    assert db.query(SalesOutbox).filter_by(kind="meta_purchase").count() == 2         # one per sale


# ── 49: unmatched money ──────────────────────────────────────────────────

def test_49_unmatched_payment_goes_to_review_and_never_to_an_unrelated_job(db):
    other = _worked_example(db)
    stranger = _lead(db)
    _stripe_pay(db, _link(db, stranger, kind="balance", amount=50000), pi="pi_un")
    p = sl.get_payment(db, "stripe_pi:pi_un")
    assert p.sale_id is None and _reviews(db, "unmatched_payment")
    assert not _sales(db, stranger)
    assert _fin(db, other)["net_collected_cents"] == 25000
    sl.record_invoice(db, stranger, "qb:ORPHAN", kind="final", amount_cents=99900)
    assert _reviews(db, "unmatched_invoice")


def test_legacy_deposit_before_the_lifecycle_gets_its_sale_from_recorded_facts_only(db):
    lead = _lead(db, deposit_status="paid", deposit_paid_at="2026-11-01T15:00:00+00:00", deposit_amount=250,
                 deposit_paid_method="Zelle")
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="closed", closed_price=1900.0,
                    created_at="2026-10-30", tiers="{}"))
    db.commit()
    _stripe_pay(db, _link(db, lead, kind="balance", amount=165000), pi="pi_leg")
    s = _sales(db, lead)[0]
    assert s.won_at.startswith("2026-11-01") and s.meta_status == "historical"
    fin = sl.financials(db, s)
    assert fin["net_collected_cents"] == 190000 and fin["outstanding_cents"] == 0
    assert db.query(SalesOutbox).count() == 0                     # no Meta backfill, GHL-owned


# ── paid customers protected (task item 2) ───────────────────────────────

@pytest.mark.parametrize("money", ["qb_deposit", "hand_marked", "job_paid", "qb_invoice", "override"])
def test_every_kind_of_money_blocks_automated_sales_outreach(db, money):
    from datetime import datetime, timezone
    noon = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
    kw = {}
    if money in ("qb_deposit", "hand_marked"):
        kw = dict(deposit_status="paid", deposit_paid_at="2026-11-01T00:00:00+00:00")
    lead = _lead(db, **kw)
    if money == "job_paid":
        db.add(ScheduledJob(id=str(uuid.uuid4()), lead_id=lead.id, customer_name="x", address="x",
                            job_date="2026-11-05", status="completed", payment_status="paid"))
    if money == "qb_invoice":
        from database import QuickbooksInvoice
        db.add(QuickbooksInvoice(id=str(uuid.uuid4()), qb_invoice_id="Q1", lead_id=lead.id, amount_paid=500))
    if money == "override":
        sl.record_override(db, lead, actor="alanbonner", reason="r", job_value_cents=100000)
    db.commit()
    ok, why = eligibility.can_send(db, db.get(Lead, lead.id), "sms", now=noon)
    assert ok is False and why in ("paid", "won")


# ── 47: auth on estimate reopen/cancel ───────────────────────────────────

def test_47_estimate_reopen_and_cancel_require_staff_login(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import estimates as E
    from api.auth import make_token
    from database import User
    monkeypatch.setattr(E, "get_db", lambda: db)
    monkeypatch.setattr(E, "publish", lambda *a, **k: None)
    lead = _lead(db)
    db.add(Estimate(id="E-closed", lead_id=lead.id, status="closed", closed_price=1000.0, tiers="{}"))
    db.add(Estimate(id="E-sent", lead_id=lead.id, status="sent", sent_at="2026-12-01", tiers="{}"))
    db.commit()
    app = FastAPI()
    app.include_router(E.router, prefix="/api")
    c = TestClient(app)
    for path in ("/api/estimates/E-closed/reopen", "/api/estimates/E-sent/cancel",
                 "/api/sms-queue/x/send-now", "/api/sms-queue/x/cancel"):
        assert c.post(path).status_code == 401
    assert c.put("/api/estimates/E-sent/breakdown", json={"items": []}).status_code == 401
    crew = make_token(User(username="crew1", display_name="Crew", role="worker"))
    assert c.post("/api/estimates/E-closed/reopen", headers={"Authorization": f"Bearer {crew}"}).status_code == 403
    tok = make_token(User(username="olga", display_name="Olga", role="va"))
    h = {"Authorization": f"Bearer {tok}"}
    assert c.post("/api/estimates/E-closed/reopen", headers=h).status_code == 200
    assert c.post("/api/estimates/E-sent/cancel", headers=h).status_code == 200


def test_estimate_close_is_not_a_sale(db, monkeypatch):
    from api import estimates as E
    monkeypatch.setattr(E, "get_db", lambda: db)
    lead = _lead(db, sales_stage="estimate_sent")
    db.add(Estimate(id="E1", lead_id=lead.id, status="sent", tiers=json.dumps({"signature": 1500})))
    db.commit()
    E.close_estimate("E1", E.CloseBody(tier="signature"), user=OLGA)
    db.expire_all()
    assert db.get(Estimate, "E1").closed_price == 1500 and not _sales(db, lead)
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"
    assert db.query(SalesEvent).filter_by(event_type="won").count() == 0


# ── 50: A&T work and existing payment behaviour ──────────────────────────

@pytest.mark.skipif(not hasattr(PayLink, "brand"), reason="A&T PayLink.brand not merged yet")
def test_50_at_brand_bills_stay_out_of_sterling_sales(db):
    from api import stripe_pay as sp
    lead = _lead(db)
    link = _link(db, lead, kind="balance", amount=40000, brand="at",
                 items=[{"name": "House wash", "amount_cents": 40000}])
    sp.mark_pay_link_paid(link.token, sp.MarkPaidBody(how="zelle"), user=ALAN)
    db.expire_all()
    assert db.get(PayLink, link.token).status == "paid"
    assert db.query(CustomerPayment).filter_by(lead_id=lead.id).count() == 1
    assert db.query(SalePayment).count() == 0 and db.query(Sale).count() == 0


def test_won_cancels_pending_sales_tasks_but_not_manual_ones(db):
    lead = _lead(db, sales_stage="estimate_sent")
    for kind in ("followup_touch", "promised_callback", "manual"):
        db.add(TaskFollowUp(id=str(uuid.uuid4()), lead_id=lead.id, kind=kind, status="pending",
                            created_at="2026-12-01"))
    db.commit()
    _stripe_pay(db, _link(db, lead, job_total=100000))
    db.expire_all()
    st = {t.kind: t.status for t in db.query(TaskFollowUp).filter_by(lead_id=lead.id).all()}
    assert st == {"followup_touch": "cancelled", "promised_callback": "cancelled", "manual": "pending"}


def test_discounts_and_credits_need_the_override_list_change_orders_do_not(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import sales_board as SB
    from api.auth import make_token
    from database import User
    monkeypatch.setattr(SB, "get_db", lambda: db)
    app = FastAPI()
    app.include_router(SB.router, prefix="/api")
    c = TestClient(app)
    lilly = {"Authorization": f"Bearer {make_token(User(username='Geoconda', display_name='Lilly', role='va'))}"}
    owner = {"Authorization": f"Bearer {make_token(User(username='alanbonner', display_name='Alan', role='admin'))}"}
    for kind in ("discount", "credit"):
        r = c.post("/api/sales/no-such-sale/change-orders", headers=lilly,
                   json={"amount": -50, "reason": "neighbor", "kind": kind})
        assert r.status_code == 403
    # permission passes for the owner (the missing sale is then a normal 400/404, not 403)
    r = c.post("/api/sales/no-such-sale/change-orders", headers=owner,
               json={"amount": -50, "reason": "neighbor", "kind": "discount"})
    assert r.status_code != 403
    # more work sold stays open to all staff
    r = c.post("/api/sales/no-such-sale/change-orders", headers=lilly,
               json={"amount": 300, "reason": "12 pickets", "kind": "change_order"})
    assert r.status_code != 403
