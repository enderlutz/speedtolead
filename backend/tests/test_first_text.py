"""The dashboard sends a form lead's first text and makes its Sterling Sales
card (services/first_text.py, Alan 2026-12-10)."""
import json
from datetime import datetime, timezone

import pytest

from services import first_text as ft

UTC = timezone.utc


def _contact(form_id="3478980402281275", form="STERLING LEAD FORM V1 20% OFF | OCTOBER", **kw):
    c = {
        "id": "C1", "firstName": "Patrick", "lastName": "Cullen", "phone": "+15550001111",
        "email": "p@example.com", "address1": "1 Main St", "postalCode": "77493",
        "dateAdded": "2026-12-11T01:01:39.720Z", "tags": [],
        "createdBy": {"source": "INTEGRATION"},
        "lastAttributionSource": {"formId": form_id, "formName": form} if form_id else {},
        "customFields": [],
    }
    c.update(kw)
    return c


@pytest.fixture
def on(db, monkeypatch):
    from database import SystemConfig
    from services import ghl, notifications, on_call, name_from_email
    for k in ("dashboard_first_text_on", "followup_master_on"):
        db.add(SystemConfig(key=k, value="true", updated_at=""))
    db.commit()
    calls = {"create": 0, "sms": []}
    state = {"contact": _contact()}
    monkeypatch.setattr(ghl, "get_contact", lambda cid, loc=None, api_key=None: dict(state["contact"]))
    monkeypatch.setattr(ghl, "find_opportunity_for_contact", lambda *a, **k: None)

    def create(**kw):
        calls["create"] += 1
        return f"opp{calls['create']}"
    monkeypatch.setattr(ghl, "create_opportunity", create)
    monkeypatch.setattr(ghl, "send_sms", lambda cid, body, **kw: calls["sms"].append((cid, body)) or True)
    monkeypatch.setattr(on_call, "start_clock", lambda *a, **k: "")
    monkeypatch.setattr(name_from_email, "check_lead_soon", lambda *a, **k: None)
    monkeypatch.setattr(notifications, "send_sms", lambda *a, **k: True)
    monkeypatch.setattr(notifications, "send_whatsapp", lambda *a, **k: True)
    from config import get_settings
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    return calls, state


def test_send_at_follows_p01_window():
    h = lambda y, m, d, hh, mm: datetime(y, m, d, hh, mm, tzinfo=ft.HOUSTON)
    assert ft.send_at(h(2026, 12, 10, 19, 1)) == h(2026, 12, 10, 19, 2).astimezone(UTC)
    assert ft.send_at(h(2026, 12, 10, 23, 0)) == h(2026, 12, 11, 5, 30).astimezone(UTC)
    assert ft.send_at(h(2026, 12, 10, 4, 0)) == h(2026, 12, 10, 5, 30).astimezone(UTC)
    assert ft.send_at(h(2026, 12, 10, 21, 59)) == h(2026, 12, 11, 5, 30).astimezone(UTC)


def test_text_matches_the_form():
    assert ft.text_kind(_contact()) == "questions"                                # OCTOBER
    assert ft.text_kind(_contact(form_id="1944008286224398")) == "sides"          # PREMIUM AD
    assert ft.text_kind(_contact(form_id="", tags=["website-lead"])) == "sides"   # website
    assert ft.first_text("sides", "Ann").startswith("Hi Ann! this is Amy with Sterling Fence Staining, Sister company")


def test_new_lead_gets_card_and_one_text(db, on):
    calls, state = on
    t0 = datetime(2026, 12, 11, 1, 1, 40, tzinfo=UTC)   # 7:01 PM Houston
    r = ft.handle_form_fill("C1", "LOC", now=t0)
    assert r["new"] and r["card"] == "opp1" and r["text"] == "questions"
    from database import Lead, SalesOutbox
    db.expire_all()
    lead = db.query(Lead).filter(Lead.ghl_contact_id == "C1").one()
    assert lead.sales_opp_id == "opp1" and lead.sales_stage == "new_lead"
    assert lead.ghl_opportunity_id == ""
    # Not due yet, then due a minute later.
    assert ft.send_due(db, now=t0) == 0
    assert ft.send_due(db, now=datetime(2026, 12, 11, 1, 2, 41, tzinfo=UTC)) == 1
    assert calls["sms"] == [("C1", ft.first_text("questions", "Patrick"))]
    assert db.query(SalesOutbox).filter(SalesOutbox.kind == "first_text").one().status == "sent"

    # Patrick: a second form 27 minutes later keeps one card and gets no second text.
    state["contact"] = _contact(form_id="1944008286224398", form="FENCE REVIVE-FULL DETAIL -PREMIUM AD 5/11/2026")
    r2 = ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 11, 1, 28, 4, tzinfo=UTC))
    assert not r2["new"] and r2["card"] == "opp1" and r2["text"] == ""
    assert calls["create"] == 1
    assert db.query(Lead).filter(Lead.ghl_contact_id == "C1").count() == 1
    db.expire_all()
    fills = json.loads(db.query(Lead).one().form_data)["form_fills"]
    assert [f["form_id"] for f in fills] == ["3478980402281275", "1944008286224398"]

    # A day later the same person filling again is a new lead again.
    r3 = ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 12, 2, 0, tzinfo=UTC))
    assert r3["text"] == "sides" and calls["create"] == 1


def test_first_reply_alerts_alan_once(db, on):
    calls, _ = on
    t0 = datetime(2026, 12, 11, 1, 1, 40, tzinfo=UTC)
    ft.handle_form_fill("C1", "LOC", now=t0)
    ft.send_due(db, now=datetime(2026, 12, 11, 1, 3, tzinfo=UTC))
    from database import Lead, SalesOutbox
    from services import first_text
    lead = db.query(Lead).one()
    sent = []
    import services.ghl as ghl
    ghl.send_sms = lambda cid, body, **kw: sent.append(body) or True  # restored by monkeypatch teardown
    row = db.query(SalesOutbox).one()
    row.sent_at = datetime.now(UTC).isoformat()
    db.commit()
    assert first_text.on_reply(db, lead) is True
    assert first_text.on_reply(db, lead) is False
    assert len(sent) == 1 and "REPLIED TO INTRO" in sent[0]


def test_switch_off_does_nothing(db, monkeypatch):
    from services import ghl
    monkeypatch.setattr(ghl, "get_contact", lambda *a, **k: pytest.fail("GHL read with the switch off"))
    assert ft.handle_form_fill("C1", "")["status"] == "ignored"
    assert ft.send_due(db) == 0


def test_other_location_ignored(db, on):
    assert ft.handle_form_fill("C1", "WOODLANDS")["status"] == "ignored"
