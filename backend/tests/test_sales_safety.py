"""Send safety for the follow-up engine (2026-12-26): replies pause, emailed
opt-outs, no-send days, and the last look before a message leaves. Every GHL
call is stubbed; nothing here can reach a customer."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from database import FollowUpEvent, FollowUpRun, PayLink, SalesReplyHold, SystemConfig, TaskFollowUp
from services import eligibility, followup_engine as fe, no_send_days, sales_holds
from test_be2_engine import T0, _due, _lead, _live, _outcomes, _seed, _tick, clock, sends  # noqa: F401


@pytest.fixture(autouse=True)
def _no_ghl(monkeypatch):
    from services import ghl
    monkeypatch.setattr(ghl, "set_dnd", lambda *a, **k: True)
    monkeypatch.setattr(ghl, "cancel_scheduled_message", lambda *a, **k: True)


def _on(db, *keys):
    for k in keys:
        SystemConfig.set(db, k, "true")


def _run_at(db, step, **lead_kw):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db, sales_stage="estimate_sent", sales_owner="dashboard", **lead_kw)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = step
    db.commit()
    return lead, run


# ── replies pause ────────────────────────────────────────────────────────

def test_reply_pauses_then_resume_sends_once_and_never_bursts(db, clock, sends):
    _on(db, "reply_hold_on")
    lead, run = _run_at(db, 2)
    assert fe.on_inbound_message(db, lead, "how long does it last?", message_id="m9")["action"] == "held"
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == [] and _outcomes(db, run.id) == []
    # Ten days later a person says carry on: what went stale is skipped.
    clock.now = T0 + timedelta(days=10)
    sales_holds.resolve(db, lead, "resume", actor="olga")
    _tick(db, run)
    assert sends == []
    assert db.query(SalesReplyHold).one().status == "resolved"
    db.refresh(run)
    assert run.status == "active"


def test_reply_does_not_take_the_follow_up_calls_slot(db, clock, sends):
    _on(db, "reply_hold_on")
    lead, _ = _run_at(db, 2)
    fe.on_inbound_message(db, lead, "what brand do you use?", message_id="m1")
    fe.on_inbound_message(db, lead, "hello?", message_id="m2")
    assert db.query(TaskFollowUp).filter(TaskFollowUp.kind == "followup_touch").count() == 0
    assert db.query(SalesReplyHold).count() == 1


def test_reply_changes_nothing_while_the_switch_is_off(db, clock, sends):
    lead, run = _run_at(db, 2)
    fe.on_inbound_message(db, lead, "what brand do you use?", message_id="m1")
    assert db.query(SalesReplyHold).count() == 0
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1


def test_a_person_can_still_answer_while_held(db, clock, sends):
    _on(db, "reply_hold_on")
    lead, _ = _run_at(db, 2)
    fe.on_inbound_message(db, lead, "what brand?", message_id="m1")
    assert eligibility.can_send(db, lead, "sms", now=T0)[1] == "reply_hold"
    assert eligibility.can_send(db, lead, "sms", now=T0, automated=False)[0] is True


def test_temporary_delay_is_never_a_lost_customer(db, clock, sends):
    lead, _ = _run_at(db, 2)
    for bad in ("price", "timing", "spouse", ""):
        with pytest.raises(ValueError):
            sales_holds.resolve(db, lead, "declined", actor="olga", reason=bad)
    db.refresh(lead)
    assert lead.sales_stage == "estimate_sent"


# ── emailed unsubscribe ──────────────────────────────────────────────────

@pytest.mark.parametrize("words,stop", [
    ("UNSUBSCRIBE", True), ("Please unsubscribe me", True), ("take me off your list", True), ("please stop emailing me", True),
    ("don't contact me until January", False), ("can you stop by Tuesday?", False), ("take off the back side please", False),
    ("Sounds good.\n\nIf you'd rather not get these emails, reply UNSUBSCRIBE and we will stop.", False)])
def test_email_opt_out_words(words, stop):
    assert sales_holds.is_email_opt_out(words) is stop


def test_emailed_unsubscribe_stops_everything(db, clock, sends):
    _on(db, "email_opt_out_on")
    lead, run = _run_at(db, 2)
    now = datetime.now(timezone.utc).isoformat()
    assert sales_holds.on_email_replies(db, lead.id, [(now, "unsubscribe", "e1")]) == "opted_out"
    db.refresh(lead), db.refresh(run)
    assert lead.do_not_contact and run.status == "stopped"
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    assert eligibility.can_send(db, lead, "email", now=clock.now)[0] is False


def test_reading_old_email_history_changes_nothing(db):
    _on(db, "email_opt_out_on", "reply_hold_on")
    lead = _lead(db, sales_owner="dashboard")
    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    assert sales_holds.on_email_replies(db, lead.id, [(old, "unsubscribe", "e1")]) == ""
    db.refresh(lead)
    assert not lead.do_not_contact


# ── no-send days ─────────────────────────────────────────────────────────

def test_the_five_days():
    assert {d.isoformat() for d in no_send_days.annual(2027)} == {"2027-01-01", "2027-03-28", "2027-07-04", "2027-11-25",
                                                                  "2027-12-25"}
    assert date(2026, 11, 26) in no_send_days.annual(2026) and date(2026, 4, 5) in no_send_days.annual(2026)


def test_a_no_send_day_waits_and_does_not_burst(db, clock, sends):
    _on(db, "no_send_days_on")
    SystemConfig.set(db, no_send_days.EXTRA_KEY, "2026-12-03")
    lead, run = _run_at(db, 2)
    clock.now = datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc)
    assert eligibility.can_send(db, lead, "sms", now=clock.now) == (False, "holiday")
    due = _due(db, run, 2)
    if due.date() == date(2026, 12, 3):
        clock.now = due + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    assert datetime.fromisoformat(run.next_due_at) > clock.now
    for m in range(0, 60, 5):                         # next morning, tick after tick
        clock.now = datetime(2026, 12, 4, 16, m, tzinfo=timezone.utc)
        _tick(db, run)
    assert len(sends) <= 1


def test_holiday_is_houston_time(db):
    _on(db, "no_send_days_on")
    assert no_send_days.blocked(db, datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc))       # 11:30 PM Christmas
    assert not no_send_days.blocked(db, datetime(2026, 12, 26, 6, 30, tzinfo=timezone.utc))
    assert not no_send_days.blocked(db, datetime(2026, 12, 25, 5, 30, tzinfo=timezone.utc))   # still the 24th


# ── the last look ────────────────────────────────────────────────────────

@pytest.mark.parametrize("what,left", [("paid", "stopped"), ("stop", "stopped"), ("paused", "paused")])
def test_something_changes_between_claim_and_send(db, clock, sends, monkeypatch, what, left):
    lead, run = _run_at(db, 2)
    real = fe._claim_step

    def claim_then_change(d, r, *a, **k):
        ev = real(d, r, *a, **k)
        if what == "paid":
            d.add(PayLink(token=str(uuid.uuid4()), lead_id=lead.id, kind="deposit", amount_cents=25000, status="paid",
                          paid_at=clock.now.isoformat()))
        elif what == "stop":
            lead.do_not_contact = True
        else:
            r.status = "paused"
        d.commit()
        return ev

    monkeypatch.setattr(fe, "_claim_step", claim_then_change)
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    assert run.status == left
    assert db.query(FollowUpEvent).filter(FollowUpEvent.outcome.in_(("sent", "sending"))).count() == 0
    if what == "paused":                              # unpaused, it still goes, once
        monkeypatch.setattr(fe, "_claim_step", real)
        run.status = "active"
        db.commit()
        _tick(db, run)
        _tick(db, run)
        assert len(sends) == 1


def test_number_two_backup_waits_for_the_reply_then_goes(db, clock, sends):
    """The #2 call's backup text: held while a reply waits, sent once after."""
    from test_be2_engine import _run_to_call, _seed_blueprint, _staff
    _on(db, "reply_hold_on")
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _staff(db)
    lead = _lead(db, sales_owner="dashboard", sales_stage="estimate_sent")
    _, opens = _run_to_call(db, clock, lead)
    n = len(sends)
    sales_holds.open_hold(db, lead, channel="sms", message_ref="m1")
    clock.now = opens + timedelta(hours=2, minutes=5)
    assert fe._tick_call_backups(db) == 0 and len(sends) == n
    sales_holds.resolve(db, lead, "resume", actor="olga")
    clock.now = opens + timedelta(hours=2, minutes=10)
    assert fe._tick_call_backups(db) == 1 and len(sends) == n + 1
    assert fe._tick_call_backups(db) == 0 and len(sends) == n + 1
