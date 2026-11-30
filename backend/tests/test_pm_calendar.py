"""PM HQ calendar (Alan, 2026-10-18): days put on a job here are the same
crew days the customer's Company Cam profile edits; only admins add them;
progress comes from the crew's checklists and buttons."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from api import company_cam as cc  # noqa: E402
from api import pm_calendar as pm  # noqa: E402
from database import CompanyCamJob, Lead, User  # noqa: E402

ALAN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}
OLGA = {"sub": "olga", "name": "Olga", "role": "va"}
CHRIS = {"sub": "Chris", "name": "Chris", "role": "worker"}


def _seed(db):
    db.add(Lead(id="Y", contact_name="YOGI", address="1 Oak St, Cypress", status="closed"))
    db.add(Lead(id="T", contact_name="Taiyeb", address="2 Elm St, Cypress", status="closed"))
    db.add(User(id="u1", username="Chris", display_name="Chris", role="worker", password_hash="x"))
    db.add(User(id="u2", username="BrentBrown", display_name="Brent", role="worker", password_hash="x"))
    db.commit()


def _days(db, lead_id):
    return [(e["username"], e["date"], e["task"]) for e in cc._crew_entries(db.query(CompanyCamJob).filter_by(lead_id=lead_id).first())]


def test_a_day_added_in_pm_hq_is_the_jobs_crew_day(db, monkeypatch):
    _seed(db)
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-20", username="chris", task="cleaning"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-21", username="Chris", task="staining"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-21", username="Chris", task="staining"), user=ALAN)  # twice = once
    assert _days(db, "Y") == [("Chris", "2026-10-20", "cleaning"), ("Chris", "2026-10-21", "staining")]
    cal = pm.calendar("2026-10-01", "2026-10-31", user=ALAN)
    assert [(d["name"], d["date"], d["person"], d["task"]) for d in cal["days"]] == [
        ("YOGI", "2026-10-20", "Chris", "cleaning"), ("YOGI", "2026-10-21", "Chris", "staining")]
    assert cal["can_edit"] is True
    pm.unassign(pm.DayBody(lead_id="Y", date="2026-10-20", username="Chris", task="cleaning"), user=ALAN)
    assert _days(db, "Y") == [("Chris", "2026-10-21", "staining")]


def test_only_admins_add_days_and_the_crew_cant_open_it():
    from api.auth import require_admin
    with pytest.raises(HTTPException):
        require_admin(OLGA)
    with pytest.raises(HTTPException):
        pm._office(CHRIS)
    assert pm._office(OLGA) == OLGA


def test_the_crew_sees_each_of_their_days_on_a_job(db, monkeypatch):
    _seed(db)
    db.add(CompanyCamJob(id="J", lead_id="Y", crew_json=json.dumps([
        {"username": "Chris", "date": "2026-10-20", "task": "cleaning", "pay_type": "flat", "pay": 100},
        {"username": "Chris", "date": "2026-10-21", "task": "staining", "pay_type": "flat", "pay": 100},
        {"username": "BrentBrown", "date": "2026-10-21", "task": "staining"}])))
    db.commit()
    monkeypatch.setattr(cc, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(cc, "_sees_all", lambda u: u.get("role") in ("admin", "va"))
    import api.permissions as perms
    monkeypatch.setattr(perms, "require_perm", lambda *_a, **_k: (lambda u: u))
    rows = cc.company_cam_jobs("", user=CHRIS)
    assert [(r["date"], r["task"], r["pay"]) for r in rows] == [("2026-10-20", "cleaning", 100.0), ("2026-10-21", "staining", 100.0)]


def test_progress_follows_the_checklists_and_buttons():
    j = CompanyCamJob(cleaner_checklist_json="[]", stainer_checklist_json="[]")
    assert pm.progress(j)["percent"] == 0 and pm.progress(j)["stage"] == "Not started"
    j.cleaner_checklist_json = json.dumps([i["key"] for i in pm.CLEANER_CHECKLIST])
    assert pm.progress(j)["percent"] == 40 and pm.progress(j)["stage"] == "Cleaned, ready to stain"
    j.stainer_checklist_json = json.dumps([pm.STAINER_CHECKLIST[0]["key"], "junk"])
    p = pm.progress(j)
    assert p["stage"] == "Staining" and 40 < p["percent"] < 50
    j.almost_done_sent_at = "2026-10-18T20:00:00"
    assert pm.progress(j)["percent"] == 90
    j.completed_at = "2026-10-18T21:00:00"
    assert pm.progress(j) | {} == pm.progress(j) and pm.progress(j)["percent"] == 100


def test_today_and_past(db, monkeypatch):
    _seed(db)
    db.add(CompanyCamJob(id="J1", lead_id="Y", crew_json=json.dumps([{"username": "Chris", "date": "2026-10-18", "task": "cleaning"}])))
    db.add(CompanyCamJob(id="J2", lead_id="T", completed_at="2026-10-17T22:00:00", final_color="Darkest Night",
                         crew_json=json.dumps([{"username": "Chris", "date": "2026-10-16", "task": "cleaning"},
                                               {"username": "BrentBrown", "date": "2026-10-17", "task": "staining"}])))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(pm, "_today_ct", lambda: "2026-10-18")
    t = pm.today(user=ALAN)
    assert [(c["name"], [x["person"] for x in c["crew"]]) for c in t["jobs"]] == [("YOGI", ["Chris"])]
    past = pm.past(user=ALAN)
    assert [p["name"] for p in past] == ["Taiyeb"]
    assert past[0]["color"] == "Darkest Night" and [c["person"] for c in past[0]["crew"]] == ["Chris", "Brent"]


def test_the_days_order_is_set_kept_and_followed_by_the_crew(db, monkeypatch):
    """Alan, 2026-10-18: Jose stains exolei's fence first, then Laura's."""
    _seed(db)
    db.add(Lead(id="E", contact_name="exolei Morales", address="811 Remwick Dr", status="closed"))
    db.add(Lead(id="L", contact_name="Laura Henderson", address="33202 Big Spruce Dr", status="closed"))
    db.add(User(id="u3", username="Jose Arthur", display_name="Jose Arthur", role="worker", password_hash="x"))
    db.commit()
    for mod in (pm, cc):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="L", date="2026-10-19", username="Jose Arthur", task="staining"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="E", date="2026-10-19", username="Jose Arthur", task="staining"), user=ALAN)
    names = lambda: [d["name"] for d in pm.calendar("2026-10-19", "2026-10-19", user=ALAN)["days"]]  # noqa: E731
    assert names() == ["Laura Henderson", "exolei Morales"]  # in the order they were added
    pm.reorder(pm.OrderBody(date="2026-10-19", lead_ids=["E", "L"]), user=ALAN)
    assert names() == ["exolei Morales", "Laura Henderson"]
    # The profile saving its crew list keeps the order.
    job = db.query(CompanyCamJob).filter_by(lead_id="E").first()
    monkeypatch.setattr(cc, "_sees_all", lambda u: u.get("role") in ("admin", "va"))
    import api.permissions as perms
    monkeypatch.setattr(perms, "require_perm", lambda *_a, **_k: (lambda u: u))
    cc.update_company_cam("E", cc.CompanyCamPatch(crew=[{"username": "Jose Arthur", "date": "2026-10-19", "task": "staining"}]), user=ALAN)
    db.refresh(job)
    assert cc._crew_entries(job)[0]["order"] == 1
    assert names() == ["exolei Morales", "Laura Henderson"]
    # The crew's own list runs in the same order.
    jose = {"sub": "Jose Arthur", "role": "worker"}
    assert [r["name"] for r in cc.company_cam_jobs("", user=jose)] == ["exolei Morales", "Laura Henderson"]



def test_each_worker_has_their_own_order_for_the_day(db, monkeypatch):
    """Monday: Chris cleans Jerry then Christopher; Jose stains exolei then Laura.
    Moving Chris's jobs leaves Jose's alone."""
    _seed(db)
    for lid, name in (("J", "Jerry Tuyo"), ("C", "Christopher"), ("E", "exolei Morales"), ("L", "Laura Henderson")):
        db.add(Lead(id=lid, contact_name=name, address="x", status="closed"))
    db.add(User(id="u3", username="Jose Arthur", display_name="Jose Arthur", role="worker", password_hash="x"))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    for lid, who, task in (("C", "Chris", "cleaning"), ("J", "Chris", "cleaning"), ("E", "Jose Arthur", "staining"), ("L", "Jose Arthur", "staining")):
        pm.assign(pm.DayBody(lead_id=lid, date="2026-10-19", username=who, task=task), user=ALAN)
    def lane(who):
        return [d["name"] for d in pm.calendar("2026-10-19", "2026-10-19", user=ALAN)["days"] if d["username"] == who]
    assert lane("Chris") == ["Christopher", "Jerry Tuyo"] and lane("Jose Arthur") == ["exolei Morales", "Laura Henderson"]
    pm.reorder(pm.OrderBody(date="2026-10-19", lead_ids=["J", "C"], username="Chris"), user=ALAN)
    assert lane("Chris") == ["Jerry Tuyo", "Christopher"]
    assert lane("Jose Arthur") == ["exolei Morales", "Laura Henderson"]


def test_two_people_can_stain_the_same_job_together(db, monkeypatch):
    """Alan, 2026-10-18: Jose and Alfredo stain exolei's fence together."""
    _seed(db)
    db.add(Lead(id="E", contact_name="exolei Morales", address="x", status="closed"))
    db.add(User(id="u3", username="Jose Arthur", display_name="Jose Arthur", role="worker", password_hash="x"))
    db.add(User(id="u4", username="Alfredo", display_name="Alfredo", role="worker", password_hash="x"))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="E", date="2026-10-19", username="Jose Arthur", task="staining"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="E", date="2026-10-19", username="Alfredo", task="staining"), user=ALAN)
    days = pm.calendar("2026-10-19", "2026-10-19", user=ALAN)["days"]
    assert sorted((d["person"], d["task"]) for d in days) == [("Alfredo", "staining"), ("Jose Arthur", "staining")]
    monkeypatch.setattr(cc, "_sees_all", lambda u: u.get("role") in ("admin", "va"))
    import api.permissions as perms
    monkeypatch.setattr(perms, "require_perm", lambda *_a, **_k: (lambda u: u))
    assert cc.crew_guard("E", user={"sub": "Alfredo", "role": "worker"})["sub"] == "Alfredo"
    assert [r["name"] for r in cc.company_cam_jobs("", user={"sub": "Alfredo", "role": "worker"})] == ["exolei Morales"]


def test_a_helpers_order_follows_the_main_tech(db, monkeypatch):
    """Alfredo rides with Jose: drag Jose's jobs and Alfredo's list follows."""
    _seed(db)
    for lid, name in (("E", "exolei Morales"), ("L", "Laura Henderson")):
        db.add(Lead(id=lid, contact_name=name, address="x", status="closed"))
    db.add(User(id="u3", username="Jose Arthur", display_name="Jose Arthur", role="worker", password_hash="x"))
    db.add(User(id="u4", username="Alfredo", display_name="Alfredo", role="worker", password_hash="x"))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    for lid in ("L", "E"):
        pm.assign(pm.DayBody(lead_id=lid, date="2026-10-19", username="Jose Arthur", task="staining"), user=ALAN)
        pm.assign(pm.DayBody(lead_id=lid, date="2026-10-19", username="Alfredo", task="staining", helper=True), user=ALAN)
    def lane(who):
        return [d["name"] for d in pm.calendar("2026-10-19", "2026-10-19", user=ALAN)["days"] if d["username"] == who]
    assert lane("Alfredo") == lane("Jose Arthur") == ["Laura Henderson", "exolei Morales"]
    pm.reorder(pm.OrderBody(date="2026-10-19", lead_ids=["E", "L"], username="Jose Arthur"), user=ALAN)
    assert lane("Alfredo") == lane("Jose Arthur") == ["exolei Morales", "Laura Henderson"]
    alf = [d for d in pm.calendar("2026-10-19", "2026-10-19", user=ALAN)["days"] if d["username"] == "Alfredo"][0]
    assert alf["helper"] is True and alf["with"] == ["Jose Arthur"]
    monkeypatch.setattr(cc, "_sees_all", lambda u: u.get("role") in ("admin", "va"))
    import api.permissions as perms
    monkeypatch.setattr(perms, "require_perm", lambda *_a, **_k: (lambda u: u))
    assert [r["name"] for r in cc.company_cam_jobs("", user={"sub": "Alfredo", "role": "worker"})] == ["exolei Morales", "Laura Henderson"]


def test_a_fence_that_needs_no_cleaning(db, monkeypatch):
    """exolei's fence is brand new: no cleaning photos owed, cleaning counts as
    done in the progress, and only the office can say so."""
    _seed(db)
    monkeypatch.setattr(cc, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    monkeypatch.setattr(cc, "_sees_all", lambda u: u.get("role") in ("admin", "va"))
    import api.permissions as perms
    monkeypatch.setattr(perms, "require_perm", lambda *_a, **_k: (lambda u: u))
    db.add(CompanyCamJob(id="J", lead_id="Y", crew_json="[]")); db.commit()
    job = db.query(CompanyCamJob).filter_by(lead_id="Y").first()
    assert any("Before-cleaning" in b for b in cc._blockers(job, []))
    with pytest.raises(HTTPException):
        cc.update_company_cam("Y", cc.CompanyCamPatch(no_cleaning=True), user=CHRIS)
    cc.update_company_cam("Y", cc.CompanyCamPatch(no_cleaning=True), user=ALAN)
    db.refresh(job)
    assert job.no_cleaning is True
    assert not any("cleaning photos" in b.lower() for b in cc._blockers(job, []))
    assert pm.progress(job)["percent"] == 40 and pm.progress(job)["stage"] == "Cleaned, ready to stain"
    assert cc._job_dict(job)["no_cleaning"] is True


def test_after_cleaning_photos_finish_the_clean():
    """Chris (2026-10-19): photos in, one box left unticked: cleaning is still finished."""
    from api.pm_calendar import progress
    job = CompanyCamJob(cleaner_checklist_json='["plants_watered", "fence_rinsed", "hose_rolled"]', stainer_checklist_json="[]")
    assert progress(job)["stage"] == "Cleaning" and not progress(job)["cleaning_done"]
    p = progress(job, cleaned=True)
    assert p["cleaning_done"] and p["stage"] == "Cleaned, ready to stain" and p["percent"] == 40


def test_a_view_only_login_sees_the_jobs_but_no_pay(db, monkeypatch):
    """Alec (social media, 2026-10-20) is given PM HQ to look at: the jobs and
    who's on them, never anyone's pay, no changes."""
    from api import permissions
    _seed(db)
    db.add(User(id="u9", username="AlecWigderson", display_name="Alec Wigderson", role="social", password_hash="x",
                permissions=json.dumps({"pm_hq": True})))
    db.add(User(id="u8", username="Nobody", display_name="Nobody", role="social", password_hash="x"))
    db.commit()
    for mod in (pm, cc, permissions):
        monkeypatch.setattr(mod, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-20", username="Chris", task="cleaning"), user=ALAN)
    job = db.query(CompanyCamJob).filter_by(lead_id="Y").first()
    entries = json.loads(job.crew_json or "[]")
    for e in entries:
        e["pay_type"], e["pay"] = "flat", 73.0
    job.crew_json = json.dumps(entries)
    db.commit()
    alec = {"sub": "AlecWigderson", "name": "Alec Wigderson", "role": "social"}
    assert pm._office(alec) == alec
    cal = pm.calendar("2026-10-01", "2026-10-31", user=alec)
    assert [d["name"] for d in cal["days"]] == ["YOGI"]
    assert cal["days"][0]["pay"] == 0.0 and cal["days"][0]["pay_type"] == ""
    assert cal["can_edit"] is False and cal["show_pay"] is False
    assert pm.calendar("2026-10-01", "2026-10-31", user=ALAN)["days"][0]["pay"] == 73.0
    with pytest.raises(HTTPException):
        pm._office({"sub": "Nobody", "name": "Nobody", "role": "social"})


def test_drag_a_job_to_another_day_and_the_helper_goes_along(db, monkeypatch):
    """Alan, 2026-10-21: Michelle Stout was put on Wednesday, meant for
    Thursday. Jose's day moves, Christian (helping) goes with him, and it
    lands last in Jose's Thursday order."""
    _seed(db)
    db.add(Lead(id="M", contact_name="Michelle Stout", address="x", status="closed"))
    db.add(User(id="u3", username="Jose Arthur", display_name="Jose Arthur", role="worker", password_hash="x"))
    db.add(User(id="u5", username="ChristianGarza", display_name="Christian Garza", role="worker", password_hash="x"))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-22", username="Jose Arthur", task="staining"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="M", date="2026-10-21", username="Jose Arthur", task="staining"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="M", date="2026-10-21", username="ChristianGarza", task="staining", helper=True), user=ALAN)
    assert pm.move(pm.MoveBody(lead_id="M", username="jose arthur", task="staining",
                               from_date="2026-10-21", to_date="2026-10-22"), user=ALAN)["moved"] == 2
    assert sorted(_days(db, "M")) == [("ChristianGarza", "2026-10-22", "staining"), ("Jose Arthur", "2026-10-22", "staining")]
    jose = [d["name"] for d in pm.calendar("2026-10-22", "2026-10-22", user=ALAN)["days"] if d["username"] == "Jose Arthur"]
    assert jose == ["YOGI", "Michelle Stout"]
    # Dragging the helper alone moves only the helper.
    pm.move(pm.MoveBody(lead_id="M", username="ChristianGarza", task="staining",
                        from_date="2026-10-22", to_date="2026-10-23"), user=ALAN)
    assert sorted(_days(db, "M")) == [("ChristianGarza", "2026-10-23", "staining"), ("Jose Arthur", "2026-10-22", "staining")]
    with pytest.raises(HTTPException):
        pm.move(pm.MoveBody(lead_id="M", username="Jose Arthur", task="staining",
                            from_date="2026-10-21", to_date="2026-10-24"), user=ALAN)


def test_week_map_pins_the_weeks_jobs_and_added_customers(db, monkeypatch):
    """Alan, 2026-10-25: a map under the calendar, name + where the job stands."""
    _seed(db)
    db.add(Lead(id="R", contact_name="Russ", address="505 Whitetail Run Ct", status="estimate_sent", lat=29.9, lng=-95.6))
    db.query(Lead).filter_by(id="Y").update({"lat": 29.95, "lng": -95.65})
    db.add(CompanyCamJob(id="J", lead_id="Y", crew_json=json.dumps([
        {"username": "Chris", "date": "2026-10-26", "task": "cleaning"},
        {"username": "Chris", "date": "2026-10-28", "task": "staining"}]),
        cleaner_checklist_json=json.dumps([i["key"] for i in pm.CLEANER_CHECKLIST])))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    import services.geocoder as g
    monkeypatch.setattr(g, "geocode_address", lambda *a, **k: None)
    pm.add_pin(pm.PinBody(lead_id="R"), user=ALAN)
    pm.add_pin(pm.PinBody(lead_id="R"), user=ALAN)  # twice = once
    out = pm.week_map("2026-10-26", "2026-11-01", user=ALAN)
    by = {p["name"]: p for p in out["pins"]}
    assert set(by) == {"YOGI", "Russ"}
    assert by["YOGI"]["status"] == "cleaned" and [d["task"] for d in by["YOGI"]["days"]] == ["cleaning", "staining"]
    assert by["Russ"]["status"] == "pending" and by["Russ"]["added"] and by["Russ"]["lat"] == 29.9
    pm.remove_pin("R", user=ALAN)
    assert [p["name"] for p in pm.week_map("2026-10-26", "2026-11-01", user=ALAN)["pins"]] == ["YOGI"]


def test_map_status_done_once_stained():
    j = CompanyCamJob(cleaner_checklist_json="[]", stainer_checklist_json=json.dumps([i["key"] for i in pm.STAINER_CHECKLIST]))
    assert pm.map_status(j, cleaned=True) == "done"
    assert pm.map_status(None, cleaned=False) == "pending"


def test_map_redoes_a_middle_of_texas_pin_and_cleans_the_address():
    assert not pm._in_area(31.9685988, -99.9018131)   # "somewhere in Texas"
    assert pm._in_area(29.8, -95.8)                    # Katy
    assert pm._street("6215 North Lazy Meadow Way (Tom & Jerry Anne Clark, Jimmy's parents)") == "6215 North Lazy Meadow Way"
    assert pm._street("7022 Golden Groundsel Dr Katy, TX  77493 United States") == "7022 Golden Groundsel Dr Katy, TX 77493"


def test_repairs_day_then_staining_day(db, monkeypatch):
    """Alan, 2026-10-26: Chris Harrell gets repairs Tuesday and stain
    Wednesday; a repairs day is a fence day, not a pressure-washing job."""
    _seed(db)
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(cc, "get_db", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-27", username="Chris", task="repairs"), user=ALAN)
    pm.assign(pm.DayBody(lead_id="Y", date="2026-10-28", username="Chris", task="staining"), user=ALAN)
    assert _days(db, "Y") == [("Chris", "2026-10-27", "repairs"), ("Chris", "2026-10-28", "staining")]
    job = db.query(CompanyCamJob).filter_by(lead_id="Y").first()
    from services.company_cam import is_pw_job
    assert not is_pw_job(job, cc._crew_entries(job))
    with pytest.raises(HTTPException):
        pm.assign(pm.DayBody(lead_id="Y", date="2026-10-28", username="Chris", task="painting"), user=ALAN)


def test_a_pin_hidden_for_a_week_stays_off_that_weeks_map_only(db, monkeypatch):
    """Alan, 2026-10-27: every job is on the map by itself, and any pin can
    come off for the week; next week starts fresh."""
    _seed(db)
    db.query(Lead).filter_by(id="Y").update({"lat": 29.95, "lng": -95.65})
    db.add(CompanyCamJob(id="J", lead_id="Y", crew_json=json.dumps([
        {"username": "Chris", "date": "2026-10-27", "task": "cleaning"},
        {"username": "Chris", "date": "2026-11-03", "task": "staining"}])))
    db.commit()
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    import services.geocoder as g
    monkeypatch.setattr(g, "geocode_address", lambda *a, **k: None)
    week1, week2 = ("2026-10-26", "2026-11-01"), ("2026-11-02", "2026-11-08")
    assert pm.week_map(*week1, user=ALAN)["pins"][0]["hidden"] is False
    pm.hide_pin(pm.HideBody(lead_id="Y", start=week1[0]), user=ALAN)
    assert pm.week_map(*week1, user=ALAN)["pins"][0]["hidden"] is True
    assert pm.week_map(*week2, user=ALAN)["pins"][0]["hidden"] is False
    pm.hide_pin(pm.HideBody(lead_id="Y", start=week1[0], hidden=False), user=ALAN)
    assert pm.week_map(*week1, user=ALAN)["pins"][0]["hidden"] is False
    with pytest.raises(HTTPException):
        pm.hide_pin(pm.HideBody(lead_id="Y", start="next week"), user=ALAN)


def test_needs_day_lists_paid_jobs_missing_a_cleaning_or_stain_day():
    """Alan, 2026-11-17: a paid job has to be made to get a cleaning day and
    a stain day; a stain day on or before the cleaning is flagged too."""
    from api.pm_calendar import needs_day_from

    class J:
        def __init__(self, crew, no_cleaning=False, package="signature", sqft=1000.0, color=""):
            self.crew_json = json.dumps(crew); self.no_cleaning = no_cleaning
            self.package = package; self.sqft = sqft; self.color = color; self.final_color = ""

    rows = [
        {"lead_id": "a", "stage": "deposit_paid", "name": "Karen", "address": "1 Oak", "booked_date": "2026-11-24", "total": 1814.67},
        {"lead_id": "b", "stage": "deposit_paid", "name": "Luis", "address": "2 Oak", "booked_date": "", "total": 1764.94},
        {"lead_id": "c", "stage": "deposit_paid", "name": "Fine", "address": "3 Oak", "booked_date": "2026-11-20", "total": 900},
        {"lead_id": "d", "stage": "deposit_paid", "name": "Backwards", "address": "4 Oak", "booked_date": "2026-11-20", "total": 900},
        {"lead_id": "e", "stage": "deposit_paid", "name": "Washing only", "address": "5 Oak", "booked_date": "", "total": 300},
        {"lead_id": "f", "stage": "ready", "name": "Done already", "address": "6 Oak", "booked_date": "", "total": 900},
    ]
    jobs = {
        "a": None,
        "b": J([{"username": "Chris", "date": "2026-11-18", "task": "cleaning", "helper": False}], color="TBD"),
        "c": J([{"username": "Chris", "date": "2026-11-18", "task": "cleaning", "helper": False},
                {"username": "Jose Arthur", "date": "2026-11-20", "task": "staining", "helper": False}]),
        "d": J([{"username": "Chris", "date": "2026-11-20", "task": "cleaning", "helper": False},
                {"username": "Jose Arthur", "date": "2026-11-20", "task": "staining", "helper": False}]),
        "e": J([{"username": "BrentBrown", "date": "2026-11-19", "task": "pressure_washing", "helper": False}]),
        "f": None,
    }
    out = needs_day_from(rows, jobs)
    assert [x["name"] for x in out] == ["Backwards", "Karen", "Luis"]   # by booked day, no day last
    by = {x["name"]: x for x in out}
    assert by["Karen"]["missing"] == ["cleaning", "staining"]
    assert by["Luis"]["missing"] == ["staining"] and by["Luis"]["cleaning_date"] == "2026-11-18" and by["Luis"]["color"] == ""
    assert by["Backwards"]["missing"] == [] and by["Backwards"]["too_close"] is True


def test_week_map_puts_every_google_calendar_job_on_it(db, monkeypatch):
    """Alan, 2026-11-29: every job on Google Calendar for the week shows on
    the map, held (purple) ones marked, events matched to their customer by
    the booking's event or a one-of-a-kind name; the rest pin by address."""
    _seed(db)
    db.query(Lead).filter_by(id="Y").update({"lat": 29.95, "lng": -95.65})
    db.query(Lead).filter_by(id="T").update({"lat": 29.91, "lng": -95.61})
    db.add(CompanyCamJob(id="J", lead_id="Y", crew_json=json.dumps([
        {"username": "Chris", "date": "2026-11-30", "task": "cleaning"}])))
    db.commit()
    events = [
        {"google_event_id": "e1", "summary": "YOGI - Fence Staining", "location": "", "start": "2026-11-30T07:30:00-06:00", "color_id": "5"},
        {"google_event_id": "e2", "summary": "Taiyeb- Fence Staining", "location": "", "start": "2026-12-02", "color_id": "3"},
        {"google_event_id": "e3", "summary": "Somebody New", "location": "9 Pine St, Katy", "start": "2026-12-01", "color_id": "11"},
    ]
    monkeypatch.setattr(pm, "_calendar_events", lambda db, s, e: events)
    monkeypatch.setattr(pm, "get_db", lambda: db); monkeypatch.setattr(db, "close", lambda: None)
    import services.geocoder as g
    monkeypatch.setattr(g, "geocode_address", lambda *a, **k: {"lat": 29.8, "lng": -95.8})
    by = {p["name"]: p for p in pm.week_map("2026-11-30", "2026-12-06", user=ALAN)["pins"]}
    assert set(by) == {"YOGI", "Taiyeb", "Somebody New"}
    # The crew day already says Monday; the calendar doesn't repeat it.
    assert [d["task"] for d in by["YOGI"]["days"]] == ["cleaning"] and not by["YOGI"]["held"]
    assert by["Taiyeb"]["held"] and by["Taiyeb"]["days"][0]["task"] == "calendar"
    loose = by["Somebody New"]
    assert loose["from_calendar"] and loose["lead_id"] == "gcal:e3" and loose["lat"] == 29.8
    # A calendar-only pin can be hidden for the week like any other.
    pm.hide_pin(pm.HideBody(lead_id="gcal:e3", start="2026-11-30"), user=ALAN)
    assert {p["lead_id"]: p for p in pm.week_map("2026-11-30", "2026-12-06", user=ALAN)["pins"]}["gcal:e3"]["hidden"]


def test_calendar_titles_give_the_customer_name():
    assert pm._event_name("Sterling Fence Staining · Fence staining · Brian Stott") == "Brian Stott"
    assert pm._event_name("Sterling Fence Staining · Fence staining + pressure washing · Brian Scott Whitmore") == "Brian Scott Whitmore"
    assert pm._event_name("Kavya Reddy | Fence Staining | Held, deposit pending") == "Kavya Reddy"
    assert pm._event_name("Kevin Romero | Pergola | Held, deposit pending") == "Kevin Romero"
    assert pm._event_name("Neal Advani- Fence Staining") == "Neal Advani"
