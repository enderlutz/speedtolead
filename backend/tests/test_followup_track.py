"""Sales board > Follow-up track: where each estimate-sent customer is in
Sequence B by the calendar (read-only, nothing enrolled or sent)."""
import uuid
from datetime import datetime, timedelta, timezone

import clock
from api import sales_board as sb
from database import Lead, Estimate


def _lead(db, name, sent_days_ago, now, **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, address="1 Test St", **kw)
    db.add(lead)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="sent",
                    sent_at=(now - timedelta(days=sent_days_ago)).isoformat(),
                    tiers='{"signature": 2000}'))
    db.commit()
    return lead


def test_track_places_customers_by_calendar(db, monkeypatch):
    now = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)      # Wed 2 PM Houston
    monkeypatch.setattr(clock, "now_utc", lambda: now)
    _lead(db, "Day Four", 4, now)                                # #7 whole-day call, today
    _lead(db, "Day Seven", 7, now)                               # after #8 (day 5), before #9 (day 10)
    _lead(db, "Day Thirty Five", 35, now)                        # #12 call was day 30
    _lead(db, "Paid", 4, now, deposit_status="paid")
    _lead(db, "Opted Out", 4, now, do_not_contact=True)
    _lead(db, "Old", 500, now)
    out = sb.followup_track(user={"sub": "t"})
    cols = {c["number"]: c for c in out["columns"]}
    assert len(cols) == 27 and out["total"] == 3 and out["finished"] == 1
    names = {n: [x["name"] for x in c["cards"]] for n, c in cols.items() if c["cards"]}
    assert names == {7: ["Day Four"], 8: ["Day Seven"], 12: ["Day Thirty Five"]}
    c7 = cols[7]["cards"][0]
    assert c7["call_today"] and not c7["called"] and c7["next"] == 8 and c7["day"] == 4
    assert cols[7]["who"] == "Lilly" and cols[7]["calls_today"] == 1 and cols[7]["hot"]
    assert out["calls_today"] == {"lilly": 1, "alan": 0}
    c12 = cols[12]["cards"][0]
    assert c12["call_overdue"] and not c12["call_today"]
    assert out["hot"]["count"] == 3 and not out["engine_on"] and out["note"]
    assert cols[8]["who"] == "" and not cols[13]["hot"]


def test_track_marks_a_call_already_made(db, monkeypatch):
    from database import CallRecording
    now = datetime(2026, 12, 9, 20, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(clock, "now_utc", lambda: now)
    lead = _lead(db, "Rung", 4, now)
    db.add(CallRecording(id=str(uuid.uuid4()), lead_id=lead.id,
                         created_at=(now - timedelta(hours=1)).isoformat()))
    db.commit()
    out = sb.followup_track(user={"sub": "t"})
    card = out["columns"][6]["cards"][0]
    assert card["called"] and card["call_today"]
    assert out["calls_today"]["lilly"] == 0 and out["columns"][6]["calls_today"] == 0
