"""The HOA / commercial job card (Alan, 2026-12-22): storage photo, job
photo, repair counter, leaving photo, storage photo. House jobs unchanged.
Synthetic data only."""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from api import crew_tasks, job_visits as jv  # noqa: E402,F401  (crew_tasks: its table)
from services import crew_day, hoa_card  # noqa: E402
from services.company_cam import valid_section  # noqa: E402

DAY = "2026-12-22"
HOURLY = {"sub": "hourlyhand", "name": "Hourly Hand", "role": "worker"}


@pytest.fixture
def worker(db):
    from database import User
    db.add(User(id="w1", username="hourlyhand", display_name="Hourly Hand", password_hash="x", role="worker",
                permissions="{}", created_at="", hourly_rate=18.0))
    db.commit()


def _job(db, crew):
    from database import CompanyCamJob, Lead
    lead = Lead(id=str(uuid.uuid4()), contact_name="Some HOA", address="1 Main St", division="fence", status="closed")
    db.add(lead)
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=lead.id, crew_json=json.dumps(crew)))
    db.commit()
    return lead


def _photo(db, lead_id, section, hour, sub="hourlyhand"):
    from database import CompanyCamPhoto
    at = f"{DAY}T{hour:02d}:00:00+00:00"
    db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=lead_id, section=section, seq=1, uploaded_sub=sub,
                           uploaded_by=sub, taken_at=at, uploaded_at=at))
    db.commit()


def test_storage_photo_sections_are_allowed():
    assert valid_section("storage_start") and valid_section("storage_end")
    assert [s["key"] for s in hoa_card.SECTIONS] == ["storage_start", "stain_before", "stain_after", "storage_end"]


def test_turning_it_on_needs_one_photo_and_can_be_turned_off(db):
    lead = _job(db, [])
    assert not hoa_card.is_on(db, lead.id)
    hoa_card.set_on(db, lead.id, True)
    db.commit()
    assert hoa_card.is_on(db, lead.id)
    assert jv.need_for(db, lead.id) == 1
    hoa_card.set_on(db, lead.id, False)
    db.commit()
    assert not hoa_card.is_on(db, lead.id)


def test_hourly_worker_on_an_hoa_job_today_can_log_the_storage_day(db, worker, monkeypatch):
    from api import worker_shift as ws
    monkeypatch.setattr(ws, "get_db", lambda: db)
    monkeypatch.setattr(crew_day, "houston_day", lambda now=None: DAY)
    lid = _job(db, [{"username": "hourlyhand", "date": DAY, "task": "staining"}]).id
    body = ws.DayTapBody(lat=29.9, lng=-95.6, accuracy=10)
    with pytest.raises(HTTPException):            # not an HOA job yet: day-rate only
        ws.crew_day_start(body, HOURLY)
    hoa_card.set_on(db, lid, True)
    db.commit()
    assert hoa_card.on_crew_today(db, "HourlyHand", DAY)
    out = ws.crew_day_start(body, HOURLY)
    assert out["day"]["start_at"]


def test_someone_not_on_the_hoa_crew_today_cannot(db, worker):
    lead = _job(db, [{"username": "hourlyhand", "date": "2026-12-23", "task": "staining"}])
    hoa_card.set_on(db, lead.id, True)
    db.commit()
    assert not hoa_card.on_crew_today(db, "hourlyhand", DAY)


def test_checking_out_finished_never_closes_an_hoa_job(db, worker, monkeypatch):
    from database import CompanyCamJob
    monkeypatch.setattr(jv, "get_db", lambda: db)
    monkeypatch.setattr(jv, "today", lambda: DAY)
    monkeypatch.setattr(jv, "_now", lambda: f"{DAY}T22:40:00+00:00")
    lead = _job(db, [{"username": "hourlyhand", "date": DAY, "task": "staining"}])
    hoa_card.set_on(db, lead.id, True)
    db.commit()
    for section, hour in (("storage_start", 13), ("stain_before", 14), ("stain_after", 22), ("storage_end", 23)):
        _photo(db, lead.id, section, hour)
    out = jv.leave(lead.id, jv.LeaveBody(reason="finished"), HOURLY)
    assert out["job_done"] is False
    job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead.id).first()
    assert not job.completed_at


def test_storage_photos_are_not_time_at_the_job(db, worker):
    lead = _job(db, [{"username": "hourlyhand", "date": DAY, "task": "staining"}])
    for section, hour in (("storage_start", 13), ("stain_before", 14), ("stain_after", 22), ("storage_end", 23)):
        _photo(db, lead.id, section, hour)
    (v,) = jv.visits(db, lead.id)
    assert v["arrived_at"].startswith(f"{DAY}T14") and v["last_photo_at"].startswith(f"{DAY}T22")


def test_hoa_checklist_only_asks_for_the_leaving_photo(db):
    from api.company_cam import _blockers
    from database import CompanyCamJob, CompanyCamPhoto
    lead = _job(db, [])
    hoa_card.set_on(db, lead.id, True)
    db.commit()
    job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead.id).first()
    assert _blockers(job, []) == ["Leaving the job: one photo."]
    _photo(db, lead.id, "stain_after", 22)
    photos = db.query(CompanyCamPhoto).filter(CompanyCamPhoto.lead_id == lead.id).all()
    assert _blockers(job, photos) == []
