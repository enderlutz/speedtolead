"""Follow-ups #1 and #2 never go while we're on the phone with the customer
(Alan, 2026-12-10, Patrick Cullen: the estimate went out mid-call and the
thank-you came due before the call ended). #1 goes 5 minutes after the call."""
from datetime import datetime, timedelta, timezone

from services import call_live
from services import followup_engine as fe
from tests.test_be2_engine import T0, _due, _lead, _live, _seed_blueprint, _tick, clock, sends  # noqa: F401


def _call(start, status, secs=0):
    return {"messageType": "TYPE_CALL", "dateAdded": start.isoformat().replace("+00:00", "Z"),
            "meta": {"call": {"status": status, "duration": secs}}}


NOW = datetime(2026, 12, 11, 1, 15, tzinfo=timezone.utc)


def test_call_state_reads_patricks_call():
    # Patrick: started 7:06, 551 s, completed -> ended 7:15:18.
    start = datetime(2026, 12, 11, 1, 6, 7, tzinfo=timezone.utc)
    st = call_live.call_state([_call(start, "completed", 551)], NOW + timedelta(minutes=1))
    assert not st["on_call"] and st["ended_at"] == start + timedelta(seconds=551)
    # The same call while it was still going: no final status yet.
    assert call_live.call_state([_call(start, "in-progress")], NOW)["on_call"]
    assert call_live.call_state([_call(start, "")], NOW)["on_call"]
    # A stuck "open" record stops holding after 90 minutes; old calls don't count.
    assert not call_live.call_state([_call(NOW - timedelta(hours=2), "ringing")], NOW)["on_call"]
    assert call_live.call_state([_call(NOW - timedelta(hours=4), "completed", 60)], NOW)["ended_at"] is None
    # Texts are ignored.
    assert call_live.call_state([{"messageType": "TYPE_SMS", "dateAdded": NOW.isoformat()}], NOW) == \
        {"on_call": False, "ended_at": None}


def test_hold_until(monkeypatch):
    five = timedelta(minutes=5)
    monkeypatch.setattr(call_live, "_messages", lambda lead: [_call(NOW - timedelta(minutes=8), "in-progress")])
    assert call_live.hold_until(None, NOW, after_call=five) == NOW + call_live.RECHECK
    ended = NOW - timedelta(minutes=2)
    monkeypatch.setattr(call_live, "_messages", lambda lead: [_call(ended - timedelta(minutes=9), "completed", 540)])
    assert call_live.hold_until(None, NOW, after_call=five) == ended + five
    assert call_live.hold_until(None, NOW + timedelta(minutes=4), after_call=five) is None
    monkeypatch.setattr(call_live, "_messages", lambda lead: [])
    assert call_live.hold_until(None, NOW, after_call=five) is None

    def boom(lead):
        raise RuntimeError("GHL down")
    monkeypatch.setattr(call_live, "_messages", boom)
    assert call_live.hold_until(None, NOW, after_call=five) is None   # never stuck on GHL


def test_thank_you_waits_for_the_call_to_end_then_5_minutes(db, clock, sends, monkeypatch):
    _live(db)
    _seed_blueprint(db, approve=(0,))
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    due = _due(db, run, 0)
    calls = [_call(due - timedelta(minutes=8), "in-progress")]
    monkeypatch.setattr(call_live, "_messages", lambda lead: calls)
    clock.now = due + timedelta(minutes=1)
    _tick(db, run)
    assert sends == [] and run.current_step == 0          # still on the phone
    end = clock.now + timedelta(minutes=3)
    calls[:] = [_call(due - timedelta(minutes=8), "completed", int((end - (due - timedelta(minutes=8))).total_seconds()))]
    clock.now = end + timedelta(minutes=1)
    _tick(db, run)
    assert sends == [] and run.next_due_at == (end + timedelta(minutes=5)).isoformat()
    clock.now = end + timedelta(minutes=5, seconds=10)
    _tick(db, run)
    assert len(sends) == 1 and sends[0][0] == "sms" and sends[0][3] == f"{run.id}:0"


def test_no_call_sends_on_time(db, clock, sends):
    _live(db)
    _seed_blueprint(db, approve=(0,))
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    clock.now = _due(db, run, 0) + timedelta(seconds=30)
    _tick(db, run)
    assert len(sends) == 1
