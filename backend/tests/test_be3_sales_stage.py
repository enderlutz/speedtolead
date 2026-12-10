"""WS-BE3 (sales sprint 2026-12-01): the 5-stage state machine, its hooks,
the TOTAL mirror, Sequence B enrollment, derive_stage and the sales board.

The follow-up engine (BE2) and GHL are stubbed; nothing reaches the network.
"""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from database import (  # noqa: E402
    Lead, Estimate, Proposal, PayLink, CallRecording, FollowUpRun, SalesAuditLog, SystemConfig,
)
from services import sales_stage as ss  # noqa: E402
from services import pipeline_stages as ps  # noqa: E402
import services.ghl as ghl  # noqa: E402

STAFF = {"sub": "alanbonner", "name": "Alan", "role": "va"}
ADMIN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


def _lead(db, owner="dashboard", stage="new_lead", **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Test Person", address="1 Oak St",
                  contact_phone="+15555550100", ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}",
                  ghl_location_id="loc-1", pipeline_version="v2", status="new",
                  sales_owner=owner, sales_stage=stage, created_at="2026-12-01T12:00:00+00:00")
    fields.update(kw)
    lead = Lead(**fields)
    db.add(lead)
    db.commit()
    return lead


@pytest.fixture
def engine(monkeypatch):
    """BE2's engine, recorded."""
    import services.followup_engine as fe
    calls = []
    monkeypatch.setattr(fe, "enroll", lambda db, lead, family, **k: calls.append(("enroll", lead.id, family, k)) or object())
    monkeypatch.setattr(fe, "stop_runs", lambda db, lead, reason, **k: calls.append(("stop", lead.id, reason, k)) or 0)
    monkeypatch.setattr(fe, "on_inbound_message",
                        lambda db, lead, body, **k: calls.append(("inbound", lead.id, body, k)) or {})
    return calls


@pytest.fixture
def ghl_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(ghl, "update_opportunity_stage",
                        lambda opp, stage, loc=None, **k: calls.append(("update", opp, stage)) or True)
    monkeypatch.setattr(ghl, "create_opportunity",
                        lambda **k: calls.append(("create", k["pipeline_id"], k["pipeline_stage_id"])) or "opp-total-1")
    tags = []
    monkeypatch.setattr(ghl, "add_contact_tag", lambda cid, tag, loc=None: tags.append(tag) or True)
    calls_tags = tags
    return calls, calls_tags


def _audit(db, lead_id, event="stage"):
    return [(r.from_value, r.to_value) for r in db.query(SalesAuditLog)
            .filter_by(lead_id=lead_id, event=event).order_by(SalesAuditLog.at).all()]


# ── transitions ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("frm,to", [
    ("new_lead", "info_needed"), ("new_lead", "estimate_sent"), ("new_lead", "closed"),
    ("info_needed", "estimate_sent"), ("info_needed", "closed"),
    ("estimate_sent", "closed"),
])
def test_every_allowed_transition_moves_and_writes_an_audit_row(db, engine, ghl_calls, frm, to):
    lead = _lead(db, stage=frm)
    assert ss.transition(db, lead, to, actor="alanbonner", reason="r") is True
    db.expire_all()
    got = db.query(Lead).filter_by(id=lead.id).first()
    assert got.sales_stage == to and got.sales_stage_at
    assert _audit(db, lead.id) == [(frm, to)]


@pytest.mark.parametrize("frm,to", [
    ("info_needed", "new_lead"), ("estimate_sent", "info_needed"), ("estimate_sent", "new_lead"),
    ("won", "closed"), ("closed", "new_lead"), ("closed", "estimate_sent"), ("won", "estimate_sent"),
    ("new_lead", "won"), ("estimate_sent", "won"), ("new_lead", "bogus"),
])
def test_illegal_transitions_are_refused_and_leave_no_trace(db, engine, ghl_calls, frm, to):
    lead = _lead(db, stage=frm)
    assert ss.transition(db, lead, to, actor="x") is False
    db.expire_all()
    assert db.query(Lead).filter_by(id=lead.id).first().sales_stage == frm
    assert _audit(db, lead.id) == []


def test_won_only_via_payment_or_admin_override(db, engine, ghl_calls):
    lead = _lead(db, stage="estimate_sent")
    assert ss.transition(db, lead, "won", actor="x") is False
    assert ss.on_payment(db, lead, "deposit") is True
    assert lead.sales_stage == "won"
    other = _lead(db, stage="estimate_sent")
    assert ss.transition(db, other, "won", actor="alanbonner", reason="paid by check", override=True)
    assert _audit(db, other.id)[-1] == ("estimate_sent", "won")
    # Terminal stages move only with an override.
    assert ss.transition(db, other, "closed", actor="x", reason="no") is False
    assert ss.transition(db, other, "closed", actor="x", reason="refund", override=True) is True


def test_closed_keeps_its_reason(db, engine, ghl_calls):
    lead = _lead(db, stage="estimate_sent")
    ss.transition(db, lead, "closed", actor="x", reason="hired_competitor")
    assert lead.closed_reason == "hired_competitor"


# ── side effects + TOTAL mirror ──────────────────────────────────────────

def test_dashboard_side_effects(db, engine, ghl_calls):
    lead = _lead(db, stage="new_lead")
    ss.transition(db, lead, "info_needed", actor="x")
    assert engine[-1][:3] == ("enroll", lead.id, "A") and engine[-1][3]["classification"] == 1
    ss.transition(db, lead, "estimate_sent", actor="x")
    # A ends, then B starts at once (Alan 2026-12-10), not at the end of day 0.
    assert engine[-2][:3] == ("stop", lead.id, "moved_to_B") and engine[-2][3]["families"] == ("A",)
    assert engine[-1][:3] == ("enroll", lead.id, "B")
    ss.on_payment(db, lead, "full")
    assert engine[-1][:3] == ("stop", lead.id, "won")
    l2 = _lead(db, stage="info_needed")
    ss.transition(db, l2, "closed", actor="x", reason="not_interested")
    assert engine[-1][:3] == ("stop", l2.id, "closed")


def _sender_on(db):
    SystemConfig.set(db, "sales_outbox_sender_on", "true")
    SystemConfig.set(db, "ghl_opportunity_sync_on", "true")
    db.commit()


def _outbox_ghl(monkeypatch):
    """Phase 2B: GHL writes go through the outbox sender; record them."""
    calls = []
    monkeypatch.setattr(ghl, "find_opportunity_for_contact", lambda loc, pipe, cid: None)
    monkeypatch.setattr(ghl, "create_opportunity",
                        lambda **k: calls.append(("create", k["pipeline_id"], k["pipeline_stage_id"], k["status"]))
                        or "opp-sales-1")
    monkeypatch.setattr(ghl, "update_opportunity",
                        lambda opp, **k: calls.append(("update", opp, k["stage_id"], k["status"])) or True)
    return calls


def test_first_push_queues_then_creates_the_sterling_sales_card_then_moves_it(db, engine, ghl_calls, monkeypatch):
    from services import sales_outbox
    old_calls, _ = ghl_calls
    calls = _outbox_ghl(monkeypatch)
    lead = _lead(db, stage="new_lead")
    ss.transition(db, lead, "estimate_sent", actor="x")
    # Nothing leaves with the switches off (the default).
    assert sales_outbox.process(db)["sent"] == 0 and calls == [] and old_calls == []
    _sender_on(db)
    assert sales_outbox.process(db)["sent"] == 1
    assert calls[0] == ("create", ps.SALES_PIPELINE_ID, ps.SALES_STAGE_ESTIMATE_PRESENTED, "open")
    assert calls[1] == ("update", "opp-sales-1", ps.SALES_STAGE_ESTIMATE_PRESENTED, "open")
    db.expire_all()
    assert db.query(Lead).filter_by(id=lead.id).first().sales_opp_id == "opp-sales-1"
    ss.transition(db, lead, "closed", actor="x", reason="diy")
    sales_outbox.process(db)
    assert calls[-1] == ("update", "opp-sales-1", ps.SALES_STAGE_CLOSED_LOST, "lost")
    # Pipelines A/B untouched: the lead's own stage column didn't move.
    assert lead.ghl_pipeline_stage_id in ("", None)


def test_sales_stage_ids_can_be_overridden_from_system_config(db, engine, ghl_calls, monkeypatch):
    from services import sales_outbox
    calls = _outbox_ghl(monkeypatch)
    SystemConfig.set(db, "sales_stage_won_id", "fixed-won-id")
    _sender_on(db)
    lead = _lead(db, stage="estimate_sent", pipeline_version="v3", ghl_opportunity_id="opp-v3")
    ss.on_payment(db, lead, "deposit")
    sales_outbox.process(db)
    assert calls == [("update", "opp-v3", "fixed-won-id", "won")]


def test_ghl_owned_lead_gets_no_side_effects_and_no_ghl_push(db, engine, ghl_calls):
    calls, _ = ghl_calls
    lead = _lead(db, owner="ghl", stage="estimate_sent")
    assert ss.on_payment(db, lead, "deposit") is True      # stage set -> WON recorded locally
    assert lead.sales_stage == "won"
    assert engine == [] and calls == []


# ── hooks: GHL-owned leads untouched ─────────────────────────────────────

def test_ghl_owned_lead_untouched_by_every_hook(db, engine, ghl_calls, monkeypatch):
    calls, tags = ghl_calls
    from api import leads as leads_api
    from api import scheduling
    lead = _lead(db, owner="ghl", stage="")
    leads_api.ask_for_address(lead.id, user=STAFF)
    assert tags == ["asking-for-address"]
    db.expire_all()
    lead = db.query(Lead).filter_by(id=lead.id).first()
    assert lead.sales_stage == ""
    assert ss.on_payment(db, lead, "deposit") is False and lead.sales_stage == ""
    assert ss.mark_estimate_sent(db, lead) is False
    assert ss.stamp_new_lead(db, lead) is False            # switch off by default
    lead.ghl_opportunity_id = "opp-a"
    scheduling._push_lead_to_scheduled_stage(lead)
    assert calls == [("update", "opp-a", scheduling.CLOSED_SCHEDULED_STAGE_ID)]
    assert engine == []


def test_scheduling_never_moves_a_dashboard_lead_on_a_or_b(db, engine, ghl_calls):
    calls, _ = ghl_calls
    from api import scheduling
    lead = _lead(db, stage="estimate_sent", ghl_opportunity_id="opp-a")
    scheduling._push_lead_to_scheduled_stage(lead)
    assert calls == []


def test_ask_address_on_a_dashboard_lead_adds_no_tag_and_moves_to_info_needed(db, engine, ghl_calls):
    _, tags = ghl_calls
    from api import leads as leads_api
    lead = _lead(db, stage="new_lead")
    r = leads_api.ask_for_address(lead.id, user=STAFF)
    assert tags == [] and r["tagged"] is False and r["sales_stage"] == "info_needed"
    db.expire_all()
    got = db.query(Lead).filter_by(id=lead.id).first()
    assert got.sales_stage == "info_needed" and got.kanban_column == "no_address"
    assert ("enroll", lead.id, "A") in [c[:3] for c in engine]


def test_paid_stripe_deposit_marks_won(db, engine, ghl_calls, monkeypatch):
    """Phase 2A: Won comes from the sale lifecycle inside the payment path
    (stripe_pay._book_paid), no longer from after_pay_hooks.on_paid."""
    from services import after_pay_hooks as hooks
    from api import stripe_pay as sp
    import api.booking
    monkeypatch.setattr(api.booking, "on_deposit_paid", lambda lead_id: None)
    monkeypatch.setattr(hooks, "alert_alan", lambda text: None)

    def pay(lead, tok):
        link = PayLink(token=tok, lead_id=lead.id, kind="deposit", amount_cents=25000, status="open",
                       job_total_cents=120000, answers="{}")
        db.add(link)
        db.commit()
        sp._record_paid(db, link, {"id": f"cs_{tok}", "amount_total": 25000, "payment_status": "paid",
                                   "metadata": {"pay_link": tok}}, event_id=f"evt_{tok}")

    lead = _lead(db, stage="estimate_sent")
    pay(lead, "t-won")
    db.expire_all()
    assert db.query(Lead).filter_by(id=lead.id).first().sales_stage == "won"
    plain = _lead(db, owner="ghl", stage="")
    pay(plain, "t-plain")
    db.expire_all()
    assert db.query(Lead).filter_by(id=plain.id).first().sales_stage == ""   # board gate unchanged
    from database import Sale
    assert db.query(Sale).filter_by(lead_id=plain.id).count() == 1          # but the sale is recorded


# ── estimate send ────────────────────────────────────────────────────────

def _seed_send(db, owner, stage="new_lead"):
    lead = _lead(db, owner=owner, stage=stage, id="L")
    db.add(Estimate(id="E", lead_id="L", service_type="fence_staining", status="sent",
                    sent_at="2026-12-01T15:00:00+00:00",
                    tiers='{"essential": 1000, "signature": 1200, "legacy": 1500}'))
    db.add(Proposal(id="P", token="tok12345abcd", estimate_id="E", lead_id="L", status="sent",
                    proposal_version="interactive", pdf_data=None, pdf_page_count=0,
                    created_at="2026-12-01T15:00:00"))
    db.commit()
    return lead


def _run_bg(db, monkeypatch, *, eligible=(True, "ok")):
    from api import estimates as E
    import services.eligibility as elig
    texts, tags, consulted = [], [], []
    monkeypatch.setattr(E, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(E, "get_cached_template", lambda: None)
    monkeypatch.setattr(E, "send_sms", lambda cid, msg, loc=None: texts.append(msg) or True)
    monkeypatch.setattr(E, "add_contact_tag", lambda cid, tag, loc=None: tags.append(tag) or True)
    monkeypatch.setattr(E, "add_contact_note", lambda *a, **k: "n")
    monkeypatch.setattr(E, "notify_estimate_sent", lambda *a, **k: None)
    monkeypatch.setattr(E, "_alert_team_pipeline_failure", lambda *a, **k: None)
    import services.opportunity_value as ov
    monkeypatch.setattr(ov, "push_signature_price_if_unset", lambda *a, **k: None)
    monkeypatch.setattr(elig, "can_send",
                        lambda db_, lead, ch, **k: consulted.append((ch, k.get("automated"))) or eligible)
    E._approve_estimate_background(proposal_id="P", token="tok12345abcd", estimate_id="E", lead_id="L",
                                   body_field_overrides=None, body_extra_fields=None, send_sms_flag=True,
                                   also_email_flag=False, scheduled_send_at=None, apply_tag=True)
    return texts, tags, consulted


def test_dashboard_estimate_send_no_tag_total_push_eligibility_consulted(db, engine, ghl_calls, monkeypatch):
    calls, _ = ghl_calls
    _seed_send(db, "dashboard")
    texts, tags, consulted = _run_bg(db, monkeypatch)
    assert len(texts) == 1
    assert tags == []                                   # no 'estimate sent' tag -> no GHL P04
    assert consulted == [("sms", False)]
    db.expire_all()
    assert db.query(Lead).filter_by(id="L").first().sales_stage == "estimate_sent"
    from database import SalesOutbox
    row = db.query(SalesOutbox).filter_by(idempotency_key="ghl_opp:L").first()
    assert row is not None and json.loads(row.payload)["stage_id"] == ps.SALES_STAGE_ESTIMATE_PRESENTED
    assert calls == []                                  # queued, never sent with the switches off


def test_dashboard_estimate_text_blocked_by_eligibility(db, engine, ghl_calls, monkeypatch):
    _seed_send(db, "dashboard")
    texts, tags, consulted = _run_bg(db, monkeypatch, eligible=(False, "dnc"))
    assert texts == [] and consulted == [("sms", False)]


def test_ghl_owned_estimate_send_is_exactly_as_before(db, engine, ghl_calls, monkeypatch):
    calls, _ = ghl_calls
    _seed_send(db, "ghl", stage="")
    texts, tags, consulted = _run_bg(db, monkeypatch)
    assert len(texts) == 1 and tags == ["estimate sent"] and consulted == []
    assert calls == [] and engine == []
    db.expire_all()
    assert db.query(Lead).filter_by(id="L").first().sales_stage == ""


def test_next_day_followup_cancels_only_manual_tasks(db):
    from api import estimates as E
    from database import TaskFollowUp
    lead = _lead(db)
    for kind in ("manual", "followup_touch"):
        db.add(TaskFollowUp(id=str(uuid.uuid4()), lead_id=lead.id, due_at="2026-12-02T00:00:00+00:00",
                            status="pending", kind=kind, created_at="x"))
    db.commit()
    E._schedule_next_day_estimate_followup(lead)
    db.commit()
    rows = {(t.kind, t.status) for t in db.query(TaskFollowUp).filter_by(lead_id=lead.id).all()}
    assert ("followup_touch", "pending") in rows
    assert ("manual", "cancelled") in rows and ("manual", "pending") in rows


# ── inbound ──────────────────────────────────────────────────────────────

def test_ghl_owned_lead_replies_never_reach_the_engine(db, engine):
    """GHL handles STOP for its own leads (DND is mirrored), so nothing new
    happens for a GHL-owned lead (safety review 2026-12-01)."""
    lead = _lead(db, owner="ghl", stage="")
    ss.on_inbound(db, lead, "STOP", message_id="m1")
    ss.on_inbound(db, lead, "what time tomorrow?", message_id="m2")
    assert [c for c in engine if c[0] == "inbound"] == []


def test_dashboard_lead_every_reply_reaches_the_engine(db, engine):
    lead = _lead(db)
    ss.on_inbound(db, lead, "what time tomorrow?", message_id="m2")
    assert engine == [("inbound", lead.id, "what time tomorrow?", {"message_id": "m2"})]


def test_stop_via_real_engine_sets_do_not_contact_for_dashboard_owned(db, monkeypatch):
    """Unstubbed BE2 on_inbound_message: the STOP check marks the lead."""
    lead = _lead(db)
    ss.on_inbound(db, lead, "STOP", message_id="m1")
    db.expire_all()
    assert db.query(Lead).filter_by(id=lead.id).first().do_not_contact is True


def test_ordinary_replies_are_not_opt_outs():
    from services.followup_ai import is_stop_keyword
    for ok in ("Don't text, call me at 5", "stop by tomorrow", "Cancel", "opt out of the second coat?",
               "remove me from tuesday schedule", "Do not text this number, it is my work phone"):
        assert is_stop_keyword(ok) is False, ok
    for stop in ("STOP", "Stop texting me", "unsubscribe", "please remove me from your list", "don't text me"):
        assert is_stop_keyword(stop) is True, stop


def test_webhook_inbound_calls_the_engine_and_skips_ghl_style_moves_for_dashboard(db, engine, monkeypatch):
    import asyncio
    from api import webhooks
    import services.reply_handlers as rh
    import services.fast_sync as fs
    monkeypatch.setattr(fs, "want", lambda *a, **k: None)
    dispatched = []
    monkeypatch.setattr(rh, "dispatch_reply_handlers", lambda *a, **k: dispatched.append(a) or [])
    lead = _lead(db)

    class Req:
        query_params = {}
        headers = {}

        async def json(self):
            return {"type": "InboundMessage", "contactId": lead.ghl_contact_id, "body": "can you come friday",
                    "messageId": "gm-1"}
    monkeypatch.setattr(webhooks, "_verify_webhook_token", lambda r: None)
    asyncio.run(webhooks.ghl_message_webhook(Req()))
    assert ("inbound", lead.id, "can you come friday", {"message_id": "gm-1"}) in engine
    assert dispatched == []


def test_dispatch_returns_early_for_dashboard_leads(db, engine, monkeypatch):
    import services.reply_handlers as rh
    monkeypatch.setattr(rh, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(rh, "_get_contact_tags", lambda *a: (_ for _ in ()).throw(AssertionError("no GHL")))
    lead = _lead(db)
    assert rh.dispatch_reply_handlers(lead.id, "hi", message_id="m") == ["dashboard_inbound"]
    assert engine[-1][0] == "inbound"


def test_poller_message_sync_feeds_new_recent_inbound_to_the_engine(db, engine, monkeypatch):
    import clock
    from services import poller
    lead = _lead(db)
    today = clock.now_utc().isoformat()
    msgs = [{"id": "x1", "direction": "inbound", "body": "yes please", "dateAdded": today},
            {"id": "x2", "direction": "inbound", "body": "old", "dateAdded": "2026-01-01T00:00:00Z"},
            {"id": "x3", "direction": "outbound", "body": "hi", "dateAdded": today}]
    monkeypatch.setattr(ghl, "loc2_pulls_paused", lambda loc: False)
    monkeypatch.setattr(ghl, "get_conversations", lambda cid, loc=None: [{"id": "cv"}])
    monkeypatch.setattr(ghl, "get_conversation_messages_all", lambda cid, loc=None: msgs)
    assert poller._sync_messages_for_lead(db, lead) == 3
    assert [c[2] for c in engine if c[0] == "inbound"] == ["yes please"]
    # Seen again: nothing new, no second call.
    poller._sync_messages_for_lead(db, lead)
    assert len([c for c in engine if c[0] == "inbound"]) == 1


# ── Sequence B at the end of day 0 ───────────────────────────────────────

def _sent_lead(db, sent_at, **kw):
    lead = _lead(db, stage="estimate_sent", **kw)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="sent", sent_at=sent_at, tiers="{}"))
    db.commit()
    return lead


def test_enroll_due_b_class_2_vs_3_same_sequence(db, engine):
    sent = "2026-12-01T15:00:00+00:00"                 # 9 AM Houston
    never = _sent_lead(db, sent)
    talked = _sent_lead(db, sent)
    db.add(CallRecording(id="c1", lead_id=talked.id, duration_seconds=95, is_voicemail=False))
    vm = _sent_lead(db, sent)
    db.add(CallRecording(id="c2", lead_id=vm.id, duration_seconds=120, is_voicemail=True))
    db.commit()
    now = datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)   # 9 PM Houston
    got = {r["lead_id"]: r["classification"] for r in ss.enroll_due_b(db, now)}
    assert got == {never.id: 2, talked.id: 3, vm.id: 2}
    enrolls = [c for c in engine if c[0] == "enroll"]
    assert {c[2] for c in enrolls} == {"B"}                  # one family, one sequence
    assert all(c[3]["anchor_at"] == sent for c in enrolls)


def test_enroll_due_b_waits_for_the_end_of_day_0(db, engine):
    _sent_lead(db, "2026-12-01T19:00:00+00:00")               # 1 PM Houston
    assert ss.enroll_due_b(db, datetime(2026, 12, 1, 22, 0, tzinfo=timezone.utc)) == []   # 3 h later
    assert len(ss.enroll_due_b(db, datetime(2026, 12, 2, 1, 0, tzinfo=timezone.utc))) == 1  # 6 h later


def test_enroll_due_b_skips_paid_active_b_and_ghl_owned(db, engine):
    sent = "2026-12-01T15:00:00+00:00"
    paid = _sent_lead(db, sent)
    db.add(PayLink(token="t1", lead_id=paid.id, kind="deposit", amount_cents=25000, status="paid",
                   paid_at="2026-12-01T16:00:00+00:00", answers="{}"))
    has_b = _sent_lead(db, sent)
    db.add(FollowUpRun(id="r1", lead_id=has_b.id, sequence_id="s", status="active", family="B"))
    done_b = _sent_lead(db, sent)
    db.add(FollowUpRun(id="r2", lead_id=done_b.id, sequence_id="s", status="completed", family="B"))
    _sent_lead(db, sent, sales_owner="ghl")
    db.commit()
    assert ss.enroll_due_b(db, datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)) == []


# ── derive_stage ─────────────────────────────────────────────────────────

def test_derive_stage_cases(db):
    base = dict(owner="ghl", stage="")
    assert ss.derive_stage(db, _lead(db, **base)) == "new_lead"
    assert ss.derive_stage(db, _lead(db, kanban_column="no_address", **base)) == "info_needed"
    assert ss.derive_stage(db, _lead(db, kanban_column="needs_info", **base)) == "info_needed"
    sent = _lead(db, **base)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=sent.id, status="sent", sent_at="2026-11-01", tiers="{}"))
    db.commit()
    assert ss.derive_stage(db, sent) == "estimate_sent"
    assert ss.derive_stage(db, _lead(db, do_not_contact=True, **base)) == "closed"
    assert ss.derive_stage(db, _lead(db, ghl_pipeline_stage_id="f207a600-81c9-4150-941c-e977ea876929", **base)) == "closed"
    won = _lead(db, do_not_contact=True, **base)
    db.add(PayLink(token="t-w", lead_id=won.id, kind="deposit", amount_cents=25000, status="paid", answers="{}"))
    db.commit()
    assert ss.derive_stage(db, won) == "won"                 # payment beats everything
    # "closed" estimate status without payment is not WON.
    said_yes = _lead(db, status="closed", **base)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=said_yes.id, status="closed", tiers="{}"))
    db.commit()
    assert ss.derive_stage(db, said_yes) == "estimate_sent"
    # derive never writes
    assert db.query(SalesAuditLog).count() == 0


# ── new leads ────────────────────────────────────────────────────────────

def test_stamp_new_lead_only_with_the_switch_on(db, engine, ghl_calls):
    lead = _lead(db, owner="ghl", stage="")
    assert ss.stamp_new_lead(db, lead) is False and lead.sales_owner == "ghl"
    SystemConfig.set(db, "dashboard_owns_new_leads", "true")
    db.commit()
    assert ss.stamp_new_lead(db, lead) is True
    assert lead.sales_owner == "dashboard" and lead.sales_stage == "new_lead"


def test_total_cfg_never_collides_with_a_or_b(monkeypatch):
    from services import poller
    pipelines = [
        {"id": "ZSoj", "name": "FENCE STAINING NEW AUTOMATION FLOW", "stages": [{"id": "a1", "name": "New Lead"}]},
        {"id": "QSiq", "name": "STERLING", "stages": [{"id": "b1", "name": "New Lead"}]},
        {"id": ps.TOTAL_PIPELINE_ID, "name": "TOTAL", "stages": [{"id": "t1", "name": "NEW LEAD"}]},
        {"id": "other", "name": "Total sterling export", "stages": []},
    ]
    monkeypatch.setattr(poller, "get_pipelines", lambda loc: pipelines)
    assert poller._find_pipeline_and_stages("loc", poller._CFG_A)[0] == "ZSoj"
    assert poller._find_pipeline_and_stages("loc", poller._CFG_B)[0] == "QSiq"
    assert poller._find_pipeline_and_stages("loc", poller._CFG_TOTAL)[0] == ps.TOTAL_PIPELINE_ID


def test_total_pass_is_off_by_default(db, monkeypatch):
    from services import poller
    monkeypatch.setattr(poller, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    assert poller._total_sync_on() is False
    SystemConfig.set(db, "total_pipeline_sync_on", "true")
    db.commit()
    assert poller._total_sync_on() is True


# ── sales board API ──────────────────────────────────────────────────────

def test_sales_board_shape_and_money(db, monkeypatch):
    from api import sales_board as sb
    monkeypatch.setattr(sb, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    a = _lead(db, stage="estimate_sent", sales_stage_at="2026-11-28T12:00:00+00:00", deal_owner="alanbonner")
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=a.id, status="sent", sent_at="2026-11-28",
                    tiers=json.dumps({"signature": 1200})))
    _lead(db, stage="new_lead")
    _lead(db, owner="ghl", stage="")                         # not on the board
    db.commit()
    out = sb.sales_board(owner="", brand="", user=STAFF)
    cols = {c["stage"]: c for c in out["columns"]}
    assert list(cols) == ["new_lead", "info_needed", "estimate_sent", "won", "closed", "campaign_completed"]
    assert cols["estimate_sent"]["public_stage"] == "estimate_presented"
    assert cols["closed"]["ghl_status"] == "lost"
    assert cols["estimate_sent"]["count"] == 1 and cols["estimate_sent"]["signature_total"] == 1200
    card = cols["estimate_sent"]["cards"][0]
    assert {"id", "name", "address", "owner", "days_in_stage", "next_followup"} <= set(card)
    assert card["owner"] == "alanbonner" and card["days_in_stage"] >= 3
    assert cols["new_lead"]["count"] == 1
    assert sb.sales_board(owner="alanbonner", brand="", user=STAFF)["columns"][0]["count"] == 0
    assert sb.sales_board(owner="", brand="sterling_b", user=STAFF)["columns"][2]["count"] == 0


def test_sales_stage_endpoint_rules(db, engine, ghl_calls, monkeypatch):
    from api import sales_board as sb
    monkeypatch.setattr(sb, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    blank = _lead(db, owner="ghl", stage="")
    with pytest.raises(HTTPException) as e:
        sb.set_sales_stage(blank.id, sb.SalesStageBody(to="closed", reason="spam"), user=STAFF)
    assert e.value.status_code == 409
    lead = _lead(db, stage="estimate_sent")
    # Phase 2A: Won through this endpoint is the authorized override:
    # reason + confirmed value required, and only the configured override
    # users (default alanbonner) may, whatever their role.
    with pytest.raises(HTTPException) as e:
        sb.set_sales_stage(lead.id, sb.SalesStageBody(to="won"), user=STAFF)
    assert e.value.status_code == 400
    other_admin = {"sub": "CruzHanzel", "name": "Cruz", "role": "admin"}
    with pytest.raises(HTTPException) as e:
        sb.set_sales_stage(lead.id, sb.SalesStageBody(to="won", reason="check", job_value=1200, override=True),
                           user=other_admin)
    assert e.value.status_code == 403
    with pytest.raises(HTTPException) as e:
        sb.set_sales_stage(lead.id, sb.SalesStageBody(to="closed"), user=STAFF)
    assert e.value.status_code == 400
    r = sb.set_sales_stage(lead.id, sb.SalesStageBody(to="won", reason="check", job_value=1200), user=ADMIN)
    assert r["sales_stage"] == "won"
    l2 = _lead(db, stage="new_lead")
    assert sb.set_sales_stage(l2.id, sb.SalesStageBody(to="closed", reason="spam"), user=STAFF)["closed_reason"] == "spam"
