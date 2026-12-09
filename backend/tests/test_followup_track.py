"""Sales board > Follow-up track: only customers really enrolled in
Sequence B, on the follow-up their enrollment says (read-only)."""
import uuid
from datetime import datetime, timedelta, timezone

import clock
from api import sales_board as sb
from database import Lead, Estimate, FollowUpRun

NOW = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)          # Wed 2 PM Houston


def _lead(db, name, **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, address="1 Test St", **kw)
    db.add(lead)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="sent",
                    sent_at=(NOW - timedelta(days=4)).isoformat(), tiers='{"signature": 2000}'))
    db.commit()
    return lead


def _enroll(db, lead, slot, due, **kw):
    """slot = the follow-up waiting to go; the engine stores slot - 1."""
    db.add(FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id="seq-b", family="B",
                       current_step=slot - 1, next_due_at=due.isoformat(),
                       anchor_at=(NOW - timedelta(days=4)).isoformat(),
                       **{"status": "active", "test_mode": False, **kw}))
    db.commit()


def test_nobody_enrolled_means_an_empty_track(db, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    _lead(db, "Has Estimate Only")
    out = sb.followup_track(user={"sub": "t"})
    assert out["total"] == 0 and len(out["columns"]) == 27
    assert all(c["count"] == 0 for c in out["columns"])
    assert out["calls_today"] == {"lilly": 0, "alan": 0} and "Nobody is enrolled" in out["note"]


def test_only_enrolled_customers_on_their_follow_up(db, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    _lead(db, "Not Enrolled")
    _enroll(db, _lead(db, "Call Due"), 7, NOW - timedelta(hours=5))            # #7 call came due this morning
    _enroll(db, _lead(db, "Waiting"), 9, NOW + timedelta(days=3))              # #9 not due: on #8
    _enroll(db, _lead(db, "Test Run"), 7, NOW - timedelta(hours=5), test_mode=True)
    _enroll(db, _lead(db, "Stopped"), 7, NOW - timedelta(hours=5), status="stopped")
    _enroll(db, _lead(db, "Paid", deposit_status="paid"), 7, NOW - timedelta(hours=5))
    out = sb.followup_track(user={"sub": "t"})
    cols = {c["number"]: c for c in out["columns"]}
    names = {n: [x["name"] for x in c["cards"]] for n, c in cols.items() if c["cards"]}
    assert names == {7: ["Call Due"], 8: ["Waiting"]} and out["total"] == 2 and out["note"] == ""
    c7 = cols[7]["cards"][0]
    assert c7["call_today"] and not c7["called"] and c7["next"] == 8 and c7["day"] == 4
    assert cols[7]["who"] == "Lilly" and cols[7]["calls_today"] == 1 and cols[7]["hot"]
    assert out["calls_today"] == {"lilly": 1, "alan": 0} and out["hot"]["count"] == 2
    c8 = cols[8]["cards"][0]
    assert c8["next"] == 9 and c8["next_due"] and not c8["call_today"]


def test_a_call_already_made_drops_off_the_count(db, monkeypatch):
    from database import CallRecording
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    lead = _lead(db, "Rung")
    _enroll(db, lead, 7, NOW - timedelta(hours=5))
    db.add(CallRecording(id=str(uuid.uuid4()), lead_id=lead.id, created_at=(NOW - timedelta(hours=1)).isoformat()))
    db.commit()
    out = sb.followup_track(user={"sub": "t"})
    card = out["columns"][6]["cards"][0]
    assert card["called"] and card["call_today"]
    assert out["calls_today"]["lilly"] == 0 and out["columns"][6]["calls_today"] == 0
