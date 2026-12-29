"""One estimate text, only on an explicitly selected first inside-only quote."""
import json
from datetime import datetime

import pytest
from fastapi import BackgroundTasks, HTTPException
from pydantic import ValidationError

from api import estimates
from database import Contact, Estimate, Lead, Proposal, SmsQueue
from services import at_fence_handoff, opportunity_value, sms_worker


INSIDE = ["Inside Front", "Inside Left", "Inside Back", "Inside Right"]
WHEN = "2026-12-28T22:10:00+00:00"
USER = {"sub": "olga", "name": "Olga"}


@pytest.fixture
def sends(db, monkeypatch):
    data = json.dumps({"fence_sides": INSIDE, "linear_feet": 120})
    db.add(Lead(id="lead", contact_name="Jill Test", contact_phone="+15555550100",
                ghl_contact_id="test", pipeline_version="v2", form_data=data))
    db.add(Estimate(id="quote", lead_id="lead", inputs=data,
                    tiers='{"essential": 1000, "signature": 1200, "legacy": 1500}'))
    db.commit()
    out = []
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat("2026-12-28T22:00:00+00:00"))
    monkeypatch.setattr(db, "close", lambda: None)
    for module in (estimates, sms_worker):
        monkeypatch.setattr(module, "get_db", lambda: db)
        monkeypatch.setattr(module, "send_sms", lambda cid, msg, loc: out.append(msg) or True)
    monkeypatch.setattr(estimates, "get_cached_template", lambda: None)
    monkeypatch.setattr(estimates, "_estimate_send_board_on", lambda db: False)
    monkeypatch.setattr(estimates, "_ensure_sterling_a_opportunity", lambda *a: False)
    for name in ("_mark_lead_estimate_sent", "add_contact_note", "notify_estimate_sent",
                 "_record_estimate_sent", "_sales_stage_estimate_sent"):
        monkeypatch.setattr(estimates, name, lambda *a, **kw: None)
    monkeypatch.setattr(opportunity_value, "push_signature_price_if_unset", lambda *a: None)
    monkeypatch.setattr(sms_worker, "_mark_estimate_sent", lambda *a: None)
    monkeypatch.setattr(sms_worker, "_now", lambda: WHEN)
    monkeypatch.setattr(sms_worker.time, "sleep", lambda *a: None)
    return out


def _approve(**kwargs):
    tasks = BackgroundTasks()
    body = estimates.ApproveBody(apply_tag=False, **kwargs)
    result = estimates.approve_estimate("quote", tasks, body, USER)
    for task in tasks.tasks:
        task.func(*task.args, **task.kwargs)
    return result["proposal_url"]


@pytest.mark.parametrize("scheduled", [False, True])
def test_inside_only_one_message_with_the_link(db, sends, scheduled):
    url = _approve(unconfirmed_sections=True, scheduled_send_at=WHEN if scheduled else None)
    expected = (
        "Hi Jill, it's Amy with Sterling Fence Staining. Since we couldn't confirm which sides you "
        "wanted stained, we based your estimate on the inside of your fence only. If you'd like to "
        "change which sections we stain, just let me know. We'll update the estimate, and the price "
        f"may change. Thanks!\n\n{url}"
    )
    if scheduled:
        pending = db.query(SmsQueue).one()
        assert sends == [] and pending.message_body == expected and pending.send_at == WHEN
        db.get(Lead, "lead").contact_name = "Changed after scheduling"
        db.commit()
        sms_worker.process_pending_messages()
        sms_worker.process_pending_messages()
        assert pending.status == "sent"
    else:
        assert db.query(SmsQueue).count() == 0
    assert sends == [expected]


def test_confirmed_inside_only_keeps_normal_text(db, sends):
    url = _approve()
    assert sends == [f"Here it is!\nSterling Fence Staining - Your Estimate\n\n{url}"]
    with pytest.raises(ValidationError):
        estimates.ApproveBody(unconfirmed_sections="true")


def test_confirmed_custom_scheduling_unchanged(db, sends):
    custom_time = "2026-12-29T17:00:00Z"
    url = _approve(scheduled_send_at=custom_time)
    pending = db.query(SmsQueue).one()
    assert pending.send_at == custom_time and sends == []
    assert pending.message_body == f"Here it is!\nSterling Fence Staining - Your Estimate\n\n{url}"


def test_customer_from_at_and_no_usable_names(db):
    lead = Lead(form_data='{"came_in":{"how":"at"}}', contact_name="555-0100")
    msg = at_fence_handoff.unconfirmed_estimate_text(db, lead, "https://example.test", "", "")
    assert msg.startswith("Hi there, this is Sterling Fence Staining. " + at_fence_handoff.SISTER_LINE)
    assert msg.count("https://example.test") == 1


@pytest.mark.parametrize("case", ["outside", "partial", "prior_proposal", "prior_send", "dnc", "email_only",
                                 "wrong_feet", "zero_feet", "not_pending", "late", "dnd_sms"])
def test_invalid_requests_stop_before_approval(db, sends, case):
    lead, est = db.get(Lead, "lead"), db.get(Estimate, "quote")
    if case == "outside":
        est.inputs = json.dumps({"fence_sides": INSIDE + ["Outside Front"]})
    if case == "partial":
        lead.form_data = json.dumps({"fence_sides": INSIDE[:-1]})
    if case == "prior_proposal":
        db.add(Proposal(id="old", token="old", lead_id="lead", estimate_id="previous"))
    if case == "prior_send":
        db.add(Estimate(id="previous", lead_id="lead", status="sent"))
    if case == "dnc":
        lead.do_not_contact = True
    if case == "dnd_sms":
        db.add(Contact(id="fixture", ghl_contact_id=lead.ghl_contact_id, dnd_sms=True))
    if case == "wrong_feet":
        est.inputs = json.dumps({"fence_sides": INSIDE, "linear_feet": "119"})
    if case == "zero_feet":
        est.inputs = lead.form_data = json.dumps({"fence_sides": INSIDE, "linear_feet": "0"})
    if case == "not_pending":
        est.status = "cancelled"
    initial = est.status
    db.commit()
    with pytest.raises(HTTPException) as exc:
        _approve(unconfirmed_sections=True, send_sms=case != "email_only", also_email=case == "email_only",
                 scheduled_send_at="2026-12-29T01:30:00Z" if case == "late" else None)
    assert exc.value.status_code == 400
    assert est.status == initial and not db.query(Proposal).filter_by(estimate_id=est.id).first()
    assert sends == [] and db.query(SmsQueue).count() == 0


def test_stop_before_due_blocks_the_queued_estimate(db, sends):
    lead = db.get(Lead, "lead")
    lead.sales_owner = "dashboard"
    db.commit()
    _approve(unconfirmed_sections=True, scheduled_send_at=WHEN)
    lead.do_not_contact = True
    db.commit()
    sms_worker.process_pending_messages()
    assert db.query(SmsQueue).one().status == "blocked" and not sends


@pytest.mark.parametrize(("now", "target"), [
    ("2026-12-28T13:59:59Z", None),                         # weekday before opening
    ("2026-12-29T01:30:00Z", None),                         # weekday closing
    ("2026-12-29T01:20:00Z", "2026-12-29T01:30:00Z"),      # exactly closing
    ("2026-07-11T22:55:00Z", "2026-07-11T23:05:00Z"),      # Saturday, daylight saving
    ("2026-12-27T16:30:00Z", None),                         # Sunday before opening
    ("2026-12-28T22:00:00Z", "invalid"),
    ("2026-12-28T22:00:00Z", "2026-12-28T22:10:00"),       # no zone
    ("2026-12-28T22:00:00Z", "2026-12-28T21:59:00Z"),      # stale
    ("2026-12-28T22:00:00Z", "2026-12-28T22:45:00Z"),      # custom delay
])
def test_invalid_first_estimate_time(monkeypatch, now, target):
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat(now))
    with pytest.raises(HTTPException) as exc:
        estimates._same_day_send_times(target)
    assert exc.value.status_code == 400


def test_close_and_device_clock_boundaries(monkeypatch):
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat("2026-12-28T22:00:00Z"))
    assert estimates._same_day_send_times("2026-12-28T16:10:03-06:00") == (WHEN, "2026-12-29T01:30:00+00:00")
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat("2026-12-29T01:19:59Z"))
    assert estimates._same_day_send_times("2026-12-29T01:29:59Z")[0] == "2026-12-29T01:29:00+00:00"
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat("2026-12-29T01:29:59Z"))
    assert estimates._same_day_send_times(None) == (None, "2026-12-29T01:30:00+00:00")


@pytest.mark.parametrize("unconfirmed", [False, True])
def test_preset_worker_and_manual_override_respect_original_close(db, sends, monkeypatch, unconfirmed):
    _approve(ten_minute_preset=True, unconfirmed_sections=unconfirmed, scheduled_send_at=WHEN)
    pending = db.query(SmsQueue).one()
    assert pending.send_before == "2026-12-29T01:30:00+00:00"
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat(pending.send_before))
    with pytest.raises(HTTPException, match="closing time"):
        estimates.send_scheduled_sms_now(pending.id, USER)
    alerts = []
    monkeypatch.setattr(estimates, "_alert_team_pipeline_failure",
                        lambda reason, **kw: alerts.append((reason, kw["review_only"])))
    sms_worker.process_pending_messages()
    sms_worker.process_pending_messages()
    assert pending.status == "blocked"
    assert not sends and alerts == [(sms_worker.EXPIRED_PRESET, True)]


def test_cancel_during_worker_wait(db, sends, monkeypatch):
    _approve(unconfirmed_sections=True, scheduled_send_at=WHEN)
    pending = db.query(SmsQueue).one()
    monkeypatch.setattr(sms_worker.time, "sleep", lambda _: estimates.cancel_scheduled_sms(pending.id, USER))
    sms_worker.process_pending_messages()
    assert pending.status == "cancelled" and not sends


def test_unconfirmed_preference_changes_while_queued(db, sends):
    _approve(unconfirmed_sections=True, scheduled_send_at=WHEN)
    db.get(Lead, "lead").do_not_contact = True
    db.commit()
    sms_worker.process_pending_messages()
    assert db.query(SmsQueue).one().status == "blocked" and not sends


def test_delayed_immediate_background_task_cannot_send_after_close(db, sends, monkeypatch):
    tasks = BackgroundTasks()
    estimates.approve_estimate("quote", tasks, estimates.ApproveBody(unconfirmed_sections=True), USER)
    monkeypatch.setattr(estimates.clock, "now_utc", lambda: datetime.fromisoformat("2026-12-29T01:30:00Z"))
    alerts = []
    monkeypatch.setattr(estimates, "_alert_team_pipeline_failure", lambda reason, **kw: alerts.append(reason))
    for task in tasks.tasks:
        task.func(*task.args, **task.kwargs)
    assert not sends and "closing time" in alerts[0]


def test_customer_calls_back_and_rep_cancels_estimate(db, sends, monkeypatch):
    from api import leads
    from services import address_check
    monkeypatch.setattr(leads, "get_db", lambda: db)
    monkeypatch.setattr(address_check, "needs_check", lambda lead: False)
    _approve(ten_minute_preset=True, unconfirmed_sections=True, scheduled_send_at=WHEN)
    info = leads.get_lead("lead")["estimates"][0]
    assert info["same_day_sms"] == {"status": "pending", "send_at": WHEN, "sent_at": None}
    estimates.cancel_estimate("quote", USER)
    sms_worker.process_pending_messages()
    assert not sends and db.query(SmsQueue).one().status == "cancelled"
    assert db.get(Estimate, "quote").status == "pending"
    assert db.query(Proposal).one().status == "cancelled"
    # A corrected proposal should never show the cancelled message or send its old text.
    _approve(ten_minute_preset=True, scheduled_send_at=WHEN)
    assert leads.get_lead("lead")["estimates"][0]["same_day_sms"]["status"] == "pending"
    sms_worker.process_pending_messages()
    assert len(sends) == 1 and "couldn't confirm" not in sends[0]
    assert leads.get_lead("lead")["estimates"][0]["same_day_sms"]["status"] == "sent"


def test_estimate_cancelled_before_background_task(db, sends):
    tasks = BackgroundTasks()
    body = estimates.ApproveBody(unconfirmed_sections=True, scheduled_send_at=WHEN)
    estimates.approve_estimate("quote", tasks, body, USER)
    estimates.cancel_estimate("quote", USER)
    for task in tasks.tasks:
        task.func(*task.args, **task.kwargs)
    assert db.query(SmsQueue).count() == 0 and not sends


def test_existing_queue_survives_deadline_migration(db):
    import database
    from sqlalchemy import text
    db.commit()
    # Only the test fixture's disposable SQLite database is used here.
    with database._engine.begin() as conn:
        assert conn.dialect.name == "sqlite"
        conn.execute(text("ALTER TABLE sms_queue DROP COLUMN send_before"))
        conn.execute(text("INSERT INTO sms_queue (id, lead_id, ghl_contact_id, message_body, send_at, "
                          "apply_tag, also_email) VALUES ('old', 'l', 'c', 'hello', 'later', false, false)"))
    database._run_migrations()
    database._run_migrations()
    original = db.get(SmsQueue, "old")
    assert original.send_before is None and original.message_body == "hello"
