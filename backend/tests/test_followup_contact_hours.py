"""A/B follow-ups keep to the approved contact hours (audit F1/F10, 2026-12-19).

Held and catch-up touches used to go at the legal window's opening (8 AM
Saturday, 9 AM Sunday), all on the same minute. They now wait for the approved
hours (weekdays 8-7:30, Saturday 10-6, Sunday 11-5, Houston) and spread over
the first hour. Every GHL call is mocked.
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from database import Lead  # noqa: E402
from services import contact_hours  # noqa: E402
from services import followup_engine as fe  # noqa: E402
from test_be2_engine import (_due, _events, _lead, _live, _outcomes, _seed, _tick,  # noqa: E402,F401
                             clock, sends, tasks)


def utc(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=timezone.utc)


# Houston is UTC-6 in December.
THU_10AM = utc(2026, 12, 17, 16)        # anchor: Thursday 10 AM
FRI_10AM = utc(2026, 12, 18, 16)
FRI_729PM = utc(2026, 12, 19, 1, 29)
FRI_730PM = utc(2026, 12, 19, 1, 30)
SAT_8AM = utc(2026, 12, 19, 14)
SAT_10AM = utc(2026, 12, 19, 16)
SAT_11AM = utc(2026, 12, 19, 17)
SUN_905AM = utc(2026, 12, 20, 15, 5)
SUN_11AM = utc(2026, 12, 20, 17)
SUN_NOON = utc(2026, 12, 20, 18)
SUN_5PM = utc(2026, 12, 20, 23)
MON_8AM = utc(2026, 12, 21, 14)
MON_9AM = utc(2026, 12, 21, 15)


def _held_run(db, held_to, *, lead=None, family="B", position=2):
    """A live run whose step `position` the old code held to `held_to`."""
    lead = lead or _lead(db)
    run = fe.enroll(db, lead, family, classification=2, anchor_at=THU_10AM.isoformat(), mode="live")
    run.current_step = position
    run.next_due_at = held_to.isoformat()
    run.paused_reason = f"rescheduled:{position}:{held_to.isoformat()}"
    db.commit()
    return run


def _reschedules(db, run):
    return [json.loads(e.payload) for e in _events(db, run.id) if e.event_type == "rescheduled"]


# ── the helper ────────────────────────────────────────────────────────────

def test_approved_slot_weekday_weekend_boundaries():
    run = type("R", (), {"id": "run-1"})()
    spread = fe._opening_spread(run)
    assert timedelta(0) <= spread < timedelta(minutes=fe.OPENING_SPREAD_MIN)
    # open: the moment itself, no spread
    assert fe._approved_slot(run, FRI_729PM) == FRI_729PM
    assert fe._approved_slot(run, SAT_10AM + timedelta(minutes=90)) == SAT_10AM + timedelta(minutes=90)
    # Friday 7:30 PM is closing: Saturday 10 AM + spread (not 8 AM)
    assert fe._approved_slot(run, FRI_730PM) == SAT_10AM + spread
    assert fe._approved_slot(run, SAT_8AM) == SAT_10AM + spread
    # Saturday 6 PM closes: Sunday 11 AM + spread (not 9 AM)
    assert fe._approved_slot(run, utc(2026, 12, 20, 0)) == SUN_11AM + spread
    assert fe._approved_slot(run, SUN_905AM) == SUN_11AM + spread
    # Sunday 5 PM closes: Monday 8 AM + spread
    assert fe._approved_slot(run, SUN_5PM) == MON_8AM + spread
    # every slot it gives is inside the approved hours
    for h in range(0, 24 * 7):
        assert contact_hours.is_open(fe._approved_slot(run, FRI_10AM + timedelta(hours=h)))


def test_spread_is_fixed_per_run_and_differs_across_runs():
    runs = [type("R", (), {"id": f"run-{i}"})() for i in range(20)]
    a = [fe._opening_spread(r) for r in runs]
    assert a == [fe._opening_spread(r) for r in runs]
    assert len(set(a)) >= 10


# ── the 8 AM Saturday case from the audit ────────────────────────────────

def test_saturday_8am_catch_up_waits_for_10am_then_sends_once(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    run = _held_run(db, SAT_8AM)
    clock.now = SAT_8AM
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    slot = datetime.fromisoformat(run.next_due_at)
    assert SAT_10AM <= slot < SAT_11AM
    assert run.current_step == 2 and run.paused_reason == f"rescheduled:2:{run.next_due_at}"
    assert _reschedules(db, run)[-1]["reason"] == "outside_contact_hours"
    # 9:59 still closed: nothing
    clock.now = SAT_10AM - timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    # at its slot it goes, once, and is not counted as missed
    clock.now = slot
    _tick(db, run)
    assert len(sends) == 1
    _tick(db, run)
    assert len(sends) == 1
    assert (2, "skipped_missed") not in _outcomes(db, run.id)


def test_twenty_held_at_8am_spread_over_the_first_hour(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    runs = [_held_run(db, SAT_8AM) for _ in range(20)]
    clock.now = SAT_8AM
    for r in runs:
        _tick(db, r)
    assert sends == []
    slots = []
    for r in runs:
        db.refresh(r)
        slots.append(datetime.fromisoformat(r.next_due_at))
    assert all(SAT_10AM <= s < SAT_11AM for s in slots)
    assert len(set(slots)) >= 10                      # not all on one minute
    # at 10:00 only the ones whose slot has come go
    clock.now = SAT_10AM
    for r in runs:
        db.refresh(r)
        if datetime.fromisoformat(r.next_due_at) <= clock.now:
            _tick(db, r)
    assert len(sends) == sum(1 for s in slots if s <= SAT_10AM) < 20


def test_sunday_905am_waits_for_11am(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    run = _held_run(db, SUN_905AM)
    clock.now = SUN_905AM
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    slot = datetime.fromisoformat(run.next_due_at)
    assert SUN_11AM <= slot < SUN_NOON


def test_weekday_boundaries_729_sends_730_waits_for_8am(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    a = _held_run(db, FRI_729PM)
    clock.now = FRI_729PM
    _tick(db, a)
    assert len(sends) == 1
    b = _held_run(db, FRI_730PM)
    clock.now = FRI_730PM
    _tick(db, b)
    assert len(sends) == 1
    db.refresh(b)
    assert SAT_10AM <= datetime.fromisoformat(b.next_due_at) < SAT_11AM   # Friday night -> Saturday 10
    c = _held_run(db, utc(2026, 12, 22, 1, 45))                           # Monday 7:45 PM
    clock.now = utc(2026, 12, 22, 1, 45)
    _tick(db, c)
    db.refresh(c)
    assert utc(2026, 12, 22, 14) <= datetime.fromisoformat(c.next_due_at) < utc(2026, 12, 22, 15)


def test_daily_cap_on_friday_moves_to_saturday_10_not_8(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    a = fe.enroll(db, lead, "A", classification=1, anchor_at=THU_10AM.isoformat(), mode="live")
    b = fe.enroll(db, lead, "B", classification=2, anchor_at=THU_10AM.isoformat(), mode="live")
    for r in (a, b):
        r.current_step = 2
    db.commit()
    clock.now = _due(db, a, 2) + timedelta(minutes=1)
    _tick(db, a)
    _tick(db, b)
    assert len(sends) == 1
    db.refresh(b)
    assert SAT_10AM <= datetime.fromisoformat(b.next_due_at) < SAT_11AM
    assert _reschedules(db, b)[-1]["reason"] == "daily_cap"


def test_legal_quiet_hours_at_night_go_to_the_next_approved_opening(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    run = _held_run(db, utc(2026, 12, 22, 3))                              # Monday 9 PM
    clock.now = utc(2026, 12, 22, 3)
    _tick(db, run)
    db.refresh(run)
    assert _reschedules(db, run)[-1]["reason"] == "quiet_hours"
    assert utc(2026, 12, 22, 14) <= datetime.fromisoformat(run.next_due_at) < utc(2026, 12, 22, 15)


def test_eligibility_still_wins_outside_hours(db, clock, sends):
    """Do-not-contact stops the run; the hours gate never keeps it alive or sends."""
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = _held_run(db, SAT_8AM, lead=lead)
    lead.do_not_contact = True
    db.commit()
    clock.now = SAT_8AM
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    assert run.status == "stopped"


def test_deferred_run_resumes_inside_approved_hours(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=THU_10AM.isoformat(), mode="live")
    fe.defer(db, lead, SAT_8AM.isoformat(), "customer said Saturday")
    clock.now = SAT_8AM + timedelta(minutes=1)
    for _ in range(4):
        _tick(db, run)
    assert sends == []                                                     # nothing at 8 AM Saturday
    db.refresh(run)
    if run.status == "active" and run.next_due_at:
        assert contact_hours.is_open(datetime.fromisoformat(run.next_due_at))


def test_call_tasks_keep_their_own_timing(db, clock, sends, tasks):
    """The hours gate is for customer touches; a call task (staff) is unchanged."""
    _live(db)
    _seed(db, approve_all=True)
    run = _held_run(db, SAT_8AM, position=4)                               # day 3 call task
    clock.now = SAT_8AM
    _tick(db, run)
    assert not any(p.get("reason") == "outside_contact_hours" for p in _reschedules(db, run))
