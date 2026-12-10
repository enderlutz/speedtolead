"""The lead page's Send with estimate_send_sales_board_on (Alan 2026-12-10).

Send = the dashboard owns the lead. The GHL card goes to Sterling Sales /
Estimate Presented (the lead's own card is MOVED there; a call-in gets one
made there), never A's old ESTIMATE SENT, and the old "estimate sent" tag
is never added. Follow-ups On = Sequence B starts the moment the estimate
is delivered (follow-up 1 is 5 minutes later); Off = it never starts.
Switch off = today's send, unchanged. GHL and the engine are stubbed.
"""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import BackgroundTasks  # noqa: E402

from database import Estimate, Lead, SalesAuditLog, SystemConfig, FollowUpRun  # noqa: E402
from api import estimates as est_api  # noqa: E402
from services import sales_stage as ss  # noqa: E402
from services import sales_flags  # noqa: E402
from services import pipeline_stages as ps  # noqa: E402
import services.ghl as ghl  # noqa: E402
import services.poller as poller  # noqa: E402

A_SENT = "dc3600f2-009b-4075-95fa-786823131416"
USER = {"sub": "alanbonner", "name": "Alan"}


def _flag(db, on=True):
    SystemConfig.set(db, sales_flags.ESTIMATE_SEND_SALES_BOARD, "true" if on else "false")
    db.commit()


def _lead(db, version="v2", opp="opp-a-1", **kw):
    fields = dict(id=str(uuid.uuid4()), contact_name="Kenneth Test", contact_phone="+17135550077",
                  ghl_contact_id=f"c-{uuid.uuid4().hex[:8]}", ghl_location_id="loc-a",
                  ghl_opportunity_id=opp, pipeline_version=version, status="new",
                  created_at="2026-12-10T20:00:00+00:00")
    fields.update(kw)
    lead = Lead(**fields)
    est = Estimate(id=str(uuid.uuid4()), lead_id=lead.id, status="pending", inputs="{}", breakdown="[]",
                   tiers=json.dumps({"essential": 1500, "signature": 1987.16, "legacy": 2400}),
                   created_at="2026-12-10T20:00:00+00:00")
    db.add_all([lead, est])
    db.commit()
    return lead, est


@pytest.fixture
def engine(monkeypatch):
    import services.followup_engine as fe
    calls = []
    monkeypatch.setattr(fe, "enroll", lambda db, lead, family, **k: calls.append(("enroll", lead.id, family, k)) or object())
    monkeypatch.setattr(fe, "stop_runs", lambda db, lead, reason, **k: calls.append(("stop", lead.id, reason, k)) or 0)
    return calls


@pytest.fixture
def ghl_rec(monkeypatch):
    rec = {"update": [], "create": [], "stage": [], "tags": [], "find": []}
    monkeypatch.setattr(ghl, "update_opportunity", lambda opp, **k: rec["update"].append((opp, k)) or True)
    monkeypatch.setattr(ghl, "create_opportunity", lambda **k: rec["create"].append(k) or "opp-sales-new")
    monkeypatch.setattr(ghl, "find_opportunity_for_contact", lambda *a: rec["find"].append(a) or None)
    monkeypatch.setattr(est_api, "update_opportunity_stage", lambda *a, **k: rec["stage"].append(a) or True)
    monkeypatch.setattr(ghl, "add_contact_tag", lambda cid, tag, loc=None: rec["tags"].append(tag) or True)
    monkeypatch.setattr(poller, "_find_pipeline_and_stages", lambda loc, *a: ("pipe-a", {"estimate sent": A_SENT}))
    return rec


def _send(est, followups=None, apply_tag=True):
    body = est_api.ApproveBody(apply_tag=apply_tag, followups=followups)
    return est_api.approve_estimate(est.id, BackgroundTasks(), body, user=USER)


def _delivered(db, lead, est):
    """What the background send does once the text actually went out."""
    db.expire_all()
    lead = db.query(Lead).filter(Lead.id == lead.id).first()
    est_api._sales_stage_estimate_sent(db, lead, USER, est.id)
    db.expire_all()
    return db.query(Lead).filter(Lead.id == lead.id).first()


def _events(db, lead_id, event):
    return [(r.from_value, r.to_value) for r in db.query(SalesAuditLog)
            .filter_by(lead_id=lead_id, event=event).order_by(SalesAuditLog.at).all()]


# ── switch on ────────────────────────────────────────────────────────────

def test_send_moves_the_card_to_sterling_sales_and_starts_b_at_once(db, engine, ghl_rec):
    _flag(db)
    lead, est = _lead(db)
    r = _send(est, followups=True)
    assert r["opportunity_created"] is False
    assert ghl_rec["stage"] == []            # never pushed to A's ESTIMATE SENT
    assert ghl_rec["create"] == []
    db.expire_all()
    row = db.query(Lead).filter(Lead.id == lead.id).first()
    assert row.sales_owner == "dashboard" and row.kanban_column == "estimate_sent"
    assert _events(db, lead.id, "followups") == [("on", "on")]

    row = _delivered(db, row, est)
    assert row.sales_stage == "estimate_sent"
    # Its own A card, moved onto Sterling Sales at Estimate Presented.
    assert len(ghl_rec["update"]) == 1
    opp, k = ghl_rec["update"][0]
    assert opp == "opp-a-1"
    assert k["pipeline_id"] == ps.sales_pipeline_id(db)
    assert k["stage_id"] == ps.sales_stage_id(db, "estimate_sent") == ps.SALES_STAGE_ESTIMATE_PRESENTED
    assert k["status"] == "open"
    assert row.sales_opp_id == "opp-a-1" and row.pipeline_version == "v2"
    # Sequence B starts now, anchored at the delivery, not at 8 PM.
    enrolls = [c for c in engine if c[0] == "enroll"]
    assert [(c[2], c[3]["classification"]) for c in enrolls] == [("B", 2)]
    assert enrolls[0][3]["anchor_at"] == row.seq_b_anchor_at
    assert ("stop", lead.id, "moved_to_B", {"families": ("A",)}) in engine


def test_follow_ups_off_moves_the_card_but_never_starts_b(db, engine, ghl_rec):
    _flag(db)
    lead, est = _lead(db)
    _send(est, followups=False, apply_tag=False)
    row = _delivered(db, lead, est)
    assert row.sales_stage == "estimate_sent"
    assert len(ghl_rec["update"]) == 1
    assert not [c for c in engine if c[0] == "enroll"]
    assert _events(db, lead.id, "followups") == [("on", "off")]
    # The day-0 catch-up skips it too.
    assert ss.enroll_due_b(db, datetime(2026, 12, 12, 3, 0, tzinfo=timezone.utc)) == []


def test_a_call_in_gets_its_card_made_on_sterling_sales(db, engine, ghl_rec):
    _flag(db)
    lead, est = _lead(db, version="contact", opp="")
    _send(est, followups=True)
    row = _delivered(db, lead, est)
    assert len(ghl_rec["create"]) == 1
    made = ghl_rec["create"][0]
    assert made["pipeline_id"] == ps.sales_pipeline_id(db)
    assert made["pipeline_stage_id"] == ps.SALES_STAGE_ESTIMATE_PRESENTED
    assert row.sales_opp_id == "opp-sales-new"
    assert row.pipeline_version == "v2"      # back on the dashboard board
    assert row.ghl_opportunity_id == ""       # no A card was made


def test_no_old_estimate_sent_tag(db, engine, ghl_rec):
    _flag(db)
    lead, _ = _lead(db)
    lead.sales_owner = "dashboard"
    db.commit()
    assert est_api._dashboard_owned(lead)    # the background send skips the tag for these


def test_a_failed_push_stays_queued(db, engine, ghl_rec, monkeypatch):
    from database import SalesOutbox
    _flag(db)
    monkeypatch.setattr(ghl, "update_opportunity", lambda opp, **k: False)
    lead, est = _lead(db)
    _send(est, followups=True)
    row = _delivered(db, lead, est)
    assert row.sales_stage == "estimate_sent"
    box = db.query(SalesOutbox).filter_by(lead_id=lead.id).first()
    assert box.status == "pending" and box.last_error == "update_failed"


def test_a_resend_never_restarts_b(db, engine, ghl_rec):
    _flag(db)
    lead, est = _lead(db)
    _send(est, followups=True)
    _delivered(db, lead, est)
    db.add(FollowUpRun(id="r-b", lead_id=lead.id, sequence_id="s", status="active", family="B"))
    db.commit()
    lead = db.query(Lead).filter(Lead.id == lead.id).first()
    assert ss.enroll_b_now(db, lead) is None


# ── switch off: today's send ─────────────────────────────────────────────

def test_switch_off_is_todays_send(db, engine, ghl_rec):
    lead, est = _lead(db)
    _send(est, followups=True)
    assert ghl_rec["stage"] == [("opp-a-1", A_SENT, "loc-a")]   # A's ESTIMATE SENT, as today
    row = _delivered(db, lead, est)
    assert (row.sales_owner or "ghl") == "ghl"
    assert ghl_rec["update"] == []
    assert not [c for c in engine if c[0] == "enroll"]


def test_switch_off_follow_ups_off_is_the_old_no_tag_send(db, engine, ghl_rec, monkeypatch):
    seen = {}
    monkeypatch.setattr(BackgroundTasks, "add_task", lambda self, fn, **k: seen.update(k))
    lead, est = _lead(db)
    _send(est, followups=False)
    assert seen["apply_tag"] is False
    _send_on = _lead(db)[1]
    _send(_send_on, followups=True, apply_tag=True)
    assert seen["apply_tag"] is True
