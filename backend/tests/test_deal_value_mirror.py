"""The deal value GHL and the dashboard both carry (Alan 2026-12-10).

Not sold yet: the price of the package the customer told us on a call they
want; Signature when they never said. Sold: the exact final invoice total
once there is one (booked + change orders before that), pushed to the GHL
card right away so the two mirror each other. GHL is stubbed.
"""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from database import CallIntent, Estimate, Lead, Sale, SaleInvoice, SystemConfig  # noqa: E402
from services import call_intent, sales_flags, sales_outbox, sale_lifecycle as sl  # noqa: E402
from services import sales_stage as ss  # noqa: E402
from api import sales_board  # noqa: E402
import services.ghl as ghl  # noqa: E402


def _lead(db, **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Pat Test", ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc",
                  ghl_opportunity_id="opp-1", pipeline_version="v2", status="new",
                  sales_owner="dashboard", sales_stage="estimate_sent", created_at="2026-12-10T20:00:00+00:00")
    fields.update(kw)
    lead = Lead(**fields)
    db.add_all([lead, Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="sent", inputs="{}", breakdown="[]",
                               sent_at="2026-12-10T20:00:00+00:00", created_at="2026-12-10T20:00:00+00:00",
                               tiers=json.dumps({"essential": 1500, "signature": 2000, "legacy": 2600}))])
    db.commit()
    return lead


def _said(db, lead, package, at):
    db.add(CallIntent(id=str(uuid.uuid4()), recording_id=str(uuid.uuid4()), lead_id=lead.id, brief="-",
                      package_wanted=package, call_at=at, created_at=at))
    db.commit()


@pytest.fixture
def values(monkeypatch):
    rec = []
    monkeypatch.setattr(ghl, "update_opportunity_value", lambda opp, v, location_id=None: rec.append((opp, v)) or True)
    return rec


def test_the_reader_keeps_only_a_real_package():
    assert call_intent.intent_fields({"package_wanted": "Legacy"})["package_wanted"] == "legacy"
    assert call_intent.intent_fields({"package_wanted": "none"})["package_wanted"] == ""
    assert call_intent.intent_fields({"package_wanted": "the gold one"})["package_wanted"] == ""
    assert call_intent.intent_fields({})["package_wanted"] == ""


def test_no_package_said_stays_signature(db):
    lead = _lead(db)
    assert ss.presented_value(db, lead.id) == (2000, "signature")
    _said(db, lead, "", "2026-12-10T21:00:00+00:00")             # a call where they never said
    assert ss.presented_value(db, lead.id) == (2000, "signature")
    assert sales_outbox._value_cents(db, lead) == 200000


def test_the_package_they_named_sets_the_value(db):
    lead = _lead(db)
    _said(db, lead, "legacy", "2026-12-10T21:00:00+00:00")
    assert ss.presented_value(db, lead.id) == (2600, "legacy")
    assert sales_outbox._value_cents(db, lead) == 260000
    assert sales_board._signatures(db, [lead.id])[lead.id] == 2600


def test_their_latest_call_wins(db):
    lead = _lead(db)
    _said(db, lead, "legacy", "2026-12-10T21:00:00+00:00")
    _said(db, lead, "essential", "2026-12-11T15:00:00+00:00")
    assert ss.presented_value(db, lead.id) == (1500, "essential")
    _said(db, lead, "signature", "2026-12-12T15:00:00+00:00")
    assert ss.presented_value(db, lead.id) == (2000, "signature")
    assert sales_board._signatures(db, [lead.id])[lead.id] == 2000


def test_a_named_package_re_pushes_the_card(db, monkeypatch):
    lead = _lead(db)
    pushed = []
    monkeypatch.setattr(ss, "push_sales_stage", lambda db, lead, *a, **k: pushed.append(lead.id) or True)
    assert ss.value_changed(db, lead) is True and pushed == [lead.id]
    ghl_lead = _lead(db, sales_owner="ghl")
    assert ss.value_changed(db, ghl_lead) is False and pushed == [lead.id]


def _sale(db, lead, booked=200000):
    sale = Sale(id=str(uuid.uuid4()), sale_key=f"sale:{lead.id}:1", lead_id=lead.id, project_seq=1, status="won",
                original_value_cents=booked, current_value_cents=booked, won_at="2026-12-10T22:00:00+00:00")
    db.add(sale)
    db.commit()
    return sale


def test_sold_job_mirrors_the_final_invoice(db, values):
    SystemConfig.set(db, sales_flags.ESTIMATE_SEND_SALES_BOARD, "true")
    lead = _lead(db, sales_stage="won", sales_opp_id="opp-sales")
    _said(db, lead, "legacy", "2026-12-10T21:00:00+00:00")
    sale = _sale(db, lead, booked=260000)
    assert sales_outbox._value_cents(db, lead) == 260000             # booked, before any invoice
    db.add(SaleInvoice(id=str(uuid.uuid4()), invoice_key="paylink:x", sale_id=sale.id, lead_id=lead.id,
                       kind="final", amount_cents=284950, status="open"))
    db.commit()
    sl._refresh(db, sale)
    db.commit()
    assert sl.deal_value_cents(sale) == 284950
    assert sales_outbox._value_cents(db, lead) == 284950
    assert values == [("opp-sales", 2849.50)]                        # GHL got the exact invoice total
    assert sales_board._signatures(db, [lead.id])[lead.id] == 2849.50   # and the board shows the same
    sl._refresh(db, sale)                                            # nothing moved: no second push
    assert len(values) == 1


def test_mirror_waits_for_the_switch(db, values):
    lead = _lead(db, sales_stage="won")
    sale = _sale(db, lead)
    db.add(SaleInvoice(id=str(uuid.uuid4()), invoice_key="paylink:y", sale_id=sale.id, lead_id=lead.id,
                       kind="final", amount_cents=210000, status="open"))
    db.commit()
    sl._refresh(db, sale)
    assert values == []
    assert sales_outbox.push_value_now(db, None) is False


def test_dashboard_leads_at_estimate_presented_get_their_calls_read(db):
    from services import call_poller
    lead = _lead(db, ghl_pipeline_stage_id="sterling-sales-stage")
    assert lead.id in call_poller._open_lead_ids(db)
