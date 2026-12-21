"""A new number that calls without a message gets three texts and is deleted
on day 4 if they never answer (services/missed_call.py, Alan 2026-12-21)."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import missed_call as mc

# Monday 2026-12-21, 2:00 PM Houston.
CALL = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)


def _iso(d):
    return d.isoformat()


@pytest.fixture
def world(db, monkeypatch):
    from config import get_settings
    from database import SystemConfig
    from services import ghl
    w = {"sent": [], "deleted": [], "contact": {"id": "C1", "phone": "+18325550111", "tags": []}}
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    monkeypatch.setattr(ghl, "send_sms", lambda cid, body, location_id=None, idempotency_key=None:
                        w["sent"].append((cid, body)) or True)
    monkeypatch.setattr(ghl, "get_contact", lambda cid, loc=None: dict(w["contact"]) if w["contact"] else None)
    monkeypatch.setattr(ghl, "delete_contact", lambda cid, loc=None: w["deleted"].append(cid) or True)
    SystemConfig.set(db, "followup_master_on", "true")
    SystemConfig.set(db, mc.START_KEY, (CALL - timedelta(hours=1)).isoformat())
    return w


def _caller(db, cid="C1", added=CALL, version="contact", phone="+18325550111"):
    from database import Contact, Lead, Message
    lead = Lead(id=str(uuid.uuid4()), ghl_contact_id=cid, ghl_location_id="LOC", contact_phone=phone,
                phone_key=phone[-10:], pipeline_version=version, status="contact", form_data="{}",
                created_at=_iso(added))
    db.add(lead)
    db.add(Contact(id=str(uuid.uuid4()), ghl_contact_id=cid, ghl_location_id="LOC", phone=phone,
                   phone_key=phone[-10:], date_added=_iso(added), lead_id=lead.id, tags_json="[]"))
    db.add(Message(id=str(uuid.uuid4()), ghl_contact_id=cid, lead_id=lead.id, direction="inbound",
                   message_type="TYPE_CALL", body="", created_at=_iso(CALL)))
    db.commit()
    return lead


def _rows(db):
    from database import SalesOutbox
    return {json.loads(r.payload)["step"]: r for r in db.query(SalesOutbox).filter(SalesOutbox.kind == mc.KIND).all()}


def test_the_words(world):
    morning = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)       # 9 AM Houston
    assert mc.text_for("text1", CALL, CALL) == (
        "Good afternoon! This is Sterling Fence Staining. Sorry we just missed your call. How can we help you?")
    assert "yesterday" in mc.text_for("text2", morning, CALL)
    last = mc.text_for("text3", morning, CALL)
    assert last.startswith("Good morning!") and "Monday, December 21" in last and "won't reach out again" in last
    for step in ("text1", "text2", "text3"):
        body = mc.text_for(step, morning, CALL)
        assert len(body) < 320 and body.isascii()


def test_a_silent_new_caller_gets_three_texts_then_is_deleted(db, world):
    from database import Contact
    _caller(db)
    assert mc.queue(db, CALL + timedelta(minutes=5)) == 0            # waits for a voicemail first
    assert mc.queue(db, CALL + timedelta(minutes=16)) == 1
    assert mc.queue(db, CALL + timedelta(minutes=17)) == 0           # once per person
    rows = _rows(db)
    assert set(rows) == {"text1", "text2", "text3", "delete"}
    days = {k: datetime.fromisoformat(r.next_attempt_at) for k, r in rows.items()}
    assert days["text2"] - days["text1"] == timedelta(days=1)
    assert days["text3"] - days["text1"] == timedelta(days=3)
    assert days["delete"] - days["text1"] == timedelta(days=4)

    for k in ("text1", "text2", "text3"):
        mc.send_due(db, days[k] + timedelta(seconds=5))
    assert [b.split("!")[0] for _, b in world["sent"]] == ["Good afternoon"] * 3
    assert world["deleted"] == []
    out = mc.send_due(db, days["delete"] + timedelta(seconds=5))
    assert out["deleted"] == 1 and world["deleted"] == ["C1"]
    db.expire_all()
    assert db.query(Contact).filter(Contact.ghl_contact_id == "C1").first() is None
    from services import spam_filter
    assert spam_filter.deleted(db)[0]["by"] == "missed-call texts"


def test_an_answer_stops_everything_and_nothing_is_deleted(db, world):
    from database import Message
    lead = _caller(db)
    mc.queue(db, CALL + timedelta(minutes=16))
    rows = _rows(db)
    mc.send_due(db, datetime.fromisoformat(rows["text1"].next_attempt_at) + timedelta(seconds=5))
    db.add(Message(id=str(uuid.uuid4()), ghl_contact_id="C1", lead_id=lead.id, direction="inbound",
                   message_type="TYPE_SMS", body="I need a quote for my fence", created_at=_iso(CALL + timedelta(hours=2))))
    db.commit()
    out = mc.send_due(db, CALL + timedelta(days=6))
    assert out["stopped"] == 1 and len(world["sent"]) == 1 and world["deleted"] == []
    assert {r.status for k, r in _rows(db).items() if k != "text1"} == {"cancelled"}


def test_somebody_who_became_a_lead_is_left_alone(db, world):
    lead = _caller(db)
    mc.queue(db, CALL + timedelta(minutes=16))
    lead.pipeline_version = "v2"
    db.commit()
    mc.send_due(db, CALL + timedelta(days=6))
    assert world["sent"] == [] and world["deleted"] == []


def test_who_never_gets_the_texts(db, world):
    from database import CallTranscript, Employee, Message
    # an old contact who called again
    _caller(db, cid="OLD", added=CALL - timedelta(days=40), phone="+18325550001")
    # a caller who left a voicemail with words (read by inbound_lead instead)
    vm = _caller(db, cid="VM", phone="+18325550002")
    db.add(CallTranscript(id=str(uuid.uuid4()), recording_id="R1", lead_id=vm.id,
                          full_text="Hi, I'd like a price on staining my back fence, please call me back.",
                          created_at=_iso(CALL)))
    # somebody who texted us before calling
    tx = _caller(db, cid="TX", phone="+18325550003")
    db.add(Message(id=str(uuid.uuid4()), ghl_contact_id="TX", lead_id=tx.id, direction="inbound",
                   message_type="TYPE_SMS", body="hello", created_at=_iso(CALL - timedelta(minutes=5))))
    # a worker's phone
    _caller(db, cid="CREW", phone="+18325550004")
    db.add(Employee(id=str(uuid.uuid4()), first_name="crew", last_name="x", phone="+18325550004"))
    # a real lead
    _caller(db, cid="LEAD", version="v2", phone="+18325550005")
    db.commit()
    assert mc.queue(db, CALL + timedelta(minutes=16)) == 0


def test_switch_off_sends_nothing(db, world):
    from database import SystemConfig
    _caller(db)
    SystemConfig.set(db, "missed_call_texts_on", "false")
    assert mc.minute(db) == {"started": 0}
    assert _rows(db) == {}


def test_a_late_call_waits_for_morning(db, world):
    late = datetime(2026, 12, 22, 3, 30, tzinfo=timezone.utc)        # 9:30 PM Houston
    assert mc.in_window(late) == datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)   # 8 AM


def test_calls_from_before_it_was_switched_on_are_left_alone(db, world):
    from database import SystemConfig
    _caller(db)
    SystemConfig.set(db, mc.START_KEY, "")
    assert mc.queue(db, CALL + timedelta(minutes=16)) == 0          # first run: stamps "now", looks no further back
    assert SystemConfig.get(db, mc.START_KEY, "") != ""
    assert mc.queue(db, CALL + timedelta(minutes=30)) == 0          # that call came before the stamp
