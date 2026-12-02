"""Sales-sprint migrations (M1-M9, docs/audits/sprint-72h-plan-2026-12-01.md §2).

Additive only: run twice without error, new columns carry defaults that keep
today's behaviour, and the partial unique indexes block exactly what they
should.
"""
import uuid

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

import database
from database import (
    FollowUpEvent, FollowUpRun, FollowUpSequence, FollowUpStep, Lead, Message,
    SalesAuditLog, TaskFollowUp, User,
)


def _id() -> str:
    return str(uuid.uuid4())


EXPECTED = {
    "leads": {"sales_stage", "sales_stage_at", "closed_reason", "sales_owner", "deal_owner",
              "claimed_by", "claimed_at", "meta_lead_id"},
    "users": {"closer", "followup_specialist", "availability", "availability_at"},
    "followup_sequences": {"family", "version"},
    "followup_steps": {"day_offset", "kind", "approved_at", "approved_by", "enabled"},
    "followup_runs": {"family", "anchor_at", "classification", "deferred_until",
                      "deferral_reason", "cohort", "mode"},
    "followup_events": {"idempotency_key", "outcome"},
    "task_follow_ups": {"kind", "assigned_to", "run_id", "step_index", "outcome"},
    "messages": {"delivery_status", "provider_id"},
    "sales_audit_log": {"id", "lead_id", "actor", "event", "from_value", "to_value", "reason", "at"},
}


def _index_names(table: str) -> set[str]:
    return {i["name"] for i in inspect(database._engine).get_indexes(table)}


def test_migrations_run_twice(db):
    database._run_migrations()
    database._run_migrations()
    database._migrate_sales_sprint()
    insp = inspect(database._engine)
    for table, cols in EXPECTED.items():
        have = {c["name"] for c in insp.get_columns(table)}
        assert cols <= have, (table, cols - have)
    assert "uq_followup_runs_active_family" in _index_names("followup_runs")
    assert "uq_followup_events_idempotency_key" in _index_names("followup_events")
    assert "uq_task_follow_ups_pending_kind" in _index_names("task_follow_ups")
    assert "idx_sales_audit_log_lead" in _index_names("sales_audit_log")


def test_alter_path_on_old_tables_keeps_rows_and_defaults(db):
    """Simulate a pre-sprint production table: build it without the new
    columns, put a row in, migrate twice, check the row is untouched and reads
    back the behaviour-preserving defaults."""
    eng = database._engine
    with eng.begin() as conn:
        conn.execute(text("DROP TABLE followup_steps"))
        conn.execute(text(
            "CREATE TABLE followup_steps (id TEXT PRIMARY KEY, sequence_id TEXT NOT NULL, "
            "position INTEGER DEFAULT 0, delay_hours NUMERIC(10,2) DEFAULT 24, "
            "channel TEXT DEFAULT 'sms', message_template TEXT DEFAULT '')"))
        conn.execute(text("INSERT INTO followup_steps (id, sequence_id, message_template) "
                          "VALUES ('s1', 'q1', 'hello')"))
        conn.execute(text("DROP TABLE task_follow_ups"))
        conn.execute(text(
            "CREATE TABLE task_follow_ups (id TEXT PRIMARY KEY, lead_id TEXT NOT NULL, "
            "due_at TEXT DEFAULT '', status TEXT DEFAULT 'pending')"))
        conn.execute(text("INSERT INTO task_follow_ups (id, lead_id) VALUES ('t1', 'L1')"))
        conn.execute(text("DROP TABLE users"))
        conn.execute(text(
            "CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL, "
            "password_hash TEXT NOT NULL)"))
        conn.execute(text("INSERT INTO users (id, username, password_hash) VALUES ('u1', 'x', 'h')"))

    database._run_migrations()
    database._run_migrations()

    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM followup_steps")).scalar() == 1
        step = conn.execute(text(
            "SELECT message_template, enabled, kind, day_offset FROM followup_steps")).one()
        assert step.message_template == "hello"
        assert bool(step.enabled) is True       # existing steps keep firing
        assert step.kind == "" and step.day_offset is None
        tf = conn.execute(text("SELECT kind, outcome, step_index FROM task_follow_ups")).one()
        assert tf.kind == "manual" and tf.outcome == "" and tf.step_index is None
        u = conn.execute(text("SELECT closer, followup_specialist, availability FROM users")).one()
        assert not u.closer and not u.followup_specialist and u.availability == "off"
    assert "uq_task_follow_ups_pending_kind" in _index_names("task_follow_ups")


def test_orm_defaults_preserve_behaviour(db):
    lead = Lead(id=_id())
    user = User(id=_id(), username=f"u-{_id()}", password_hash="x")
    seq = FollowUpSequence(id=_id(), name="seq")
    step = FollowUpStep(id=_id(), sequence_id=seq.id)
    run = FollowUpRun(id=_id(), lead_id=lead.id, sequence_id=seq.id)
    ev = FollowUpEvent(id=_id(), run_id=run.id, event_type="step_sent", created_at="x")
    tf = TaskFollowUp(id=_id(), lead_id=lead.id)
    msg = Message(id=_id(), lead_id=lead.id)
    db.add_all([lead, user, seq, step, run, ev, tf, msg])
    db.commit()
    for o in (lead, user, seq, step, run, ev, tf, msg):
        db.refresh(o)
    assert lead.sales_stage == "" and lead.sales_owner == "ghl" and lead.claimed_by == ""
    assert lead.meta_lead_id == "" and lead.deal_owner == ""
    assert user.closer is False and user.followup_specialist is False
    assert user.availability == "off" and user.availability_at == ""
    assert seq.family == "" and seq.version == 1
    assert step.enabled is True and step.day_offset is None and step.kind == ""
    assert run.mode == "live" and run.family == "" and run.classification is None
    assert ev.idempotency_key is None and ev.outcome == ""
    assert tf.kind == "manual" and tf.step_index is None and tf.assigned_to == ""
    assert msg.delivery_status == "" and msg.provider_id == ""
    assert step.to_dict()["enabled"] is True
    assert run.to_dict()["mode"] == "live"
    assert tf.to_dict()["kind"] == "manual"


def _run(lead_id, family, status):
    return FollowUpRun(id=_id(), lead_id=lead_id, sequence_id="seq", family=family, status=status)


def test_one_active_run_per_family(db):
    db.add(_run("L1", "A", "active"))
    db.commit()
    db.add(_run("L1", "A", "deferred"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.add(_run("L1", "A", "active"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_active_plus_completed_allowed(db):
    db.add_all([
        _run("L1", "A", "active"),
        _run("L1", "A", "completed"),
        _run("L1", "A", "stopped"),
        _run("L1", "B", "active"),      # other family
        _run("L2", "A", "active"),      # other lead
        _run("L1", "", "active"),       # legacy runs (no family) not covered
        _run("L1", "", "active"),
    ])
    db.commit()
    assert db.query(FollowUpRun).count() == 7


def test_event_idempotency_key_unique_nulls_allowed(db):
    db.add_all([
        FollowUpEvent(id=_id(), run_id="r", event_type="x", created_at="t"),
        FollowUpEvent(id=_id(), run_id="r", event_type="x", created_at="t"),
        FollowUpEvent(id=_id(), run_id="r", event_type="step_sent", created_at="t",
                      idempotency_key="r:0"),
    ])
    db.commit()
    db.add(FollowUpEvent(id=_id(), run_id="r", event_type="step_sent", created_at="t",
                         idempotency_key="r:0"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_task_follow_up_one_pending_per_kind(db):
    db.add_all([
        TaskFollowUp(id=_id(), lead_id="L1", kind="manual", status="pending"),
        TaskFollowUp(id=_id(), lead_id="L1", kind="closer_handback", status="pending"),
        TaskFollowUp(id=_id(), lead_id="L1", kind="manual", status="done"),
        TaskFollowUp(id=_id(), lead_id="L1", kind="manual", status="cancelled"),
    ])
    db.commit()
    db.add(TaskFollowUp(id=_id(), lead_id="L1", kind="manual", status="pending"))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_sales_audit_log_roundtrip(db):
    db.add(SalesAuditLog(id=_id(), lead_id="L1", actor="system", event="stage",
                         from_value="new_lead", to_value="info_needed", reason="", at="t"))
    db.commit()
    assert db.query(SalesAuditLog).filter_by(lead_id="L1").count() == 1
