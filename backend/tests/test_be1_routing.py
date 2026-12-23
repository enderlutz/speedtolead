"""Closer routing & sales tasks (sprint 2026-12-01, WS-BE1).

What these pin:
  * closer_routing_on OFF = the shift routing, untouched
  * ON: both Available -> fewer open tasks wins (tie: longest since last one);
    one Available -> that one; none -> offered to both, both alerted
  * nobody has ever set availability -> the shift schedule still decides
  * the claim is atomic: exactly one closer wins
  * 3 minutes unclaimed/uncalled -> the OTHER closer, once; never the
    follow-up specialist; a claimed or called lead is left alone
  * a first call closes the new_lead task
  * Amy gets closer alerts when the switch is on, not when it's off
  * a promised call-back goes to the closer who promised it
"""
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from database import Lead, Message, OnCallShift, SystemConfig, TaskFollowUp, User  # noqa: E402
from services import on_call as oc  # noqa: E402
from services import sales_tasks as st  # noqa: E402

TEN_AM = datetime(2026, 10, 20, 15, 0, tzinfo=timezone.utc)   # Tuesday 10:00 AM Houston


@pytest.fixture
def sent(monkeypatch):
    out = {"person": [], "alan": [], "assigned": []}

    def person(db, u, text, force=False):
        out["person"].append((u.username, text))
        return True
    monkeypatch.setattr(oc, "message_person", person)
    monkeypatch.setattr(oc, "_alan", lambda text: out["alan"].append(text))
    from services import ghl
    monkeypatch.setattr(ghl, "assign_contact",
                        lambda cid, uid, location_id=None: out["assigned"].append((cid, uid)) or True)
    return out


def _on(db, on=True):
    SystemConfig.set(db, "closer_routing_on", "true" if on else "false")
    db.commit()


def _user(db, name, role="va", closer=False, fu=False, availability="off", set_at=""):
    u = User(id=str(uuid.uuid4()), username=name, display_name=name.title(), password_hash="x", role=role,
             phone="+15550100001", ghl_user_id=f"ghl-{name}", created_at="2026-10-01T00:00:00Z",
             closer=closer, followup_specialist=fu, availability=availability, availability_at=set_at)
    db.add(u)
    db.commit()
    return u


def _team(db, alan="available", amy="available", set_at="2026-10-20T14:00:00+00:00"):
    _user(db, "alanbonner", role="admin", closer=True, availability=alan, set_at=set_at)
    _user(db, "olga", closer=True, availability=amy, set_at=set_at)
    _user(db, "Geoconda", fu=True, availability="available", set_at=set_at)


def _lead(db, name="Customer"):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, contact_phone="+17135550000", ghl_contact_id="c-" + name,
                pipeline_version="v2", status="new", created_at="2026-10-20T14:00:00Z")
    db.add(lead)
    db.commit()
    return lead


def _get(db, lead):
    db.expire_all()
    return db.query(Lead).filter_by(id=lead.id).first()


def _task(db, lead, kind="new_lead"):
    db.expire_all()
    return db.query(TaskFollowUp).filter_by(lead_id=lead.id, kind=kind, status="pending").first()


# ── Flag off: today's behaviour ───────────────────────────────────────────

def test_flag_off_keeps_shift_routing(db, sent):
    _team(db)
    _shift(db, "olga")
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"
    assert _task(db, lead) is None                      # no sales task without the switch
    assert sent["person"][0] == ("olga", sent["person"][0][1])
    assert "Call within 5 minutes" in sent["person"][0][1]


def test_flag_off_nobody_on_shift_nobody_gets_it(db, sent):
    _team(db)                                           # Available closers, but the switch is off
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == ""
    assert _get(db, lead).oncall_to == ""
    assert _task(db, lead) is None


def _shift(db, name, day="2026-10-20", start=8 * 60, end=20 * 60):
    db.add(OnCallShift(id=str(uuid.uuid4()), username=name, date=day, start_min=start, end_min=end))
    db.commit()


# ── Assignment ────────────────────────────────────────────────────────────

def test_both_available_fewer_open_tasks_wins(db, sent):
    _team(db)
    _on(db)
    busy = _lead(db, "Busy")
    st.create_task(db, busy.id, "new_lead", assigned_to="alanbonner")
    db.commit()
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"
    t = _task(db, lead)
    assert t.assigned_to == "olga"
    assert ("ghl-olga" in [u for _, u in sent["assigned"]])
    assert any(n == "olga" and "NEW LEAD for you" in m for n, m in sent["person"])
    assert any("It's Amy's" in m for m in sent["alan"])          # Alan hears whose it is


def test_tie_goes_to_whoever_got_one_longest_ago(db, sent):
    _team(db)
    _on(db)
    old, new = _lead(db, "Old"), _lead(db, "New")
    for lead, who, at in ((old, "olga", "2026-10-19T10:00:00+00:00"), (new, "alanbonner", "2026-10-20T10:00:00+00:00")):
        t = st.create_task(db, lead.id, "new_lead", assigned_to=who)
        t.created_at = at
        st.finish_task(db, t, "called")
    db.commit()
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"


def test_one_available_gets_it(db, sent):
    _team(db, alan="off", amy="available")
    _on(db)
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"
    _team_off = db.query(User).filter_by(username="alanbonner").first()
    _team_off.availability = "on_call"
    db.commit()
    assert [u.username for u in st.available_closers(db)] == ["olga"]


def test_none_available_offered_to_both(db, sent):
    _team(db, alan="off", amy="on_call")
    _on(db)
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == ""
    got = _get(db, lead)
    assert got.oncall_to == "" and got.oncall_at.startswith("2026-10-20T15:00")
    assert _task(db, lead).assigned_to == ""
    assert any("First to tap Claim" in m for m in sent["alan"])
    assert any(n == "olga" and "First to tap Claim" in m for n, m in sent["person"])
    assert not any(n == "Geoconda" for n, _ in sent["person"])


def test_no_availability_ever_set_falls_back_to_shifts(db, sent):
    _team(db, alan="off", amy="off", set_at="")
    _shift(db, "olga")
    _on(db)
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"
    assert _task(db, lead).assigned_to == "olga"


def test_follow_up_specialist_is_never_a_closer(db, sent):
    _team(db, alan="off", amy="off")
    g = db.query(User).filter_by(username="Geoconda").first()
    g.closer = True                                      # both boxes ticked by mistake
    db.commit()
    assert st.available_closers(db) == []
    assert st.followup_specialist(db) == "Geoconda"


def test_morning_handoff_splits_between_available_closers(db, sent):
    _team(db)
    _on(db)
    a, b = _lead(db, "A"), _lead(db, "B")
    for l in (a, b):
        l.oncall_to = oc.MORNING
    db.commit()
    out = oc.tick(TEN_AM)
    assert out["morning"] == 2
    owners = {_get(db, a).oncall_to, _get(db, b).oncall_to}
    assert owners == {"alanbonner", "olga"}


def test_morning_waits_when_nobody_available(db, sent):
    _team(db, alan="off", amy="off")
    _on(db)
    a = _lead(db, "A")
    a.oncall_to = oc.MORNING
    db.commit()
    assert oc.tick(TEN_AM)["morning"] == 0
    assert _get(db, a).oncall_to == oc.MORNING


# ── Claim ─────────────────────────────────────────────────────────────────

def test_claim_only_first_wins(db):
    _team(db)
    lead = _lead(db)
    st.create_task(db, lead.id, "new_lead")
    db.commit()
    assert st.claim(db, lead.id, "olga") is True
    assert st.claim(db, lead.id, "alanbonner") is False
    got = _get(db, lead)
    assert got.claimed_by == "olga" and got.oncall_to == "olga"
    assert _task(db, lead).assigned_to == "olga"


def test_concurrent_claim_exactly_one(db):
    import database
    _team(db)
    lead = _lead(db)
    # Read the id here, on the test's own thread. The test's session expired
    # the lead when it committed, so touching lead.id inside a worker thread
    # reloads it through this shared session from two threads at once, which
    # SQLAlchemy refuses ("concurrent operations are not permitted"); one
    # thread then died with no result. Each thread uses only its own session.
    lead_id = lead.id
    barrier = threading.Barrier(2)
    results: dict[str, bool] = {}

    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker
    make = sessionmaker(bind=database._engine)          # one real session per thread

    def go(name):
        s = make()
        try:
            barrier.wait()
            for _ in range(20):                          # SQLite may say "locked": retry like a tap would
                try:
                    results[name] = st.claim(s, lead_id, name)
                    break
                except OperationalError:
                    s.rollback()
                    threading.Event().wait(0.05)
        finally:
            s.close()

    threads = [threading.Thread(target=go, args=(n,)) for n in ("olga", "alanbonner")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results.values()) == [False, True]
    winner = next(n for n, ok in results.items() if ok)
    assert _get(db, lead).claimed_by == winner


# ── 3-minute re-offer ─────────────────────────────────────────────────────

def test_three_minutes_goes_to_the_other_closer_once(db, sent):
    _team(db)
    _on(db)
    busy = _lead(db, "Busy")
    st.create_task(db, busy.id, "new_lead", assigned_to="alanbonner")
    db.commit()
    lead = _lead(db)
    assert oc.start_clock(lead.id, TEN_AM) == "olga"
    sent["person"].clear(); sent["alan"].clear()
    assert oc.tick(TEN_AM + timedelta(minutes=2))["reoffered"] == 0
    out = oc.tick(TEN_AM + timedelta(minutes=4))
    assert out["reoffered"] == 1
    got = _get(db, lead)
    assert got.oncall_to == "alanbonner"
    assert _task(db, lead).assigned_to == "alanbonner"
    assert any("NEW LEAD for you" in m for m in sent["alan"])           # the other closer
    assert any(n == "olga" and "went to" in m for n, m in sent["person"])  # both hear
    assert not any(n == "Geoconda" for n, _ in sent["person"])
    assert oc.tick(TEN_AM + timedelta(minutes=4, seconds=30))["reoffered"] == 0   # once


def test_claimed_or_called_lead_is_not_reoffered(db, sent):
    _team(db)
    _on(db)
    claimed, called = _lead(db, "Claimed"), _lead(db, "Called")
    oc.start_clock(claimed.id, TEN_AM)
    oc.start_clock(called.id, TEN_AM)
    st.claim(db, claimed.id, "olga")
    db.add(Message(id=str(uuid.uuid4()), lead_id=called.id, direction="outbound", message_type="TYPE_CALL",
                   body="", created_at="2026-10-20T15:01:00+00:00"))
    db.commit()
    out = oc.tick(TEN_AM + timedelta(minutes=4))
    assert out["reoffered"] == 0
    assert _get(db, called).first_call_at
    db.expire_all()
    t = db.query(TaskFollowUp).filter_by(lead_id=called.id, kind="new_lead").first()
    assert t.status == "done" and t.outcome == "called"


def test_offered_to_both_gets_one_more_nudge(db, sent):
    _team(db, alan="off", amy="off")
    _on(db)
    lead = _lead(db)
    oc.start_clock(lead.id, TEN_AM)
    sent["person"].clear(); sent["alan"].clear()
    assert oc.tick(TEN_AM + timedelta(minutes=4))["reoffered"] == 1
    assert any("3 MINUTES" in m for m in sent["alan"])
    assert any(n == "olga" and "3 MINUTES" in m for n, m in sent["person"])


# ── Equal alerts ─────────────────────────────────────────────────────────

def test_amy_gets_closer_alerts_only_with_the_switch(db, monkeypatch):
    from services import ghl
    got = []
    monkeypatch.setattr(ghl, "send_whatsapp", lambda cid, text, location_id=None: got.append((cid, text)) or True)
    monkeypatch.setattr(ghl, "send_sms", lambda cid, text, **k: got.append((cid, text)) or True)
    monkeypatch.setattr(oc, "_check_whatsapp", lambda *a, **k: "ok")
    _team(db)
    amy = db.query(User).filter_by(username="olga").first()
    amy.ghl_contact_id = "c-amy"
    db.commit()
    assert oc.message_person(db, amy, "5 minutes alarm") is True
    assert got == []                                     # muted: new-lead only
    assert "olga" not in [u.username for u in oc.alarm_people(db)]
    _on(db)
    assert oc.message_person(db, amy, "5 minutes alarm") is True
    assert got == [("c-amy", "5 minutes alarm")]
    assert "olga" in [u.username for u in oc.alarm_people(db)]
    assert "Geoconda" not in [u.username for u in oc.alarm_people(db)]


def test_alert_closers_reaches_both(db, sent):
    _team(db)
    assert oc.alert_closers(db, "Paid $250") == 2
    assert sent["alan"] == ["Paid $250"]
    assert sent["person"] == [("olga", "Paid $250")]


# ── Promised call-backs ──────────────────────────────────────────────────

def _due_callback(db, owner):
    lead = _lead(db, "Callback")
    lead.callback_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    lead.callback_note = "asked for a call at 5 PM"
    lead.callback_owner = owner
    db.commit()
    return lead


def test_promised_callback_goes_to_the_promiser(db, sent):
    from services import fast_sync
    _team(db)
    _on(db)
    _due_callback(db, "olga")
    assert fast_sync.alert_due_callbacks(db) == 1
    assert [n for n, _ in sent["person"]] == ["olga"]
    assert sent["alan"] == []


def test_promise_by_non_closer_still_goes_to_alan(db, sent):
    from services import fast_sync
    _team(db)
    _on(db)
    _due_callback(db, "Geoconda")
    fast_sync.alert_due_callbacks(db)
    assert sent["person"] == [] and len(sent["alan"]) == 1


def test_promised_callback_flag_off_goes_to_alan(db, sent):
    from services import fast_sync
    _team(db)
    _due_callback(db, "olga")
    fast_sync.alert_due_callbacks(db)
    assert sent["person"] == [] and len(sent["alan"]) == 1


def test_stella_reminder_goes_to_the_closer_who_promised(db, monkeypatch):
    from config import get_settings
    from database import CallRecording
    from services import callback_reminder as cr, ghl, stella
    _team(db)
    _on(db)
    amy = db.query(User).filter_by(username="olga").first()
    amy.ghl_contact_id = "c-amy"
    db.commit()
    lead = _lead(db, "Promise")
    rec = CallRecording(id=str(uuid.uuid4()), lead_id=lead.id, call_direction="outbound", is_voicemail=False,
                        duration_seconds=300, recorded_by="ghl-olga",
                        created_at=(datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat())
    db.add(rec)
    db.commit()
    texts = []
    monkeypatch.setattr(get_settings(), "owner_ghl_contact_id", "c-owner", raising=False)
    monkeypatch.setattr(ghl, "send_sms", lambda cid, msg, **k: texts.append((cid, msg, k.get("scheduled_at"))) or True)
    monkeypatch.setattr(stella, "on", lambda db: True)
    when = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%dT12:00")
    monkeypatch.setattr(cr, "_ask", lambda db, f, p=None: {"owed": True, "reminder": "📞 CALL NOW ❗❗❗ Promise",
                                                          "when": when, "why": "asked for Thursday"})
    out = cr._run_for_recording(db, rec, "Okay, talk to you Thursday. Thank you, bye.")
    assert out.get("promiser") == "olga" and out.get("scheduled")
    assert texts and all(cid == "c-amy" for cid, _, _ in texts)        # nothing to Alan
    assert any(at for _, _, at in texts)                                # the reminder is scheduled
    t = _task(db, lead, "promised_callback")
    assert t is not None and t.assigned_to == "olga"
