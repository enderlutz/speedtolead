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
    assert "Sterling" in body and body.endswith("Reply STOP to opt out")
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
    assert sends[0][2].endswith("Reply STOP to opt out")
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
    assert run.next_due_at == datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc).isoformat()  # 8 AM Central
    clock.now = datetime(2026, 12, 3, 14, 5, tzinfo=timezone.utc)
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


def test_stale_blueprint_step_is_blocked_never_sent(db, clock, sends):
    out = _seed_blueprint(db, approve=(0,))
    st = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out["B"]["id"],
                                       FollowUpStep.position == 0).one()
    ref = json.loads(st.variants)
    ref["_blueprint"]["fingerprint"] = "0000000000000000"     # saved from an older copy
    st.variants = json.dumps(ref)
    db.commit()
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    clock.now = _due(db, run, 0) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.outcome == "blocked_unapproved"]
    assert ev and ev[0]["reason"] == "blueprint_changed"


def test_picture_text_steps_wait(db, clock, sends):
    _seed_blueprint(db, approve=(4,))         # #5 testimonial picture text
    _live(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    run.current_step = 4
    db.commit()
    clock.now = _due(db, run, 4) + timedelta(minutes=1)
    _tick(db, run)
    assert sends == []
    ev = [json.loads(e.payload) for e in _events(db, run.id) if e.outcome == "blocked_unapproved"]
    assert ev and ev[-1]["reason"] == "picture_text_not_wired"


def test_city_from_address():
    from services.sequence_b_live import city_from_address
    assert city_from_address("123 Oak St, Cypress, TX 77429") == "Cypress"
    assert city_from_address("123 Oak St") == ""
