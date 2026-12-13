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
    calls = {"create": 0, "sms": [], "moves": [], "alerts": []}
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
    monkeypatch.setattr(ghl, "update_opportunity_stage",
                        lambda opp, stage, loc=None: calls["moves"].append((opp, stage)) or True)
    monkeypatch.setattr(notifications, "send_sms", lambda cid, msg, *a, **k: calls["alerts"].append(msg) or True)
    monkeypatch.setattr(notifications, "send_whatsapp", lambda cid, msg, *a, **k: calls["alerts"].append(msg) or True)
    from config import get_settings
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    monkeypatch.setattr(get_settings(), "owner_ghl_contact_id", "ALAN")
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


def test_ghl_branch_picks_the_text_and_tag_stays_in_ghl(db, on, monkeypatch):
    """GHL's own branch decides the text, as P01 does (Alan 2026-12-10: the
    forms keep the same first message). The dashboard adds no tag and no
    detailed alert of its own: those stay in GHL."""
    from services import ghl
    monkeypatch.setattr(ghl, "add_contact_tag", lambda *a, **k: pytest.fail("tag is GHL's job"))
    calls, _ = on
    t0 = datetime(2026, 12, 11, 1, 1, 40, tzinfo=UTC)
    r = ft.handle_form_fill("C1", "LOC", kind="sides", now=t0)   # OCTOBER form, but GHL said sides
    assert r["text"] == "sides"
    ft.send_due(db, now=datetime(2026, 12, 11, 1, 3, tzinfo=UTC))
    assert calls["sms"] == [("C1", ft.first_text("sides", "Patrick"))]


def test_webhook_passes_ghl_text_choice(db, on, monkeypatch):
    from fastapi.testclient import TestClient
    import api.webhooks as wh
    from main import app
    seen = []
    monkeypatch.setattr(wh, "_verify_webhook_token", lambda request: None)
    monkeypatch.setattr(ft, "form_fill_soon", lambda cid, loc="", kind="": seen.append((cid, loc, kind)) or True)
    c = TestClient(app)
    r = c.post("/webhook/ghl/form-fill", json={"contact_id": "C1", "location": {"id": "LOC"},
                                                "customData": {"text": "questions"}})
    assert r.json()["status"] == "queued"
    c.post("/webhook/ghl/form-fill", json={"contact_id": "C2", "customData": {"text": "nonsense"}})
    assert seen == [("C1", "LOC", "questions"), ("C2", "", "")]


def test_switch_off_does_nothing(db, monkeypatch):
    from services import ghl
    monkeypatch.setattr(ghl, "get_contact", lambda *a, **k: pytest.fail("GHL read with the switch off"))
    assert ft.handle_form_fill("C1", "")["status"] == "ignored"
    assert ft.send_due(db) == 0


def test_other_location_ignored(db, on):
    assert ft.handle_form_fill("C1", "WOODLANDS")["status"] == "ignored"


# ── the safety net: a form lead the ping never brought in (Alan 2026-12-12) ──

@pytest.fixture
def net(db, on, monkeypatch):
    from database import SystemConfig
    from services import ghl, after_pay_hooks
    calls, state = on
    row = db.query(SystemConfig).filter(SystemConfig.key == "dashboard_first_text_on").one()
    row.updated_at = "2026-12-11T00:00:00+00:00"          # switched on before these fills
    db.commit()
    recent = {"list": [_contact(dateAdded="2026-12-11T01:01:39Z")]}
    ghl_msgs = {"list": []}
    alerts = []
    monkeypatch.setattr(ghl, "get_contacts", lambda loc, max_contacts=0: [dict(c) for c in recent["list"]])
    monkeypatch.setattr(ghl, "get_conversations", lambda cid, loc=None: [{"id": "conv"}])
    monkeypatch.setattr(ghl, "get_conversation_messages", lambda conv, loc=None: ghl_msgs["list"])
    monkeypatch.setattr(after_pay_hooks, "alert_alan", lambda text: alerts.append(text))
    ft._warned.clear()
    return calls, state, recent, ghl_msgs, alerts


def test_missed_ping_gets_card_text_and_a_warning(db, net):
    calls, state, recent, _, alerts = net
    fill = datetime(2026, 12, 11, 1, 1, 39, tzinfo=UTC)
    from datetime import timedelta
    assert ft.sweep_missed(db, now=fill + timedelta(minutes=2)) == 0      # still inside the 3 minutes
    assert alerts == []
    later = fill + timedelta(minutes=3, seconds=5)
    assert ft.sweep_missed(db, now=later) == 1
    from database import Lead
    db.expire_all()
    lead = db.query(Lead).filter(Lead.ghl_contact_id == "C1").one()
    assert lead.sales_stage == "new_lead" and lead.sales_opp_id == "opp1"
    assert len(alerts) == 1 and "ping never reached" in alerts[0] and "sent the first text itself" in alerts[0]
    ft.send_due(db, now=later + timedelta(minutes=2))
    assert calls["sms"] == [("C1", ft.first_text("questions", "Patrick"))]
    # Next minute: already in, nothing more, no second warning.
    assert ft.sweep_missed(db, now=later + timedelta(minutes=1)) == 0
    assert len(alerts) == 1 and calls["create"] == 1


def test_ping_that_arrived_is_left_alone(db, net):
    from datetime import timedelta
    calls, _, _, _, alerts = net
    fill = datetime(2026, 12, 11, 1, 1, 39, tzinfo=UTC)
    ft.handle_form_fill("C1", "LOC", now=fill)                             # the ping worked
    assert ft.sweep_missed(db, now=fill + timedelta(minutes=5)) == 0
    assert alerts == [] and calls["create"] == 1


def test_any_form_counts_but_not_other_contacts(db, net):
    from datetime import timedelta
    _, _, recent, _, alerts = net
    added = "2026-12-11T01:01:39Z"
    recent["list"] = [
        _contact(id="X1", form_id="", dateAdded=added),                              # a text, a call, a crew member
        _contact(id="X2", form_id="999", form="Some form nobody wired", dateAdded=added),
        _contact(id="X3", form_id="", tags=["website-lead"], dateAdded=added),
        _contact(id="X4", dateAdded="2026-12-10T20:00:00Z"),                         # before the switch
    ]
    assert ft.is_intake_lead(recent["list"][1]) and ft.is_intake_lead(recent["list"][2])
    assert not ft.is_intake_lead(recent["list"][0])
    ft.sweep_missed(db, now=datetime(2026, 12, 11, 1, 5, tzinfo=UTC))
    assert len(alerts) == 2


def test_ghl_already_texted_means_card_but_no_second_text(db, net):
    from datetime import timedelta
    calls, _, _, ghl_msgs, alerts = net
    ghl_msgs["list"] = [{"direction": "outbound", "body": "Hi Patrick! this is Amy with Sterling Fence Staining."}]
    later = datetime(2026, 12, 11, 1, 5, tzinfo=UTC)
    assert ft.sweep_missed(db, now=later) == 1
    ft.send_due(db, now=later + timedelta(minutes=5))
    assert calls["sms"] == [] and calls["create"] == 1
    assert "already sent the first text" in alerts[0]


def test_net_does_nothing_with_the_switch_off(db, monkeypatch):
    from services import ghl
    monkeypatch.setattr(ghl, "get_contacts", lambda *a, **k: pytest.fail("GHL read with the switch off"))
    assert ft.sweep_missed(db) == 0


def test_repeat_fill_goes_back_to_new_lead_and_stops_follow_ups(db, on, monkeypatch):
    """Alan 2026-12-12: an old lead filling a form again is a new lead again:
    card back to New Lead, follow-ups stop, the alert says they came back.
    Even within 24 hours it alerts and moves; only the text waits."""
    calls, state = on
    from database import Lead, Estimate
    from services import followup_engine, pipeline_stages as ps
    stopped = []
    monkeypatch.setattr(followup_engine, "stop_runs",
                        lambda db, lead, reason, **k: stopped.append(reason) or 1)
    ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 1, 18, 0, tzinfo=UTC))
    lead = db.query(Lead).one()
    lead.sales_stage = "estimate_sent"
    est = db.query(Estimate).filter(Estimate.lead_id == lead.id).one()
    est.sent_at = "2026-11-20T18:00:00+00:00"
    db.commit()
    calls["alerts"].clear()

    r = ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 12, 18, 0, tzinfo=UTC))
    db.expire_all()
    lead = db.query(Lead).one()
    assert not r["new"] and lead.sales_stage == "new_lead"
    assert calls["moves"] == [("opp1", ps.SALES_STAGE_NEW_LEAD)]
    assert stopped == ["came_back"]
    assert any(a.startswith("Came back") and "Estimate sent" in a and "11/20" in a for a in calls["alerts"])

    # Again 10 minutes later: still alerted and on New Lead, no second text.
    calls["alerts"].clear()
    r2 = ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 12, 18, 10, tzinfo=UTC))
    assert r2["text"] == "" and any(a.startswith("Came back") for a in calls["alerts"])


def test_repeat_fill_holds_for_customers_and_opt_outs(db, on, monkeypatch):
    calls, state = on
    from database import Lead
    from services import sale_lifecycle as sl
    ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 1, 18, 0, tzinfo=UTC))
    lead = db.query(Lead).one()
    lead.sales_stage = "won"
    db.commit()
    monkeypatch.setattr(sl, "has_open_sale", lambda db, lead: True)
    calls["alerts"].clear()
    ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 12, 18, 0, tzinfo=UTC))
    db.expire_all()
    assert db.query(Lead).one().sales_stage == "won" and calls["moves"] == []
    assert any("paying customer" in a for a in calls["alerts"])

    monkeypatch.setattr(sl, "has_open_sale", lambda db, lead: False)
    state["contact"] = _contact(dnd=True)
    calls["alerts"].clear()
    r = ft.handle_form_fill("C1", "LOC", now=datetime(2026, 12, 14, 18, 0, tzinfo=UTC))
    assert r["text"] == "" and calls["moves"] == []
    assert any("opted out" in a for a in calls["alerts"])
