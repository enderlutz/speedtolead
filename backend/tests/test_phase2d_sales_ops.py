"""Phase 2D (2026-12-02): sales action queue, channel preferences, estimate
versions / quality checks / corrections, final-invoice-paid => Won, value
separation, the two-day call consolidation rule and project examples.

Every new behaviour is behind a sales_flags switch that defaults OFF (or is
read-only); each switch is tested off and on. GHL, Stripe and QuickBooks are
never reached (conftest stubs + local fakes). Synthetic data only: no real
customer names, phones or addresses.
"""
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from database import (  # noqa: E402
    Lead, Estimate, Message, PayLink, Proposal, Sale, SalePayment, SystemConfig, TaskFollowUp, Contact,
    ContactRestriction, PaymentReviewItem, ScheduledJob, EstimateVersion, ProjectExample, SalesAuditLog,
    EstimateCorrectionRequest, FollowUpRun, FollowUpEvent, FollowUpStep, FollowUpSequence,
)
from services import sales_flags  # noqa: E402
from services import eligibility  # noqa: E402
from services import sale_lifecycle as sl  # noqa: E402
from services import sales_tasks as st  # noqa: E402
from services import contact_restrictions as cr  # noqa: E402
from services import estimate_quality as eq  # noqa: E402
from services import project_examples as pe  # noqa: E402
from services import sales_action_queue as saq  # noqa: E402
import services.ghl as ghl  # noqa: E402

# Tuesday 2026-12-01 10:00 Central
T0 = datetime(2026, 12, 1, 16, 0, tzinfo=timezone.utc)
STAFF = {"sub": "alanbonner", "name": "Alan", "role": "admin"}
VA = {"sub": "Geoconda", "name": "Geoconda", "role": "va"}

NEW_FLAGS = ("channel_prefs_on", "estimate_versions_on", "estimate_quality_block_on", "estimate_corrections_on",
             "final_payment_won_on", "call_consolidation_on", "project_examples_on",
             "project_examples_price_band_on")


@pytest.fixture(autouse=True)
def quiet(monkeypatch, db):
    """One shared session for the endpoints; no GHL, no alerts, no booking."""
    import api.booking
    from services import after_pay_hooks as hooks, on_call
    from api import sales_ops, sales_tasks as sta, estimates as ests
    monkeypatch.setattr(api.booking, "on_deposit_paid", lambda lead_id: None)
    monkeypatch.setattr(hooks, "alert_alan", lambda text: None)
    monkeypatch.setattr(on_call, "alert_closers", lambda *a, **k: None, raising=False)
    for mod in (sales_ops, sta, ests):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    for name in ("send_sms", "send_email", "update_opportunity", "create_opportunity", "find_opportunity_for_contact"):
        if hasattr(ghl, name):
            monkeypatch.setattr(ghl, name, lambda *a, **k: pytest.fail("GHL must not be called"))
    yield
    db.rollback()       # db.close is patched out above: never leave a write lock behind


def _lead(db, **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Test Customer", contact_phone="+15555550100",
                  ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc-1", pipeline_version="v2",
                  status="sent", sales_owner="dashboard", sales_stage="estimate_sent",
                  address="100 Example Way, Testville TX 77000", zip_code="77000",
                  created_at=T0.isoformat())
    fields.update(kw)
    lead = Lead(**fields)
    db.add(lead)
    db.commit()
    return lead


def _on(db, *keys, value="true"):
    for k in keys:
        SystemConfig.set(db, k, value)
    db.commit()


def _msg(db, lead, direction, body, at, mtype="SMS"):
    db.add(Message(id=str(uuid.uuid4()), lead_id=lead.id, ghl_contact_id=lead.ghl_contact_id,
                   direction=direction, body=body, message_type=mtype, created_at=at.isoformat()))
    db.commit()


def _estimate(db, lead, *, sqft=1000.0, tiers=(1500, 1800, 2400), sides=("back", "left"), status="pending",
              address=None, **kw):
    inputs = {"fence_sides": list(sides), "_sqft": sqft}
    if address is not None:
        inputs["address"] = address
    est = Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status=status, inputs=json.dumps(inputs),
                   tiers=json.dumps(dict(zip(("essential", "signature", "legacy"), tiers))),
                   estimate_low=tiers[1], estimate_high=tiers[1], created_at=T0.isoformat(), **kw)
    db.add(est)
    db.commit()
    return est


def _set_estimate(db, est, *, sqft=None, tiers=None):
    inputs = json.loads(est.inputs)
    if sqft is not None:
        inputs["_sqft"] = sqft
    est.inputs = json.dumps(inputs)
    if tiers is not None:
        est.tiers = json.dumps(dict(zip(("essential", "signature", "legacy"), tiers)))
    db.commit()


def _codes(ws):
    return {w["code"] for w in ws}


def _queue(db, now=None, **kw):
    return saq.build_queue(db, now=now or T0, **kw)


def _row(rows, lead, typ):
    return next((r for r in rows if r["lead_id"] == lead.id and r["type"] == typ), None)


# ── switches ─────────────────────────────────────────────────────────────

def test_every_new_switch_ships_off(db):
    flags = sales_flags.all_flags(db)
    for k in NEW_FLAGS:
        assert flags[k] is False, k
    assert sales_flags.number(db, sales_flags.CALL_CONSOLIDATION_DAYS, 2.0) == 2.0


def test_every_new_endpoint_requires_staff():
    from api import sales_ops
    from api.auth import require_staff
    routes = [r for r in sales_ops.router.routes if hasattr(r, "dependant")]
    assert len(routes) >= 15
    for r in routes:
        deps = [d.call for d in r.dependant.dependencies]
        assert require_staff in deps, r.path


# ── 1. sales action queue ────────────────────────────────────────────────

def test_queue_unanswered_question_after_n_hours_only_when_nobody_replied(db):
    waiting = _lead(db)
    replied = _lead(db)
    fresh = _lead(db)
    _msg(db, waiting, "inbound", "Do you do cedar?", T0 - timedelta(hours=3))
    _msg(db, replied, "inbound", "Do you do cedar?", T0 - timedelta(hours=5))
    _msg(db, replied, "outbound", "Yes we do", T0 - timedelta(hours=4))
    _msg(db, fresh, "inbound", "Hello?", T0 - timedelta(minutes=30))
    rows = _queue(db)
    r = _row(rows, waiting, "unanswered_question")
    assert r and "question" in r["reason"] and r["age_text"] == "3 h" and r["suggested_action"] == "text"
    assert _row(rows, replied, "unanswered_question") is None
    assert _row(rows, fresh, "unanswered_question") is None


def test_queue_buying_signals_and_pay_questions(db):
    buyer = _lead(db)
    payer = _lead(db)
    paid = _lead(db, deposit_status="paid", deposit_paid_at=(T0 - timedelta(days=1)).isoformat())
    _msg(db, buyer, "inbound", "Signature looks good, go ahead for Tuesday", T0 - timedelta(hours=1))
    _msg(db, payer, "inbound", "How do I pay the deposit? Can I use Zelle", T0 - timedelta(hours=1))
    _msg(db, paid, "inbound", "Go ahead with Tuesday", T0 - timedelta(hours=1))
    rows = _queue(db)
    b = _row(rows, buyer, "buying_signal")
    assert b and "a date" in b["reason"] and "a package" in b["reason"] and "go ahead" in b["reason"]
    assert _row(rows, payer, "payment_assistance") is not None
    assert _row(rows, payer, "buying_signal") is None
    assert _row(rows, paid, "buying_signal") is None          # money on record: not a buying signal


def test_queue_payment_assistance_from_pay_links_and_failed_payments(db):
    stuck = _lead(db)
    viewed = _lead(db)
    failed = _lead(db)
    db.add(PayLink(token=f"t-{uuid.uuid4().hex[:8]}", lead_id=stuck.id, kind="deposit", amount_cents=25000,
                   status="open", answers="{}", checkout_started_at=(T0 - timedelta(hours=1)).isoformat()))
    db.add(PayLink(token=f"t-{uuid.uuid4().hex[:8]}", lead_id=viewed.id, kind="deposit", amount_cents=25000,
                   status="open", answers="{}", first_viewed_at=(T0 - timedelta(hours=6)).isoformat()))
    db.add(PayLink(token=f"t-{uuid.uuid4().hex[:8]}", lead_id=viewed.id, kind="deposit", amount_cents=25000,
                   status="paid", answers="{}", checkout_started_at=(T0 - timedelta(hours=6)).isoformat()))
    db.commit()
    sl.record_payment(db, failed, source="stripe", payment_key="stripe_session:cs_f", kind="deposit",
                      amount_cents=25000, status="failed")
    rows = _queue(db)
    assert "didn't finish" in _row(rows, stuck, "payment_assistance")["reason"]
    assert "Opened" in _row(rows, viewed, "payment_assistance")["reason"]
    assert "failed" in _row(rows, failed, "payment_assistance")["reason"]


def test_queue_due_callbacks_reconnects_and_corrections(db):
    due = _lead(db)
    later = _lead(db)
    wrong = _lead(db)
    asked = _lead(db)
    st.create_task(db, due.id, "promised_callback", assigned_to="olga",
                   due_at=(T0 - timedelta(minutes=10)).isoformat(), note="call after work")
    st.create_task(db, later.id, "promised_callback", due_at=(T0 + timedelta(days=1)).isoformat())
    db.commit()
    _msg(db, wrong, "inbound", "That's the wrong house, we are on the corner", T0 - timedelta(hours=1))
    est = _estimate(db, asked)
    db.add(EstimateCorrectionRequest(id=str(uuid.uuid4()), estimate_id=est.id, lead_id=asked.id,
                                     text="we only have the back side", requested_at=T0.isoformat()))
    db.commit()
    rows = _queue(db)
    r = _row(rows, due, "promised_callback")
    assert r and r["assignee"] == "olga" and r["suggested_action"] == "call"
    assert _row(rows, later, "promised_callback") is None
    assert _row(rows, wrong, "estimate_correction") is not None
    assert _row(rows, asked, "estimate_correction") is not None


def test_queue_greys_do_not_contact_and_never_suggests_a_blocked_channel(db):
    stop = _lead(db, do_not_contact=True)
    texts_only = _lead(db)
    cr.record_preference(db, texts_only, "text_only", actor="olga", reason="said texts only")
    for lead in (stop, texts_only):
        st.create_task(db, lead.id, "promised_callback", due_at=(T0 - timedelta(hours=1)).isoformat())
    db.commit()
    rows = _queue(db, now=datetime.now(timezone.utc))
    s = _row(rows, stop, "promised_callback")
    assert s["blocked"] is True and s["suggested_action"] == "" and "STOP" in s["blocked_reason"]
    t = _row(rows, texts_only, "promised_callback")
    assert t["blocked"] is False and t["suggested_action"] == "text"
    assert rows[-1]["blocked"] is True                                   # greyed rows sink to the bottom
    assert _row(_queue(db, now=datetime.now(timezone.utc), include_blocked=False), stop, "promised_callback") is None


def test_queue_is_ranked_by_the_priority_constant_and_is_read_only(db):
    a, b = _lead(db), _lead(db)
    _msg(db, a, "inbound", "anyone there", T0 - timedelta(hours=9))
    _msg(db, b, "inbound", "how do I pay", T0 - timedelta(hours=3))
    before = (db.query(TaskFollowUp).count(), db.query(SalesAuditLog).count(), db.query(ContactRestriction).count())
    rows = _queue(db)
    types = [r["type"] for r in rows if r["lead_id"] in (a.id, b.id)]
    assert types.index("payment_assistance") < types.index("unanswered_question")
    assert saq.PRIORITY_ORDER[0] == "payment_assistance"
    assert (db.query(TaskFollowUp).count(), db.query(SalesAuditLog).count(),
            db.query(ContactRestriction).count()) == before


def test_queue_endpoint(db):
    from api import sales_ops
    lead = _lead(db)
    _msg(db, lead, "inbound", "call me please", datetime.now(timezone.utc) - timedelta(hours=1))
    out = sales_ops.sales_action_queue(include_blocked=True, limit=50, user=STAFF)
    assert out["priority_order"] == list(saq.PRIORITY_ORDER)
    assert any(r["lead_id"] == lead.id and r["type"] == "buying_signal" for r in out["rows"])


# ── 7. channel preferences & restrictions ────────────────────────────────

# Restrictions start when they are recorded (real time), so channel checks
# use a fixed FUTURE weekday inside the send window: Tue 2027-01-05 11 AM Central.
NOON = datetime(2027, 1, 5, 17, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("pref,blocked,open_", [
    ("text_only", {"email", "call"}, {"sms"}),
    ("email_only", {"sms", "call"}, {"email"}),
    ("no_calls", {"call"}, {"sms", "email"}),
    ("no_texts", {"sms"}, {"email", "call"}),
    ("stop", {"sms", "email", "call"}, set()),
])
def test_each_preference_blocks_exactly_its_channels(db, pref, blocked, open_):
    lead = _lead(db, sales_stage="estimate_sent", contact_email="someone@example.com")
    cr.record_preference(db, lead, pref, actor="olga", reason=f"customer: {pref}")
    for ch in blocked:
        ok, why = eligibility.can_send(db, lead, ch, now=NOON)
        assert not ok and why in ("restricted", "dnc"), (pref, ch, why)
    for ch in open_:
        assert eligibility.can_send(db, lead, ch, now=NOON) == (True, "ok"), (pref, ch)
    cs = cr.channel_status(db, lead, NOON)
    assert {c for c in ("sms", "email", "call") if not cs[c]["allowed"]} == blocked
    if pref == "stop":
        assert db.get(Lead, lead.id).do_not_contact is True and cs["no_contact"]


def test_preferences_are_recorded_once(db):
    lead = _lead(db)
    a = cr.record_preference(db, lead, "no_calls", actor="olga")
    b = cr.record_preference(db, lead, "no_calls", actor="olga")
    assert a.id == b.id and db.query(ContactRestriction).filter_by(lead_id=lead.id).count() == 1
    with pytest.raises(ValueError):
        cr.record_preference(db, lead, "carrier_pigeon", actor="olga")


def test_no_contact_until_blocks_everything_then_waits_for_the_reconnect(db):
    lead = _lead(db, contact_email="someone@example.com")
    until = NOON + timedelta(days=3)
    r = cr.record_preference(db, lead, "no_contact_until", actor="olga", until=until.isoformat())
    for ch in ("sms", "email", "call"):
        assert eligibility.can_send(db, lead, ch, now=NOON + timedelta(days=1))[1] == "restricted"
    assert eligibility.can_send(db, lead, "sms", now=until + timedelta(hours=1))[1] == "awaiting_reconnect"
    assert db.get(TaskFollowUp, r.reconnect_task_id).kind == "agreed_reconnect"


def test_person_sent_messages_honour_preferences_only_with_the_switch(db):
    lead = _lead(db)
    cr.record_preference(db, lead, "no_texts", actor="olga")
    assert eligibility.can_send(db, lead, "sms", now=NOON, automated=False) == (True, "ok")
    _on(db, "channel_prefs_on")
    assert eligibility.can_send(db, lead, "sms", now=NOON, automated=False) == (False, "restricted")
    assert eligibility.can_send(db, lead, "call", now=NOON, automated=False) == (True, "ok")


def test_daily_cap_still_applies_after_preferences(db):
    lead = _lead(db, contact_email="someone@example.com")
    cr.record_preference(db, lead, "no_calls", actor="olga")
    run = FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id="s", status="active", family="B",
                      started_at=T0.isoformat())
    db.add(run)
    db.add(FollowUpEvent(id=str(uuid.uuid4()), run_id=run.id, event_type="step_sent", payload="{}",
                         outcome="sent", created_at=(NOON - timedelta(minutes=5)).isoformat()))
    db.commit()
    assert eligibility.can_send(db, lead, "sms", now=NOON) == (False, "daily_cap")
    assert eligibility.can_send(db, lead, "call", now=NOON) == (False, "restricted")


def test_ghl_dnd_and_tags_map_into_restrictions_without_any_ghl_call(db):
    lead = _lead(db, contact_email="someone@example.com")
    c = Contact(id=str(uuid.uuid4()), ghl_contact_id=lead.ghl_contact_id, dnd_sms=False, dnd=False,
                tags_json=json.dumps(["Text Only", "estimate sent"]))
    db.add(c)
    staff_row = cr.record_preference(db, lead, "no_email", actor="olga")
    out = cr.sync_from_ghl_mirror(db, lead)
    assert out["added"] == ["ghl:channel_only:sms"]
    assert eligibility.can_send(db, lead, "call", now=NOON)[1] == "restricted"
    assert cr.sync_from_ghl_mirror(db, lead) == {"added": [], "removed": []}          # idempotent
    c.tags_json = json.dumps(["do-not-call"])
    c.dnd_sms = True
    db.commit()
    out = cr.sync_from_ghl_mirror(db, lead)
    assert set(out["added"]) == {"ghl:channel_block:call", "ghl:channel_block:sms"}
    assert out["removed"] == ["ghl:channel_only:sms"]
    assert db.get(ContactRestriction, staff_row.id).status == "active"              # staff rows untouched
    assert db.get(Lead, lead.id).do_not_contact is False                            # never flips STOP
    c.tags_json, c.dnd_sms, c.dnd = "[]", False, True
    db.commit()
    cr.sync_from_ghl_mirror(db, lead)
    assert cr.channel_status(db, lead, NOON)["no_contact"] is True


def test_channel_preference_endpoint_is_off_by_default(db):
    from api import sales_ops
    lead = _lead(db)
    with pytest.raises(HTTPException) as e:
        sales_ops.set_channel_preference(lead.id, sales_ops.PreferenceIn(preference="no_calls"), user=STAFF)
    assert e.value.status_code == 404
    _on(db, "channel_prefs_on")
    out = sales_ops.set_channel_preference(lead.id, sales_ops.PreferenceIn(preference="no_calls"), user=STAFF)
    assert out["status"]["call"]["allowed"] is False
    status = sales_ops.lead_channel_status(lead.id, user=STAFF)
    assert status["restrictions"][0]["kind"] == "channel_block"


# ── 8. estimate versions, quality checks, corrections ────────────────────

def test_versions_record_only_with_the_switch(db):
    lead = _lead(db)
    est = _estimate(db, lead)
    eq.snapshot_if_on(db, est, actor="olga", reason="saved")
    assert db.query(EstimateVersion).count() == 0
    _on(db, "estimate_versions_on")
    eq.snapshot_if_on(db, est, actor="olga", reason="saved")
    _set_estimate(db, est, sqft=1200, tiers=(1700, 2000, 2700))
    eq.snapshot_if_on(db, est, actor="olga", reason="saved")
    vs = eq.versions(db, estimate_id=est.id)
    assert [v["version_no"] for v in vs] == [1, 2]
    assert vs[0]["sqft"] == 1000 and vs[1]["tiers"]["signature"] == 2000 and vs[1]["sides"] == ["back", "left"]
    assert vs[0]["actor"] == "olga" and vs[0]["reason"] == "saved"


def test_sent_hook_and_breakdown_edit_hook_snapshot_without_changing_the_estimate(db, monkeypatch):
    from api import estimates as ests
    _on(db, "estimate_versions_on")
    lead = _lead(db)
    est = _estimate(db, lead, status="sent")
    before = (est.tiers, est.inputs, est.status)
    ests._sales_stage_estimate_sent(db, lead, {"sub": "olga"}, est.id)
    v = db.query(EstimateVersion).filter_by(estimate_id=est.id).one()
    assert (v.reason, v.actor) == ("sent", "olga")
    db.expire_all()
    est = db.get(Estimate, est.id)
    assert (est.tiers, est.inputs, est.status) == before
    monkeypatch.setattr(ests, "log_event", lambda *a, **k: None)
    body = ests.BreakdownOverrideBody(items=[
        {"label": "Essential", "value": 1500, "tier": "essential"},
        {"label": "Signature", "value": 1800, "tier": "signature"},
        {"label": "Legacy", "value": 2400, "tier": "legacy"}])
    ests.override_breakdown(est.id, body, user={"sub": "olga"})
    assert db.query(EstimateVersion).filter_by(estimate_id=est.id, reason="breakdown_edited").count() == 1


def test_quality_checks_find_the_listed_problems(db):
    lead = _lead(db)
    good = _estimate(db, lead, address="100 Example Way")
    assert eq.quality_checks(db, good, lead) == []
    zero = _estimate(db, lead, sqft=0, sides=())
    assert {"zero_sqft", "missing_sides"} <= _codes(eq.quality_checks(db, zero, lead))
    odd = _estimate(db, lead, sqft=40, tiers=(2000, 1800, 2400))
    assert {"implausible_sqft", "packages_out_of_order"} <= _codes(eq.quality_checks(db, odd, lead))
    elsewhere = _estimate(db, lead, address="999 Other Road")
    assert "address_mismatch" in _codes(eq.quality_checks(db, elsewhere, lead))
    sent_no_link = _estimate(db, lead, status="sent")
    assert "estimate_link_missing" in _codes(eq.quality_checks(db, sent_no_link, lead))
    db.add(Proposal(id=str(uuid.uuid4()), token="tok12345", estimate_id=sent_no_link.id, lead_id=lead.id,
                    status="sent", created_at=T0.isoformat()))
    db.commit()
    assert "estimate_link_missing" not in _codes(eq.quality_checks(db, sent_no_link, lead))
    nobody = _lead(db, contact_phone="", contact_email="")
    assert "no_contact_channel" in _codes(eq.quality_checks(db, _estimate(db, nobody), nobody))


def test_quality_checks_compare_against_the_previous_version(db):
    _on(db, "estimate_versions_on")
    lead = _lead(db)
    est = _estimate(db, lead, sqft=1000, tiers=(1500, 1800, 2400))
    eq.snapshot(db, est, actor="olga")
    _set_estimate(db, est, sqft=1400, tiers=(1300, 1600, 2200))        # area +40%, price down
    assert "area_price_opposite" in _codes(eq.quality_checks(db, est, lead))
    eq.snapshot(db, est, actor="olga")
    _set_estimate(db, est, sqft=1350, tiers=(1400, 1700, 2300))        # area -4%, price up
    assert "price_up_area_down" in _codes(eq.quality_checks(db, est, lead))


def test_quality_warnings_block_approve_only_with_the_switch(db):
    from api import estimates as ests
    lead = _lead(db)
    est = _estimate(db, lead, sqft=0)
    assert eq.blocking(db, eq.quality_checks(db, est, lead)) == []
    _on(db, "estimate_quality_block_on")
    with pytest.raises(HTTPException) as e:
        ests.approve_estimate(est.id, background_tasks=None, body=ests.ApproveBody(), user=STAFF)
    assert e.value.status_code == 409 and "square footage" in e.value.detail["message"]
    assert db.get(Estimate, est.id).status == "pending"                  # nothing was sent
    from api import sales_ops
    q = sales_ops.estimate_quality(est.id, user=STAFF)
    assert q["block_on"] is True and q["blocking"]


def test_correction_needs_a_note_a_switch_and_a_new_version_to_finish(db):
    from api import sales_ops, sales_tasks as sta
    lead = _lead(db)
    est = _estimate(db, lead)
    with pytest.raises(HTTPException) as e:
        sales_ops.open_estimate_correction(lead.id, sales_ops.CorrectionIn(note="wrong sides"), user=STAFF)
    assert e.value.status_code == 404
    _on(db, "estimate_corrections_on")
    with pytest.raises(HTTPException):
        sales_ops.open_estimate_correction(lead.id, sales_ops.CorrectionIn(note="  "), user=STAFF)
    task = sales_ops.open_estimate_correction(
        lead.id, sales_ops.CorrectionIn(note="customer says only the back side", estimate_id=est.id), user=STAFF)["task"]
    assert task["kind"] == "estimate_correction" and "only the back side" in task["note"]
    # a re-send alone is not a correction
    eq.snapshot(db, est, actor="olga", reason="sent")
    with pytest.raises(HTTPException) as e:
        sta.task_outcome(task["id"], sta.OutcomeIn(outcome="done"), user=STAFF)
    assert e.value.status_code == 409
    # the save hook records while a correction is open, even with versions off
    _set_estimate(db, est, sqft=600, tiers=(900, 1100, 1500))
    eq.snapshot_if_on(db, est, actor="olga", reason="saved")
    out = sta.task_outcome(task["id"], sta.OutcomeIn(outcome="done", note="fixed to back only"), user=STAFF)
    assert out["task"]["status"] == "done" and out["task"]["outcome"].startswith("corrected:v")
    assert "estimate_correction" in st.KINDS


def test_followup_queue_labels_the_new_kind():
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/FollowUpQueue.tsx").read_text()
    assert "estimate_correction:" in src


# ── 10. final invoice paid => Won ────────────────────────────────────────

def _final_pay(db, lead, key="stripe_session:cs_final", amount=180000, invoice=180000, **kw):
    return sl.record_payment(db, lead, source="stripe", payment_key=key, kind="balance", amount_cents=amount,
                             status="verified", actor="payment:stripe", invoice_key=f"paylink:{key}",
                             invoice_kind="final", invoice_amount_cents=invoice, **kw)


def test_final_payment_without_a_deposit_is_unmatched_with_the_switch_off(db):
    lead = _lead(db)
    assert _final_pay(db, lead)["result"] == "unmatched"
    assert db.query(Sale).count() == 0


def test_final_payment_with_no_deposit_marks_won_once(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    out = _final_pay(db, lead)
    assert out["result"] == "won" and out["won_method"] == "final_payment"
    sales = sl.lead_sales(db, lead.id)
    assert len(sales) == 1 and sales[0].won_method == "final_payment" and sales[0].original_value_cents == 180000
    assert db.query(SalePayment).filter_by(lead_id=lead.id, kind="deposit").count() == 0    # no fake deposit
    db.expire_all()
    assert db.get(Lead, lead.id).sales_stage == "won"
    # a replayed webhook: nothing new
    assert _final_pay(db, lead)["result"] == "duplicate"
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 1
    assert db.query(SalePayment).filter_by(lead_id=lead.id).count() == 1


def test_final_payment_after_a_deposit_changes_nothing_about_won(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    sl.record_payment(db, lead, source="stripe", payment_key="stripe_session:cs_dep", kind="deposit",
                      amount_cents=25000, status="verified", job_value_cents=180000)
    sale = sl.lead_sales(db, lead.id)[0]
    out = _final_pay(db, lead, amount=155000, deposit_credit_cents=25000)
    assert out["result"] == "allocated" and out["sale_key"] == sale.sale_key
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 1
    assert sl.lead_sales(db, lead.id)[0].won_method == "deposit"


def test_final_payment_after_an_override_attaches_to_that_sale(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    sl.record_override(db, lead, actor="alanbonner", reason="signed on paper", job_value_cents=180000)
    _final_pay(db, lead)
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 1
    assert sl.lead_sales(db, lead.id)[0].won_method == "override"


def test_ambiguous_final_payment_goes_to_review_not_a_guess(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    for d in ("2026-12-05", "2026-12-20"):
        db.add(ScheduledJob(id=str(uuid.uuid4()), lead_id=lead.id, job_date=d))
    db.commit()
    out = _final_pay(db, lead)
    assert out["result"] == "review"
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 0
    assert [r.kind for r in db.query(PaymentReviewItem).all()] == ["ambiguous_final_payment"]
    assert db.query(SalePayment).filter_by(lead_id=lead.id).one().status == "review"


def test_quickbooks_job_invoice_names_its_job_so_it_is_never_ambiguous(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    jobs = [ScheduledJob(id=str(uuid.uuid4()), lead_id=lead.id, job_date=d) for d in ("2026-12-05", "2026-12-20")]
    db.add_all(jobs)
    jobs[0].qb_invoice_id, jobs[0].qb_invoice_amount, jobs[0].amount_collected = "QB-1", 1500, 1500
    jobs[0].payment_status, jobs[0].paid_at = "paid", T0.isoformat()
    db.commit()
    out = sl.record_job_payment(db, jobs[0])
    assert out["result"] == "won"
    assert sl.record_job_payment(db, jobs[0])["result"] == "duplicate"
    assert db.query(Sale).filter_by(lead_id=lead.id).count() == 1


def test_two_open_sales_and_a_final_payment_goes_to_review_with_the_switch(db):
    _on(db, "final_payment_won_on")
    lead = _lead(db)
    sl.record_payment(db, lead, source="stripe", payment_key="stripe_session:a", kind="deposit",
                      amount_cents=25000, status="verified", job_value_cents=100000)
    sl.record_payment(db, lead, source="stripe", payment_key="stripe_session:b", kind="deposit",
                      amount_cents=25000, status="verified", job_value_cents=90000, new_project=True)
    assert len(sl.lead_sales(db, lead.id)) == 2
    assert _final_pay(db, lead, amount=75000)["result"] == "review"


# ── 11. value separation ─────────────────────────────────────────────────

def test_booked_final_invoiced_and_collected_never_overwrite_each_other(db):
    lead = _lead(db)
    sl.record_payment(db, lead, source="stripe", payment_key="stripe_session:dep", kind="deposit",
                      amount_cents=25000, status="verified", job_value_cents=250000)
    sale = sl.lead_sales(db, lead.id)[0]
    fin = sl.financials(db, sale)
    assert (fin["booked_value_cents"], fin["final_invoiced_value_cents"], fin["collected_revenue_cents"]) == \
        (250000, 0, 25000)
    sl.record_change_order(db, sale, 30000, reason="ten pickets", actor="alanbonner")
    sl.record_payment(db, lead, source="stripe", payment_key="stripe_session:fin", kind="balance",
                      amount_cents=255000, status="verified", invoice_key="paylink:fin", invoice_kind="final",
                      invoice_amount_cents=280000, deposit_credit_cents=25000)
    db.expire_all()
    sale = db.get(Sale, sale.id)
    fin = sl.financials(db, sale)
    assert fin["booked_value_cents"] == 250000 == sale.original_value_cents
    assert fin["final_invoiced_value_cents"] == 280000 == sale.final_invoiced_value_cents
    assert fin["collected_revenue_cents"] == 280000 == sale.collected_revenue_cents
    sl.record_refund(db, payment_key="stripe_session:fin", refunded_total_cents=10000)
    db.expire_all()
    sale = db.get(Sale, sale.id)
    assert (sale.original_value_cents, sale.final_invoiced_value_cents, sale.collected_revenue_cents) == \
        (250000, 280000, 270000)
    d = sl.sale_dict(db, sale)
    assert {"booked_value_cents", "final_invoiced_value_cents", "collected_revenue_cents"} <= set(d)


def test_customer_lifetime_value_spans_every_lead_row_of_the_customer(db):
    from api import sales_ops
    first = _lead(db, contact_phone="+15555550111")
    again = _lead(db, contact_phone="(555) 555-0111", ghl_contact_id="c-other")
    stranger = _lead(db, contact_phone="+15555550999")
    for lead, value in ((first, 200000), (again, 300000), (stranger, 999900)):
        sl.record_payment(db, lead, source="stripe", payment_key=f"stripe_session:{lead.id}", kind="deposit",
                          amount_cents=25000, status="verified", job_value_cents=value)
    ltv = sl.customer_lifetime_value(db, first)
    assert set(ltv["lead_ids"]) == {first.id, again.id}
    assert ltv["sales"] == 2 and ltv["booked_value_cents"] == 500000 and ltv["collected_revenue_cents"] == 50000
    sale_id = sl.lead_sales(db, again.id)[0].id
    out = sales_ops.get_sale(sale_id, user=STAFF)
    assert out["sale"]["booked_value_cents"] == 300000 and out["customer_lifetime"]["sales"] == 2


# ── 14. two-day call consolidation ───────────────────────────────────────

def _pending(db, lead):
    db.expire_all()
    return {t.kind: t for t in db.query(TaskFollowUp).filter_by(lead_id=lead.id, status="pending").all()}


def test_consolidation_off_keeps_both_tasks(db):
    lead = _lead(db)
    st.create_task(db, lead.id, "followup_touch", due_at=(T0 + timedelta(days=1)).isoformat())
    st.create_task(db, lead.id, "promised_callback", due_at=(T0 + timedelta(days=2)).isoformat())
    db.commit()
    assert set(_pending(db, lead)) == {"followup_touch", "promised_callback"}


def test_consolidation_on_keeps_the_human_call_and_notes_the_merged_one(db):
    _on(db, "call_consolidation_on")
    lead = _lead(db)
    touch = st.create_task(db, lead.id, "followup_touch", due_at=(T0 + timedelta(hours=10)).isoformat(),
                           note="sequence call: ask about colour")
    kept = st.create_task(db, lead.id, "promised_callback", due_at=(T0 + timedelta(days=2)).isoformat(),
                          note="call Thursday")
    db.commit()
    p = _pending(db, lead)
    assert set(p) == {"promised_callback"} and p["promised_callback"].id == kept.id
    assert "Merged followup touch" in p["promised_callback"].note and "ask about colour" in p["promised_callback"].note
    assert db.get(TaskFollowUp, touch.id).outcome == f"merged_into:{kept.id}"
    # the engine creating a sequence call next to the callback gets the callback back
    again = st.create_task(db, lead.id, "followup_touch", due_at=(T0 + timedelta(days=1)).isoformat())
    assert again.id == kept.id


def test_consolidation_window_is_a_setting(db):
    _on(db, "call_consolidation_on")
    lead = _lead(db)
    st.create_task(db, lead.id, "promised_callback", due_at=T0.isoformat())
    st.create_task(db, lead.id, "followup_touch", due_at=(T0 + timedelta(days=3)).isoformat())
    db.commit()
    assert set(_pending(db, lead)) == {"promised_callback", "followup_touch"}
    other = _lead(db)
    SystemConfig.set(db, "call_consolidation_days", "4")
    st.create_task(db, other.id, "promised_callback", due_at=T0.isoformat())
    st.create_task(db, other.id, "followup_touch", due_at=(T0 + timedelta(days=3)).isoformat())
    db.commit()
    assert set(_pending(db, other)) == {"promised_callback"}


def test_an_agreed_reconnect_is_never_merged_away(db):
    _on(db, "call_consolidation_on")
    lead = _lead(db)
    r = cr.record_no_contact_until(db, lead, (T0 + timedelta(days=2)).isoformat(), actor="olga")
    st.create_task(db, lead.id, "promised_callback", due_at=(T0 + timedelta(days=1)).isoformat())
    db.commit()
    p = _pending(db, lead)
    assert set(p) == {"agreed_reconnect"} and p["agreed_reconnect"].id == r.reconnect_task_id


# ── engine: consolidation of automated texts + {{project_example}} ───────

def _seed(db):
    from services.sequence_seed import seed_sterling_sequences
    from _legacy_b_fixture import TEXTS_B  # engine mechanics on a plain-text B
    out = seed_sterling_sequences(db, b_texts=TEXTS_B)
    for fam in ("A", "B"):
        for s in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out[fam]["id"]).all():
            s.enabled = True
            s.approved_at = T0.isoformat()
    db.commit()
    return out


@pytest.fixture
def engine(monkeypatch):
    from services import followup_engine as fe

    class Clock:
        now = T0

    c = Clock()
    monkeypatch.setattr(fe, "_now_dt", lambda: c.now)
    monkeypatch.setattr(fe, "_now", lambda: c.now.isoformat())
    return fe, c


def _first_text_step(db, fe, run):
    seq = db.get(FollowUpSequence, run.sequence_id)
    steps = fe._family_steps(db, seq.id)
    for r in fe.family_schedule(run, steps, seq):
        if r["kind"] == "sms":
            return r["position"], datetime.fromisoformat(r["due_at"])
    raise AssertionError("no sms step")


def _tick_at(db, fe, clock, run, when):
    clock.now = when
    db.expire_all()
    fe._SENT_THIS_TICK.clear()
    fe._advance_family_run(db, db.get(FollowUpRun, run.id))
    db.commit()


def _tick_until(db, fe, clock, run, when, pos, tries=6):
    """Earlier steps act first (one touch per tick): tick until `pos` is decided."""
    for _ in range(tries):
        _tick_at(db, fe, clock, run, when)
        if _event_for(db, run, pos) is not None:
            return


def _event_for(db, run, pos):
    for e in db.query(FollowUpEvent).filter_by(run_id=run.id).all():
        if e.idempotency_key == f"{run.id}:{pos}":
            return e
    return None


@pytest.mark.parametrize("switch", [False, True])
def test_engine_folds_an_automated_text_into_a_nearby_human_call(db, engine, switch):
    fe, clock = engine
    _seed(db)
    if switch:
        _on(db, "call_consolidation_on")
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    pos, due = _first_text_step(db, fe, run)
    st.create_task(db, lead.id, "promised_callback", due_at=(due + timedelta(days=1)).isoformat(), note="cb")
    db.commit()
    _tick_until(db, fe, clock, run, due + timedelta(minutes=5), pos)
    ev = _event_for(db, run, pos)
    assert ev is not None
    if switch:
        assert ev.outcome == "skipped_consolidated"
    else:
        assert ev.outcome != "skipped_consolidated"


def test_engine_skips_project_example_steps_unless_an_approved_example_exists(db, engine):
    fe, clock = engine
    _seed(db)
    lead = _lead(db)
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    pos, due = _first_text_step(db, fe, run)
    step = db.query(FollowUpStep).filter_by(sequence_id=run.sequence_id, position=pos).one()
    step.message_template = "We just finished {{project_example}}. Want yours done too?"
    step.branch_field = ""
    db.commit()
    _tick_until(db, fe, clock, run, due + timedelta(minutes=5), pos)
    assert _event_for(db, run, pos).outcome == "skipped_no_example"      # switch off: never sent raw

    lead2 = _lead(db)
    run2 = fe.enroll(db, lead2, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    _on(db, "project_examples_on")
    _tick_until(db, fe, clock, run2, due + timedelta(minutes=5), pos)
    assert _event_for(db, run2, pos).outcome == "skipped_no_example"     # on, but nothing approved

    ex = pe.upsert(db, {"city": "Testville", "zip_code": "77000", "wood_type": "cedar", "package": "signature",
                        "stain_color": "Desert Tan"}, actor="alanbonner")
    pe.approve(db, ex.id, actor="alanbonner")
    lead3 = _lead(db)
    run3 = fe.enroll(db, lead3, "B", classification=2, anchor_at=T0.isoformat(), mode="shadow")
    _tick_until(db, fe, clock, run3, due + timedelta(minutes=5), pos)
    ev = _event_for(db, run3, pos)
    assert ev.outcome == "shadow"
    body = json.loads(ev.payload)["body"]
    assert "a cedar fence in Testville (77000), Signature package, Desert Tan" in body
    assert "{{" not in body


# ── 4. project examples ──────────────────────────────────────────────────

PII_KEYS = {"lead_id", "job_id", "contact_name", "name", "address", "street", "phone", "email",
            "price", "closed_price", "amount", "created_by", "approved_by"}


def test_find_examples_returns_only_approved_rows_and_only_public_fields(db):
    lead = _lead(db)
    hidden = pe.upsert(db, {"city": "Testville", "zip_code": "77000", "package": "legacy", "lead_id": lead.id,
                            "job_id": "job-1", "price_band": "$2,000-$2,500"}, actor="olga")
    shown = pe.upsert(db, {"neighbourhood": "Sample Park", "zip_code": "77001", "package": "signature",
                           "lead_id": lead.id, "job_id": "job-2", "price_band": "$1,500-$2,000",
                           "assets": [{"kind": "photo", "ref": "cc://photo/1"}, {"kind": "zip", "ref": "x"}]},
                    actor="olga")
    pe.approve(db, shown.id, actor="alanbonner")
    found = pe.find_examples(db, near_zip="77000", limit=5)
    assert [f["id"] for f in found] == [shown.id]
    assert not (set(found[0]) & PII_KEYS) and "price_band" not in found[0]
    assert found[0]["assets"] == [{"kind": "photo", "ref": "cc://photo/1"}]
    _on(db, "project_examples_price_band_on")
    assert pe.find_examples(db)[0]["price_band"] == "$1,500-$2,000"
    flat = json.dumps(pe.find_examples(db))
    for secret in (lead.id, "job-2", "Test Customer", "Example Way", "+1555"):
        assert secret not in flat
    assert hidden.approved_for_public is False


def test_examples_refuse_street_phone_email_and_reapproval_after_edit(db):
    with pytest.raises(ValueError):
        pe.upsert(db, {"neighbourhood": "123 Oak Street"}, actor="olga")
    with pytest.raises(ValueError):
        pe.upsert(db, {"scope": "call 555-555-0100"}, actor="olga")
    with pytest.raises(ValueError):
        pe.upsert(db, {"city": "someone@example.com"}, actor="olga")
    ex = pe.upsert(db, {"city": "Testville", "stain_color": "Cedar Tone"}, actor="olga")
    assert json.loads(ex.facts_source_json)["wood_type"] == "unknown"
    pe.approve(db, ex.id, actor="alanbonner")
    pe.upsert(db, {"stain_color": "Desert Tan"}, actor="olga", example_id=ex.id)
    assert db.get(ProjectExample, ex.id).approved_for_public is False
    with pytest.raises(ValueError):
        pe.approve(db, pe.upsert(db, {"package": "signature"}, actor="olga").id, actor="alanbonner")  # no area


def test_example_endpoints_list_find_and_approval_permission(db):
    from api import sales_ops
    made = sales_ops.add_example(sales_ops.ExampleIn(city="Testville", zip_code="77000"), user=VA)
    with pytest.raises(HTTPException) as e:
        sales_ops.approve_example(made["id"], sales_ops.ApproveIn(), user=VA)
    assert e.value.status_code == 403
    sales_ops.approve_example(made["id"], sales_ops.ApproveIn(), user=STAFF)
    found = sales_ops.find_examples(zip="77000", package="", color="", wood="", limit=3, user=VA)
    assert found["lines"] == ["a fence in Testville (77000)"]
    assert sales_ops.list_examples(approved="1", user=VA)["examples"][0]["approved_by"] == "alanbonner"


def test_example_text_is_empty_when_switched_off(db):
    ex = pe.upsert(db, {"city": "Testville"}, actor="olga")
    pe.approve(db, ex.id, actor="alanbonner")
    lead = _lead(db)
    assert pe.example_text_for_lead(db, lead) == ""
    _on(db, "project_examples_on")
    assert pe.example_text_for_lead(db, lead) == "a fence in Testville"
