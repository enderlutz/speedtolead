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
    # #12 is the whole-day call (#7 stopped being one 2026-12-14: it's the Klarna picture text).
    _enroll(db, _lead(db, "Call Due"), 12, NOW - timedelta(hours=5))           # #12 call came due this morning
    _enroll(db, _lead(db, "Waiting"), 9, NOW + timedelta(days=3))              # #8 done: on #9, counting down
    _enroll(db, _lead(db, "Test Run"), 12, NOW - timedelta(hours=5), test_mode=True)
    _enroll(db, _lead(db, "Stopped"), 12, NOW - timedelta(hours=5), status="stopped")
    _enroll(db, _lead(db, "Paid", deposit_status="paid"), 12, NOW - timedelta(hours=5))
    out = sb.followup_track(user={"sub": "t"})
    cols = {c["number"]: c for c in out["columns"]}
    names = {n: [x["name"] for x in c["cards"]] for n, c in cols.items() if c["cards"]}
    assert names == {12: ["Call Due"], 9: ["Waiting"]} and out["total"] == 2 and out["note"] == ""
    c12 = cols[12]["cards"][0]
    assert c12["call_today"] and not c12["called"] and c12["next"] == 13 and c12["day"] == 4   # days since their estimate (helper anchors 4 days back)
    assert cols[12]["who"] == "Lilly" and cols[12]["calls_today"] == 1 and cols[12]["hot"]
    assert out["calls_today"] == {"lilly": 1, "alan": 0} and out["hot"]["count"] == 2
    c9 = cols[9]["cards"][0]
    assert c9["due_at"] == (NOW + timedelta(days=3)).isoformat() and c9["next"] == 10 and not c9["call_today"]


def test_done_moves_them_on_soonest_first(db, monkeypatch):
    # Alan 2026-12-13: a finished follow-up moves the customer to the next one with a countdown;
    # the one closest to going is on top.
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    _enroll(db, _lead(db, "Later"), 4, NOW + timedelta(hours=20))      # got #3, waiting on #4
    _enroll(db, _lead(db, "Sooner"), 4, NOW + timedelta(hours=2))
    _enroll(db, _lead(db, "Overdue"), 4, NOW - timedelta(minutes=5))   # going out now
    cards = {c["number"]: c for c in sb.followup_track(user={"sub": "t"})["columns"]}[4]["cards"]
    assert [c["name"] for c in cards] == ["Overdue", "Sooner", "Later"]
    assert cards[1]["due_at"] == (NOW + timedelta(hours=2)).isoformat() and cards[1]["next"] == 5


def test_a_call_already_made_drops_off_the_count(db, monkeypatch):
    from database import CallRecording
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    lead = _lead(db, "Rung")
    _enroll(db, lead, 12, NOW - timedelta(hours=5))
    db.add(CallRecording(id=str(uuid.uuid4()), lead_id=lead.id, created_at=(NOW - timedelta(hours=1)).isoformat()))
    db.commit()
    out = sb.followup_track(user={"sub": "t"})
    card = out["columns"][11]["cards"][0]
    assert card["called"] and card["call_today"]
    assert out["calls_today"]["lilly"] == 0 and out["columns"][11]["calls_today"] == 0


def test_seven_is_a_picture_text_not_a_call(db, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    _enroll(db, _lead(db, "Klarna Day"), 7, NOW - timedelta(minutes=5))
    out = sb.followup_track(user={"sub": "t"})
    card = out["columns"][6]["cards"][0]
    assert not card["call_today"] and out["columns"][6]["calls_today"] == 0
    assert out["calls_today"] == {"lilly": 0, "alan": 0}


def test_timed_call_shows_waiting_then_a_two_hour_countdown(db, monkeypatch):
    """#2 (Alan, 2026-12-09): the customer sits on the call with a timer for
    the hour of waiting, then a countdown of the 2 hours left to call before
    the text sends."""
    from database import CallRecording

    def card(now):
        monkeypatch.setattr(clock, "now_utc", lambda: now)
        out = sb.followup_track(user={"sub": "t"})
        return out, out["columns"][1]["cards"][0]

    lead = _lead(db, "Just Estimated")
    opens = NOW + timedelta(minutes=40)                                    # call window opens 2:40 PM Wed
    _enroll(db, lead, 2, opens)
    out, c = card(NOW)
    assert c["call_state"] == "waiting" and c["open_seconds_left"] == 40 * 60 and out["open_now"]
    assert c["call_opens_label"] == "Wed Dec 9, 2:40 PM" and c["text_at_label"] == "Wed Dec 9, 4:40 PM"
    assert out["columns"][0]["count"] == 0                                 # not shown on #1 any more
    out, c = card(opens + timedelta(minutes=30))
    assert c["call_state"] == "open" and c["open_seconds_left"] == 90 * 60 and c["call_today"] and not c["called"]
    out, c = card(opens + timedelta(hours=2))
    assert c["call_state"] == "text_due" and c["open_seconds_left"] == 0
    db.add(CallRecording(id=str(uuid.uuid4()), lead_id=lead.id, created_at=(opens + timedelta(minutes=50)).isoformat()))
    db.commit()
    out, c = card(opens + timedelta(hours=1))
    assert c["call_state"] == "called" and c["called"]


def test_timed_call_window_survives_the_engine_moving_on(db, monkeypatch):
    """Once the engine has made the call task it points at #3; the card stays
    on #2 with the countdown, timed from the estimate."""
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    lead = _lead(db, "Window Open")
    db.add(FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id="seq-b", family="B", current_step=2,
                       next_due_at=(NOW + timedelta(hours=22)).isoformat(),
                       anchor_at=(NOW - timedelta(hours=2)).isoformat(), status="active", test_mode=False))
    db.commit()
    c = sb.followup_track(user={"sub": "t"})["columns"][1]["cards"][0]     # estimate noon, call 1 PM, text 3 PM
    assert c["call_state"] == "open" and c["open_seconds_left"] == 60 * 60 and c["text_at_label"] == "Wed Dec 9, 3:00 PM"


def test_card_shows_the_exact_follow_up_3_text_without_sending(db, monkeypatch):
    # Alan 2026-12-13: a small toggle under each follow-up 3 customer shows the text they'll get.
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    from services import followup_engine as fe
    sent = []
    monkeypatch.setattr(fe, "_family_send", lambda *a, **k: sent.append(a) or (True, "x", "t", ""))
    lead = _lead(db, "Pat Preview")
    _enroll(db, lead, 3, NOW + timedelta(hours=5))
    out = sb.followup_track_preview(lead.id, n=3, user={"sub": "t"})
    assert out["as_of"] == (NOW + timedelta(hours=5)).isoformat()
    [m] = out["messages"]
    # no finished job with a photo in this test db -> the safe text-only ask, no picture
    assert m["version"] == "text_only" and m["photos"] == [] and m["text"].startswith("Hey Pat!")
    assert sent == []


def test_text_and_email_steps_that_get_a_call_say_so(db, monkeypatch):
    """Alan 2026-12-28: #6, #9 and #11 are a text or email AND a call, and
    the track shows it. #2 and #12 are calls already; the rest are not calls."""
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    cols = {c["number"]: c for c in sb.followup_track(user={"sub": "t"})["columns"]}
    assert {n for n, c in cols.items() if c["call_too"]} == {6, 9, 11}
    assert {n for n, c in cols.items() if c["call_purpose"]} == {2, 6, 9, 11, 12}
    assert cols[2]["kind"] == cols[12]["kind"] == "call_task" and not cols[2]["call_too"]
    assert (cols[6]["day"], cols[9]["day"], cols[11]["day"]) == ("Day 3, 10 AM", "Day 10, 10 AM", "Day 21, 10 AM")
    assert cols[12]["day"].startswith("Day 30")
    assert "video" in cols[6]["call_purpose"] and "stain samples" in cols[9]["call_purpose"]
    assert "owner" in cols[11]["call_purpose"] and "estimate" in cols[2]["call_purpose"]
