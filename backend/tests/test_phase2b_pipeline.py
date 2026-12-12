"""Phase 2B (2026-12-02): Sterling Sales retarget, six stages, GHL status /
value sync through the durable outbox, send-level restrictions (brief v2
§9), ordinary callbacks never touching the campaign, and every new switch
off by default.

Numbers in test names are the owner brief v2 §15 acceptance-test numbers;
the ones not implemented in this phase are at the bottom, marked PENDING.
GHL is mocked everywhere (the outbox sender is exercised only with fakes);
engine-level checks use the real engine on a local SQLite copy of the seeded
A/B sequences with a fake clock. Synthetic data only.
"""
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from database import (  # noqa: E402
    Lead, Estimate, FollowUpRun, FollowUpEvent, FollowUpStep, FollowUpSequence, SalesOutbox, PaymentReviewItem,
    SystemConfig, TaskFollowUp, ContactRestriction, SalesAuditLog, Sale,
)
from services import pipeline_stages as ps  # noqa: E402
from services import sales_stage as ss  # noqa: E402
from services import sales_flags  # noqa: E402
from services import sales_outbox  # noqa: E402
from services import eligibility  # noqa: E402
from services import followup_engine as fe  # noqa: E402
import services.ghl as ghl  # noqa: E402

# Tuesday 2026-12-01 10:00 Central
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
def ghl_fake(monkeypatch):
    """Every GHL opportunity call recorded; nothing reaches the network."""
    rec = {"create": [], "update": [], "find": [], "fail_update": False, "existing": None}

    def find(loc, pipe, cid):
        rec["find"].append(cid)
        return rec["existing"]

    def create(**k):
        rec["create"].append(k)
        rec["existing"] = "opp-new"
        return "opp-new"

    def update(opp, **k):
        rec["update"].append((opp, k))
        return not rec["fail_update"]

    monkeypatch.setattr(ghl, "find_opportunity_for_contact", find)
    monkeypatch.setattr(ghl, "create_opportunity", create)
    monkeypatch.setattr(ghl, "update_opportunity", update)
    monkeypatch.setattr(ghl, "update_opportunity_stage", lambda *a, **k: pytest.fail("direct stage push"))
    return rec


@pytest.fixture
def real_tasks(monkeypatch):
    """No alert may leave from routing helpers."""
    from services import on_call
    monkeypatch.setattr(on_call, "alert_closers", lambda *a, **k: None, raising=False)


def _lead(db, owner="dashboard", stage="new_lead", **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Test Customer", contact_phone="+15555550100",
                  ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc-1", pipeline_version="v2",
                  status="new", sales_owner=owner, sales_stage=stage, created_at=T0.isoformat())
    fields.update(kw)
    lead = Lead(**fields)
    db.add(lead)
    db.commit()
    return lead


def _on(db, *keys):
    for k in keys:
        SystemConfig.set(db, k, "true")
    db.commit()


# ── retarget + six stages ────────────────────────────────────────────────

def test_sterling_sales_ids_status_map_and_config_overrides(db):
    assert ps.SALES_PIPELINE_ID == "0TusziYXOJvVLQnoSfGv"
    assert [n for _, n in ps.SALES_STAGE_IDS_IN_ORDER] == [
        "New Lead", "Information Needed", "Estimate Presented", "Closed Won", "Closed Lost", "Campaign Completed"]
    assert ps.sales_stage_id(db, "won") == "48024c33-5cb8-429b-bc9c-d860fec1510a"
    assert ps.sales_stage_id(db, "closed_lost") == "ce4257ca-2f24-4b82-833e-c054dcdf2b01"
    assert ps.sales_stage_id(db, "campaign_completed") == "39132e89-cfa3-4555-b0cf-0a33590d780f"
    # the old TOTAL ids are gone, including the mistyped CLOSED JOB one
    import inspect
    src = inspect.getsource(ps)
    assert "xZWVoIlIrV2Dtaa6FCjM" in src.split("TOTAL_PIPELINE_ID =")[0]           # only in the history note
    assert "f3b60bdd-1390-48f5-8481-13389eb244d5" not in src
    assert ps.TOTAL_STAGE_WON == ps.SALES_STAGE_CLOSED_WON
    assert [ps.ghl_status_for(s) for s in ps.SALES_STAGES] == ["open", "open", "open", "won", "lost", "abandoned"]
    assert ps.ABANDONED_STATUS_VERIFIED is False
    SystemConfig.set(db, "sales_pipeline_id", "PIPE-2")
    SystemConfig.set(db, "sales_stage_estimate_sent_id", "STAGE-EP")
    db.commit()
    assert ps.sales_pipeline_id(db) == "PIPE-2" and ps.sales_stage_id(db, "estimate_presented") == "STAGE-EP"


def test_six_stage_rules_aliases_reason_and_terminals(db, ghl_fake):
    lead = _lead(db, stage="new_lead")
    assert ss.transition(db, lead, "estimate_presented", actor="olga") and lead.sales_stage == "estimate_sent"
    assert ss.transition(db, lead, "won", actor="olga") is False                       # payment/override only
    assert ss.transition(db, lead, "closed_lost", actor="olga") is False               # needs a reason
    assert ss.transition(db, lead, "campaign_completed", actor="engine") is True
    assert ss.transition(db, lead, "estimate_sent", actor="olga") is False            # terminal
    l2 = _lead(db, stage="info_needed")
    assert ss.transition(db, l2, "closed_lost", actor="olga", reason="hired_competitor")
    assert l2.sales_stage == "closed" and l2.closed_reason == "hired_competitor"


def test_reopen_needs_a_verified_new_inquiry_and_a_duplicate_never_resets(db, ghl_fake):
    lead = _lead(db, stage="closed", closed_reason="not_interested")
    assert ss.reopen_on_new_inquiry(db, lead, actor="intake", evidence="duplicate_submission") is False
    assert ss.reopen_on_new_inquiry(db, lead, actor="intake", evidence="") is False
    open_lead = _lead(db, stage="estimate_sent")
    assert ss.reopen_on_new_inquiry(db, open_lead, actor="intake", evidence="new_form_submission") is False
    assert open_lead.sales_stage == "estimate_sent"                                   # clock not reset
    assert ss.reopen_on_new_inquiry(db, lead, actor="intake", evidence="new_form_submission") is True
    assert lead.sales_stage == "new_lead"
    dnc = _lead(db, stage="closed", closed_reason="opted_out", do_not_contact=True)
    assert ss.reopen_on_new_inquiry(db, dnc, actor="intake", evidence="new_form_submission") is False   # 51
    assert db.query(PaymentReviewItem).filter_by(kind="reopen_blocked_opt_out").count() == 1


# ── 5 / 6 / 46: Estimate Presented only on a successful send ─────────────

def _seed_send(db):
    from database import Proposal
    lead = _lead(db, id="L")
    db.add(Estimate(id="E", lead_id="L", service_type="fence_staining", status="sent",
                    sent_at="2026-12-01T15:00:00+00:00", tiers='{"essential": 1000, "signature": 1200, "legacy": 1500}'))
    db.add(Proposal(id="P", token="tok12345abcd", estimate_id="E", lead_id="L", status="sent",
                    proposal_version="interactive", pdf_data=None, pdf_page_count=0, created_at="2026-12-01T15:00:00"))
    db.commit()
    return lead


def _bg(db, monkeypatch, sms_ok: bool):
    from api import estimates as E
    import services.eligibility as elig
    import services.opportunity_value as ov
    monkeypatch.setattr(E, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(E, "get_cached_template", lambda: None)
    monkeypatch.setattr(E, "send_sms", lambda cid, msg, loc=None: sms_ok)
    monkeypatch.setattr(E, "add_contact_tag", lambda *a, **k: True)
    monkeypatch.setattr(E, "add_contact_note", lambda *a, **k: "n")
    monkeypatch.setattr(E, "notify_estimate_sent", lambda *a, **k: None)
    monkeypatch.setattr(E, "_alert_team_pipeline_failure", lambda *a, **k: None)
    monkeypatch.setattr(E, "_alert_team_sms_failure", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(ov, "push_signature_price_if_unset", lambda *a, **k: None)
    monkeypatch.setattr(elig, "can_send", lambda *a, **k: (True, "ok"))
    E._approve_estimate_background(proposal_id="P", token="tok12345abcd", estimate_id="E", lead_id="L",
                                   body_field_overrides=None, body_extra_fields=None, send_sms_flag=True,
                                   also_email_flag=False, scheduled_send_at=None, apply_tag=True,
                                   sender_sub="olga")


def test_06_failed_send_is_not_estimate_presented(db, monkeypatch, ghl_fake):
    _seed_send(db)
    _bg(db, monkeypatch, sms_ok=False)
    db.expire_all()
    lead = db.get(Lead, "L")
    assert lead.sales_stage == "new_lead" and not lead.seq_b_anchor_at


def test_05_46_successful_send_presents_once_and_a_requote_moves_the_anchor(db, monkeypatch, ghl_fake):
    _seed_send(db)
    _bg(db, monkeypatch, sms_ok=True)
    db.expire_all()
    lead = db.get(Lead, "L")
    assert lead.sales_stage == "estimate_sent"
    first = lead.seq_b_anchor_at
    assert first and db.get(Estimate, "E").sent_by == "olga"
    lead.seq_b_anchor_at = "2026-08-01T15:00:00+00:00"                          # pretend the first send was long ago
    db.commit()
    ss.mark_estimate_sent(db, lead, actor="alanbonner", estimate_id="E")          # re-quote later
    db.expire_all()
    assert db.get(Lead, "L").seq_b_anchor_at > "2026-08-01T15:00:00+00:00"   # B counts from the latest estimate
    assert db.query(SalesAuditLog).filter_by(lead_id="L", event="stage", to_value="estimate_sent").count() == 1


# ── 36 / 37 / 53: outbox ─────────────────────────────────────────────────

def test_flags_default_off_and_nothing_leaves_the_outbox_with_them_off(db, ghl_fake):
    flags = sales_flags.all_flags(db)
    assert flags["sales_outbox_sender_on"] is False and flags["ghl_opportunity_sync_on"] is False
    assert flags["meta_capi_on"] is False and flags["dashboard_owns_new_leads"] is False
    assert flags["followup_shadow"] is True                                           # unchanged default
    lead = _lead(db)
    ss.transition(db, lead, "info_needed", actor="x")
    assert db.query(SalesOutbox).count() == 1
    assert sales_outbox.process(db) == {"sent": 0, "failed": 0, "dead": 0, "skipped": 0, "enabled": False}
    _on(db, "sales_outbox_sender_on")                                                  # GHL switch still off
    assert sales_outbox.process(db)["skipped"] == 1
    assert ghl_fake["create"] == [] and ghl_fake["update"] == []
    assert db.query(SalesOutbox).one().status == "pending"


def test_ghl_owned_leads_are_never_queued(db, ghl_fake):
    lead = _lead(db, owner="ghl", stage="estimate_sent")
    from services import sale_lifecycle as sl
    sl.record_override(db, lead, actor="alanbonner", reason="r", job_value_cents=100000)
    assert db.query(SalesOutbox).count() == 0


def test_36_stage_status_value_are_independent_fields_and_a_drag_is_not_a_payment(db, ghl_fake):
    from services import sale_lifecycle as sl
    _on(db, "sales_outbox_sender_on", "ghl_opportunity_sync_on")
    lead = _lead(db, stage="estimate_sent", pipeline_version="v3", ghl_opportunity_id="opp-1", deal_owner="olga")
    sl.record_override(db, lead, actor="alanbonner", reason="signed", job_value_cents=280000)
    sales_outbox.process(db)
    opp, k = ghl_fake["update"][-1]
    assert opp == "opp-1" and k["stage_id"] == ps.SALES_STAGE_CLOSED_WON and k["status"] == "won"
    assert k["monetary_value"] == 2800.0 and k["pipeline_id"] == ps.SALES_PIPELINE_ID
    # someone drags another card to Closed Won in GHL: not a sale
    other = _lead(db, stage="estimate_sent", pipeline_version="v3", ghl_opportunity_id="opp-2")
    assert ss.observe_ghl_stage(db, other, ps.SALES_STAGE_CLOSED_WON) == "won"
    db.commit()
    db.expire_all()
    assert db.get(Lead, other.id).sales_stage == "estimate_sent"
    assert db.query(Sale).filter_by(lead_id=other.id).count() == 0
    item = db.query(PaymentReviewItem).filter_by(kind="ghl_stage_conflict").one()
    assert "not a sale" in json.loads(item.detail)["note"]


def test_37_53_ghl_failure_retry_and_crash_replay_never_lose_or_duplicate(db, ghl_fake):
    from services import sale_lifecycle as sl
    _on(db, "sales_outbox_sender_on", "ghl_opportunity_sync_on")
    lead = _lead(db, stage="estimate_sent")
    sl.record_override(db, lead, actor="alanbonner", reason="signed", job_value_cents=150000)
    ghl_fake["fail_update"] = True                       # card created, then the update fails ("crash")
    out = sales_outbox.process(db)
    assert out["failed"] == 1 and len(ghl_fake["create"]) == 1
    row = db.query(SalesOutbox).filter_by(kind="ghl_opportunity_sync").one()
    assert row.status == "failed" and row.attempts == 1 and row.next_attempt_at > datetime.now(timezone.utc).isoformat()
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 1                     # local sale intact
    # a "restart" that forgot the new opp id: the find-before-create stops a 2nd card
    db.get(Lead, lead.id).sales_opp_id = ""
    db.commit()
    ghl_fake["fail_update"] = False
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    assert sales_outbox.process(db, now=later)["sent"] == 1
    assert len(ghl_fake["create"]) == 1 and ghl_fake["update"][-1][0] == "opp-new"
    # replaying the same state sends nothing new
    sales_outbox.enqueue_opportunity_sync(db, db.get(Lead, lead.id), reason="replay")
    db.commit()
    assert db.query(SalesOutbox).filter_by(kind="ghl_opportunity_sync").one().status == "sent"
    assert db.query(SalesOutbox).count() == 1


def test_outbox_dead_letter_after_max_attempts_goes_to_review(db, ghl_fake):
    _on(db, "sales_outbox_sender_on", "ghl_opportunity_sync_on")
    lead = _lead(db, stage="new_lead")
    ss.transition(db, lead, "info_needed", actor="x")
    ghl_fake["fail_update"] = True
    t = datetime.now(timezone.utc)
    for i in range(sales_outbox.MAX_ATTEMPTS):
        sales_outbox.process(db, now=t + timedelta(days=i + 1))
    assert db.query(SalesOutbox).one().status == "dead"
    assert db.query(PaymentReviewItem).filter_by(kind="ghl_sync_dead").count() == 1


def test_poller_b_never_picks_sterling_sales_by_name(monkeypatch):
    from services import poller
    pipelines = [
        {"id": ps.SALES_PIPELINE_ID, "name": "Sterling Sales", "stages": [{"id": "s1", "name": "New Lead"}]},
        {"id": "ZSoj", "name": "FENCE STAINING NEW AUTOMATION FLOW", "stages": [{"id": "a1", "name": "New Lead"}]},
        {"id": "QSiq", "name": "STERLING", "stages": [{"id": "b1", "name": "New Lead"}]},
    ]
    monkeypatch.setattr(poller, "get_pipelines", lambda loc: pipelines)
    assert poller._find_pipeline_and_stages("loc", poller._CFG_B)[0] == "QSiq"
    assert poller._find_pipeline_and_stages("loc", poller._CFG_A)[0] == "ZSoj"
    assert poller._find_pipeline_and_stages("loc", poller._CFG_TOTAL)[0] == ps.SALES_PIPELINE_ID


# ── campaigns: engine-level with a fake clock ────────────────────────────

def _seed(db):
    from services.sequence_seed import seed_sterling_sequences
    from _legacy_b_fixture import TEXTS_B  # engine mechanics on a plain-text B
    out = seed_sterling_sequences(db, b_texts=TEXTS_B)
    for fam in ("A", "B"):
        for st in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out[fam]["id"]).all():
            st.enabled = True
            st.approved_at = T0.isoformat()
    db.commit()
    return out


@pytest.fixture
def sends(monkeypatch):
    calls = []
    monkeypatch.setattr(ghl, "send_sms", lambda cid, msg, location_id=None, **k: calls.append(("sms", cid)) or True)
    monkeypatch.setattr(ghl, "send_email", lambda *a, **k: calls.append(("email",)) or True)
    monkeypatch.setattr(ghl, "send_via_provider", lambda **k: (True, "m1", ""))
    monkeypatch.setattr(fe, "send_sms", lambda *a, **k: True)
    return calls


def _b_run(db, lead, anchor=T0):
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=anchor.isoformat(), mode="shadow")
    assert run is not None
    return run


def _schedule(db, run):
    seq = db.get(FollowUpSequence, run.sequence_id)
    steps = fe._family_steps(db, seq.id)
    return [(r["position"], r["kind"], r["due_at"]) for r in fe.family_schedule(run, steps, seq)]


def test_09_10_11_54_ordinary_callbacks_are_extra_tasks_and_never_touch_b(db, clock, sends, real_tasks):
    from services import sales_tasks
    _seed(db)
    james = _lead(db, stage="estimate_sent")
    john = _lead(db, stage="estimate_sent")
    rj, rn = _b_run(db, james), _b_run(db, john)
    before = _schedule(db, rn)
    # John answers, asks for a Thursday callback (an ordinary promise, not a restriction)
    sales_tasks.create_task(db, john.id, "promised_callback", assigned_to="Geoconda",
                            due_at=(T0 + timedelta(days=2)).isoformat(), note="call Thursday")
    db.commit()
    db.expire_all()
    rn = db.get(FollowUpRun, rn.id)
    rj = db.get(FollowUpRun, rj.id)
    assert (rn.status, rn.deferred_until, rn.anchor_at) == ("active", "", rj.anchor_at)     # 9
    assert _schedule(db, rn) == _schedule(db, rj) == before                                  # 54
    assert rn.sequence_id == rj.sequence_id
    for who in (james, john):
        assert eligibility.can_send(db, db.get(Lead, who.id), "sms", now=T0 + timedelta(hours=2)) == (True, "ok")
    # the callback happens, still thinking (10), asks for another (11): B unchanged
    t = db.query(TaskFollowUp).filter_by(lead_id=john.id, kind="promised_callback").one()
    sales_tasks.finish_task(db, t, "talked_not_now")
    sales_tasks.create_task(db, john.id, "promised_callback", due_at=(T0 + timedelta(days=5)).isoformat())
    db.commit()
    assert _schedule(db, db.get(FollowUpRun, rn.id)) == before
    assert db.get(FollowUpRun, rn.id).status == "active"


def test_41_explicit_no_contact_until_monday_is_send_level_no_reset_no_burst(db, clock, sends, real_tasks):
    from services import contact_restrictions as cr
    _seed(db)
    lead = _lead(db, stage="estimate_sent")
    run = _b_run(db, lead)
    before = _schedule(db, run)
    monday = T0 + timedelta(days=6)
    r = cr.record_no_contact_until(db, lead, monday.isoformat(), actor="Geoconda",
                                   reason="asked: don't contact me until Monday", source="call",
                                   starts_at=T0.isoformat())
    assert eligibility.can_send(db, lead, "sms", now=T0 + timedelta(days=1, hours=1))[1] == "restricted"
    assert eligibility.can_send(db, lead, "sms", now=T0 + timedelta(days=1, hours=1), automated=False) == (True, "ok")
    # advance the engine day by day through the restriction
    for d in range(1, 7):
        clock.now = T0 + timedelta(days=d, hours=1)
        db.expire_all()
        fe._SENT_THIS_TICK.clear()
        fe._advance_family_run(db, db.get(FollowUpRun, run.id))
        db.commit()
    db.expire_all()
    run = db.get(FollowUpRun, run.id)
    assert run.anchor_at == T0.isoformat() and _schedule(db, run) == before                # calendar unchanged
    ev = db.query(FollowUpEvent).filter(FollowUpEvent.run_id == run.id,
                                        FollowUpEvent.outcome == "blocked_ineligible:restricted").all()
    assert ev, "each suppressed touch is recorded"
    assert not [e for e in db.query(FollowUpEvent).filter_by(run_id=run.id).all() if e.outcome in ("shadow", "sent")]
    # the period ends: the agreed human reconnect comes first
    after = monday + timedelta(hours=2)
    assert eligibility.can_send(db, lead, "sms", now=after)[1] == "awaiting_reconnect"
    task = db.get(TaskFollowUp, r.reconnect_task_id)
    task.status = "done"
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=after)[1] in ("ok", "daily_cap")
    # no catch-up burst: at most one touch on the next tick
    clock.now = after
    fe._SENT_THIS_TICK.clear()
    fe._advance_family_run(db, db.get(FollowUpRun, run.id))
    db.commit()
    shadow_after = [e for e in db.query(FollowUpEvent).filter_by(run_id=run.id).all()
                    if e.outcome == "shadow" and e.created_at >= monday.isoformat()]
    assert len(shadow_after) <= 1


def test_asked_to_wait_outcome_records_a_restriction_and_never_defers_the_run(db, clock, sends, real_tasks,
                                                                                 monkeypatch):
    from api import sales_tasks as api_st
    from database import User
    monkeypatch.setattr(api_st, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    _seed(db)
    db.add(User(id=str(uuid.uuid4()), username="Geoconda", display_name="Lilly", role="va",
                password_hash="x", followup_specialist=True))
    lead = _lead(db, stage="estimate_sent")
    run = _b_run(db, lead)
    task = TaskFollowUp(id=str(uuid.uuid4()), lead_id=lead.id, kind="followup_touch", status="pending",
                        assigned_to="Geoconda", created_at=T0.isoformat())
    db.add(task)
    db.commit()
    out = api_st.task_outcome(task.id, api_st.OutcomeIn(outcome="deferred",
                                                        defer_until=(T0 + timedelta(days=30)).isoformat()),
                              user={"sub": "Geoconda", "name": "Lilly", "role": "va"})
    assert out["engine_deferred"] is False and out["restriction_id"]
    db.expire_all()
    run = db.get(FollowUpRun, run.id)
    assert run.status == "active" and run.deferred_until == ""
    assert db.query(ContactRestriction).filter_by(lead_id=lead.id).one().source == "task_outcome:deferred"


def test_44_45_booking_invite_and_ordinary_reply_never_pause_b(db, clock, sends, real_tasks, monkeypatch):
    from database import Booking
    from services import sales_tasks
    monkeypatch.setattr(sales_tasks, "route_to_closer", lambda db_, lead, **k: sales_tasks.create_task(
        db_, lead.id, "closer_handback"))
    _seed(db)
    lead = _lead(db, stage="estimate_sent")
    run = _b_run(db, lead)
    before = _schedule(db, run)
    db.add(Booking(token=uuid.uuid4().hex, lead_id=lead.id, status="held", date="2026-12-12", tier="signature",
                   created_at=T0.isoformat()))
    db.commit()
    assert eligibility.is_paid(db, lead) is False and lead.sales_stage == "estimate_sent"   # 44
    fe.on_inbound_message(db, lead, "how much for the front too?", message_id="m1")        # 45
    db.expire_all()
    run = db.get(FollowUpRun, run.id)
    assert run.status == "active" and _schedule(db, run) == before
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id).count() == 1


def test_13_opt_out_suppresses_immediately_and_is_not_re_enrolled(db, clock, sends, real_tasks):
    _seed(db)
    lead = _lead(db, stage="estimate_sent")
    run = _b_run(db, lead)
    fe.on_inbound_message(db, lead, "STOP", message_id="m-stop")
    db.expire_all()
    assert db.get(FollowUpRun, run.id).status == "stopped"
    lead = db.get(Lead, lead.id)
    assert eligibility.can_send(db, lead, "sms", now=T0)[1] == "dnc"
    assert fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat()) is None


def test_38_historical_paying_customer_never_enrolled_in_b(db, clock, real_tasks):
    _seed(db)
    paid = _lead(db, stage="estimate_sent", deposit_status="paid", deposit_paid_at="2026-09-01T00:00:00+00:00")
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=paid.id, status="sent", sent_at="2026-11-01T00:00:00+00:00",
                    tiers="{}"))
    db.commit()
    assert ss.enroll_due_b(db, now=T0) == []
    assert db.query(FollowUpRun).filter_by(lead_id=paid.id).count() == 0


def test_39_finished_campaign_is_campaign_completed_with_no_restart(db, clock, sends, real_tasks):
    SystemConfig.set(db, "followup_shadow", "false")
    db.commit()
    seq = FollowUpSequence(id=str(uuid.uuid4()), name="B test", family="B", version=9, active=True,
                           created_at=T0.isoformat())
    db.add(seq)
    db.commit()
    lead = _lead(db, stage="estimate_sent")
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="live")
    fe._advance_family_run(db, run)
    db.commit()
    db.expire_all()
    assert db.get(FollowUpRun, run.id).status == "completed"
    lead = db.get(Lead, lead.id)
    assert lead.sales_stage == "campaign_completed"
    assert eligibility.can_send(db, lead, "sms", now=T0)[1] == "completed"
    assert ss.enroll_due_b(db, now=T0 + timedelta(days=2)) == []


def test_52_sequence_a_hands_over_only_after_a_real_estimate(db, clock, real_tasks, monkeypatch):
    _seed(db)
    lead = _lead(db, stage="new_lead")
    ss.transition(db, lead, "info_needed", actor="olga")
    a = db.query(FollowUpRun).filter_by(lead_id=lead.id, family="A").one()
    assert a.status == "active"
    assert ss.enroll_due_b(db, now=T0 + timedelta(days=1)) == []                        # no estimate yet
    ss.mark_estimate_sent(db, lead, actor="olga")
    db.expire_all()
    assert db.get(FollowUpRun, a.id).status == "stopped"
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"


# ── PENDING (not implemented in Phase 2A/2B; specified for 2C/3) ─────────

PENDING = {
    "01": "one canonical opportunity + immediate task on intake (routing switch on) - 2C",
    "02": "duplicate Facebook submission dedupe across intake paths - 2C",
    "03_04": "Information Needed vs Estimate Needed task split - 2C",
    "07_08": "B content/cadence for Customer 2 and 3 (same B) - schedules pending owner approval",
    "12": "active-live-conversation send guard (bounded window) - policy pending approval",
    "33_34_35": "Lilly closes without hand-back / claims / concurrent claim - 2C (claim atomicity exists)",
    "42_43_57_58_59": "callback escalation + collision merge rule - pending approval",
    "55_56_60_to_72": "Section 18 objection/maintenance scaffold - separate workstream",
}


@pytest.mark.skip(reason="PENDING: " + "; ".join(f"{k}: {v}" for k, v in PENDING.items()))
def test_pending_acceptance_scenarios():
    pass


def test_reconnect_task_never_merges_into_an_unrelated_promised_callback(db, clock, real_tasks):
    """A no-contact reconnect is its own task kind, so a pending ordinary
    call-back (different day, different reason) is left alone."""
    from services import contact_restrictions as cr, sales_tasks
    lead = _lead(db, stage="estimate_sent")
    cb = sales_tasks.create_task(db, lead.id, "promised_callback", assigned_to="Geoconda",
                                 due_at=(T0 + timedelta(days=2)).isoformat(), note="call Thursday")
    db.commit()
    r = cr.record_no_contact_until(db, lead, (T0 + timedelta(days=30)).isoformat(), actor="olga",
                                   reason="travelling", source="call", starts_at=T0.isoformat())
    assert r.reconnect_task_id and r.reconnect_task_id != cb.id
    recon = db.get(TaskFollowUp, r.reconnect_task_id)
    assert recon.kind == "agreed_reconnect" and recon.due_at.startswith((T0 + timedelta(days=30)).date().isoformat())
    db.refresh(cb)
    assert cb.status == "pending" and cb.due_at.startswith((T0 + timedelta(days=2)).date().isoformat())
