"""The follow-ups switch on the Estimate sent card (Alan, 2026-12-19): after
Send, follow-ups can be turned off and back on. The lead stays in Estimate
Presented; only Sequence B pauses, and it picks back up where it was."""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from database import FollowUpEvent, FollowUpRun, Lead, SalesAuditLog  # noqa: E402
from services import sales_stage as ss  # noqa: E402

ACTOR = "staff:alanbonner"


def _lead(db, **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Test Person", contact_phone="+17135550123",
                  ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc", status="new",
                  sales_owner="dashboard", sales_stage="estimate_sent",
                  created_at="2026-12-19T20:00:00+00:00")
    fields.update(kw)
    lead = Lead(**fields)
    db.add(lead)
    db.commit()
    return lead


def _run(db, lead, status="active", reason="", deferred_until=""):
    run = FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id="seq-b", family="B",
                      status=status, paused_reason=reason, current_step=0,
                      next_due_at="2026-12-20T17:00:00+00:00", started_at="2026-12-20T02:31:30+00:00",
                      deferred_until=deferred_until)
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def no_enroll(monkeypatch):
    calls = []
    monkeypatch.setattr(ss, "enroll_b_now", lambda db, lead, now=None: calls.append(lead.id))
    monkeypatch.setattr(ss, "_is_paid", lambda db, lead: False)
    return calls


def test_off_pauses_b_and_keeps_the_stage(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead)
    assert ss.followups_state(db, lead)["on"] is True
    out = ss.set_followups(db, lead, False, actor=ACTOR)
    db.refresh(run)
    db.refresh(lead)
    assert run.status == "paused" and run.paused_reason == ss.SWITCH_REASON
    assert lead.sales_stage == "estimate_sent"
    assert out["on"] is False and out["state"] == "off"
    assert ss.followups_off(db, lead)
    assert db.query(FollowUpEvent).filter_by(run_id=run.id, event_type="paused").count() == 1


def test_on_picks_the_same_run_back_up(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead)
    ss.set_followups(db, lead, False, actor=ACTOR)
    out = ss.set_followups(db, lead, True, actor=ACTOR)
    db.refresh(run)
    assert run.status == "active" and run.paused_reason == "" and run.next_due_at
    assert out["on"] is True and out["state"] == "running"
    assert not ss.followups_off(db, lead)
    assert no_enroll == []          # no second B run
    events = [a.to_value for a in db.query(SalesAuditLog).filter_by(lead_id=lead.id, event=ss.FOLLOWUPS_EVENT)]
    assert sorted(events) == ["off", "on"]


def test_on_keeps_a_wait_until_date(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead, status="deferred", deferred_until="2099-01-05T15:00:00+00:00")
    ss.set_followups(db, lead, False, actor=ACTOR)
    ss.set_followups(db, lead, True, actor=ACTOR)
    db.refresh(run)
    assert run.status == "deferred"


def test_sent_with_follow_ups_off_can_be_turned_on(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead, status="stopped", reason=ss.SWITCH_REASON)
    ss.audit(db, lead.id, actor="x", event=ss.FOLLOWUPS_EVENT, from_value="on", to_value="off")
    db.commit()
    assert ss.followups_state(db, lead)["state"] == "off"
    ss.set_followups(db, lead, True, actor=ACTOR)
    db.refresh(run)
    assert run.status == "active"


def test_no_run_yet_on_enrolls_now(db, no_enroll):
    lead = _lead(db)
    ss.audit(db, lead.id, actor="x", event=ss.FOLLOWUPS_EVENT, from_value="on", to_value="off")
    db.commit()
    ss.set_followups(db, lead, True, actor=ACTOR)
    assert no_enroll == [lead.id]


def test_a_run_held_for_a_reply_is_never_restarted(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead, status="paused", reason="customer_replied")
    state = ss.followups_state(db, lead)
    assert state["state"] == "held" and state["can_switch"] is False
    ss.set_followups(db, lead, True, actor=ACTOR)
    db.refresh(run)
    assert run.status == "paused" and run.paused_reason == "customer_replied"


def test_on_refused_after_do_not_contact_or_a_sale(db, no_enroll):
    lead = _lead(db, do_not_contact=True)
    with pytest.raises(ValueError):
        ss.set_followups(db, lead, True, actor=ACTOR)
    lead2 = _lead(db, sales_stage="won")
    with pytest.raises(ValueError):
        ss.set_followups(db, lead2, True, actor=ACTOR)


def test_off_still_allowed_after_a_sale(db, no_enroll):
    lead = _lead(db, sales_stage="won")
    run = _run(db, lead)
    ss.set_followups(db, lead, False, actor=ACTOR)
    db.refresh(run)
    assert run.status == "paused"


def test_a_hand_pause_from_the_panel_counts_as_off(db, no_enroll):
    lead = _lead(db)
    run = _run(db, lead, status="paused", reason="manual")
    assert ss.followups_state(db, lead)["state"] == "off"
    ss.set_followups(db, lead, True, actor=ACTOR)
    db.refresh(run)
    assert run.status == "active"
