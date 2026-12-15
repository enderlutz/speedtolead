"""The thank-you text 10 minutes after an online payment, and the PDF receipt
(services/paid_thanks.py, services/receipt_pdf.py, Alan 2026-12-15)."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import paid_thanks as pt


def _ago(m):
    return (datetime.now(timezone.utc) - timedelta(minutes=m)).isoformat()


@pytest.fixture
def world(db, monkeypatch):
    from database import Lead, SystemConfig
    from services import after_pay_hooks as hooks, company_cam, ghl
    db.add(SystemConfig(key="paid_thanks_text_on", value="true", updated_at=""))
    db.add(Lead(id="L", contact_name="Pat Doe", contact_phone="+18325550101", ghl_contact_id="C1", ghl_location_id="LOC",
                status="closed", form_data="{}"))
    db.commit()
    w = {"texts": [], "ok": True, "photos": ["p"]}
    monkeypatch.setattr(ghl, "send_sms", lambda cid, body, *a, **k: w["texts"].append(body) or w["ok"])
    monkeypatch.setattr(company_cam, "customer_photos", lambda db, lead_id: w["photos"])
    monkeypatch.setattr(hooks, "_base", lambda: "https://estimate.test")
    return w


def _pay(db, *, token="T" * 27, kind="balance", ago=11, review=None, stripe=True):
    from database import CustomerPayment, PayLink
    db.add(PayLink(token=token, lead_id="L", kind=kind, amount_cents=10000, status="paid", paid_at=_ago(ago), ask_review=review))
    db.add(CustomerPayment(id=str(uuid.uuid4()), lead_id="L", pay_link_token=token, kind=kind, amount_cents=10000, currency="usd",
                           method="card", stripe_session_id="cs_" + token if stripe else None, created_at=_ago(ago)))
    db.commit()
    return token


def test_review_box_ticked(db, world):
    t = _pay(db)
    assert pt.send_due(db) == 1
    body = world["texts"][0]
    assert f"/receipt/{t}" in body and f"/after/{t}" in body and "thank you for your payment" in body and "photos" in body
    assert pt.send_due(db) == 0 and len(world["texts"]) == 1          # once, ever


@pytest.mark.parametrize("kw", [dict(review=0), dict(review=-1), dict(kind="full")])
def test_no_review_box_is_thanks_and_receipt_only(db, world, kw):
    t = _pay(db, **kw)
    assert pt.send_due(db) == 1
    assert f"/receipt/{t}" in world["texts"][0] and "/after/" not in world["texts"][0] and "eview" not in world["texts"][0]


@pytest.mark.parametrize("kw", [dict(ago=8), dict(ago=90), dict(kind="deposit"), dict(stripe=False)])
def test_who_gets_nothing(db, world, kw):
    _pay(db, **kw)
    assert pt.send_due(db) == 0 and world["texts"] == []


def test_switch_off_sends_nothing(db, world):
    from database import SystemConfig
    db.query(SystemConfig).filter(SystemConfig.key == "paid_thanks_text_on").one().value = "false"
    _pay(db)
    assert pt.send_due(db) == 0 and world["texts"] == []


def test_not_after_somebody_texted_the_receipt_by_hand(db, world):
    from database import Message
    t = _pay(db)
    db.add(Message(id="m", lead_id="L", ghl_contact_id="C1", direction="outbound", message_type="TYPE_SMS",
                   body=f"Thanks! https://estimate.test/receipt/{t}", created_at=_ago(1)))
    db.commit()
    assert pt.send_due(db) == 0 and world["texts"] == []


def test_do_not_contact_and_already_reviewed(db, world):
    from database import Lead
    lead = db.query(Lead).one()
    lead.form_data = '{"google_review_left_at": "2026-12-01"}'
    _pay(db)
    assert pt.send_due(db) == 1 and "/after/" not in world["texts"][0]
    lead.do_not_contact = True
    _pay(db, token="U" * 27)
    assert pt.send_due(db) == 0 and len(world["texts"]) == 1


def test_already_tapped_google_gets_only_the_receipt(db, world):
    from database import PayLink
    _pay(db)
    db.query(PayLink).one().answers = '{"review_clicked": true}'
    db.commit()
    assert pt.send_due(db) == 1 and "/after/" not in world["texts"][0]


def test_two_bills_in_a_day_ask_once(db, world):
    _pay(db)
    pt.send_due(db)
    _pay(db, token="U" * 27, kind="extra")
    assert pt.send_due(db) == 1 and "/after/" in world["texts"][0] and "/after/" not in world["texts"][1]


def test_a_failed_send_is_tried_three_times(db, world):
    world["ok"] = False
    _pay(db)
    for _ in range(5):
        assert pt.send_due(db) == 0
    assert len(world["texts"]) == 3


def test_the_text_fits(db, world):
    from types import SimpleNamespace as NS
    lead = NS(contact_name="Maximiliana Featherstonehaugh", form_data="{}")
    for review in (True, False):
        body = pt.words(lead, "x" * 27, review, True).replace("https://estimate.test", "https://estimate.sterlingfencetx.com")
        assert len(body) <= 320, len(body)
        body.encode("ascii")


def test_the_pdf(db):
    import fitz
    from services import receipt_pdf as rp
    info = {"amount": 1350.9, "name": "PAT DOE", "address": "1 Test St, Houston, TX 77001", "paid_at": "2026-12-16T02:00:00+00:00",
            "date": "2026-12-15T21:00:00+00:00", "method": "card", "invoice_number": "STF-12", "credit": 250, "brand": "sterling",
            "items": [{"name": "Legacy Finish", "description": "Cleaning, two coats — cleanup", "amount": 1728.9, "qty": 1, "discount": 128.0, "discount_label": "Package discount"}]
            + [{"name": f"Picket {n}", "amount": 14.0, "qty": 2, "unit_price": 7.0} for n in range(30)]}
    doc = fitz.open(stream=rp.build(info), filetype="pdf")
    text = "".join(p.get_text() for p in doc)
    for want in ("Receipt", "Pat Doe", "December 15, 2026", "Legacy Finish", "-$128.00", "Previously paid", "$1,350.90", "Picket 29"):
        assert want in text, want
    assert doc.page_count > 1 and rp.filename(info) == "Sterling-Fence-Staining-Receipt-STF-12.pdf"
    assert rp.build({"amount": 5})                                   # nothing filled in: still a file


def test_pdf_only_for_a_paid_bill(db, world):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import receipt_pdf
    from database import PayLink
    app = FastAPI()
    app.include_router(receipt_pdf.router, prefix="/api")
    c = TestClient(app)
    t = _pay(db)
    world["photos"] = []
    r = c.get(f"/api/pay/{t}/receipt.pdf")
    assert r.status_code == 200 and r.content[:4] == b"%PDF" and "attachment" in r.headers["content-disposition"]
    db.query(PayLink).one().status = "open"
    db.commit()
    assert c.get(f"/api/pay/{t}/receipt.pdf").status_code == 404
