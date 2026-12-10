"""BE2 API (sales sprint 2026-12-01): sequences by family, approve/disable,
shadow report, sales flags, seed."""
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import followups as api  # noqa: E402
from database import FollowUpStep, Lead  # noqa: E402
from services import followup_engine as fe  # noqa: E402

ADMIN = {"sub": "alanbonner", "role": "admin"}


def test_seed_then_list_family_with_steps(db):
    first = api.seed_sterling(ADMIN)["seeded"]
    again = api.seed_sterling(ADMIN)["seeded"]
    assert first["B"]["created"] and not again["B"]["created"]
    out = api.list_sequences(family="B", user=ADMIN)["sequences"]
    assert len(out) == 1 and out[0]["family"] == "B"
    steps = out[0]["steps"]
    assert len(steps) == 27          # Sequence B = the blueprint's 27 slots
    s = steps[2]
    assert s["day_offset"] == 1 and s["kind"] == "sms" and s["text"] and s["enabled"] is False and s["approved_at"] == ""
    # without family the old shape is unchanged
    assert "steps" not in api.list_sequences(family=None, user=ADMIN)["sequences"][0]


def test_approve_and_disable(db):
    api.seed_sterling(ADMIN)
    out = api.list_sequences(family="A", user=ADMIN)["sequences"][0]["steps"]
    sms = out[2]
    approved = api.approve_step(sms["id"], ADMIN)["step"]
    assert approved["enabled"] is True and approved["approved_by"] == "alanbonner" and approved["approved_at"]
    disabled = api.disable_step(sms["id"], ADMIN)["step"]
    assert disabled["enabled"] is False
    mail = next(s for s in out if s["kind"] == "mail")
    with pytest.raises(HTTPException):
        api.approve_step(mail["id"], ADMIN)


def test_sales_flags(db):
    flags = api.get_sales_flags(ADMIN)["flags"]
    assert flags["followup_shadow"] is True and flags["closer_routing_on"] is False
    flags = api.set_sales_flag(api.SalesFlagBody(key="closer_routing_on", on=True), ADMIN)["flags"]
    assert flags["closer_routing_on"] is True
    with pytest.raises(HTTPException):
        api.set_sales_flag(api.SalesFlagBody(key="made_up", on=True), ADMIN)


def test_shadow_report_groups_what_would_send(db, monkeypatch):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    from services.sequence_seed import seed_sterling_sequences
    from _legacy_b_fixture import TEXTS_B   # engine mechanics on a plain-text B
    seed_sterling_sequences(db, b_texts=TEXTS_B)
    for st in db.query(FollowUpStep).filter(FollowUpStep.position >= 2).all():
        st.enabled, st.approved_at = True, now.isoformat()
    lead = Lead(id=str(uuid.uuid4()), contact_name="Test Person", ghl_contact_id=str(uuid.uuid4()),
                pipeline_version="v2", status="new", created_at=now.isoformat())
    db.add(lead)
    db.commit()
    run = fe.enroll(db, lead, "B", classification=2, anchor_at=(now - timedelta(days=1)).isoformat(), mode="shadow")
    # Pretend it's noon Central on a weekday so quiet hours don't interfere.
    noon = datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc)
    run.anchor_at = (noon - timedelta(days=1, minutes=1)).isoformat()
    db.commit()
    monkeypatch.setattr(fe, "_now_dt", lambda: noon)
    monkeypatch.setattr(fe, "_now", lambda: now.isoformat())
    fe._SENT_THIS_TICK.clear()
    fe._advance_run(db, run)
    db.commit()
    rep = api.shadow_report(days=30, user=ADMIN)
    assert rep["totals"].get("shadow") == 1
    # day-0 closer calls: the first is a day old (missed), the second still pending approval
    assert rep["totals"].get("skipped_missed") == 1
    assert rep["totals"].get("blocked_unapproved") == 1
    item = next(i for i in rep["items"] if i["outcome"] == "shadow")
    assert item["kind"] == "sms" and item["step_position"] == 2 and "Reply STOP" not in item["body"]
    assert rep["same_day_doubles"] == []
