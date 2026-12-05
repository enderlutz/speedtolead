"""Queued estimate texts and screenshot leads under the sales switches
(sprint 2026-12-01). Switches off = exactly today's behaviour."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from database import Lead, SmsQueue, SystemConfig
from services import sms_worker as sw

STAFF = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


@pytest.fixture
def worker(monkeypatch):
    out = {"sent": [], "tags": [], "stage": [], "events": []}
    monkeypatch.setattr(sw, "send_sms", lambda cid, body, loc=None: out["sent"].append((cid, body)) or True)
    monkeypatch.setattr(sw.time, "sleep", lambda s: None)
    monkeypatch.setattr(sw, "log_event", lambda lid, ev, *a, **k: out["events"].append(ev))
    monkeypatch.setattr(sw, "publish", lambda *a, **k: None)
    import services.ghl as g
    monkeypatch.setattr(g, "add_contact_tag", lambda cid, tag, loc=None: out["tags"].append(tag) or True)
    import api.estimates as est
    monkeypatch.setattr(est, "_estimate_sent_tag", lambda lead: "estimate sent", raising=False)
    from services import sales_stage
    monkeypatch.setattr(sales_stage, "mark_estimate_sent",
                        lambda db, lead, actor="system", **k: out["stage"].append(lead.id) or True)
    return out


def _queued(db, owner="ghl"):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Customer", contact_phone="+17135550000", ghl_contact_id="c-1",
                pipeline_version="v2", status="estimated", sales_owner=owner, created_at="2026-12-01T14:00:00Z")
    db.add(lead)
    msg = SmsQueue(id=str(uuid.uuid4()), lead_id=lead.id, ghl_contact_id="c-1", message_body="Your estimate",
                   proposal_url="https://x/p", status="pending", apply_tag=True,
                   send_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())
    db.add(msg)
    db.commit()
    return lead, msg


def _status(db, msg):
    db.expire_all()
    return db.query(SmsQueue).filter_by(id=msg.id).first().status


def test_ghl_lead_unchanged(db, worker):
    lead, msg = _queued(db)
    sw.process_pending_messages()
    assert _status(db, msg) == "sent"
    assert worker["sent"] == [("c-1", "Your estimate")]
    assert worker["tags"] == ["estimate sent"]
    # 2026-12-05: GHL leads now reach mark_estimate_sent too, which only
    # stamps the Sequence B anchor for them (no stage move; that is tested
    # in test_sequence_b_blueprint.test_scheduled_send_stamps_ghl_owned_leads).
    assert worker["stage"] == [lead.id]


def test_dashboard_lead_no_ghl_tag_and_moves_to_estimate_sent(db, worker):
    lead, msg = _queued(db, owner="dashboard")
    sw.process_pending_messages()
    assert _status(db, msg) == "sent"
    assert worker["tags"] == []
    assert "estimate_sent_tag_skipped" in worker["events"]
    assert worker["stage"] == [lead.id]


def test_dashboard_lead_blocked_by_eligibility(db, worker, monkeypatch):
    from services import sales_stage
    monkeypatch.setattr(sales_stage, "estimate_sms_allowed", lambda db, lead: (False, "dnc"))
    lead, msg = _queued(db, owner="dashboard")
    sw.process_pending_messages()
    assert _status(db, msg) == "blocked"
    assert worker["sent"] == [] and worker["stage"] == []


# ── Screenshot leads ─────────────────────────────────────────────────────

@pytest.fixture
def ghl(monkeypatch):
    import services.ghl as g
    monkeypatch.setattr(g, "upsert_contact", lambda loc, **kw: "ghl-new-1")
    monkeypatch.setattr(g, "add_contact_note", lambda cid, body, location_id=None: "n1")


def test_manual_lead_switch_off_stays_ghl(db, ghl):
    from api import lead_from_screenshot as lfs
    out = lfs.create_manual_lead(lfs.ManualLead(name="Pat Doe", phone="713-555-0102"), STAFF)
    db.expire_all()
    lead = db.query(Lead).filter_by(id=out["lead_id"]).first()
    assert (lead.sales_owner or "ghl") == "ghl" and (lead.sales_stage or "") == ""


def test_manual_lead_switch_on_is_dashboard_owned(db, ghl, monkeypatch):
    from api import lead_from_screenshot as lfs
    from services import sales_stage
    pushed = []
    monkeypatch.setattr(sales_stage, "push_total_stage",
                        lambda db, lead, stage, actor="system": pushed.append((lead.id, stage, actor)) or True)
    SystemConfig.set(db, "dashboard_owns_new_leads", "true")
    db.commit()
    out = lfs.create_manual_lead(lfs.ManualLead(name="Pat Doe", phone="713-555-0103"), STAFF)
    db.expire_all()
    lead = db.query(Lead).filter_by(id=out["lead_id"]).first()
    assert lead.sales_owner == "dashboard" and lead.sales_stage == "new_lead"
    assert pushed == [(lead.id, "new_lead", "alanbonner")]
