"""Closed lost on its own, for every customer (Alan, 2026-12-17): an older
lead from before the Sales board existed closes too and lands on the board in
Closed lost, its call-backs stop, GHL's deal goes to Lost, and "asked us to
stop" (a customer in hospice upset that we keep calling) is do-not-contact
with Do Not Disturb on in GHL."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import clock
from database import Lead, SystemConfig
from services import auto_lost, callback_reminder, sales_flags

NOW = datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)


@pytest.fixture
def on(db, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    SystemConfig.set(db, sales_flags.AUTO_CLOSED_LOST, "true")
    db.commit()
    calls = {"alan": [], "dnd": [], "opp": [], "cancelled": []}
    monkeypatch.setattr("services.after_pay_hooks.alert_alan", lambda m: calls["alan"].append(m))
    monkeypatch.setattr("services.ghl.set_dnd", lambda cid, loc=None: calls["dnd"].append(cid) or True)
    monkeypatch.setattr("services.ghl.update_opportunity",
                        lambda oid, **kw: calls["opp"].append((oid, kw.get("status"))) or True)
    monkeypatch.setattr("services.ghl.cancel_scheduled_message",
                        lambda mid, location_id=None: calls["cancelled"].append(mid) or True)
    return calls


def _older_lead(db, status="sent", **kw):
    """A GHL-run lead from before the board: no sales stage, one call-back
    still waiting."""
    fd = {"callback_reminders": [{"recording_id": "r1", "scheduled": True, "ghl_message_id": "m1",
                                  "when": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}]}  # real clock: pending_reminders reads it
    lead = Lead(id=str(uuid.uuid4()), contact_name="Pat Older", address="2 Test St", sales_owner="ghl",
                sales_stage="", status=status, ghl_contact_id=f"c-{uuid.uuid4().hex[:6]}",
                ghl_opportunity_id="opp-1", ghl_location_id="loc-1", form_data=json.dumps(fd), **kw)
    db.add(lead)
    db.commit()
    return lead


def _tag(cat="opt_out", quote="Why do you keep calling me? I'm in hospice care."):
    return {"category": cat, "confidence": "high", "said_at": NOW - timedelta(minutes=5), "quote": quote}


STOP = lambda db, lead: {"final": True, "reason": "opted_out",  # noqa: E731
                         "quote": "Why do you keep calling me? I'm in hospice care.", "why": "x"}
FINAL_NO = lambda db, lead: {"final": True, "reason": "hired_competitor",  # noqa: E731
                             "quote": "We went with someone else.", "why": "x"}


def test_an_older_lead_who_asks_us_to_stop_goes_to_closed_lost_and_do_not_contact(db, on):
    lead = _older_lead(db)
    assert auto_lost.from_objections(db, lead, [_tag()], check=STOP)
    db.refresh(lead)
    assert lead.sales_stage == "closed" and lead.closed_reason == "opted_out"   # on the board, Closed lost
    assert lead.do_not_contact is True
    assert "DO NOT CONTACT" in json.loads(lead.form_data)["notes"]
    rec = json.loads(lead.form_data)["callback_reminders"][0]
    assert rec["cancelled_at"] and on["cancelled"] == ["m1"]                    # the call-back is off
    assert on["dnd"] == [lead.ghl_contact_id]                                  # Do Not Disturb in GHL
    assert on["opp"] == [("opp-1", "lost")]                                    # GHL's deal matches
    assert len(on["alan"]) == 1 and "Do not contact" in on["alan"][0] and "hospice" in on["alan"][0]


def test_an_older_lead_with_a_final_no_closes_without_do_not_contact(db, on):
    lead = _older_lead(db)
    assert auto_lost.from_objections(db, lead, [_tag("went_elsewhere", "We went with someone else.")],
                                     check=FINAL_NO)
    db.refresh(lead)
    assert lead.sales_stage == "closed" and lead.closed_reason == "hired_competitor"
    assert not lead.do_not_contact and on["dnd"] == []
    assert on["opp"] == [("opp-1", "lost")] and on["cancelled"] == ["m1"]
    assert "Put back" in on["alan"][0]


@pytest.mark.parametrize("status", ["won", "booked", "archived", "contact"])
def test_older_leads_that_are_booked_won_archived_or_not_homeowners_are_left_alone(db, on, status):
    lead = _older_lead(db, status=status)
    assert not auto_lost.from_objections(db, lead, [_tag()], check=STOP)
    assert db.get(Lead, lead.id).sales_stage == ""


def test_a_paid_older_lead_is_never_touched(db, on, monkeypatch):
    lead = _older_lead(db)
    monkeypatch.setattr("services.sale_lifecycle.has_recorded_money", lambda db, lead, now_iso="": True)
    assert not auto_lost.from_objections(db, lead, [_tag()], check=STOP)
    assert db.get(Lead, lead.id).sales_stage == "" and on["dnd"] == []


def test_a_dashboard_lead_leaves_ghl_to_the_outbox(db, on):
    lead = _older_lead(db)
    lead.sales_owner, lead.sales_stage = "dashboard", "estimate_sent"
    db.commit()
    assert auto_lost.from_objections(db, lead, [_tag()], check=STOP)
    assert on["opp"] == []                      # the sales outbox mirrors it, not a second PUT
    assert on["dnd"] == [lead.ghl_contact_id]   # a stop is still Do Not Disturb


def test_closed_lost_and_do_not_contact_count_as_nothing_left_to_chase(db):
    lead = _older_lead(db)
    assert not callback_reminder.deal_closed(db, lead)
    lead.sales_stage = "closed"
    assert callback_reminder.deal_closed(db, lead)
    lead.sales_stage, lead.do_not_contact = "", True
    assert callback_reminder.deal_closed(db, lead)
