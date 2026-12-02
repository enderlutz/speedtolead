"""Sales tasks API + one-pending-per-kind + permissions (sprint 2026-12-01, WS-BE1)."""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402

from config import get_settings  # noqa: E402
from database import Lead, TaskFollowUp, User  # noqa: E402
from services import on_call as oc  # noqa: E402
from services import sales_tasks as st  # noqa: E402


@pytest.fixture
def quiet(monkeypatch):
    out = []
    monkeypatch.setattr(oc, "message_person", lambda db, u, text, force=False: out.append((u.username, text)) or True)
    monkeypatch.setattr(oc, "_alan", lambda text: out.append(("alan", text)))
    return out


def _user(db, name, role="va", closer=False, fu=False, availability="available"):
    u = User(id=str(uuid.uuid4()), username=name, display_name=name.title(), password_hash="x", role=role,
             phone="+15550100001", ghl_user_id=f"ghl-{name}", closer=closer, followup_specialist=fu,
             availability=availability, availability_at="2026-12-01T14:00:00+00:00")
    db.add(u)
    db.commit()
    return u


def _team(db):
    _user(db, "alanbonner", role="admin", closer=True)
    _user(db, "olga", closer=True)
    _user(db, "Geoconda", fu=True)


def _lead(db, name="Customer"):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, contact_phone="+17135550000", status="new",
                created_at="2026-12-01T14:00:00Z")
    db.add(lead)
    db.commit()
    return lead


def _client(*routers):
    app = FastAPI()
    for r in routers:
        app.include_router(r, prefix="/api")
    return TestClient(app)


def _as(sub, role="va"):
    tok = jwt.encode({"sub": sub, "role": role}, get_settings().auth_secret, algorithm="HS256")
    return {"Authorization": "Bearer " + tok}


@pytest.fixture
def api():
    from api import sales_tasks
    return _client(sales_tasks.router)


# ── create_task ───────────────────────────────────────────────────────────

def test_one_pending_per_lead_and_kind(db):
    lead = _lead(db)
    a = st.create_task(db, lead.id, "new_lead", assigned_to="olga")
    db.commit()
    b = st.create_task(db, lead.id, "new_lead", assigned_to="alanbonner")
    db.commit()
    assert a.id == b.id and b.assigned_to == "olga"
    c = st.create_task(db, lead.id, "followup_touch", assigned_to="Geoconda")
    db.commit()
    assert c.id != a.id
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id, status="pending").count() == 2
    st.finish_task(db, a, "called")
    db.commit()
    d = st.create_task(db, lead.id, "new_lead")
    db.commit()
    assert d.id != a.id                                  # a finished task doesn't block a new one


def test_create_task_survives_a_race_on_the_unique_index(db, monkeypatch):
    lead = _lead(db)
    first = st.create_task(db, lead.id, "closer_handback")
    db.commit()
    real = st.pending_task
    calls = {"n": 0}

    def blind(db_, lead_id, kind):                       # the precheck misses the row once
        calls["n"] += 1
        return None if calls["n"] == 1 else real(db_, lead_id, kind)
    monkeypatch.setattr(st, "pending_task", blind)
    again = st.create_task(db, lead.id, "closer_handback")
    db.commit()
    assert again.id == first.id
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id, kind="closer_handback").count() == 1


def test_unknown_kind_is_refused(db):
    with pytest.raises(ValueError):
        st.create_task(db, "x", "manual")


def test_followup_specialist_fallback(db):
    assert st.followup_specialist(db) == "Geoconda"
    _user(db, "lily2", fu=True)
    assert st.followup_specialist(db) == "lily2"


# ── route_to_closer / ready-to-close ──────────────────────────────────────

def test_route_prefers_available_deal_owner(db, quiet):
    _team(db)
    lead = _lead(db)
    lead.deal_owner = "alanbonner"
    other = _lead(db, "Other")
    st.create_task(db, other.id, "new_lead", assigned_to="alanbonner")   # Alan is busier
    db.commit()
    t = st.route_to_closer(db, lead, reason="wants to book")
    db.commit()
    assert t.assigned_to == "alanbonner"


def test_route_owner_off_goes_to_the_other(db, quiet):
    _team(db)
    db.query(User).filter_by(username="alanbonner").first().availability = "off"
    lead = _lead(db)
    lead.deal_owner = "alanbonner"
    db.commit()
    assert st.route_to_closer(db, lead, reason="price question").assigned_to == "olga"


def test_route_nobody_available_offers_both(db, quiet):
    _team(db)
    for u in db.query(User).all():
        u.availability = "off"
    lead = _lead(db)
    db.commit()
    t = st.route_to_closer(db, lead, reason="financing")
    assert t.assigned_to == ""
    who = {n for n, _ in quiet}
    assert who == {"alan", "olga"}


def _routing_on(db):
    from database import SystemConfig
    SystemConfig.set(db, "closer_routing_on", "true")
    db.commit()


def test_ready_to_close_twice_makes_one_handback(db, api, quiet):
    _team(db)
    _routing_on(db)
    lead = _lead(db)
    r1 = api.post(f"/api/leads/{lead.id}/ready-to-close", json={"reason": "wants to book"}, headers=_as("Geoconda"))
    r2 = api.post(f"/api/leads/{lead.id}/ready-to-close", json={"reason": "again"}, headers=_as("Geoconda"))
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json()["task"]["id"] == r2.json()["task"]["id"]
    assert r2.json()["already_open"] is True
    db.expire_all()
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id, kind="closer_handback").count() == 1
    alerts_after_first = len(quiet)
    assert alerts_after_first > 0


# ── claim / availability / closers ───────────────────────────────────────

def test_claim_api(db, api):
    _team(db)
    lead = _lead(db)
    r = api.post(f"/api/leads/{lead.id}/claim", headers=_as("olga"))
    assert r.json()["ok"] is True and r.json()["claimed_by_name"] == "Amy"
    r = api.post(f"/api/leads/{lead.id}/claim", headers=_as("alanbonner", "admin"))
    assert r.json()["ok"] is False and r.json()["claimed_by"] == "olga"
    assert api.post(f"/api/leads/{lead.id}/claim", headers=_as("Geoconda")).status_code == 403


def test_closer_screens_not_live_while_routing_is_off(db, api):
    _team(db)
    assert api.get("/api/closers", headers=_as("olga")).status_code == 404
    lead = _lead(db)
    assert api.post(f"/api/leads/{lead.id}/ready-to-close", json={"reason": "wants to book"},
                    headers=_as("Geoconda")).status_code == 404


def test_availability_api(db, api):
    _team(db)
    _routing_on(db)
    r = api.post("/api/closers/me/availability", json={"availability": "on_call"}, headers=_as("olga"))
    assert r.status_code == 200 and r.json()["availability"] == "on_call"
    assert api.post("/api/closers/me/availability", json={"availability": "busy"},
                    headers=_as("olga")).status_code == 400
    assert api.post("/api/closers/me/availability", json={"availability": "off"},
                    headers=_as("Geoconda")).status_code == 403
    rows = api.get("/api/closers", headers=_as("Geoconda")).json()
    assert {c["username"]: c["availability"] for c in rows["closers"]} == {"alanbonner": "available", "olga": "on_call"}
    assert {c["name"] for c in rows["closers"]} == {"Alan", "Amy"}
    assert all(c["open_tasks"] == 0 for c in rows["closers"])
    assert rows["followup_specialist"] == "Geoconda"


# ── my tasks + outcomes ──────────────────────────────────────────────────

def test_mine_only_shows_my_tasks(db, api):
    _team(db)
    a, b, c = _lead(db, "A"), _lead(db, "B"), _lead(db, "C")
    st.create_task(db, a.id, "followup_touch", assigned_to="Geoconda", due_at="2099-12-02T15:00:00+00:00")
    st.create_task(db, b.id, "closer_handback", assigned_to="olga")
    st.create_task(db, c.id, "new_lead", assigned_to="")          # offered to both closers
    db.commit()
    g = api.get("/api/sales-tasks/mine", headers=_as("Geoconda")).json()["tasks"]
    assert [t["contact_name"] for t in g] == ["A"]
    o = api.get("/api/sales-tasks/mine", headers=_as("olga")).json()["tasks"]
    assert sorted(t["contact_name"] for t in o) == ["B", "C"]
    adm = api.get("/api/sales-tasks/mine", headers=_as("alanbonner", "admin")).json()["tasks"]
    assert len(adm) == 3
    row = g[0]
    for k in ("contact_name", "address", "phone", "family", "sequence_name", "day_offset", "script",
              "last_interaction", "last_interaction_at", "overdue"):
        assert k in row, k
    assert row["overdue"] is False


def test_outcome_ready_to_close_hands_back_once(db, api, quiet):
    _team(db)
    lead = _lead(db)
    t = st.create_task(db, lead.id, "followup_touch", assigned_to="Geoconda")
    db.commit()
    r = api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "ready_to_close", "note": "wants Friday", "reason": "wants_to_book"},
                 headers=_as("Geoconda"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["task"]["status"] == "done" and body["task"]["outcome"] == "ready_to_close"
    assert body["handback"]["kind"] == "closer_handback" and body["handback"]["assigned_to"] in ("alanbonner", "olga")
    assert "wants to book - wants Friday" in body["handback"]["note"]
    # Finished: a second tap is refused, and still one hand-back.
    assert api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "ready_to_close"},
                    headers=_as("Geoconda")).status_code == 409
    db.expire_all()
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id, kind="closer_handback").count() == 1


def test_outcome_stop_sets_do_not_contact(db, api):
    _team(db)
    lead = _lead(db)
    t = st.create_task(db, lead.id, "followup_touch", assigned_to="Geoconda")
    db.commit()
    assert api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "stop"},
                    headers=_as("Geoconda")).status_code == 200
    db.expire_all()
    assert db.query(Lead).filter_by(id=lead.id).first().do_not_contact is True


def test_outcome_deferred_needs_a_date_and_records_it(db, api):
    _team(db)
    lead = _lead(db)
    t = st.create_task(db, lead.id, "followup_touch", assigned_to="Geoconda")
    db.commit()
    assert api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "deferred"},
                    headers=_as("Geoconda")).status_code == 400
    r = api.post(f"/api/sales-tasks/{t.id}/outcome",
                 json={"outcome": "deferred", "defer_until": "2027-01-05T15:00:00+00:00", "note": "after holidays"},
                 headers=_as("Geoconda"))
    assert r.status_code == 200
    assert "2027-01-05" in r.json()["task"]["note"]


def test_cannot_act_on_someone_elses_task(db, api):
    _team(db)
    lead = _lead(db)
    t = st.create_task(db, lead.id, "closer_handback", assigned_to="olga")
    db.commit()
    assert api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "done"},
                    headers=_as("Geoconda")).status_code == 403
    assert api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "done"},
                    headers=_as("alanbonner", "admin")).status_code == 200


def test_no_answer_on_new_lead_counts_as_the_first_call(db, api):
    _team(db)
    lead = _lead(db)
    t = st.create_task(db, lead.id, "new_lead", assigned_to="olga")
    db.commit()
    api.post(f"/api/sales-tasks/{t.id}/outcome", json={"outcome": "no_answer"}, headers=_as("olga"))
    db.expire_all()
    got = db.query(Lead).filter_by(id=lead.id).first()
    assert got.first_call_at and got.first_call_by == "olga"


# ── daily_tasks: a manual follow-up never cancels sales tasks ─────────────

def test_manual_follow_up_only_cancels_manual(db):
    from api import daily_tasks
    client = _client(daily_tasks.router)
    _team(db)
    lead = _lead(db)
    old_manual = TaskFollowUp(id=str(uuid.uuid4()), lead_id=lead.id, due_at="2026-12-02T15:00:00+00:00",
                              status="pending", kind="manual")
    db.add(old_manual)
    db.commit()
    kinds = {k: st.create_task(db, lead.id, k, assigned_to="olga").id
             for k in ("new_lead", "closer_handback", "promised_callback", "followup_touch")}
    db.commit()
    r = client.post(f"/api/daily-tasks/{lead.id}/follow-up",
                    json={"due_at": "2026-12-03T15:00:00+00:00", "action_type": "call"}, headers=_as("olga"))
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.query(TaskFollowUp).filter_by(id=old_manual.id).first().status == "cancelled"
    for k, tid in kinds.items():
        assert db.query(TaskFollowUp).filter_by(id=tid).first().status == "pending", k
    assert db.query(TaskFollowUp).filter_by(lead_id=lead.id, kind="manual", status="pending").count() == 1


# ── permissions ──────────────────────────────────────────────────────────

def test_closer_gets_alans_sales_keys_but_not_admin(db):
    from api.permissions import CLOSER_SALES_KEYS, apply_closer_permissions, perms_for_user
    _team(db)
    with pytest.raises(ValueError):
        apply_closer_permissions(db, "Geoconda")             # not a closer
    amy = db.query(User).filter_by(username="olga").first()
    amy.permissions = json.dumps({"estimator": False, "manage_users": True})
    db.commit()
    apply_closer_permissions(db, "olga")
    db.commit()
    db.expire_all()
    amy = db.query(User).filter_by(username="olga").first()
    keys = set(perms_for_user(db, amy))
    assert set(CLOSER_SALES_KEYS) <= keys
    assert "manage_users" not in keys
    assert amy.role == "va"
