"""A bank payment takes days to clear. While it does, the bill is locked so it
can't be paid again; if it bounces the bill opens; and money that still lands
twice is booked, reported to Alan, and never treated as a second sale
(a customer paid by bank, was told nothing came through, and paid by card,
2026-12-13)."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import api.stripe_pay as sp
from services import after_pay_hooks as hooks
from services import pay_reminders, stuck_payments
from tests.test_stripe_pay import STAFF, _event, _lead, _session, _settings


@pytest.fixture()
def bill(db, monkeypatch):
    _settings(monkeypatch)
    # No PaymentIntent lookup and no real Checkout session leaves this test.
    monkeypatch.setattr(sp.stripe.PaymentIntent, "retrieve", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("offline")))
    made = []

    def create(**k):
        made.append(k)
        return _session(id=f"cs_new_{len(made)}", client_secret="sec", url="https://stripe.test/x")
    monkeypatch.setattr(sp.stripe.checkout.Session, "create", create)
    alerts = []
    monkeypatch.setattr(hooks, "alert_alan", lambda m: alerts.append(m))
    lead = _lead(db)
    out = sp.create_pay_link(lead.id, sp.CreateLinkBody(
        kind="balance", items=[sp.InvoiceItem(name="Fence", amount=1264.70)]), STAFF)
    app = FastAPI()
    app.include_router(sp.router, prefix="/api")
    client = TestClient(app)

    def hook(kind, sid, status, event_id=None, tip=0):
        ev = {"id": event_id or f"evt_{sid}_{kind}_{status}", "type": f"checkout.session.{kind}", "data": {"object": {
            "id": sid, "object": "checkout.session", "status": "complete", "payment_status": status,
            "amount_total": 126470 + tip, "currency": "usd", "payment_intent": f"pi_{sid}",
            "metadata": {"pay_link": out["token"], "lead_id": lead.id, "kind": "balance", **({"tip_cents": str(tip)} if tip else {})}}}}
        monkeypatch.setattr(sp.stripe.Webhook, "construct_event", lambda payload, sig, secret: _event(ev))
        r = client.post("/api/stripe/webhook", content=b"{}", headers={"stripe-signature": "ok"})
        assert r.status_code == 200
        db.expire_all()

    def link():
        db.expire_all()
        return db.query(sp.PayLink).filter(sp.PayLink.token == out["token"]).first()
    return type("Bill", (), {"token": out["token"], "lead": lead, "hook": staticmethod(hook), "link": staticmethod(link),
                             "alerts": alerts, "made": made})


def _pays(db):
    from database import CustomerPayment
    db.expire_all()
    return db.query(CustomerPayment).all()


def test_a_bank_payment_locks_the_bill_until_it_clears(db, bill):
    assert sp.pay_info(bill.token)["processing"] is False
    bill.hook("completed", "cs_bank", "unpaid")
    assert sp.pay_info(bill.token)["processing"] is True and sp.pay_info(bill.token)["status"] == "open"
    assert sp.after_info(bill.token)["processing"] is True and sp.after_info(bill.token)["paid"] is False
    for body in (None, sp.SessionBody(elements=True), sp.SessionBody(embedded=True), sp.SessionBody(method="klarna")):
        out = sp.start_session(bill.token, body)
        assert out["processing"] is True and "client_secret" not in out
    assert bill.made == []  # Stripe was never asked for a second checkout
    assert sp.pay_tapped(bill.token, sp.TappedBody()) == {"ok": True, "paid": False, "processing": True}
    assert not bill.link().checkout_started_at
    # It clears: paid once, unlocked, nobody told it was paid twice.
    bill.hook("async_payment_succeeded", "cs_bank", "paid")
    link = bill.link()
    assert link.status == "paid" and not link.bank_pending_at and not link.bank_pending_session
    assert len(_pays(db)) == 1 and sp.after_info(bill.token)["paid"] is True
    assert not any("TWICE" in a for a in bill.alerts)
    # Stripe sending the first event again, late, changes nothing.
    bill.hook("completed", "cs_bank", "unpaid", event_id="evt_late")
    assert bill.link().status == "paid" and not bill.link().bank_pending_at


def test_the_thank_you_page_locks_it_even_before_the_webhook(db, bill, monkeypatch):
    def seen(status, pay, token=None):
        monkeypatch.setattr(sp.stripe.checkout.Session, "retrieve", lambda sid: _session(
            id=sid, status=status, payment_status=pay, metadata={"pay_link": token or bill.token}))
        return sp.after_info(bill.token, s="cs_bank")
    assert seen("open", "unpaid")["processing"] is False             # they backed out
    assert seen("complete", "unpaid", "someone-else")["processing"] is False
    assert seen("complete", "unpaid")["processing"] is True
    assert bill.link().bank_pending_session == "cs_bank"


def test_a_bounced_bank_payment_opens_the_bill_and_tells_alan(db, bill):
    bill.hook("completed", "cs_bank", "unpaid")
    bill.hook("async_payment_failed", "cs_other", "unpaid")           # not the one holding the lock
    assert hooks.bank_pending(bill.link()) and bill.alerts == []
    bill.hook("async_payment_failed", "cs_bank", "unpaid")
    assert not hooks.bank_pending(bill.link())
    assert len(bill.alerts) == 1 and "BANK PAYMENT FAILED: Test Customer" in bill.alerts[0]
    bill.hook("async_payment_failed", "cs_bank", "unpaid", event_id="evt_again")
    assert len(bill.alerts) == 1
    assert sp.start_session(bill.token, sp.SessionBody(elements=True))["client_secret"] == "sec"


def test_money_landing_twice_is_booked_and_alan_is_told_but_nothing_else_repeats(db, bill, monkeypatch):
    tips_paid, thanked = [], []
    monkeypatch.setattr(sp.tips, "record", lambda _db, _l, t: tips_paid.append(t) or [])
    monkeypatch.setattr(hooks, "on_paid", lambda *a, **k: thanked.append(a))
    monkeypatch.setattr(hooks, "record_collected", lambda *a: thanked.append("collected"))
    bill.hook("completed", "cs_card", "paid", tip=5000)
    paid_at = bill.link().paid_at
    assert tips_paid == [5000] and len(thanked) == 2 and bill.alerts == []
    bill.hook("async_payment_succeeded", "cs_bank", "paid", tip=5000)
    assert [p.amount_cents for p in _pays(db)] == [126470, 126470]
    assert bill.link().paid_at == paid_at
    assert tips_paid == [5000] and len(thanked) == 2                  # no second tip, no second thank-you
    assert len(bill.alerts) == 1 and "PAID TWICE: Test Customer" in bill.alerts[0] and "$1,314.70" in bill.alerts[0]
    bill.hook("async_payment_succeeded", "cs_bank", "paid", event_id="evt_retry", tip=5000)
    assert len(_pays(db)) == 2 and len(bill.alerts) == 1
    from database import SalePayment
    assert db.query(SalePayment).count() == 2                         # both reach the money records


def test_nobody_chases_or_changes_a_bill_that_is_clearing(db, bill, monkeypatch):
    link = bill.link()
    link.sent_at = (datetime.now(timezone.utc) - timedelta(days=9)).isoformat()
    link.checkout_started_at = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    db.commit()
    assert pay_reminders.needs_reminder(link)
    bill.hook("completed", "cs_bank", "unpaid")
    assert not pay_reminders.can_remind(bill.link())
    assert stuck_payments.check(db) == [] and bill.alerts == []
    for call in (lambda: sp.void_pay_link(bill.token, STAFF),
                 lambda: sp.send_pay_link(bill.token, None, STAFF),
                 lambda: sp.send_pay_link_to(bill.token, sp.SendToBody(phone="7135550100"), STAFF),
                 lambda: sp.edit_invoice(bill.token, sp.EditInvoiceBody(items=[sp.InvoiceItem(name="Fence", amount=1)]), STAFF)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 400 and "bank" in e.value.detail
    assert bill.link().status == "open" and bill.link().amount_cents == 126470
    assert sp.link_dict(bill.link())["bank_pending_at"]


def test_a_lock_nobody_ever_answers_lets_go_after_two_weeks(db, bill):
    bill.hook("completed", "cs_bank", "unpaid")
    link = bill.link()
    now = datetime.now(timezone.utc)
    assert hooks.bank_pending(link, now + timedelta(days=13))
    assert not hooks.bank_pending(link, now + timedelta(days=15))


def test_a_deposit_paid_by_bank_does_not_expire_while_it_clears(db, bill):
    out = sp.create_pay_link(bill.lead.id, sp.CreateLinkBody(kind="deposit", tier="custom", job_total=1750), STAFF)
    link = db.query(sp.PayLink).filter(sp.PayLink.token == out["token"]).first()
    link.created_at = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()
    link.bank_pending_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    db.commit()
    assert sp.pay_info(out["token"])["processing"] is True
