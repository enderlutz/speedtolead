"""Picket counter on a job card (Alan, 2026-12-21): Pickets marked and
Pickets replaced, turned on per job by the office, counted by the crew."""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from api import picket_tracker as pt  # noqa: E402

CREW = {"sub": "newhand", "name": "New Hand", "role": "worker", "perms": []}
OFFICE = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


@pytest.fixture
def lead(db, monkeypatch):
    from database import CompanyCamJob, Lead
    from api import company_cam as cc
    monkeypatch.setattr(pt, "get_db", lambda: db)
    monkeypatch.setattr(cc, "get_db", lambda: db)
    db.close = lambda: None
    ld = Lead(id=str(uuid.uuid4()), contact_name="HOA Job", address="1 Main St", division="fence", status="closed")
    db.add(ld)
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=ld.id, crew_json="[]"))
    db.commit()
    return ld


def tap(lead, what, change, user=CREW):
    return pt.tap_pickets(lead.id, pt.Tap(what=what, change=change), user=user)


def test_off_until_the_office_turns_it_on(db, lead):
    assert pt.get_pickets(lead.id, user=CREW) == {"on": False, "marked": 0, "replaced": 0, "log": []}
    with pytest.raises(HTTPException) as e:
        tap(lead, "marked", 1)
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        pt.switch_pickets(lead.id, pt.Switch(on=True), user=CREW)       # crew can't turn it on
    assert e.value.status_code == 403
    assert pt.switch_pickets(lead.id, pt.Switch(on=True), user=OFFICE)["on"] is True


def test_counts_go_up_and_down_never_below_zero_and_every_tap_is_logged(db, lead):
    pt.switch_pickets(lead.id, pt.Switch(on=True), user=OFFICE)
    tap(lead, "marked", 5)
    tap(lead, "marked", 1)
    tap(lead, "replaced", 1)
    s = tap(lead, "replaced", -3)                                         # only 1 to take back
    assert (s["marked"], s["replaced"]) == (6, 0)
    assert [(l["what"], l["change"]) for l in s["log"]] == [("replaced", -1), ("replaced", 1), ("marked", 1), ("marked", 5)]
    assert all(l["by"] == "New Hand" for l in s["log"])
    s = tap(lead, "replaced", -1)                                         # nothing to take back: no log line
    assert s["replaced"] == 0 and len(s["log"]) == 4


def test_turning_it_off_keeps_the_counts_and_bad_taps_are_refused(db, lead):
    from database import SystemConfig
    pt.switch_pickets(lead.id, pt.Switch(on=True), user=OFFICE)
    tap(lead, "marked", 10)
    pt.switch_pickets(lead.id, pt.Switch(on=False), user=OFFICE)
    pt.switch_pickets(lead.id, pt.Switch(on=True), user=OFFICE)
    assert pt.get_pickets(lead.id, user=OFFICE)["marked"] == 10
    for what, change in (("painted", 1), ("marked", 0), ("marked", 501)):
        with pytest.raises(HTTPException) as e:
            tap(lead, what, change)
        assert e.value.status_code == 400
    # Another job's counts are its own.
    saved = json.loads(SystemConfig.get(db, pt.KEY))
    assert list(saved) == [lead.id]
