"""Two-part flat pay and non-customer crew stops (Alan, 2026-12-13: Chris's
day = Inventory $20, then Kavya "$25 for going, +$30 if you clean")."""
import json
import uuid

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import company_cam as api_cc, crew_tasks as api_ct, hours_log
from api.auth import get_current_user
from crew_task_models import CrewDayTask
from database import CompanyCamJob, CompanyCamPhoto, Lead, User
from services.crew_extras import extra_earned, line_pay

DAY = "2026-12-13"


def _setup(db, extra=True):
    db.add(User(id=str(uuid.uuid4()), username="Chris", display_name="Chris", role="worker", password_hash="x"))
    lid = str(uuid.uuid4())
    db.add(Lead(id=lid, contact_name="Kavya Reddy", address="1 Main"))
    line = {"username": "Chris", "date": DAY, "task": "cleaning", "order": 2, "pay_type": "flat", "pay": 25}
    if extra:
        line.update({"pay_extra": 30, "pay_extra_label": "If you clean"})
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=lid, crew_json=json.dumps([line])))
    db.add(CrewDayTask(id="t1", username="Chris", work_date=DAY, sort_order=1, title="Inventory", pay=20,
                       note="Count the stain", done_at=""))
    db.commit()
    return lid, line


def test_extra_counts_only_after_the_after_cleaning_photos(db):
    lid, line = _setup(db)
    assert line_pay(db, lid, line) == 25
    db.add(CompanyCamPhoto(id="p1", lead_id=lid, section="clean_after", seq=1, taken_at="2026-12-13T22:00:00Z"))
    db.commit()
    assert extra_earned(db, lid, line) and line_pay(db, lid, line) == 55
    assert line_pay(db, lid, {**line, "pay_extra_done": False}) == 25


def test_crew_hours_counts_the_task_and_the_extra(db):
    lid, _ = _setup(db)
    flat = hours_log.flat_pays(db, DAY, DAY, {})
    day = flat[("chris", DAY)]
    assert day["total"] == 45   # inventory 20 + going 25 (not cleaned yet)
    assert {ln["job"] for ln in day["lines"]} == {"Kavya Reddy", "Inventory"}
    db.add(CompanyCamPhoto(id="p1", lead_id=lid, section="clean_after", seq=1, taken_at="2026-12-13T22:00:00Z"))
    db.commit()
    assert hours_log.flat_pays(db, DAY, DAY, {})[("chris", DAY)]["total"] == 75


def test_crew_list_shows_the_task_and_both_pay_parts(db, monkeypatch):
    _setup(db)
    import api.permissions as perms
    def fake(key):
        def check(user):
            if key in (user.get("perms") or []):
                return user
            from fastapi import HTTPException
            raise HTTPException(403, "no")
        return check
    monkeypatch.setattr(perms, "require_perm", fake)
    app = FastAPI()
    app.include_router(api_cc.router, prefix="/api")
    app.include_router(api_ct.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: {"sub": "Chris", "role": "worker", "perms": ["company_cam"]}
    c = TestClient(app)
    rows = c.get("/api/company-cam-jobs").json()
    task = next(r for r in rows if r.get("task_id"))
    job = next(r for r in rows if not r.get("task_id"))
    assert task["name"] == "Inventory" and task["pay"] == 20 and task["order"] == 1
    assert job["pay"] == 25 and job["pay_extra"] == 30 and job["pay_extra_label"] == "If you clean"
    assert job["pay_extra_earned"] is False
    assert rows.index(task) < rows.index(job)
    assert c.post("/api/crew-tasks/t1/done").json()["done_at"]


def test_editing_the_pay_from_an_old_screen_keeps_the_extra(db):
    lid, _ = _setup(db)
    job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lid).first()
    e = api_cc._crew_entries(job)[0]
    assert e["pay_extra"] == 30   # survives the read used by every crew write
