"""Call-backs today on the Hit List (Alan, 2026-12-10): only the call-backs a
customer asked for (or we promised) show, for the whole phone team, and
they leave the board once the call is made."""
import json
import uuid
from datetime import datetime, timedelta, timezone

from database import CallRecording, Lead
from services import callbacks_today as ct

NOW = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)      # Fri 9 AM Houston


def _lead(db, **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Test Person", contact_phone="+17135550001",
                ghl_contact_id=str(uuid.uuid4()), ghl_location_id="loc", pipeline_version="v2",
                status="new", created_at=NOW.isoformat(), **kw)
    db.add(lead)
    db.commit()
    return lead


def _rem(when, at, **kw):
    return {"recording_id": str(uuid.uuid4()), "at": at, "owed": True, "scheduled": True, "when": when,
            "why": "asked for a call Friday morning", **kw}


def test_callbacks_today_lists_asked_for_calls_and_drops_them_once_made(db):
    today_8am = "2026-12-11T08:00:00-06:00"
    tomorrow = "2026-12-12T08:00:00-06:00"
    set_at = (NOW - timedelta(hours=20)).isoformat()
    due = _lead(db, form_data=json.dumps({"callback_reminders": [_rem(today_8am, set_at)]}))
    _lead(db, form_data=json.dumps({"callback_reminders": [_rem(tomorrow, set_at)]}))              # not today
    _lead(db, form_data=json.dumps({"callback_reminders": [_rem(today_8am, set_at, cancelled_at="x")]}))
    _lead(db, form_data=json.dumps({"callback_reminders": [_rem(today_8am, set_at, owed=False)]}))
    paid = _lead(db, deposit_status="paid", form_data=json.dumps({"callback_reminders": [_rem(today_8am, set_at)]}))
    called = _lead(db, form_data=json.dumps({"callback_reminders": [_rem(today_8am, set_at)]}))
    db.add(CallRecording(id=str(uuid.uuid4()), lead_id=called.id, call_direction="outbound",
                         created_at=(NOW - timedelta(minutes=30)).isoformat()))
    db.commit()
    assert paid.id and called.id
    items = ct.due_today(db, now=NOW)
    assert [i["lead_id"] for i in items] == [due.id]
    assert (items[0]["to"], items[0]["source"], items[0]["overdue"]) == ("alan", "stella", True)
    assert items[0]["why"] == "asked for a call Friday morning" and items[0]["phone"] == "+17135550001"
    # "Called" on the board takes it off and keeps it off.
    assert ct.mark_done(db, due, "lilly") == 1
    assert ct.due_today(db, now=NOW) == []
    assert ct.mark_done(db, due, "lilly") == 0
    # The newest call's call-back is the one that counts (one per customer).
    two = _lead(db, form_data=json.dumps({"callback_reminders": [
        _rem("2026-12-10T17:00:00-06:00", (NOW - timedelta(days=1, hours=2)).isoformat()),
        _rem("2026-12-11T12:00:00-06:00", set_at)]}))
    items = ct.due_today(db, now=NOW)
    assert [(i["lead_id"], i["when"], i["overdue"]) for i in items] == [(two.id, "2026-12-11T12:00:00-06:00", False)]
