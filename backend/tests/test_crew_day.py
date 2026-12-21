"""Day-rate workers (Alan, 2026-12-20): Start my day / End my day at the
storage unit, one photo to check in and out of a job, and the day rate paid
once a day."""
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from api import crew_tasks, job_visits as jv  # noqa: E402,F401  (crew_tasks: its table)
from services import crew_day  # noqa: E402

DAY = "2026-12-21"
# 7:12 AM and 4:40 PM Houston (CST = UTC-6).
MORNING = datetime(2026, 12, 21, 13, 12, tzinfo=timezone.utc)
EVENING = datetime(2026, 12, 21, 22, 40, tzinfo=timezone.utc)
STORAGE = (29.90, -95.60)


@pytest.fixture
def workers(db):
    from database import User
    db.add_all([
        User(id="d1", username="newhand", display_name="New Hand", password_hash="x", role="worker",
             permissions="{}", created_at="", day_rate=180.0, day_hours="07:00-17:00"),
        User(id="h1", username="jose", display_name="Jose", password_hash="x", role="worker",
             permissions="{}", created_at="", hourly_rate=16.0),
    ])
    db.commit()


def _job(db, crew):
    from database import CompanyCamJob, Lead
    lead = Lead(id=str(uuid.uuid4()), contact_name="HOA Job", address="1 Main St", division="fence", status="closed")
    db.add(lead)
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=lead.id, crew_json=json.dumps(crew)))
    db.commit()
    return lead


def test_start_and_end_save_time_place_and_late_early(db, workers, monkeypatch):
    monkeypatch.setenv("STORAGE_UNIT_LATLNG", f"{STORAGE[0]},{STORAGE[1]}")
    crew_day.start(db, "newhand", "New Hand", STORAGE[0] + 0.001, STORAGE[1], 20, now=MORNING)
    db.commit()
    row = crew_day.end(db, "newhand", 30.0, -95.6, 20, now=EVENING)   # ~11 km away
    db.commit()
    d = crew_day.as_dict(row, "07:00-17:00", office=True)
    assert d["work_date"] == DAY
    assert d["start_time"] == "7:12 AM" and d["late_min"] == 12
    assert d["end_time"] == "4:40 PM" and d["early_min"] == 20
    assert d["start_where"] == "at the storage unit"
    assert "mi from the storage unit" in d["end_where"]


def test_second_start_keeps_the_first_and_end_needs_a_start(db, workers):
    with pytest.raises(ValueError):
        crew_day.end(db, "newhand", now=EVENING)
    a = crew_day.start(db, "newhand", "New Hand", now=MORNING)
    db.commit()
    b = crew_day.start(db, "newhand", "New Hand", now=EVENING)
    assert a.id == b.id and b.start_at == MORNING.isoformat()


def test_no_location_still_counts(db, workers):
    row = crew_day.start(db, "newhand", "New Hand", None, None, None, now=MORNING)
    db.commit()
    d = crew_day.as_dict(row, office=True)
    assert d["start_time"] == "7:12 AM" and d["start_where"] == "no location" and d["start_map"] == ""


def test_storage_spot_from_settings_table(db, workers, monkeypatch):
    from database import SystemConfig
    monkeypatch.delenv("STORAGE_UNIT_LATLNG", raising=False)
    db.add(SystemConfig(key="storage_unit_latlng", value=f"{STORAGE[0]},{STORAGE[1]}", updated_at=""))
    db.commit()
    row = crew_day.start(db, "newhand", "New Hand", STORAGE[0], STORAGE[1], 10, now=MORNING)
    assert row.start_distance_m == 0.0


def test_day_hours_parse():
    assert crew_day.parse_day_hours("07:00-17:00") == (420, 1020)
    assert crew_day.parse_day_hours("17:00-07:00") is None
    assert crew_day.parse_day_hours("7am-5pm") is None


def _one_photo_job(db, lead):
    from database import SystemConfig
    db.add(SystemConfig(key=jv.PHOTO_MIN_KEY, value=json.dumps({lead.id: 1}), updated_at=""))
    db.commit()


def test_one_photo_only_on_the_listed_job(db, workers):
    hoa = _job(db, [])
    other = _job(db, [])
    _one_photo_job(db, hoa)
    assert jv.need_for(db, hoa.id) == 1
    assert jv.need_for(db, other.id) == 5


def test_a_bad_setting_falls_back_to_five(db, workers):
    from database import SystemConfig
    lead = _job(db, [])
    db.add(SystemConfig(key=jv.PHOTO_MIN_KEY, value="not json", updated_at=""))
    db.commit()
    assert jv.need_for(db, lead.id) == 5


def test_one_photo_check_out_on_the_listed_job_for_everyone(db, workers, monkeypatch):
    from database import CompanyCamPhoto
    monkeypatch.setattr(jv, "get_db", lambda: db)
    monkeypatch.setattr(jv, "today", lambda: DAY)
    monkeypatch.setattr(jv, "_now", lambda: f"{DAY}T22:40:00+00:00")
    lead = _job(db, [{"username": "newhand", "date": DAY, "task": "staining"},
                     {"username": "jose", "date": DAY, "task": "staining"}])
    for sub, section, hour in (("newhand", "stain_before", 14), ("newhand", "stain_after", 22),
                               ("jose", "stain_before", 14), ("jose", "stain_after", 22)):
        db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=lead.id, section=section, seq=1, uploaded_sub=sub,
                               uploaded_by=sub, taken_at=f"{DAY}T{hour}:00:00+00:00", uploaded_at=f"{DAY}T{hour}:00:00+00:00"))
    db.commit()
    _one_photo_job(db, lead)
    jv.leave(lead.id, jv.LeaveBody(reason="early"), {"sub": "newhand", "name": "New Hand", "role": "worker"})
    jv.leave(lead.id, jv.LeaveBody(reason="early"), {"sub": "jose", "name": "Jose", "role": "worker"})
    # Any other job: still 5.
    other = _job(db, [{"username": "jose", "date": DAY, "task": "staining"}])
    db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=other.id, section="stain_before", seq=1, uploaded_sub="jose",
                           uploaded_by="jose", taken_at=f"{DAY}T15:00:00+00:00", uploaded_at=f"{DAY}T15:00:00+00:00"))
    db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=other.id, section="stain_after", seq=1, uploaded_sub="jose",
                           uploaded_by="jose", taken_at=f"{DAY}T21:00:00+00:00", uploaded_at=f"{DAY}T21:00:00+00:00"))
    db.commit()
    with pytest.raises(HTTPException) as e:
        jv.leave(other.id, jv.LeaveBody(reason="early"), {"sub": "jose", "name": "Jose", "role": "worker"})
    assert "5 before photos" in e.value.detail


def test_day_rate_paid_once_a_day_even_on_two_jobs(db, workers):
    from api import hours_log as hl
    _job(db, [{"username": "newhand", "date": DAY, "task": "staining"}])
    _job(db, [{"username": "newhand", "date": DAY, "task": "repairs"},
              {"username": "newhand", "date": "2026-12-22", "task": "staining"}])
    flat = hl.flat_pays(db, "2026-12-21", "2026-12-27", {})
    assert flat[("newhand", DAY)]["total"] == 180.0
    assert flat[("newhand", "2026-12-22")]["total"] == 180.0
    assert ("newhand", DAY) not in hl.hourly_crew_days(db, "2026-12-21", "2026-12-27")


def test_a_pay_typed_on_the_line_still_wins(db, workers):
    from api import hours_log as hl
    _job(db, [{"username": "newhand", "date": DAY, "task": "staining", "pay_type": "flat", "pay": 200}])
    flat = hl.flat_pays(db, "2026-12-21", "2026-12-27", {})
    assert flat[("newhand", DAY)]["total"] == 200.0


def test_crew_sees_only_today_s_photos_on_a_today_only_job(db, monkeypatch):
    """Brent's photos from part one stay, the office sees them all, and the
    new workers see only what was taken today (Alan, 2026-12-20)."""
    from database import CompanyCamPhoto, SystemConfig, User
    from api import company_cam as cc, permissions as perms
    monkeypatch.setattr(perms, "get_db", lambda: db)
    monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(jv, "today", lambda: DAY)
    db.close = lambda: None
    db.add(User(id="w9", username="newhand", display_name="New Hand", password_hash="x", role="worker",
                permissions='{"company_cam": true}', created_at=""))
    lead = _job(db, [{"username": "newhand", "date": DAY, "task": "staining"}])
    old = ("stain_before", "2026-11-05T15:00:00+00:00")
    yesterday = ("stain_after", "2026-12-20T22:00:00+00:00")
    now = ("stain_before", f"{DAY}T14:00:00+00:00")
    for section, at in (old, yesterday, now):
        db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=lead.id, section=section, seq=1, uploaded_sub="x",
                               uploaded_by="x", taken_at=at, uploaded_at=at))
    db.commit()
    crew = {"sub": "newhand", "role": "worker", "perms": []}
    office = {"sub": "alanbonner", "name": "Alan", "role": "admin"}

    def count(user):
        return sum(len(v) for v in cc.get_company_cam(lead.id, user=user)["photos"].values())

    # Not listed yet: everyone sees everything.
    assert count(crew) == 3
    db.add(SystemConfig(key=jv.TODAY_ONLY_KEY, value=json.dumps([lead.id]), updated_at=""))
    db.commit()
    assert count(crew) == 1
    assert count(office) == 3
    assert db.query(CompanyCamPhoto).filter(CompanyCamPhoto.lead_id == lead.id).count() == 3
