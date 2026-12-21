"""BE2 (sales sprint 2026-12-01): Sequence A/B engine, eligibility, opt-out.

Every GHL call is mocked; sales_tasks (BE1) is stubbed.
"""
import json
import sys
import types
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database  # noqa: E402
from database import (Contact, FollowUpEvent, FollowUpRun, FollowUpSequence, FollowUpStep,  # noqa: E402
                      Lead, PayLink, SystemConfig)
from services import eligibility  # noqa: E402
from services import followup_engine as fe  # noqa: E402
from services.sequence_seed import CADENCE, SEQ_B_NAME, TEXTS_A, check_text, seed_sterling_sequences  # noqa: E402
from _legacy_b_fixture import TEXTS_B  # noqa: E402  (engine mechanics on a plain-text B)

# Tuesday 2026-12-01 10:00 Central = 16:00 UTC
T0 = datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now):
        self.now = now


@pytest.fixture
def clock(monkeypatch):
    c = Clock(T0)
    monkeypatch.setattr(fe, "_now_dt", lambda: c.now)
    monkeypatch.setattr(fe, "_now", lambda: c.now.isoformat())
    return c


@pytest.fixture
def sends(monkeypatch):
    """Mock every GHL send the engine can reach; record calls."""
    from services import ghl
    calls = []

    def sms(contact_id, message, location_id=None, **kw):
        calls.append(("sms", contact_id, message, kw.get("idempotency_key")))
        return True

    def email(contact_id, subject, html_body, location_id=None, **kw):
        calls.append(("email", contact_id, subject, html_body, kw.get("idempotency_key")))
        return True

    def provider(**kw):
        calls.append(("provider", kw))
        return (True, "m1", "")

    monkeypatch.setattr(ghl, "send_sms", sms)
    monkeypatch.setattr(ghl, "send_email", email)
    monkeypatch.setattr(ghl, "send_via_provider", provider)
    monkeypatch.setattr(fe, "send_sms", sms)
    return calls


@pytest.fixture
def tasks(monkeypatch):
    """Stub BE1's services.sales_tasks."""
    import services
    rec = {"create": [], "closer": []}
    mod = types.ModuleType("services.sales_tasks")

    def create_task(db, lead_id, kind, *, assigned_to="", due_at="", run_id="", step_index=None, note=""):
        rec["create"].append(dict(lead_id=lead_id, kind=kind, assigned_to=assigned_to, due_at=due_at,
                                  run_id=run_id, step_index=step_index, note=note))
        return types.SimpleNamespace(id=f"t{len(rec['create'])}")

    def route_to_closer(db, lead, *, reason, prefer=""):
        rec["closer"].append(dict(lead_id=lead.id, reason=reason))
        return types.SimpleNamespace(id="c1")

    mod.create_task = create_task
    mod.route_to_closer = route_to_closer
    mod.followup_specialist = lambda db: "Geoconda"
    monkeypatch.setitem(sys.modules, "services.sales_tasks", mod)
    monkeypatch.setattr(services, "sales_tasks", mod, raising=False)
    return rec


def _live(db):
    db.add(SystemConfig(key="followup_shadow", value="false", updated_at=""))
    db.commit()


def _lead(db, **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Test Person", contact_phone="+17135550001",
                ghl_contact_id=str(uuid.uuid4()), ghl_location_id="loc", pipeline_version="v2",
                status="new", created_at=T0.isoformat(), **kw)
    db.add(lead)
    db.commit()
    return lead


def _seed(db, approve=(), approve_all=False):
    out = seed_sterling_sequences(db, b_texts=TEXTS_B)
    for fam in ("A", "B"):
        for st in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out[fam]["id"]).all():
            if approve_all or st.position in approve:
                st.enabled = True
                st.approved_at = T0.isoformat()
    db.commit()
    return out


def _events(db, run_id):
    db.expire_all()
    return (db.query(FollowUpEvent).filter(FollowUpEvent.run_id == run_id)
            .order_by(FollowUpEvent.created_at, FollowUpEvent.id).all())


def _outcomes(db, run_id):
    return [(json.loads(e.payload).get("step_position"), e.outcome) for e in _events(db, run_id)
            if e.idempotency_key]


def _due(db, run, position):
    seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == run.sequence_id).first()
    st = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == seq.id, FollowUpStep.position == position).first()
    return fe._family_due(run, st, seq)


def _tick(db, run):
    fe._SENT_THIS_TICK.clear()
    fe._advance_run(db, run)
    db.commit()


# ── seed ──────────────────────────────────────────────────────────────────

def test_seed_is_idempotent_and_all_drafts(db):
    from services import sequence_b_blueprint as bp
    a = seed_sterling_sequences(db)
    b = seed_sterling_sequences(db)
    assert a["A"]["created"] and a["B"]["created"]
    assert not b["A"]["created"] and b["B"]["id"] == a["B"]["id"]
    steps = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == a["B"]["id"]).order_by(FollowUpStep.position).all()
    # Sequence B is the blueprint: 27 steps pointing back to it, no copied words.
    assert len(steps) == 27
    assert [fe._blueprint_ref(s)["slot"] for s in steps] == list(range(1, 28))
    assert all(fe._blueprint_current(fe._blueprint_ref(s)) for s in steps)
    assert [s.kind for s in steps] == [sl.kind for sl in bp.SLOTS]
    assert all(s.enabled is False and s.approved_at == "" for s in steps)
    seq = db.query(FollowUpSequence).filter(FollowUpSequence.name == SEQ_B_NAME).one()
    assert seq.family == "B" and seq.trigger_event == "" and seq.active
    assert bp.BLUEPRINT_VERSION in seq.description


def test_draft_texts_follow_the_rules():
    for texts in (TEXTS_A, TEXTS_B):
        for (_, kind), t in zip(CADENCE, texts):
            assert check_text(kind, t) == [], t
            assert "—" not in t and "20%" not in t
            if kind == "sms":
                assert len(t.replace("{{current_offer}}", fe.CURRENT_OFFER_TEXT)) < 300


# ── enroll ────────────────────────────────────────────────────────────────

def test_second_enroll_same_family_returns_existing(db, clock):
    _seed(db)
    lead = _lead(db)
    r1 = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    r2 = fe.enroll(db, lead, "B", classification=3, anchor_at=T0.isoformat())
    assert r1.id == r2.id
    assert db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id).count() == 1
    assert r1.mode == "shadow"  # followup_shadow defaults on


def test_class_2_and_3_get_the_same_sequence_and_schedule(db, clock):
    _seed(db)
    l2, l3 = _lead(db), _lead(db)
    r2 = fe.enroll(db, l2, "B", classification=2, anchor_at=T0.isoformat())
    r3 = fe.enroll(db, l3, "B", classification=3, anchor_at=T0.isoformat())
    assert r2.sequence_id == r3.sequence_id
    seq = db.query(FollowUpSequence).filter(FollowUpSequence.id == r2.sequence_id).one()
    steps = fe._family_steps(db, seq.id)
    assert fe.family_schedule(r2, steps, seq) == fe.family_schedule(r3, steps, seq)


# ── gates ─────────────────────────────────────────────────────────────────

def test_unapproved_and_disabled_steps_never_send(db, clock, sends):
    _live(db)
    _seed(db)  # nothing approved
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    for _ in range(4):
        clock.now = clock.now + timedelta(hours=6)
        _tick(db, run)
    assert sends == []
    outs = _outcomes(db, run.id)
    assert outs and all(o == "blocked_unapproved" for _, o in outs)


def test_mail_never_sends_even_when_approved(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    run.current_step = 10  # day 21 mail
    db.commit()
    clock.now = _due(db, run, 10) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    assert (10, "blocked_unapproved") in _outcomes(db, run.id)


def test_shadow_sends_nothing_and_logs_the_text(db, clock, sends):
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    ev = [e for e in _events(db, run.id) if e.outcome == "shadow"]
    assert len(ev) == 1
    body = json.loads(ev[0].payload)["body"]
    assert "Sterling" in body and "STOP" not in body
    assert "free second coat" in body  # before Dec 25


def test_sms_send_passes_the_idempotency_key(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1 and sends[0][0] == "sms"
    assert sends[0][3] == f"{run.id}:2"
    assert "Reply STOP" not in sends[0][2]
    assert (2, "sent") in _outcomes(db, run.id)


def test_email_step_uses_send_email_with_unsubscribe_footer(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db, contact_email="someone@example.com")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 3  # day 2 email
    db.commit()
    clock.now = _due(db, run, 3) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1 and sends[0][0] == "email"
    _, _, subject, html, key = sends[0]
    assert subject == "Your fence estimate"
    assert "UNSUBSCRIBE" in html and "Subject:" not in html
    assert key == f"{run.id}:3"


def test_email_without_address_skips_only_that_touch(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 3
    db.commit()
    clock.now = _due(db, run, 3) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    assert (3, "blocked_ineligible:no_email") in _outcomes(db, run.id)
    db.refresh(run)
    assert run.status == "active" and run.current_step == 4


def test_call_task_step_creates_a_followup_touch(db, clock, sends, tasks):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 4  # day 3 call
    db.commit()
    clock.now = _due(db, run, 4) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    assert len(tasks["create"]) == 1
    t = tasks["create"][0]
    assert t["kind"] == "followup_touch" and t["assigned_to"] == "Geoconda"
    assert t["run_id"] == run.id and t["step_index"] == 4 and "$250" in t["note"]
    assert (4, "task_created") in _outcomes(db, run.id)


# ── idempotency ───────────────────────────────────────────────────────────

def test_same_step_twice_sends_once(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    run.current_step = 2  # a stale worker / replay sees step 2 again
    db.commit()
    _tick(db, run)
    assert len(sends) == 1


def test_two_sessions_racing_send_once(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    other = database._SessionLocal()
    try:
        run2 = other.query(FollowUpRun).filter(FollowUpRun.id == run.id).one()
        assert run2.current_step == 2
        step2 = other.query(FollowUpStep).filter(FollowUpStep.sequence_id == run2.sequence_id,
                                                 FollowUpStep.position == 2).one()
        _tick(db, run)
        # The other worker decided on step 2 before the first committed.
        ev = fe._claim_step(other, run2, step2, "step_sent", {}, "sending")
        assert ev is None
    finally:
        other.close()
    assert len(sends) == 1


def test_one_send_per_run_per_tick_no_burst_after_downtime(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db, contact_email="someone@example.com")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    # Server down 10 days: steps 0..8 (days 0-7) are long past.
    clock.now = T0 + timedelta(days=10)
    _tick(db, run)
    assert sends == []
    outs = dict(_outcomes(db, run.id))
    assert all(outs[p] == "skipped_missed" for p in range(0, 9))
    db.refresh(run)
    assert run.current_step == 9 and run.status == "active"


# ── stops, deferral, quiet hours ──────────────────────────────────────────

def test_paid_mid_run_stops_without_another_send(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1
    db.add(PayLink(token=str(uuid.uuid4()), lead_id=lead.id, kind="deposit", amount_cents=25000,
                   status="paid", paid_at=(clock.now + timedelta(hours=1)).isoformat()))
    db.commit()
    run.current_step = 5  # next sms (day 4)
    db.commit()
    clock.now = _due(db, run, 5) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1
    db.refresh(run)
    assert run.status == "stopped" and run.paused_reason == "paid"
    assert (5, "blocked_ineligible:paid") in _outcomes(db, run.id)


def test_deferral_skips_earlier_steps_and_never_bursts(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db, contact_email="someone@example.com")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    fe.defer(db, lead, (T0 + timedelta(days=10)).isoformat(), "customer said after the 10th")
    db.refresh(run)
    assert run.status == "deferred"
    # During the deferral nothing happens.
    clock.now = T0 + timedelta(days=3)
    _tick(db, run)
    assert sends == [] and _outcomes(db, run.id) == []
    # The deferral ends: everything due before it is skipped, not sent.
    sent_counts = []
    for i in range(6):
        clock.now = T0 + timedelta(days=10, minutes=5 + 5 * i)
        _tick(db, run)
        sent_counts.append(len(sends))
    assert sends == []
    outs = dict(_outcomes(db, run.id))
    assert all(outs[p] == "skipped_missed" for p in range(0, 9))
    db.refresh(run)
    assert run.status == "active" and run.current_step == 9  # day 12 call is next


def test_quiet_hours_reschedules_instead_of_skipping(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    due = _due(db, run, 2)
    # 9 PM Central the same day the step was due.
    clock.now = datetime(2026, 12, 3, 3, 0, tzinfo=timezone.utc)
    assert clock.now > due
    _tick(db, run)
    assert sends == []
    db.refresh(run)
    assert run.current_step == 2
    # 8 AM Central (the approved weekday opening) plus this run's spread (under an hour)
    slot = datetime.fromisoformat(run.next_due_at)
    assert datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc) <= slot < datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)
    clock.now = slot
    _tick(db, run)
    assert len(sends) == 1


def test_daily_cap_pushes_a_second_text_to_tomorrow(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    a = fe.enroll(db, lead, "A", classification=1, anchor_at=T0.isoformat(), mode="live")
    b = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    for r in (a, b):
        r.current_step = 2
    db.commit()
    clock.now = _due(db, a, 2) + timedelta(minutes=1)
    _tick(db, a)
    _tick(db, b)
    assert len(sends) == 1
    db.refresh(b)
    assert b.current_step == 2 and b.paused_reason.startswith("rescheduled:2:")


# ── replies and opt-out ───────────────────────────────────────────────────

def test_stop_reply_marks_dnc_and_stops_runs(db, clock, tasks):
    _seed(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    res = fe.on_inbound_message(db, lead, "STOP")
    assert res["action"] == "opted_out"
    db.refresh(lead)
    db.refresh(run)
    assert lead.do_not_contact is True
    assert run.status == "stopped" and run.paused_reason == "opted_out"
    assert tasks["create"] == []


@pytest.mark.parametrize("body", ["Stop.", "unsubscribe", "please stop texting me", "Remove me from your list", "QUIT"])
def test_stop_list(body):
    from services.followup_ai import is_stop_keyword
    assert is_stop_keyword(body)


@pytest.mark.parametrize("body", ["can you stop by tomorrow", "Not interested right now", "What colors?", "I'll call you at the end of the day"])
def test_not_stop(body):
    from services.followup_ai import is_stop_keyword
    assert not is_stop_keyword(body)


def test_reply_on_a_ghl_owned_lead_makes_no_task(db, clock, tasks):
    lead = _lead(db)  # sales_owner defaults to 'ghl'
    assert fe.on_inbound_message(db, lead, "What colors do you have?")["action"] == "none"
    assert tasks["create"] == [] and tasks["closer"] == []
    assert fe.on_inbound_message(db, lead, "STOP")["action"] == "opted_out"
    db.refresh(lead)
    assert lead.do_not_contact is True


def test_lead_created_skips_legacy_sequences_for_dashboard_leads(db, clock):
    seq = FollowUpSequence(id=str(uuid.uuid4()), name="legacy intake", trigger_event="lead_created:sterling",
                           active=True, created_at="")
    db.add(seq)
    db.commit()
    dash = _lead(db, sales_owner="dashboard")
    ghl_lead = _lead(db)
    assert fe.on_lead_created(dash.id, brand="sterling") == 0
    assert fe.on_lead_created(ghl_lead.id, brand="sterling") == 1


def test_reply_never_pauses_and_makes_a_task(db, clock, tasks):
    _seed(db)
    lead = _lead(db, sales_owner="dashboard")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    res = fe.on_inbound_message(db, lead, "What colors do you have?", message_id="m9")
    db.refresh(run)
    assert run.status == "active"
    assert res["action"] == "followup_touch"
    assert tasks["create"][0]["kind"] == "followup_touch" and tasks["create"][0]["assigned_to"] == "Geoconda"
    res = fe.on_inbound_message(db, lead, "Can we book next week?")
    assert res["action"] == "closer_handback" and tasks["closer"][0]["reason"] == "buy_intent"
    db.refresh(run)
    assert run.status == "active"


def test_old_reply_hook_keeps_family_runs_but_pauses_legacy(db, clock):
    _seed(db)
    lead = _lead(db)
    fam = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    legacy_seq = FollowUpSequence(id=str(uuid.uuid4()), name="legacy", active=True, created_at="")
    db.add(legacy_seq)
    legacy = FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id=legacy_seq.id, status="active",
                         next_due_at=T0.isoformat())
    db.add(legacy)
    db.commit()
    fe.on_customer_reply(lead.id)
    db.expire_all()
    assert db.get(FollowUpRun, fam.id).status == "active"
    assert db.get(FollowUpRun, legacy.id).status == "paused"


def test_ai_opt_out_guess_does_not_stop_a_family_lead(db, clock, monkeypatch):
    monkeypatch.setattr(fe, "publish_thought", lambda **k: None)
    _seed(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    fe.on_opt_out_detected(lead.id, "leave me alone for a while", reason="keyword_match")
    db.expire_all()
    assert db.get(Lead, lead.id).do_not_contact is False
    assert db.get(FollowUpRun, run.id).status == "active"
    fe.on_opt_out_detected(lead.id, "STOP", reason="keyword_match")
    db.expire_all()
    assert db.get(Lead, lead.id).do_not_contact is True
    assert db.get(FollowUpRun, run.id).status == "stopped"


def test_stop_runs_and_moved_to_b(db, clock):
    _seed(db)
    lead = _lead(db)
    a = fe.enroll(db, lead, "A", classification=1, anchor_at=T0.isoformat())
    assert fe.stop_runs(db, lead, "moved_to_B", families=("A",)) == 1
    db.refresh(a)
    assert a.status == "stopped" and a.paused_reason == "moved_to_B"
    a2 = fe.enroll(db, lead, "A", classification=1, anchor_at=T0.isoformat())
    assert a2.id != a.id  # a stopped run doesn't block a new one


# ── tick integration ──────────────────────────────────────────────────────

def test_tick_with_master_off_still_runs_shadow(db, clock, sends):
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    summary = fe.tick()
    assert summary["skipped_master_off"] == 1 and summary["shadow_processed"] == 1
    assert sends == []
    assert (2, "shadow") in _outcomes(db, run.id)


def test_tick_with_master_off_leaves_live_runs_alone(db, clock, sends):
    _live(db)
    _seed(db, approve_all=True)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    fe.tick()
    assert sends == [] and _outcomes(db, run.id) == []


# ── eligibility ───────────────────────────────────────────────────────────

def test_eligibility_reasons(db):
    noon = T0 + timedelta(hours=2)
    lead = _lead(db)
    assert eligibility.can_send(db, lead, "sms", now=noon) == (True, "ok")
    assert eligibility.can_send(db, lead, "email", now=noon) == (False, "no_email")
    # quiet hours: 7 AM Central Tuesday; Sunday 8:30 AM; Sunday 5:30 PM
    assert eligibility.can_send(db, lead, "sms", now=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc))[1] == "quiet_hours"
    assert eligibility.can_send(db, lead, "sms", now=datetime(2026, 12, 6, 14, 30, tzinfo=timezone.utc))[1] == "quiet_hours"
    assert eligibility.can_send(db, lead, "sms", now=datetime(2026, 12, 6, 23, 30, tzinfo=timezone.utc))[1] == "quiet_hours"
    assert eligibility.can_send(db, lead, "sms", now=datetime(2026, 12, 6, 16, 0, tzinfo=timezone.utc))[1] == "ok"
    # not automated: quiet hours don't apply
    assert eligibility.can_send(db, lead, "sms", now=datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc), automated=False) == (True, "ok")
    lead.sales_stage = "won"
    assert eligibility.can_send(db, lead, "sms", now=noon)[1] == "won"
    lead.sales_stage = "closed"
    assert eligibility.can_send(db, lead, "sms", now=noon)[1] == "closed"
    assert eligibility.can_send(db, lead, "sms", now=noon, automated=False) == (True, "ok")
    lead.sales_stage = ""
    db.add(Contact(id=str(uuid.uuid4()), ghl_contact_id=lead.ghl_contact_id, dnd_sms=True))
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=noon, automated=False) == (False, "dnd")
    lead.do_not_contact = True
    assert eligibility.can_send(db, lead, "sms", now=noon, automated=False) == (False, "dnc")


def test_eligibility_paid_only_counts_paid_deposit_full_balance(db):
    # Phase 2A: ANY money from the customer (an extra included) keeps them out
    # of sales outreach; an open (unpaid) link still doesn't.
    noon = T0 + timedelta(hours=2)
    lead = _lead(db)
    db.add(PayLink(token="x2", lead_id=lead.id, kind="deposit", amount_cents=25000, status="open"))
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=noon)[1] == "ok"
    db.add(PayLink(token="x1", lead_id=lead.id, kind="extra", amount_cents=100, status="paid", paid_at=T0.isoformat()))
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=noon)[1] == "paid"
    db.add(PayLink(token="x3", lead_id=lead.id, kind="full", amount_cents=100, status="paid", paid_at=T0.isoformat()))
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=noon)[1] == "paid"


def test_eligibility_deferred(db, clock):
    _seed(db)
    lead = _lead(db)
    fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    fe.defer(db, lead, (T0 + timedelta(days=5)).isoformat(), "later")
    assert eligibility.can_send(db, lead, "sms", now=T0 + timedelta(hours=2))[1] == "deferred"
    assert eligibility.can_send(db, lead, "sms", now=T0 + timedelta(days=5, hours=2))[1] == "ok"


# ── GHL idempotency key + MCP gate ────────────────────────────────────────

def test_send_sms_forwards_the_key(monkeypatch):
    from services import ghl
    seen = {}
    monkeypatch.setattr(ghl, "_send_message", lambda *a, **k: seen.update(k) or True)
    assert ghl.send_sms("c1", "hi", idempotency_key="run:3")
    assert seen["idempotency_key"] == "run:3"
    seen.clear()
    ghl.send_sms("c1", "hi")
    assert "idempotency_key" not in seen  # old call shape unchanged


def test_send_email_puts_the_key_in_the_header(monkeypatch):
    from services import ghl
    captured = {}

    class R:
        status_code = 200
        text = "{}"

        def raise_for_status(self):
            return None

    def post(url, headers=None, json=None, timeout=None):
        captured.update(headers or {})
        return R()

    monkeypatch.setattr(ghl._client, "post", post)
    assert ghl.send_email("c1", "s", "<p>x</p>", location_id="loc", idempotency_key="run:4")
    assert captured["Idempotency-Key"] == "run:4"


def test_mcp_send_text_refuses_a_dnc_lead(db, monkeypatch):
    from services import mcp_tools
    lead = _lead(db, do_not_contact=True)
    draft = mcp_tools.draft_text(db, lead.id, "Hi, it's Alan")
    monkeypatch.setattr(mcp_tools, "_texting_off", lambda db: False)
    with pytest.raises(mcp_tools.ToolError) as e:
        mcp_tools.send_text(db, draft["draft_id"], "send")
    assert "dnc" in str(e.value)


# ── Sequence B = the blueprint (one source, 2026-12-09) ──────────────────

def _seed_blueprint(db, approve=()):
    out = seed_sterling_sequences(db)          # the real B: built from the blueprint
    for st in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out["B"]["id"]).all():
        if st.position in approve:
            st.enabled = True
            st.approved_at = T0.isoformat()
    db.commit()
    return out


def test_blueprint_step_timing_is_the_blueprints(db):
    from services import sequence_b_blueprint as bp
    _seed_blueprint(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat())
    for n in (1, 7, 9, 10, 11, 12, 27):
        assert _due(db, run, n - 1) == bp.due_at(n, T0), n
    # #9: Day 10 at 10 AM Houston
    d9 = _due(db, run, 8).astimezone(fe.ZoneInfo("America/Chicago"))
    assert (d9.date() - T0.astimezone(fe.ZoneInfo("America/Chicago")).date()).days == 10
    assert (d9.hour, d9.minute) == (10, 0)


def test_blueprint_step_sends_the_same_words_as_the_preview(db, clock, sends):
    from services import sequence_b_blueprint as bp
    from services import sequence_b_live as live
    _seed_blueprint(db, approve=(0,))
    lead = _lead(db)
    lead.contact_name = "Maria Lopez"
    db.commit()
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    clock.now = _due(db, run, 0) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    ev = [e for e in _events(db, run.id) if e.outcome == "shadow"]
    assert len(ev) == 1
    want = bp.preview(1, live.lead_facts(db, lead), live.offer_snapshot(db))[0].rendered.text
    assert json.loads(ev[0].payload)["body"] == fe._with_footer("sms", want)
    assert "Maria" in want


def test_stale_blueprint_step_is_held_then_sent_once_after_the_rebuild(db, clock, sends):
    # Between a deploy and the steps' rebuild the saved wording is older than the code: the step
    # waits (never sent in old words, never skipped), then goes once after the rebuild.
    out = _seed_blueprint(db, approve=(0,))
    st = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out["B"]["id"],
                                       FollowUpStep.position == 0).one()
    good = st.variants
    ref = json.loads(st.variants)
    ref["_blueprint"]["fingerprint"] = "0000000000000000"     # saved from an older copy
    st.variants = json.dumps(ref)
    db.commit()
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    clock.now = _due(db, run, 0) + timedelta(minutes=1)
    _tick(db, run)
    _tick(db, run)
    assert sends == [] and run.current_step == 0 and run.status == "active"
    assert not [e for e in _events(db, run.id) if e.outcome == "blocked_unapproved"]
    held = [json.loads(e.payload) for e in _events(db, run.id) if e.outcome == "held:blueprint_changed"]
    assert held and held[0]["reason"] == "blueprint_changed"
    st.variants = good                                          # the rebuild
    db.commit()
    clock.now = clock.now + timedelta(minutes=11)
    _tick(db, run)
    _tick(db, run)
    assert len(sends) == 1 and run.current_step != 0           # once, a few minutes late


def test_picture_text_steps_wait(db, clock, sends):
    _seed_blueprint(db, approve=(12,))        # #13 day-40 picture text: not wired yet
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 12
    db.commit()
    clock.now = _due(db, run, 12) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.outcome == "blocked_unapproved"]
    assert ev and ev[-1]["reason"] == "picture_text_not_wired"


def test_city_from_address():
    from services.sequence_b_live import city_from_address
    assert city_from_address("123 Oak St, Cypress, TX 77429") == "Cypress"
    assert city_from_address("123 Oak St") == ""


# ── Follow-up 2: who gets the call, and the backup text (Alan, 2026-12-09) ──

def _call(db, lead, at, text, by="G-AMY", voicemail=False):
    from database import CallRecording, CallTranscript
    rid = str(uuid.uuid4())
    db.add(CallRecording(id=rid, lead_id=lead.id, created_at=at.isoformat(), recorded_by=by, is_voicemail=voicemail))
    db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=rid, lead_id=lead.id, full_text=text))
    db.commit()


def _staff(db):
    from database import User
    for name, ghl_id, fu in (("olga", "G-AMY", False), ("Geoconda", "G-LILLY", True)):
        db.add(User(id=str(uuid.uuid4()), username=name, display_name=name, role="va", password_hash="x",
                    ghl_user_id=ghl_id, followup_specialist=fu))
    db.commit()


WALK = "So we have three options. The Essential is the clear coat, the Signature is our most popular, and the Legacy is solid."


def test_walkthrough_means_two_package_names_on_a_real_call(db):
    from services import walkthrough
    _staff(db)
    lead = _lead(db)
    assert walkthrough.find(db, lead.id, T0) is None
    _call(db, lead, T0 - timedelta(minutes=20), "Hi, just checking you got my text about the Signature option.")
    assert walkthrough.find(db, lead.id, T0) is None                     # one package name is not a walkthrough
    _call(db, lead, T0 - timedelta(minutes=10), WALK, voicemail=True)
    assert walkthrough.find(db, lead.id, T0) is None                     # a voicemail never counts
    _call(db, lead, T0 + timedelta(hours=5), WALK)
    assert walkthrough.find(db, lead.id, T0) is None                     # a call well after the estimate
    _call(db, lead, T0 - timedelta(days=30), WALK, by="G-LILLY")
    assert walkthrough.find(db, lead.id, T0)["by"] == "Geoconda"        # any earlier call counts (Alan 2026-12-12)
    _call(db, lead, T0 - timedelta(minutes=5), WALK)
    assert walkthrough.find(db, lead.id, T0)["by"] == "olga"            # the Go High Level user on the call
    other = _lead(db)
    _call(db, other, T0 - timedelta(minutes=5), WALK, by="someone-unknown")
    assert walkthrough.find(db, other.id, T0)["by"] == ""


def _run_to_call(db, clock, lead):
    """Enroll, tick #1 (text) and #2 (call task). Returns (run, when the call window opened)."""
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    clock.now = _due(db, run, 0) + timedelta(minutes=1)
    _tick(db, run)
    opens = _due(db, run, 1)
    clock.now = opens + timedelta(minutes=1)
    _tick(db, run)
    return run, opens


def _task(db, lead):
    from database import TaskFollowUp
    db.expire_all()
    return db.query(TaskFollowUp).filter(TaskFollowUp.lead_id == lead.id, TaskFollowUp.kind == "followup_touch").one()


def test_help_call_goes_to_whoever_did_the_walkthrough_else_lilly(db, clock, sends):
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _staff(db)
    walked, cold = _lead(db), _lead(db)
    _call(db, walked, T0 - timedelta(minutes=5), WALK)
    _run_to_call(db, clock, walked)
    _run_to_call(db, clock, cold)
    t = _task(db, walked)
    assert t.assigned_to == "olga" and "when we went over your estimate earlier" in t.note
    assert "It was great speaking with you. Just wanted" in sends[0][2]                 # #1 used the walkthrough words
    t = _task(db, cold)
    assert t.assigned_to == "Geoconda" and "make sure you received your personalized estimate" in t.note


def test_thank_you_never_names_a_day(db, clock, sends):
    """Alan 2026-12-12: "just say it was great speaking with you", no today/yesterday."""
    _seed_blueprint(db, approve=(0,))
    _live(db)
    _staff(db)
    late, old = _lead(db), _lead(db)
    _call(db, late, T0 - timedelta(minutes=5), WALK)
    _call(db, old, T0 - timedelta(days=20), WALK)
    for lead in (late, old):
        run = fe.enroll(db, lead, "B", classification=3, anchor_at=T0.isoformat(), mode="live")
        clock.now = T0 + timedelta(hours=23)                                    # next day 9 AM, under 24 h late
        _tick(db, run)
    for s in sends[:2]:
        assert "It was great speaking with you. Just wanted" in s[2]
        assert "today" not in s[2] and "yesterday" not in s[2]


def test_backup_text_sends_itself_when_the_two_hours_run_out(db, clock, sends):
    from services import sequence_b_blueprint as bp
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _staff(db)
    lead = _lead(db)
    run, opens = _run_to_call(db, clock, lead)
    assert opens == T0 + timedelta(hours=1) and bp.backup_text_at(2, opens) == T0 + timedelta(hours=3)
    n = len(sends)
    clock.now = opens + timedelta(hours=1, minutes=59)
    assert fe._tick_call_backups(db) == 0 and len(sends) == n                    # still inside the 2 hours
    clock.now = opens + timedelta(hours=2, minutes=1)
    assert fe._tick_call_backups(db) == 1
    assert "make sure your personalized estimate came through properly" in sends[-1][2]
    assert sends[-1][3] == f"{run.id}:1:backup" or sends[-1][0] == "provider"
    t = _task(db, lead)
    assert t.status == "done" and t.outcome == "missed_backup_text_sent"
    assert fe._tick_call_backups(db) == 0 and len(sends) == n + 1                # never twice


def test_no_backup_text_when_somebody_called(db, clock, sends):
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _staff(db)
    lead = _lead(db)
    run, opens = _run_to_call(db, clock, lead)
    _call(db, lead, opens + timedelta(minutes=30), "Hi, it's Lilly with Sterling, left a voicemail.", voicemail=True)
    n = len(sends)
    clock.now = opens + timedelta(hours=3)
    assert fe._tick_call_backups(db) == 0 and len(sends) == n
    assert _task(db, lead).status == "pending"                                   # the person closes it


def test_backup_text_clock_pauses_overnight(db, clock, sends):
    """Estimate 6:00 PM Tuesday: the call opens 7:00 PM, 30 minutes run tonight,
    the other 1.5 hours tomorrow, so the text is due 9:30 AM Wednesday."""
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _staff(db)
    lead = _lead(db)
    six_pm = T0 + timedelta(hours=8)                                             # Tue 6:00 PM Houston
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=six_pm.isoformat(), mode="live")
    clock.now = _due(db, run, 0) + timedelta(minutes=1)
    _tick(db, run)
    opens = _due(db, run, 1)
    assert opens == six_pm + timedelta(hours=1)
    clock.now = opens + timedelta(minutes=1)
    _tick(db, run)
    n = len(sends)
    clock.now = six_pm + timedelta(hours=15)                                     # Wed 9:00 AM: 1 open hour left... not yet
    assert fe._tick_call_backups(db) == 0 and len(sends) == n
    clock.now = six_pm + timedelta(hours=15, minutes=31)                         # Wed 9:31 AM
    assert fe._tick_call_backups(db) == 1 and len(sends) == n + 1


@pytest.fixture
def team_texts(monkeypatch):
    """Record the texts the engine sends to the team (never really sent)."""
    from services import on_call
    got = []
    monkeypatch.setattr(on_call, "message_person",
                        lambda db, user, text, force=False: got.append((user.username, text, force)) or True)
    return got


def _all_staff(db):
    from database import User
    _staff(db)
    db.add(User(id=str(uuid.uuid4()), username="alanbonner", display_name="Alan", role="admin", password_hash="x",
                ghl_user_id="G-ALAN"))
    db.commit()


def test_caller_is_texted_at_the_hour_then_everyone_at_thirty_minutes(db, clock, sends, team_texts):
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _all_staff(db)
    lead = _lead(db)
    _call(db, lead, T0 - timedelta(minutes=5), WALK)                             # Amy walked them through
    run, opens = _run_to_call(db, clock, lead)
    assert [t[0] for t in team_texts] == ["olga"] and team_texts[0][2] is True   # only the caller, at the hour
    assert "FOLLOW-UP 2: call Test Person now" in team_texts[0][1] and "1:00 PM" in team_texts[0][1]
    clock.now = opens + timedelta(minutes=29)
    fe._tick_call_backups(db)
    assert len(team_texts) == 1                                                  # nothing more before 30 minutes
    clock.now = opens + timedelta(minutes=31)
    fe._tick_call_backups(db)
    assert sorted(t[0] for t in team_texts[1:]) == ["Geoconda", "alanbonner", "olga"]
    assert "FOLLOW-UP 2 not done by Olga: Test Person" in team_texts[1][1] and "Anyone can make this call" in team_texts[1][1]
    fe._tick_call_backups(db)
    assert len(team_texts) == 4                                                  # once only
    assert not [x for x in sends if "came through properly" in str(x) or "covered everything" in str(x)]


def test_no_everyone_text_once_the_call_is_made(db, clock, sends, team_texts):
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _all_staff(db)
    lead = _lead(db)
    run, opens = _run_to_call(db, clock, lead)
    assert [t[0] for t in team_texts] == ["Geoconda"]                            # no walkthrough: Lilly
    _call(db, lead, opens + timedelta(minutes=10), "Hi it's Lilly with Sterling", by="G-LILLY")
    clock.now = opens + timedelta(minutes=45)
    fe._tick_call_backups(db)
    assert len(team_texts) == 1


def test_customer_who_said_not_to_call_gets_only_the_text(db, clock, sends, tasks, team_texts):
    from database import CallIntent, TaskFollowUp
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _all_staff(db)
    lead = _lead(db)
    _call(db, lead, T0 - timedelta(minutes=5), WALK)
    db.add(CallIntent(id=str(uuid.uuid4()), recording_id="r1", lead_id=lead.id,
                      callback_phrase="I'm at work the rest of the day, just text me",
                      call_at=(T0 - timedelta(minutes=5)).isoformat(), created_at=T0.isoformat()))
    db.commit()
    run, opens = _run_to_call(db, clock, lead)
    assert tasks["create"] == [] and team_texts == []                            # no call task, nobody pinged
    assert "covered everything when we went over your estimate" in sends[-1][2]  # the text went at the hour mark
    ev = [e for e in _events(db, run.id) if e.event_type == "call_skipped_text_only"]
    assert len(ev) == 1 and "at work" in json.loads(ev[0].payload)["reason"]
    n = len(sends)
    clock.now = opens + timedelta(hours=3)
    assert fe._tick_call_backups(db) == 0 and len(sends) == n                    # never a second text


def test_a_call_back_set_for_later_changes_nothing(db):
    """Owner 2026-12-09: "there could be a call back on Thursday, but all the
    automations are still going to flow as normal", unless they say not to."""
    from database import CallIntent
    from services import walkthrough
    lead = _lead(db)
    opens = T0 + timedelta(hours=1)
    lead.callback_at = (T0 + timedelta(days=2)).isoformat()
    lead.callback_note = "asked for a call Thursday"
    db.add(CallIntent(id=str(uuid.uuid4()), recording_id="r1", lead_id=lead.id,
                      callback_phrase="call me back Thursday afternoon",
                      call_at=(T0 - timedelta(minutes=5)).isoformat(), created_at=T0.isoformat()))
    db.commit()
    assert walkthrough.no_call_reason(db, lead, T0, opens) == ""
    for said in ("we're on vacation all this week", "please don't call me, just text", "I'm busy at work today"):
        db.add(CallIntent(id=str(uuid.uuid4()), recording_id=said[:8], lead_id=lead.id, callback_phrase=said,
                          call_at=(T0 - timedelta(minutes=1)).isoformat(), created_at=T0.isoformat()))
        db.commit()
        assert walkthrough.no_call_reason(db, lead, T0, opens)
        db.query(CallIntent).filter(CallIntent.callback_phrase == said).delete()
        db.commit()


def test_estimate_sender_calls_when_nobody_walked_them_through(db, clock, sends, team_texts):
    from database import Estimate
    _seed_blueprint(db, approve=(0, 1))
    _live(db)
    _all_staff(db)
    lead = _lead(db)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, sent_at=T0.isoformat(), sent_by="olga"))
    db.commit()
    run, opens = _run_to_call(db, clock, lead)
    assert [t[0] for t in team_texts] == ["olga"]                                # the sender, not Lilly
    clock.now = opens + timedelta(minutes=31)
    fe._tick_call_backups(db)
    assert "FOLLOW-UP 2 not done by Olga: Test Person" in team_texts[1][1]


# ── Follow-up 3: the great idea (color samples / a fence the same age) ───

SAMPLES = WALK + " And on the first day, after the fence is cleaned, our cleaner puts color samples up against your fence."


def _to_three(db, clock, lead, monkeypatch):
    """Enroll and run to follow-up 3. Returns (run, [(message, pictures)])."""
    from services import ghl
    out = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        out.append((message, kw.get("attachments"))) or True)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 2
    db.commit()
    clock.now = _due(db, run, 2) + timedelta(minutes=1)
    _tick(db, run)
    return run, out


def _example(db, age="6-15 years", approved=True, photo="https://cdn.example.com/after.jpg", city="Spring"):
    from services import project_examples as pe
    row = pe.upsert(db, {"city": city, "fence_age": age, "completed_on": (T0 - timedelta(days=10)).date().isoformat(),
                         "assets": [{"kind": "photo", "ref": photo}] if photo else []}, actor="alan")
    if approved:
        pe.approve(db, row.id, actor="alan")
    return row


def test_three_sends_the_text_only_ask_when_the_piggy_bank_is_empty(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(0, 1, 2))
    _live(db)
    lead = _lead(db, form_data=json.dumps({"fence_age": "6-15 years"}))
    _example(db, approved=False)                                     # nothing approved yet
    _call(db, lead, T0 - timedelta(minutes=5), WALK)
    run, out = _to_three(db, clock, lead, monkeypatch)
    assert len(out) == 1 and "Want me to send you a few pictures of fences we've finished recently" in out[0][0]
    assert "samples" not in out[0][0] and not out[0][1]              # plain text, no picture


def test_three_sends_everyone_a_finished_fence_picture(db, clock, sends, monkeypatch):
    # Owner 2026-12-13: one real job, its real town and finish day. A form bucket ("6-15 years") is a
    # range, so it never makes a "same age" claim; the newest approved job is shown.
    _seed_blueprint(db, approve=(0, 1, 2))
    _live(db)
    lead = _lead(db, form_data=json.dumps({"fence_age": "6-15 years"}))
    old = _example(db, city="Katy", photo="https://cdn.example.com/older.jpg")
    old.completed_on = (T0 - timedelta(days=20)).date().isoformat()
    _example(db, approved=False, city="Tomball")                                             # not approved
    _example(db)                                                                             # the newest
    db.commit()
    _call(db, lead, T0 - timedelta(minutes=5), WALK)
    run, out = _to_three(db, clock, lead, monkeypatch)
    assert len(out) == 1
    assert out[0][0] == ("Hey Test! I have a great idea for your fence. We finished this one on November 21 in "
                         "Spring. Thought something like this might look great in your backyard!")
    assert "same age" not in out[0][0] and "color samples" not in out[0][0]
    assert out[0][1] == ["https://cdn.example.com/after.jpg"]


def test_three_unknown_age_gets_a_picture_without_same_age(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(0, 1, 2))
    _live(db)
    lead = _lead(db, form_data=json.dumps({"fence_age": "I don't know"}))
    _example(db)
    _call(db, lead, T0 - timedelta(minutes=5), SAMPLES)
    run, out = _to_three(db, clock, lead, monkeypatch)
    assert len(out) == 1 and "We finished this one on November 21 in Spring. Thought something" in out[0][0]
    assert "same age" not in out[0][0] and out[0][1] == ["https://cdn.example.com/after.jpg"]


def test_fence_age_brackets_never_guess():
    from services import project_examples as pe
    assert pe.age_bracket("6-15 years") == "6_15yr" and pe.age_bracket("15+ years") == "15plus"
    assert pe.age_bracket("") == "" and pe.age_bracket("I don't know") == "" and pe.age_bracket("Didn't say") == ""


# ── The piggy bank: finished jobs picked for follow-up 3 ─────────────────

def _job_photo(db, lead, section, at=None):
    from database import CompanyCamPhoto
    pid = str(uuid.uuid4())
    db.add(CompanyCamPhoto(id=pid, lead_id=lead.id, section=section, seq=1, image_data=b"not-a-real-image",
                           mime="image/jpeg", uploaded_at=(at or T0 - timedelta(days=5)).isoformat()))
    db.commit()
    return pid


def test_piggy_bank_job_is_only_public_once_approved(db, monkeypatch):
    from services import project_examples as pe
    monkeypatch.setattr(pe, "_public_base", lambda: "https://estimate.example.com")
    done = _lead(db, address="12 Oak St, Spring, TX 77379", form_data=json.dumps({"fence_age": "6-15 years"}))
    before, after = _job_photo(db, done, "clean_before"), _job_photo(db, done, "stain_after")
    jobs = pe.candidates(db)
    assert [j["lead_id"] for j in jobs["jobs"]] == [done.id] and jobs["jobs"][0]["bracket"] == "6_15yr"
    with pytest.raises(ValueError):
        pe.add_from_job(db, done.id, [before], actor="lilly")              # an after photo is required
    row = pe.add_from_job(db, done.id, [after, before], actor="lilly")
    assert pe.photo_ids(row) == [before, after]                             # before first, then after
    assert pe.match_for_age(db, "6-15 years") is None and not pe.photo_is_public(db, after)   # not approved yet
    pe.approve(db, row.id, actor="alan")
    m = pe.match_for_age(db, "6-15 years", today=T0.date())
    assert m["city"] == "Spring" and m["recent"] is True
    assert m["photos"] == [f"https://estimate.example.com/api/public/example-photo/{after}.jpg"]   # the after photo only
    assert pe.after_photo_refs(db, row) == [pe.JOB_PHOTO + after]
    assert pe.photo_is_public(db, after) and not pe.photo_is_public(db, "some-other-photo")
    assert [b["approved"] for b in pe.candidates(db)["brackets"] if b["key"] == "6_15yr"] == [1]
    pe.add_from_job(db, done.id, [after], actor="lilly")                    # changing it un-approves it
    assert not pe.photo_is_public(db, after)


def test_follow_up_3_picks_the_closest_picture(db, monkeypatch):
    from database import ProjectExample
    from services import project_examples as pe
    monkeypatch.setattr(pe, "_public_base", lambda: "https://estimate.example.com")

    def ex(city, age, done):
        db.add(ProjectExample(id=str(uuid.uuid4()), lead_id="", city=city, fence_age=age, completed_on=done,
                              approved_for_public=True,
                              assets_json=json.dumps([{"kind": "photo", "ref": "https://cdn.example.com/" + city + ".jpg"}])))
    ex("Cypress", "1-6 years", "2026-12-09")
    ex("Houston", "1-6 years", "2026-11-29")
    ex("Willis", "1-6 years", "2026-08-01")          # saved before big areas: reads Conroe
    ex("Katy", "6-15 years", "2026-12-07")
    db.commit()
    today = datetime(2026, 12, 10).date()
    m = pe.match_for(db, "1-6 years", "Houston", today=today)
    assert (m["city"], m["how"], m["same_age"], m["recent"]) == ("Houston", "same area", True, True)
    assert pe.match_for(db, "1-6 years", "Katy", today=today)["city"] == "Cypress"           # next door
    assert pe.match_for(db, "1-6 years", "Missouri City", today=today)["city"] == "Houston"  # next door
    m = pe.match_for(db, "1-6 years", "Richmond", today=today)
    assert (m["city"], m["how"]) == ("Cypress", "newest")                                     # nothing close
    m = pe.match_for(db, "1-6 years", "The Woodlands", today=today)
    assert (m["city"], m["recent"]) == ("Conroe", False)                                      # "recently" only within 90 days
    m = pe.match_for(db, "older then 15 years", "Katy", today=today)
    assert (m["city"], m["same_age"]) == ("Katy", False)                                      # no 15+ job: closest, any age
    m = pe.match_for(db, "Didn't answer", "Spring", today=today)
    assert m["same_age"] is False and m["city"] == "Cypress"
    assert pe.match_for_age(db, "older then 15 years") is None


def test_piggy_bank_city_falls_back_to_the_zip():
    from types import SimpleNamespace as N
    from services.project_examples import job_city
    assert job_city(N(address="12 Oak St, Cypress, TX 77429", zip_code="77429")) == "Cypress"
    assert job_city(N(address="3505 mirror court", zip_code="77388")) == "Spring"       # no city written: the zip's town
    assert job_city(N(address="9 spruce drive kingwood texas 77339", zip_code="33202")) == "Kingwood"  # wrong zip field
    assert job_city(N(address="1 Main St", zip_code="25611")) == ""                     # unknown zip: never guessed
    assert job_city(N(address="4 Elm St, HOUSTON, TX 77084", zip_code="77084")) == "Houston"
    assert job_city(N(address="4 Elm St, Willis, TX 77378", zip_code="77378")) == "Conroe"   # small town: the big area next to it
    assert job_city(N(address="4127 Rancho Vista Drive", zip_code="77504")) == "Houston"  # Pasadena reads Houston
    assert job_city(N(address="4 Elm St, Park Row, TX 77493", zip_code="77493")) == "Katy"   # a road written as the town: the zip's area


# ── follow-up 4: the owner's letter ──────────────────────────────────────

PORTRAIT = "https://site.example.com/team/sterling_owner_email_portrait.jpg"


def _to_four(db, clock, lead, monkeypatch, *, email_outcome="accepted", address="PO Box 1, Cypress, TX 77433"):
    """Enroll and run to follow-up 4. Returns (run, emails, texts)."""
    from database import SystemConfig
    from services import ghl, owner_letter
    if address:
        SystemConfig.set(db, "business_postal_address", address)
        db.commit()
    monkeypatch.setattr(owner_letter, "portrait_url", lambda db=None: PORTRAIT)
    emails, texts = [], []
    monkeypatch.setattr(ghl, "send_email_tracked", lambda cid, subject, html, **kw: emails.append(
        (subject, html, kw.get("text_body"))) or {"outcome": email_outcome, "message_id": "m1" if email_outcome == "accepted" else "",
                                                  "error": "" if email_outcome == "accepted" else "GHL 400: bad"})
    monkeypatch.setattr(ghl, "send_email", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("untracked email route")))
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        texts.append((message, kw.get("attachments"))) or True)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 3
    db.commit()
    clock.now = _due(db, run, 3) + timedelta(minutes=1)
    _tick(db, run)
    return run, emails, texts


def test_four_emails_the_owners_letter_with_the_portrait(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="someone@example.com")
    run, emails, texts = _to_four(db, clock, lead, monkeypatch)
    assert len(emails) == 1 and not texts
    subject, html, text = emails[0]
    assert subject == "A personal note from Sterling"
    assert PORTRAIT in html and html.index(PORTRAIT) < html.index(">Alan")   # portrait above the signature
    assert "PO Box 1, Cypress" in html and "UNSUBSCRIBE" in html and "[owner_portrait]" not in html
    assert "Reply STOP" not in (text or "")


def test_four_waits_without_the_footer_address(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="someone@example.com")
    run, emails, texts = _to_four(db, clock, lead, monkeypatch, address="")
    assert not emails and not texts
    ev = db.query(FollowUpEvent).filter(FollowUpEvent.run_id == run.id, FollowUpEvent.event_type == "step_blocked").all()
    assert any("business_postal_address" in (e.payload or "") for e in ev)


def test_four_texts_the_portrait_when_there_is_no_email(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="")
    run, emails, texts = _to_four(db, clock, lead, monkeypatch)
    assert not emails and len(texts) == 1
    assert "Alan here, the owner of Sterling" in texts[0][0] and texts[0][1] == [PORTRAIT]


def test_four_texts_only_after_a_confirmed_email_failure(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="someone@example.com")
    run, emails, texts = _to_four(db, clock, lead, monkeypatch, email_outcome="failed")
    assert len(emails) == 1 and len(texts) == 1 and texts[0][1] == [PORTRAIT]


def test_four_never_texts_after_an_unknown_email_answer(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="someone@example.com")
    run, emails, texts = _to_four(db, clock, lead, monkeypatch, email_outcome="unknown")
    assert len(emails) == 1 and not texts                          # it may have gone out: no second touch


def test_piggy_bank_fixes_a_jobs_color_name(db):
    from database import CompanyCamJob
    from services import project_examples as pe
    lead = _lead(db)
    job = CompanyCamJob(id=str(uuid.uuid4()), lead_id=lead.id, color="Redwood + Cedar Naturaltone (8 gal + 5 gal) · Valspar · Solid",
                        final_color="Pine Bark · Valspar · Solid")
    db.add(job)
    db.commit()
    assert pe.set_job_color(db, lead.id, "  Redwood Naturaltone ·  Valspar ", actor="alan") == "Redwood Naturaltone · Valspar"
    db.refresh(job)
    assert job.final_color == "Redwood Naturaltone · Valspar"
    assert job.color.startswith("Redwood + Cedar")                   # the booking note (mix, gallons) is kept
    with pytest.raises(ValueError):
        pe.set_job_color(db, lead.id, "  ", actor="alan")


def test_piggy_bank_fixes_a_fence_age_everywhere(db, monkeypatch):
    import json as _json
    from database import Estimate, ProjectExample
    from services import company_cam, project_examples as pe
    import api.leads as leads_api
    pushed = []
    monkeypatch.setattr(leads_api, "_push_estimate_inputs_to_ghl", lambda _db, _lead, fd: pushed.append(fd))
    lead = _lead(db)
    lead.form_data = _json.dumps({"fence_age": "Brand new (less than 6 months)", "fence_height": "6ft"})
    est = Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="sent", sent_at="2026-06-15T00:00:00+00:00",
                   inputs=_json.dumps({"fence_age": "6-15 years", "linear_feet": 120}), estimate_low=900, estimate_high=900)
    ex = ProjectExample(id=str(uuid.uuid4()), lead_id=lead.id, fence_age="6-15 years", city="Katy")
    db.add_all([est, ex])
    db.commit()
    assert company_cam.fence_age(db, lead) == "6-15 years"
    out = pe.set_job_age(db, lead.id, "1-6 years", actor="alan")
    assert out["bracket"] == "1_6yr" and out["estimates"] == 1 and out["examples"] == 1
    db.refresh(lead); db.refresh(est); db.refresh(ex)
    assert _json.loads(lead.form_data) == {"fence_age": "1-6 years", "fence_height": "6ft"}
    assert _json.loads(est.inputs) == {"fence_age": "1-6 years", "linear_feet": 120}
    assert est.estimate_low == 900                                    # prices already sent stay the same
    assert ex.fence_age == "1-6 years"
    assert company_cam.fence_age(db, lead) == "1-6 years"
    assert pushed == [{"fence_age": "1-6 years"}]
    with pytest.raises(ValueError):
        pe.set_job_age(db, lead.id, "about 10", actor="alan")


# ── follow-up 5: the review picture (Alan, 2026-12-10) ────────────────────

def test_five_sends_majdis_review_picture(db, clock, sends, monkeypatch):
    from services import ghl, project_examples
    monkeypatch.setattr(project_examples, "_public_base", lambda: "https://estimate.example.com")
    texts = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        texts.append((message, kw.get("attachments"))) or True)
    _seed_blueprint(db, approve=(4,))
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 4
    db.commit()
    clock.now = _due(db, run, 4) + timedelta(minutes=1)
    _tick(db, run)
    assert len(texts) == 1
    body, pics = texts[0]
    assert body.startswith("Hey Test! I wanted to share something with you. Here's what one of our Houston customers")
    assert "Reply STOP" not in body
    assert pics == ["https://estimate.example.com/followups/sterling_testimonial_2026-12-05.jpg"]


def test_five_waits_three_hours_after_four_really_went_out(db, clock, sends, monkeypatch):
    _seed_blueprint(db, approve=(3,))
    _live(db)
    lead = _lead(db, contact_email="someone@example.com")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    planned_five = _due(db, run, 4)
    late = _due(db, run, 3) + timedelta(hours=2)              # #4 went out two hours late
    run2, emails, texts = _to_four_at(db, clock, lead, run, monkeypatch, late)
    assert len(emails) == 1
    five = _due(db, run, 4)
    assert five >= late + timedelta(hours=3) and five > planned_five


def test_five_written_review_has_no_long_dash():
    from services import sequence_b_blueprint as bp
    assert "\u2014" not in bp.variant(5, "review_text").body and "outstanding, our fence" in bp.variant(5, "review_text").body


def _to_four_at(db, clock, lead, run, monkeypatch, when):
    from database import SystemConfig
    from services import ghl, owner_letter
    SystemConfig.set(db, "business_postal_address", "PO Box 1, Cypress, TX 77433")
    monkeypatch.setattr(owner_letter, "portrait_url", lambda db=None: PORTRAIT)
    emails, texts = [], []
    monkeypatch.setattr(ghl, "send_email_tracked", lambda cid, subject, html, **kw: emails.append(subject)
                        or {"outcome": "accepted", "message_id": "m1", "error": ""})
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw: texts.append(message) or True)
    run.current_step = 3
    db.commit()
    clock.now = when
    _tick(db, run)
    return run, emails, texts


# ── #6: the process video link (2026-12-10) ─────────────────────────────

def test_six_texts_the_live_video_page_link(db, clock, sends):
    from database import SystemConfig
    SystemConfig.set(db, "sequence_b_video_url", "https://estimate.sterlingfencetx.com/difference")
    db.commit()
    _seed_blueprint(db, approve=(5,))
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 5
    db.commit()
    clock.now = _due(db, run, 5) + timedelta(minutes=1)
    _tick(db, run)
    assert len(sends) == 1 and sends[0][0] == "sms"
    # The same words, ending in this customer's own code (2026-12-14), never the bare page.
    import re
    assert re.fullmatch(r"Hey Test! I wanted to give you a behind-the-scenes look at what goes into "
                        r"restoring a fence here at Sterling! Here's a quick 30-second video:"
                        r"\n\nhttps://estimate\.sterlingfencetx\.com/difference\?v=[A-Za-z0-9_-]{8,}",
                        sends[0][2])


def test_six_waits_without_the_video_link(db, clock, sends):
    _seed_blueprint(db, approve=(5,))
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 5
    db.commit()
    clock.now = _due(db, run, 5) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []


# ── #7: Klarna, Pay in 4 + FREE second coat picture text (2026-12-14) ────

KLARNA_URL = "https://estimate.example.com/followups/sterling-klarna-07.jpg"


def _seven_setup(db, monkeypatch, *, promo=True, estimate="interactive", booked=False, expired=False,
                 name="Test Person"):
    """A lead at #7 with (by default) Alan's Christmas promotion approved and an
    interactive estimate sent on T0."""
    import config
    from database import Booking, Estimate, Proposal
    from services import ghl, project_examples, promotions
    monkeypatch.setattr(project_examples, "_public_base", lambda: "https://estimate.example.com")
    monkeypatch.setattr(config, "proposal_bases", lambda: ["https://estimate.example.com"])
    flags = []
    import services.activity_log as al
    monkeypatch.setattr(al, "log_event", lambda lead_id, kind, detail, metadata=None: flags.append((lead_id, kind, detail)))
    texts = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        texts.append((message, kw.get("attachments"), kw.get("idempotency_key"))) or True)
    if promo:
        for d in (promotions.CHRISTMAS_2026, promotions.NEW_YEARS_2026):
            row = promotions.create_version(db, dict(d), actor="alan")
            promotions.approve(db, row, actor="alan", owner=True)
    _seed_blueprint(db, approve=(6, 7))
    _live(db)
    lead = _lead(db, contact_name=name) if name != "Test Person" else _lead(db)
    if estimate:
        est = Estimate(id=str(uuid.uuid4()), lead_id=lead.id, created_at=T0.isoformat())
        db.add(est)
        sent = (T0 - timedelta(days=40)) if expired else T0
        db.add(Proposal(id=str(uuid.uuid4()), token="Tok12345abcdEFGH", estimate_id=est.id, lead_id=lead.id,
                        proposal_version=estimate, created_at=sent.isoformat()))
    if booked:
        db.add(Booking(token=str(uuid.uuid4()), lead_id=lead.id, date="2026-12-20", tier="signature",
                       total_cents=150000, status="held"))
    db.commit()
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 6
    db.commit()
    return lead, run, texts, flags


def _tick_seven(db, clock, run):
    clock.now = _due(db, run, 6) + timedelta(minutes=1)
    _tick(db, run)
    db.refresh(run)


def test_seven_sends_one_picture_text_with_the_klarna_picture(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, flags = _seven_setup(db, monkeypatch)
    _tick_seven(db, clock, run)                       # #6 never went out: #7 does not care (2026-12-14)
    assert texts == [(
        "Hey Test, it's Alan with Sterling! \U0001F44B\n\n"
        "Did you know you can get your second coat FREE and pay in 4 interest-free payments with Klarna?\n\n"
        "Just choose your package and select Klarna at checkout.\n\n"
        "Book by December 25 to claim your FREE second coat \U0001F447\n\n"
        "https://estimate.example.com/p/Tok12345abcdEFGH",
        [KLARNA_URL], f"{run.id}:6")]                 # words + picture in ONE message
    assert tasks["create"] == []                      # no call task for #7, ever
    assert run.current_step == 7 and not flags
    ev = [e for e in _events(db, run.id) if e.idempotency_key == f"{run.id}:6"]
    assert len(ev) == 1 and ev[0].outcome == "sent" and json.loads(ev[0].payload)["kind"] == "mms"


def test_seven_still_sends_an_expired_interactive_estimate(db, clock, sends, monkeypatch, tasks):
    # Alan 2026-12-14: an interactive estimate whose price ended still goes;
    # the page shows the three packages at regular price and Klarna still works.
    lead, run, texts, flags = _seven_setup(db, monkeypatch, expired=True)
    _tick_seven(db, clock, run)
    assert len(texts) == 1 and texts[0][0].endswith("/p/Tok12345abcdEFGH") and texts[0][1] == [KLARNA_URL]
    assert run.current_step == 7 and not flags


def test_seven_never_goes_twice(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, _ = _seven_setup(db, monkeypatch)
    _tick_seven(db, clock, run)
    run.current_step = 6                              # a retry / restart / migration replays the step
    db.commit()
    _tick(db, run)
    _tick(db, run)
    assert len(texts) == 1


def test_seven_deadline_is_read_at_send_time(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, _ = _seven_setup(db, monkeypatch)
    clock.now = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)     # Tue Dec 22, 9 AM Houston
    run.anchor_at = (clock.now - timedelta(hours=96, minutes=1)).isoformat()
    db.commit()
    _tick(db, run)
    # Their estimate went out before Dec 21, so it keeps Christmas (Alan 2026-12-21).
    assert len(texts) == 1 and "Book by December 25 to claim" in texts[0][0]


def test_seven_says_new_years_for_an_estimate_sent_from_dec_21(db, clock, sends, monkeypatch, tasks):
    from database import Proposal
    lead, run, texts, _ = _seven_setup(db, monkeypatch)
    p = db.query(Proposal).filter(Proposal.lead_id == lead.id).first()
    p.created_at = datetime(2026, 12, 21, 16, 0, tzinfo=timezone.utc).isoformat()    # Mon Dec 21, 10 AM Houston
    clock.now = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    run.anchor_at = (clock.now - timedelta(hours=96, minutes=1)).isoformat()
    db.commit()
    _tick(db, run)
    assert len(texts) == 1 and "Book by December 31 to claim" in texts[0][0]


def test_seven_skipped_and_flagged_without_a_live_promotion_and_8_still_goes(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, flags = _seven_setup(db, monkeypatch, promo=False)
    _tick_seven(db, clock, run)
    assert texts == [] and run.current_step == 7 and run.status == "active"
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.idempotency_key == f"{run.id}:6"]
    assert "no free second coat promotion to quote" in ev[0]["reason"]
    assert flags and flags[0][1] == "followup_7_skipped"


def test_seven_skipped_after_the_promotion_ends(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, flags = _seven_setup(db, monkeypatch)
    clock.now = datetime(2027, 1, 4, 16, 0, tzinfo=timezone.utc)
    run.anchor_at = (clock.now - timedelta(hours=96, minutes=1)).isoformat()
    db.commit()
    _tick(db, run)
    assert texts == [] and flags                     # never an expired promotion, never an invented extension


@pytest.mark.parametrize("kw,why", [({"estimate": ""}, "no estimate sent"),
                                    ({"estimate": "pdf"}, "old PDF page"),
                                    ({"booked": True}, "already booked")])
def test_seven_skipped_without_a_sendable_estimate(db, clock, sends, monkeypatch, tasks, kw, why):
    lead, run, texts, flags = _seven_setup(db, monkeypatch, **kw)
    _tick_seven(db, clock, run)
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.idempotency_key == f"{run.id}:6"]
    assert texts == [] and why in ev[0]["reason"], (kw, ev)
    assert run.current_step == 7 and flags


def test_seven_respects_opt_outs(db, clock, sends, monkeypatch, tasks):
    lead, run, texts, _ = _seven_setup(db, monkeypatch)
    lead.do_not_contact = True
    db.commit()
    _tick_seven(db, clock, run)
    assert texts == []


def test_seven_says_yesterday_only_when_true():
    from zoneinfo import ZoneInfo
    hou = ZoneInfo("America/Chicago")
    fri8 = datetime(2026, 12, 11, 8, 0, tzinfo=hou)
    assert fe._was_yesterday(datetime(2026, 12, 10, 15, 30, tzinfo=hou), fri8)       # Thu afternoon -> yes
    assert not fe._was_yesterday(datetime(2026, 12, 11, 7, 59, tzinfo=hou), fri8)    # same morning -> no
    assert not fe._was_yesterday(datetime(2026, 12, 9, 15, 0, tzinfo=hou), fri8)     # two days ago -> no
    assert fe._was_yesterday(datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc), fri8)  # Thu 10 PM Houston



# ── #8: the four-legged inspector (option C, 2026-12-10) ────────────────

def _to_eight(db, clock, monkeypatch, *, hosted: bool):
    from services import ghl, project_examples
    from services import sequence_b_blueprint as bp
    monkeypatch.setattr(project_examples, "_public_base", lambda: "https://estimate.example.com")
    monkeypatch.setitem(bp.ASSETS, "fence_inspector_photo", {
        **bp.ASSETS["fence_inspector_photo"],
        "path": "/followups/test_inspector.jpg" if hosted else "", "sha256": "x" if hosted else ""})
    texts = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        texts.append((message, kw.get("attachments"))) or True)
    _seed_blueprint(db, approve=(7,))
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 7
    db.commit()
    clock.now = _due(db, run, 7) + timedelta(minutes=1)
    _tick(db, run)
    return run, texts


def test_eight_sends_the_inspector_photo(db, clock, sends, monkeypatch):
    run, texts = _to_eight(db, clock, monkeypatch, hosted=True)
    assert texts == [("Hey Test! Apparently there's a new fence inspector in town. He takes his job pretty "
                      "seriously \U0001F602", ["https://estimate.example.com/followups/test_inspector.jpg"])]


def test_eight_is_skipped_without_the_photo(db, clock, sends, monkeypatch):
    run, texts = _to_eight(db, clock, monkeypatch, hosted=False)
    assert texts == [] and sends == []
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.outcome == "blocked_unapproved"]
    assert ev and "fence_inspector_photo" in ev[-1]["reason"]


def test_follow_up_3_sends_the_color_they_liked_in_their_own_area(db, monkeypatch):
    """Alan 2026-12-10: the color the customer liked first (Kenneth: Chocolate
    Chip), the words name the customer's area, and only the after photo."""
    from database import ProjectExample
    from services import project_examples as pe, sequence_b_blueprint as bp, sequence_b_live as live, walkthrough
    monkeypatch.setattr(pe, "_public_base", lambda: "https://estimate.example.com")

    def ex(city, age, done, color):
        db.add(ProjectExample(id=str(uuid.uuid4()), lead_id="", city=city, fence_age=age, completed_on=done,
                              stain_color=color, approved_for_public=True,
                              assets_json=json.dumps([{"kind": "photo", "ref": f"https://cdn.example.com/{city}-before.jpg"},
                                                      {"kind": "photo", "ref": f"https://cdn.example.com/{city}-after.jpg"}])))
    ex("Spring", "Brand new (less than 6 months)", "2026-12-07", "Cedar naturaltone · Valspar · Solid")
    ex("Houston", "1-6 years", "2026-11-17", "Chocolate Chip · Valspar · Semi-transparent")
    ex("Katy", "6-15 years", "2026-10-30", "Chocolate Chips · Valspar · Solid")
    db.commit()
    today = datetime(2026, 12, 10).date()
    # The color beats the same age; the words name the customer's area; one picture, the after one.
    m = pe.match_for(db, "Brand new (less than 6 months)", "Spring", color="chocolate chip", today=today)
    assert (m["city"], m["say_city"], m["same_age"], m["color"]) == ("Houston", "Spring", False, "Chocolate Chip")
    assert m["photos"] == ["https://cdn.example.com/Houston-after.jpg"]
    m = pe.match_for(db, "Brand new (less than 6 months)", "Cypress", color="chocolate chip", today=today)
    assert (m["city"], m["say_city"], m["how"]) == ("Katy", "Cypress", "next door")      # Katy is next to Cypress
    m = pe.match_for(db, "", "", color="Chocolate Chip", package="signature", today=today)  # same package first
    assert (m["city"], m["same_age"]) == ("Houston", False)
    m = pe.match_for(db, "6-15 years", "", color="Chocolate Chip", today=today)        # same color AND same age
    assert (m["city"], m["say_city"], m["same_age"]) == ("Katy", "Katy", True)
    m = pe.match_for(db, "Brand new (less than 6 months)", "Spring", color="Pecan", today=today)   # no job in that color
    assert (m["city"], m["same_age"], m["color"]) == ("Spring", True, "")
    assert pe.color_key("Shown in person") == "" and pe.color_key("Cedar Natural Tone") == "cedarnaturaltone"
    assert pe.color_key("Chocolate Chips") == pe.color_key("Chocolate Chip · Valspar · Solid")

    # The color they liked comes from the call; a color the rep only listed never counts.
    lead = _lead(db, address="12 Oak St, Cypress, TX 77429",
                 form_data=json.dumps({"fence_age": "Brand new (less than 6 months)"}))
    _call(db, lead, T0 - timedelta(minutes=5),
          "Do you like any of the colors there on the signature? The one on the left is the cedar natural tone and "
          "the one on the right is the chocolate chip. Do you like the darker one or the lighter one? I like the "
          "darker one. Okay, yeah, that'll be the chocolate chip. Let me see what color she like. Okay.")
    assert walkthrough.color_liked(db, lead.id, T0) == "Chocolate Chip"
    listed = _lead(db, form_data="{}")
    _call(db, listed, T0 - timedelta(minutes=5),
          "We have cedar natural tone, chocolate chip and pine bark. Okay, I'll think about it.")
    assert walkthrough.color_liked(db, listed.id, T0) == ""
    booked = _lead(db, form_data=json.dumps({"booking_draft": {"color": "Pine Bark"}}))
    shown = _lead(db, form_data=json.dumps({"booking_draft": {"color": "Shown in person"}}))
    assert live.booking_color(booked) == "Pine Bark" and live.booking_color(shown) == "" and live.booking_color(lead) == ""
    facts = live.lead_facts(db, lead, anchor=T0, now=datetime(2026, 12, 10, 18, tzinfo=timezone.utc))
    assert facts.color_liked == "Chocolate Chip"
    # v20 (2026-12-13): the color they liked first (version B), and the words name THAT job's real town and day.
    assert (facts.project_match["city"], facts.project_match["version"]) == ("Houston", "B")
    out = bp.preview(3, facts, None)
    assert out[0].variant.key == "project"
    assert "We finished this one on November 17 in Houston. Thought something" in out[0].rendered.text
    assert "same age" not in out[0].rendered.text and "Cypress" not in out[0].rendered.text


# ── #9: Saving You Time & Guesswork (Alan 2026-12-10) ───────────────────

NINE_TEST = ("Hey Test! Choosing a stain color from a small phone screen can be tricky, especially since lighting "
             "and screen settings can change how colors appear. To save you some time and guesswork, we can bring "
             "complimentary wood stain samples to your fence cleaning appointment, so you can compare colors in "
             "your own backyard before making your final selection!")


def _to_nine(db, clock, monkeypatch, *, hosted: bool):
    from services import ghl, project_examples
    from services import sequence_b_blueprint as bp
    monkeypatch.setattr(project_examples, "_public_base", lambda: "https://estimate.example.com")
    monkeypatch.setitem(bp.ASSETS, "stain_samples_photo", {
        **bp.ASSETS["stain_samples_photo"],
        "path": "/followups/test_samples.jpg" if hosted else "", "sha256": "x" if hosted else ""})
    texts = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, message, location_id=None, **kw:
                        texts.append((message, kw.get("attachments"))) or True)
    _seed_blueprint(db, approve=(8,))     # no promotion saved or approved: #9 needs none
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 8
    db.commit()
    due = _due(db, run, 8)
    clock.now = due + timedelta(minutes=1)
    _tick(db, run)
    return run, texts, due


def test_nine_sends_the_samples_photo_with_no_offer_running(db, clock, sends, monkeypatch):
    run, texts, due = _to_nine(db, clock, monkeypatch, hosted=True)
    assert texts == [(NINE_TEST, ["https://estimate.example.com/followups/test_samples.jpg"])]
    from zoneinfo import ZoneInfo
    hou = due.astimezone(ZoneInfo("America/Chicago"))
    assert (hou.hour, hou.minute) in ((10, 0), (11, 0))                       # 10 AM, Sunday 11 AM: unchanged


def test_nine_without_the_photo_sends_the_same_words_once(db, clock, sends, monkeypatch):
    run, texts, _ = _to_nine(db, clock, monkeypatch, hosted=False)
    assert texts == [(NINE_TEST, None)]
    _tick(db, run)                                                             # a second tick sends nothing more
    assert len(texts) == 1


def test_six_sends_this_customers_own_video_code_never_the_bare_page(db, clock, sends):
    # Alan 2026-12-14: a 12/14 #6 text went out as the bare /difference page, so nobody could
    # tell whether that customer opened it. Every #6 send now carries its own ?v= code.
    from database import VideoLink
    _seed_blueprint(db, approve=(5,))
    _live(db)
    db.add(SystemConfig(key="sequence_b_video_url", value="https://estimate.sterlingfencetx.com/difference",
                        updated_at=""))
    db.commit()
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 5
    db.commit()
    clock.now = _due(db, run, 5) + timedelta(minutes=1)
    _tick(db, run)
    texts = [s[2] for s in sends if s[0] == "sms"]
    assert len(texts) == 1
    links = db.query(VideoLink).filter(VideoLink.lead_id == lead.id).all()
    assert len(links) == 1 and links[0].run_id == run.id and links[0].slot == 6
    assert f"https://estimate.sterlingfencetx.com/difference?v={links[0].code}" in texts[0]
    assert lead.id not in texts[0]
