"""PM HQ (Alan, 2026-10-18): the project manager's own job calendar.

Three views on one set of facts: Today, a month Calendar, and Past jobs.
The facts are the crew days on each Company Cam job (crew_json:
username + day + cleaning/staining), the same ones the customer's Company Cam
profile edits. So a day added here shows on the profile and on the crew's
My Schedule, and a day set on the profile shows here. Separate from Google
Calendar: nothing here writes a calendar invite.

Only admins add or remove days ("only me for now"); the office can look.
Progress comes from what the crew already record: the cleaner checklist is
worth 40%, the stainer checklist 50%, "almost done" sent lifts it to 90% and
"Job done" to 100%. A pressure-washing job (Alan, 2026-10-19) is the share
of its services with both a before and an after photo, 100% on "Job done".
No prices anywhere in this module.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from api.auth import get_current_user, require_admin
from api.company_cam import _crew_entries, _crew_options, _sees_all, default_pay, effective_order
from services.crew_pay_history import history_for_worker, record_pay_changes
from services.project_manager import availability as crew_availability
from database import CompanyCamJob, CompanyCamPhoto, Lead, User, get_db
from services.company_cam import (
    CLEANER_CHECKLIST, CREW_TASKS, PW_SERVICES, STAINER_CHECKLIST, is_pw_job, pw_custom_of, pw_label, pw_progress, pw_services_of,
)

router = APIRouter()

# Pressure washing is the third (Alan, 2026-10-19).
TASKS = CREW_TASKS


def _today_ct() -> str:
    # Central time, close enough for "which day is it" (CDT/CST both within an hour).
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return (datetime.now(timezone.utc) - timedelta(hours=5)).strftime("%Y-%m-%d")


def _office(user: dict = Depends(get_current_user)) -> dict:
    if not _sees_all(user) and not _viewer(user):
        raise HTTPException(403, "PM HQ is for the office")
    return user


def _viewer(user: dict) -> bool:
    """Someone given PM HQ to look at only (Alec, 2026-10-20): the jobs, who's
    on them and how far along. Never anyone's pay."""
    from api.permissions import require_perm
    try:
        require_perm("pm_hq")(user)
        return True
    except HTTPException:
        return False


def _ticks(raw: str | None, keys: list[dict]) -> tuple[int, int]:
    try:
        got = set(json.loads(raw or "[]"))
    except (ValueError, TypeError):
        got = set()
    valid = {i["key"] for i in keys}
    return len(got & valid), len(valid)


def _cleaned(db, lead_ids) -> set[str]:
    """Jobs with after-cleaning photos in: the cleaner's last step."""
    ids = list(lead_ids)
    if not ids:
        return set()
    rows = (db.query(CompanyCamPhoto.lead_id)
            .filter(CompanyCamPhoto.lead_id.in_(ids), CompanyCamPhoto.section == "clean_after").distinct().all())
    return {r[0] for r in rows}


def _pw_photos(db, lead_ids) -> dict[str, set[str]]:
    """lead id -> the washing sections that have a photo in."""
    ids = list(lead_ids)
    if not ids:
        return {}
    out: dict[str, set[str]] = {}
    for lid, sec in (db.query(CompanyCamPhoto.lead_id, CompanyCamPhoto.section)
                     .filter(CompanyCamPhoto.lead_id.in_(ids), CompanyCamPhoto.section.like("pw_%"))
                     .distinct().all()):
        out.setdefault(lid, set()).add(sec)
    return out


def _pw_labels(job: CompanyCamJob) -> list[str]:
    custom = pw_custom_of(job)
    return [pw_label(k, custom) for k in pw_services_of(job)]


def pw_job_progress(job: CompanyCamJob, sections: set[str]) -> dict:
    """A washing job: the share of picked services with a before and an
    after photo; "Job done" is 100%. Same shape as the fence progress."""
    done, of = pw_progress(pw_services_of(job), sections)
    pct = round(100 * done / of) if of else 0
    finished = bool((job.completed_at or "").strip())
    if finished:
        pct, stage = 100, "Done"
    elif of and done == of:
        pct, stage = min(pct, 95), "Photos in, not marked finished"
    elif sections:
        stage = "Washing"
    else:
        stage = "Not started"
    return {"percent": pct, "cleaning": [0, 0], "staining": [0, 0], "pw": [done, of], "stage": stage,
            "cleaning_done": False}


def progress(job: CompanyCamJob, cleaned: bool = False, pw_sections: set[str] | None = None) -> dict:
    """{percent, cleaning: [done, of], staining: [done, of], stage, cleaning_done}.

    After-cleaning photos count as cleaning finished even with a box left
    unticked (Alan, 2026-10-19: Chris finished two, both showed 30%).

    A pressure-washing job goes by its photos instead (pw_job_progress)."""
    if is_pw_job(job, _crew_entries(job)):
        return pw_job_progress(job, pw_sections or set())
    c_done, c_of = _ticks(job.cleaner_checklist_json, CLEANER_CHECKLIST)
    if getattr(job, "no_cleaning", False) or cleaned:
        c_done = c_of  # nothing to clean, or the after photos are in: that part is done
    s_done, s_of = _ticks(job.stainer_checklist_json, STAINER_CHECKLIST)
    pct = round(40 * c_done / (c_of or 1) + 50 * s_done / (s_of or 1))
    if (job.almost_done_sent_at or "").strip():
        pct = max(pct, 90)
    if (job.completed_at or "").strip():
        pct = 100
    # The job is done only when Alan taps "Job done" (Alan, 2026-11-06: the
    # HOA job had its staining finished but still had all the posts left).
    # Every box ticked, or "almost done" sent, without that tap is the crew
    # finished and waiting on him, which is what the 90% means.
    if pct >= 100:
        stage = "Done"
    elif (c_of and c_done == c_of and s_of and s_done == s_of) or (job.almost_done_sent_at or "").strip():
        stage = "Crew finished, waiting on your OK"
    elif s_done:
        stage = "Staining"
    elif c_done == c_of and c_of:
        stage = "Cleaned, ready to stain"
    elif c_done:
        stage = "Cleaning"
    else:
        stage = "Not started"
    return {"percent": min(pct, 100), "cleaning": [c_done, c_of], "staining": [s_done, s_of], "stage": stage,
            "cleaning_done": bool(c_of) and c_done == c_of}


def _names(db) -> dict[str, str]:
    return {u.username.lower(): (u.display_name or u.username) for u in db.query(User).all()}


def _rows(db, start: str = "", end: str = "") -> list[dict]:
    """One row per crew day: job, customer, day, person, task, progress."""
    names = _names(db)
    jobs = db.query(CompanyCamJob).filter(CompanyCamJob.crew_json.isnot(None), CompanyCamJob.crew_json != "[]").all()
    leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_([j.lead_id for j in jobs])).all()} if jobs else {}
    cleaned = _cleaned(db, leads)
    pw = _pw_photos(db, leads)
    out = []
    for j in jobs:
        lead = leads.get(j.lead_id)
        if not lead:
            continue
        prog = progress(j, j.lead_id in cleaned, pw.get(j.lead_id))
        entries = default_pay(db, _crew_entries(j))
        # When staining is booked, so a finished clean can say so.
        staining = sorted({(e["date"], names.get(e["username"].lower(), e["username"]))
                           for e in entries if e["task"] == "staining" and e["date"] and not e["helper"]})
        stopped: dict | None | bool = False   # worked out once per job, only when it shows
        for e in entries:
            day = e["date"]
            if not day or (start and day < start) or (end and day > end):
                continue
            if stopped is False:
                # Rained out or the customer changed the job on the last
                # check-out (2026-11-02): "Needs another day".
                from api.job_visits import needs_another_day
                stopped = None if j.completed_at else needs_another_day(db, j.lead_id)
            out.append({
                "lead_id": j.lead_id, "name": lead.contact_name or "", "address": lead.address or "",
                "date": day, "username": e["username"], "person": names.get(e["username"].lower(), e["username"]),
                "task": e["task"], "order": effective_order(entries, e), "helper": e["helper"],
                # What this person is paid on this job (Alan, 2026-10-19). PM HQ
                # is office-only; the crew never sees this module.
                "pay_type": e.get("pay_type") or "", "pay": e.get("pay") or 0.0,
                "with": [names.get(x["username"].lower(), x["username"]) for x in entries
                         if x["date"] == day and x["username"] != e["username"] and not x["helper"]],
                "progress": prog, "color": j.final_color or j.color or "",
                # The services on a washing job, for the day card.
                "pw_services": _pw_labels(j),
                "staining_days": [{"date": d, "person": p} for d, p in staining],
                "completed_at": j.completed_at or "", "updated_at": j.updated_at or "",
                "needs_day": stopped or None,
            })
    out.sort(key=lambda r: (r["date"], r["order"] or 999, r["name"].lower(), r["task"], r["person"].lower()))
    return out


def needs_day_from(rows: list[dict], jobs: dict) -> list[dict]:
    """The paid jobs that still need a day. `rows` are the Invoice Queue's
    stage rows, `jobs` lead_id -> CompanyCamJob. A job needs a cleaning day
    and a stain day (a lead tech on each); a washing-only job needs neither.
    Also flags a stain day on or before the cleaning day."""
    out = []
    for r in rows:
        if r.get("stage") != "deposit_paid":
            continue
        job = jobs.get(r["lead_id"])
        entries = _crew_entries(job) if job else []
        by_task: dict[str, list[str]] = {}
        for e in entries:
            if e.get("date") and not e.get("helper"):
                by_task.setdefault(e["task"], []).append(e["date"])
        if "pressure_washing" in by_task and not any(t in by_task for t in ("cleaning", "staining")):
            continue
        missing = []
        if not (job and job.no_cleaning) and "cleaning" not in by_task:
            missing.append("cleaning")
        if "staining" not in by_task:
            missing.append("staining")
        clean_d = min(by_task.get("cleaning") or [""])
        stain_d = min(by_task.get("staining") or [""])
        too_close = bool(clean_d and stain_d and stain_d <= clean_d)
        if not missing and not too_close:
            continue
        color = ((job.final_color or job.color) if job else "") or ""
        out.append({
            "lead_id": r["lead_id"], "name": r.get("name") or "", "address": r.get("address") or "",
            "booked_date": r.get("booked_date") or "", "total": r.get("total") or 0,
            "package": (job.package if job else "") or "", "sqft": (job.sqft if job else 0) or 0,
            "color": "" if re.fullmatch(r"\s*tbd\s*", color, re.I) else color,
            "missing": missing, "cleaning_date": clean_d, "staining_date": stain_d, "too_close": too_close,
        })
    out.sort(key=lambda x: (x["booked_date"] or "9999-99-99", x["name"].lower()))
    return out


def needs_day(db) -> list[dict]:
    from api.invoice_queue import stage_rows
    rows = [r for r in stage_rows(db) if r.get("stage") == "deposit_paid"]
    ids = [r["lead_id"] for r in rows]
    if not ids:
        return []
    tests = {l.id for l in db.query(Lead).filter(Lead.id.in_(ids), Lead.is_test.is_(True)).all()}
    rows = [r for r in rows if r["lead_id"] not in tests]
    jobs = {j.lead_id: j for j in db.query(CompanyCamJob).filter(CompanyCamJob.lead_id.in_(ids)).all()}
    return needs_day_from(rows, jobs)


@router.get("/pm-hq/calendar")
def calendar(start: str, end: str, user: dict = Depends(_office)):
    db = get_db()
    try:
        rows = _rows(db, start[:10], end[:10])
        crew = _crew_options(db)
        # Who's off which day (Alan, 2026-11-17: Alfredo was put on a
        # Wednesday and nothing said he only works Mondays and Tuesdays).
        # From today out two months as well as the days on screen: the
        # "Needs a day" pickers point past the visible week.
        t0 = _today_ct()
        far = (datetime.strptime(t0, "%Y-%m-%d") + timedelta(days=60)).strftime("%Y-%m-%d")
        avail = crew_availability(db, crew, min(start[:10], t0), max(end[:10], far))
        by_lower = {u.lower(): v for u, v in avail.items()}
        for r in rows:
            r["off"] = (by_lower.get(r["username"].lower()) or {}).get(r["date"])
            if not _sees_all(user):
                r["pay_type"], r["pay"] = "", 0.0
        from api.pm_fixes import fixes_for
        return {"days": rows, "crew_options": crew, "show_pay": _sees_all(user),
                "availability": avail,
                # Paid jobs with no cleaning or stain day yet (Alan, 2026-11-17:
                # "whenever a job gets scheduled it needs to make me schedule a
                # cleaning day and a staining day").
                "needs_day": needs_day(db),
                "pw_options": PW_SERVICES,   # what a washing job can include, for the add form
                # The go-backs (Alan, 2026-10-27): the open ones for the side
                # list, and the done ones on days in this range.
                "fixes": fixes_for(db, start[:10], end[:10]),
                "can_edit": user.get("role") == "admin", "today": _today_ct()}
    finally:
        db.close()


class DayBody(BaseModel):
    lead_id: str
    date: str
    username: str
    task: str = ""
    helper: bool = False


def _who(user: dict) -> str:
    return str(user.get("name") or user.get("sub") or "")


@router.get("/pm-hq/pay-history")
def pay_history(username: str = "", start: str = "", end: str = "", user: dict = Depends(_office)):
    """One worker's (or everyone's) pay changes by the day worked, newest
    change first (Alan, 2026-10-28). Office only; the crew never see pay."""
    if not _sees_all(user):
        raise HTTPException(403, "Only the office sees pay history")
    db = get_db()
    try:
        return {"history": history_for_worker(db, username, start, end)}
    finally:
        db.close()


def _job_for(db, lead_id: str) -> CompanyCamJob:
    from api.company_cam import _get_or_create, _lead_or_404
    return _get_or_create(db, _lead_or_404(db, lead_id))


@router.post("/pm-hq/assign")
def assign(body: DayBody, user: dict = Depends(require_admin)):
    try:
        datetime.strptime(body.date[:10], "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "Pick a real day")
    if body.task and body.task not in TASKS:
        raise HTTPException(400, "Cleaning, staining, pressure washing or repairs")
    db = get_db()
    try:
        u = next((x for x in db.query(User).all() if x.username.lower() == body.username.strip().lower()), None)
        if not u:
            raise HTTPException(400, "No crew account with that name")
        job = _job_for(db, body.lead_id)
        entries = _crew_entries(job)
        before = [dict(e) for e in entries]
        # Pay belongs to a line (person, day, task). A new day on the same
        # task keeps that task's pay; a different task starts blank, so the
        # worker's hourly rate applies until the office sets it (Alan,
        # 2026-10-28: a flat for the cleaning, hourly for helping stain).
        pay = next(({"pay_type": e["pay_type"], "pay": e["pay"]} for e in entries
                    if e["username"].lower() == u.username.lower() and e["task"] == body.task and e["pay_type"]),
                   {"pay_type": "", "pay": 0.0})
        # A day with no day picked yet (set on the profile) is this one, not a second line.
        blank = next((e for e in entries if e["username"].lower() == u.username.lower() and not e["date"]), None)
        if blank:
            blank.update({"date": body.date[:10], "task": body.task, "helper": body.helper})
        elif not any(e["username"].lower() == u.username.lower() and e["date"] == body.date[:10] and e["task"] == body.task for e in entries):
            # A new job on a day goes after the ones already in order.
            # Each worker has their own running order for the day; a new job goes last in theirs.
            last = max((r["order"] for r in _rows(db, body.date[:10], body.date[:10])
                        if r["username"].lower() == u.username.lower()), default=0)
            entries.append({"username": u.username, "date": body.date[:10], "task": body.task, "order": last + 1,
                            "helper": body.helper, **pay})
        record_pay_changes(db, job.lead_id, before, entries, _who(user), source="pm hq")
        job.crew_json = json.dumps(entries)
        job.updated_at = datetime.now(timezone.utc).isoformat()
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.post("/pm-hq/unassign")
def unassign(body: DayBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == body.lead_id).first()
        if not job:
            raise HTTPException(404, "No job for that customer")
        entries = _crew_entries(job)
        keep = [e for e in entries if not (e["username"].lower() == body.username.lower()
                                           and e["date"] == body.date[:10] and e["task"] == body.task)]
        if len(keep) == len(entries):
            raise HTTPException(404, "That day isn't on the job")
        record_pay_changes(db, job.lead_id, entries, keep, _who(user), source="pm hq")
        job.crew_json = json.dumps(keep)
        job.updated_at = datetime.now(timezone.utc).isoformat()
        db.commit()
        return {"ok": True}
    finally:
        db.close()


class OrderBody(BaseModel):
    date: str
    lead_ids: list[str]
    # Whose list this is (Alan, 2026-10-18: Chris does Jerry then Christopher,
    # Jose does exolei then Laura). Blank = everyone on those jobs that day.
    username: str = ""


@router.post("/pm-hq/order")
def reorder(body: OrderBody, user: dict = Depends(require_admin)):
    """One worker's running order for a day (Alan, 2026-10-18): the first job
    is where they start in the morning. First in the list is 1."""
    day = body.date[:10]
    db = get_db()
    try:
        rank = {lid: i + 1 for i, lid in enumerate(body.lead_ids)}
        for job in db.query(CompanyCamJob).filter(CompanyCamJob.lead_id.in_(list(rank))).all():
            entries = _crew_entries(job)
            for e in entries:
                if e["date"] == day and (not body.username or e["username"].lower() == body.username.lower()):
                    e["order"] = rank[job.lead_id]
            job.crew_json = json.dumps(entries)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


class MoveBody(BaseModel):
    lead_id: str
    username: str
    task: str = ""
    from_date: str
    to_date: str


@router.post("/pm-hq/move")
def move(body: MoveBody, user: dict = Depends(require_admin)):
    """Drag a worker's job to another day (Alan, 2026-10-21: Michelle Stout
    was put on Wednesday by mistake, she was meant for Thursday). A helper
    riding with them on that job that day goes along; dragging a helper moves
    only the helper. On the new day it goes last in their running order."""
    src, dst = body.from_date[:10], body.to_date[:10]
    try:
        datetime.strptime(dst, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "Pick a real day")
    if src == dst:
        return {"ok": True, "moved": 0}
    db = get_db()
    try:
        job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == body.lead_id).first()
        if not job:
            raise HTTPException(404, "No job for that customer")
        entries = _crew_entries(job)
        before = [dict(e) for e in entries]
        me = next((e for e in entries if e["username"].lower() == body.username.lower()
                   and e["date"] == src and e["task"] == body.task), None)
        if me is None:
            raise HTTPException(404, "That day isn't on the job any more. Refresh.")
        going = [me]
        if not me["helper"]:
            # The helpers on the same card: same job, same day, same task.
            going += [e for e in entries if e is not me and e["helper"] and e["date"] == src and e["task"] == me["task"]]
        target = _rows(db, dst, dst)
        keep = []
        for e in entries:
            if any(e is g for g in going):
                # Already on that day for the same work: the move just merges.
                if any(x is not e and x["username"].lower() == e["username"].lower() and x["date"] == dst
                       and x["task"] == e["task"] for x in entries):
                    continue
                last = max((r["order"] or 0 for r in target if r["username"].lower() == e["username"].lower()
                            and r["lead_id"] != body.lead_id), default=0)
                e["date"], e["order"] = dst, last + 1
            keep.append(e)
        record_pay_changes(db, job.lead_id, before, keep, _who(user), source="pm hq")
        job.crew_json = json.dumps(keep)
        job.updated_at = datetime.now(timezone.utc).isoformat()
        db.commit()
        return {"ok": True, "moved": len(going)}
    finally:
        db.close()


@router.get("/pm-hq/today")
def today(user: dict = Depends(_office)):
    """Today's jobs, one card per customer, with who's there and how far along."""
    db = get_db()
    try:
        day = _today_ct()
        rows = _rows(db, day, day)
        ids = list({r["lead_id"] for r in rows})
        photos_today: dict[str, int] = {}
        if ids:
            for p in db.query(CompanyCamPhoto).filter(CompanyCamPhoto.lead_id.in_(ids)).all():
                if str(p.uploaded_at or "")[:10] >= day:
                    photos_today[p.lead_id] = photos_today.get(p.lead_id, 0) + 1
        cards: dict[str, dict] = {}
        for r in rows:
            c = cards.setdefault(r["lead_id"], {k: r[k] for k in ("lead_id", "name", "address", "progress", "color", "completed_at", "updated_at", "pw_services")}
                                 | {"crew": [], "photos_today": photos_today.get(r["lead_id"], 0)})
            c["crew"].append({"person": r["person"], "username": r["username"], "task": r["task"]})
        first = {}
        for r in rows:
            first.setdefault(r["lead_id"], r["order"] or 999)
        from api.pm_fixes import fixes_for
        return {"today": day, "jobs": sorted(cards.values(), key=lambda c: (first[c["lead_id"]], c["name"].lower())),
                "fixes": [f for f in fixes_for(db, day, day) if f["date"] == day]}
    finally:
        db.close()


@router.get("/pm-hq/past")
def past(user: dict = Depends(_office)):
    """Jobs run through PM HQ or Company Cam that are done: marked "Job done",
    or every crew day is behind us. Newest first."""
    db = get_db()
    try:
        day = _today_ct()
        names = _names(db)
        out = []
        all_jobs = db.query(CompanyCamJob).all()
        cleaned = _cleaned(db, [j.lead_id for j in all_jobs])
        pw = _pw_photos(db, [j.lead_id for j in all_jobs])
        for j in all_jobs:
            entries = [e for e in _crew_entries(j) if e["date"]]
            if not entries:
                continue
            last = max(e["date"] for e in entries)
            if not (j.completed_at or last < day):
                continue
            lead = db.query(Lead).filter(Lead.id == j.lead_id).first()
            if not lead:
                continue
            out.append({
                "lead_id": j.lead_id, "name": lead.contact_name or "", "address": lead.address or "",
                "first_day": min(e["date"] for e in entries), "last_day": last,
                "completed_at": j.completed_at or "", "completed_by": j.completed_by or "",
                "color": j.final_color or j.color or "", "progress": progress(j, j.lead_id in cleaned, pw.get(j.lead_id)),
                "pw_services": _pw_labels(j),
                "crew": [{"person": names.get(e["username"].lower(), e["username"]), "date": e["date"], "task": e["task"]}
                         for e in sorted(entries, key=lambda e: e["date"])],
            })
        out.sort(key=lambda r: (r["completed_at"][:10] or r["last_day"]), reverse=True)
        return out
    finally:
        db.close()


# ── Week map (Alan, 2026-10-25) ──────────────────────────────────────────────
# Under the calendar: a pin for every customer on the days on screen, plus any
# customer Alan puts on it by name (an unpaid booking he's planning around,
# a neighbour). Each pin says the name and where the job stands: nothing yet,
# cleaned (🧽), or cleaned and stained (✓). For planning cleaning and staining
# routes. The added list is one list, kept until he takes a name off.
MAP_PINS_KEY = "pm_hq_map_pins"
_GEOCODE_CAP = 25  # new addresses looked up per load; the rest pin next time


def _added(db) -> list[str]:
    from database import SystemConfig
    try:
        ids = json.loads(SystemConfig.get(db, MAP_PINS_KEY, "[]"))
    except (ValueError, TypeError):
        ids = []
    return [str(i) for i in ids if i]


def _save_added(db, ids: list[str]) -> None:
    from database import SystemConfig
    SystemConfig.set(db, MAP_PINS_KEY, json.dumps(ids))


# Every job on the week is on the map by itself; Alan can take any pin off
# for that week (2026-10-27: "I can always remove them if I would like").
# Kept per week (the Monday the map shows) so next week's map starts fresh.
MAP_HIDDEN_KEY = "pm_hq_map_hidden"
_HIDDEN_WEEKS_KEPT = 12


def _hidden(db) -> dict[str, list[str]]:
    from database import SystemConfig
    try:
        raw = json.loads(SystemConfig.get(db, MAP_HIDDEN_KEY, "{}"))
    except (ValueError, TypeError):
        raw = {}
    return {str(k): [str(i) for i in v if i] for k, v in raw.items() if isinstance(v, list)} if isinstance(raw, dict) else {}


def _save_hidden(db, data: dict[str, list[str]]) -> None:
    from database import SystemConfig
    keep = dict(sorted((k, v) for k, v in data.items() if v)[-_HIDDEN_WEEKS_KEPT:])
    SystemConfig.set(db, MAP_HIDDEN_KEY, json.dumps(keep))


def _in_area(lat, lng) -> bool:
    # Greater Houston, where every job is. Anything else is a wrong lookup and
    # is redone: Michelle Stout (Katy) had the middle of Texas saved, the
    # point Google gives when it only matches "TX" (Alan, 2026-10-25).
    return bool(lat and lng) and 28.6 <= float(lat) <= 31.0 and -96.7 <= float(lng) <= -94.3


def _street(address: str) -> str:
    """The address without notes in brackets ("(Jimmy's parents)") or a
    trailing "United States", which throw the lookup off."""
    a = re.sub(r"\([^)]*\)", " ", address or "")
    a = re.sub(r",?\s*United States\s*$", "", a.strip(), flags=re.I)
    return re.sub(r"\s+", " ", a).strip(" ,")


IN_PERSON = "Shown in person"
PACKAGE_NAMES = {"essential": "Essential (clear coat)", "signature": "Signature (semi-transparent)", "legacy": "Legacy (solid)"}


def pin_facts(db, ids: list[str], jobs: dict) -> dict[str, dict]:
    """What Alan wants on a map pin's card (2026-11-14): how old the fence is,
    the package they booked, and the color, picked (which one) or still to be
    shown in person.

    Age is the customer's own answer on their latest estimate. The color comes
    from the job card first (the crew's color), then the booking; a booking
    that says "Shown in person", or no color anywhere, means it still has to
    be picked with the sample sticks."""
    from database import Booking, Estimate
    if not ids:
        return {}
    ages: dict[str, str] = {}
    closed: dict[str, str] = {}
    for e in (db.query(Estimate.lead_id, Estimate.inputs, Estimate.created_at, Estimate.closed_tier)
              .filter(Estimate.lead_id.in_(ids)).order_by(Estimate.created_at.asc()).all()):
        if (e.closed_tier or "").strip().lower() in PACKAGE_NAMES:
            closed[e.lead_id] = e.closed_tier.strip().lower()   # a job closed without a booking
        try:
            age = (json.loads(e.inputs or "{}") or {}).get("fence_age") or ""
        except ValueError:
            age = ""
        if age:
            ages[e.lead_id] = str(age)             # the newest estimate wins
    booked: dict[str, str] = {}
    tiers: dict[str, str] = {}
    for b in db.query(Booking.lead_id, Booking.color, Booking.status, Booking.tier).filter(Booking.lead_id.in_(ids)).all():
        if b.status != "cancelled":
            booked[b.lead_id] = (b.color or "").strip()
            tiers[b.lead_id] = (b.tier or "").strip()
    out = {}
    for lid in ids:
        j = jobs.get(lid)
        color = ((j.color if j else "") or "").strip()
        if not color or color == IN_PERSON:
            color = booked.get(lid, "")
        picked = bool(color) and color != IN_PERSON
        tier = tiers.get(lid, "") or closed.get(lid, "")
        out[lid] = {"fence_age": ages.get(lid, ""), "package": PACKAGE_NAMES.get(tier, tier.title()),
                    "color": color if picked else "",
                    "color_status": "picked" if picked else "in_person"}
    return out


def _color_for_tasks(facts: dict, days: list[dict]) -> dict:
    """A pressure washing or windows job has no stain color to pick."""
    tasks = {d.get("task") for d in days if d.get("task") not in ("fix", "calendar")}
    if tasks and tasks <= {"pressure_washing"}:
        return {**facts, "color": "", "color_status": "none"}
    return facts


def map_status(job: CompanyCamJob | None, cleaned: bool, pw_sections: set[str] | None = None) -> str:
    """pending (nothing done), cleaned, or done (stained or marked Job done)."""
    if not job:
        return "pending"
    prog = progress(job, cleaned, pw_sections)
    s_done, s_of = prog["staining"]
    if prog["stage"] == "Done" or (s_of and s_done == s_of):
        return "done"
    if prog["cleaning_done"] or cleaned:
        return "cleaned"
    return "pending"


# Every job on Google Calendar for the week goes on the map too (Alan,
# 2026-11-29: "show all the jobs on the Google Calendar ... for this week"):
# yellow (Sterling paid), purple (held, deposit not paid) and red (A&T washing).
CAL_KINDS = {"5": "Paid, on Google Calendar", "3": "Held on Google Calendar, deposit not paid", "11": "A&T pressure washing (Google Calendar)"}
_CAL_GEO: dict[str, tuple[float, float] | None] = {}   # event address -> point, per server run


def _calendar_events(db, start: str, end: str) -> list[dict]:
    """The week's job-colored Google Calendar events; [] when Google isn't connected."""
    from services import google_calendar as gcal
    return gcal.list_events(db, time_min=f"{start}T00:00:00Z", time_max=f"{end}T23:59:59Z",
                            role="admin", color_ids=set(CAL_KINDS))


def _event_name(summary: str) -> str:
    """The customer's name out of a calendar title. The app writes
    'Sterling Fence Staining · Fence staining · Brian Stott' (paid) and
    'Kavya Reddy | Fence Staining | Held, deposit pending' (held); hand-made
    ones look like 'Neal Advani- Fence Staining'."""
    parts = [p.strip(" -–—") for p in re.split(r"\s*[·|]\s*", summary or "")]
    if len(parts) > 1:
        skip = re.compile(r"sterling|staining|washing|cleaning|pergola|held|deposit|pending|paid|window|repair", re.I)
        names = [p for p in parts if p and not skip.search(p)]
        return names[0] if names else ""
    s = re.sub(r"^\s*(held|hold|paid|tentative)\s*[:\-]\s*", "", summary or "", flags=re.I)
    for suf in ("Fence Staining", "Fence Cleaning", "Pressure Washing", "Power Washing", "Window Cleaning"):
        i = s.lower().rfind(suf.lower())
        if i > 0:
            s = s[:i]
            break
    return s.strip(" -–—").strip()


def calendar_days(db, start: str, end: str) -> list[dict]:
    """One row per calendar job event: date, kind note, and the customer it
    belongs to (lead_id) when it can be told for sure: the event the booking
    or scheduled job made, else exactly one customer with that name. Events
    that match nobody keep their own name and address."""
    from database import Booking, ScheduledJob
    try:
        events = _calendar_events(db, start, end)
    except Exception:  # noqa: BLE001  never break the map over Google
        events = []
    if not events:
        return []
    ids = [e["google_event_id"] for e in events if e.get("google_event_id")]
    by_event: dict[str, str] = {}
    if ids:
        for b in db.query(Booking.google_event_id, Booking.lead_id).filter(Booking.google_event_id.in_(ids)).all():
            by_event[b.google_event_id] = b.lead_id
        for j in db.query(ScheduledJob.google_event_id, ScheduledJob.lead_id).filter(ScheduledJob.google_event_id.in_(ids)).all():
            if j.lead_id:
                by_event.setdefault(j.google_event_id, j.lead_id)
    names = {_event_name(e.get("summary", "")).lower() for e in events}
    names.discard("")
    by_name: dict[str, list[str]] = {}
    if names:
        from sqlalchemy import func
        for l in db.query(Lead.id, Lead.contact_name).filter(func.lower(func.trim(Lead.contact_name)).in_(names)).all():
            by_name.setdefault((l.contact_name or "").strip().lower(), []).append(l.id)
    out = []
    for e in events:
        date = (e.get("start") or "")[:10]
        if not date or date < start or date > end:
            continue
        name = _event_name(e.get("summary", ""))
        lid = by_event.get(e.get("google_event_id", ""))
        if not lid:
            hits = by_name.get(name.lower(), [])
            lid = hits[0] if len(hits) == 1 else ""
        out.append({"event_id": e.get("google_event_id", ""), "lead_id": lid, "name": name or e.get("summary", ""),
                    "address": e.get("location", "") or "", "date": date,
                    "kind": e.get("color_id", ""), "note": CAL_KINDS.get(e.get("color_id", ""), "On Google Calendar")})
    return out


@router.get("/pm-hq/map")
def week_map(start: str = "", end: str = "", user: dict = Depends(_office)):
    from config import get_settings
    from services.geocoder import geocode_address
    db = get_db()
    try:
        rows = _rows(db, start[:10], end[:10]) if start and end else []
        days: dict[str, list[dict]] = {}
        for r in rows:
            d = days.setdefault(r["lead_id"], [])
            if not any(x["date"] == r["date"] and x["task"] == r["task"] for x in d):
                d.append({"date": r["date"], "task": r["task"]})
        # A go-back at one of our customers pins them too (Alan, 2026-10-27).
        # Every open one shows on every week until it's done, day or no day
        # (Alan, 2026-10-31: "they should all be on there showing every week
        # with the big red X... so the crew can stop by on the way").
        if start and end:
            from api.pm_fixes import fixes_for
            for f in fixes_for(db, start[:10], end[:10]):
                if not f["lead_id"]:
                    continue
                in_week = bool(f["date"]) and start[:10] <= f["date"] <= end[:10]
                if in_week or not f["done_at"]:
                    days.setdefault(f["lead_id"], []).append({"date": f["date"] if in_week else "", "task": "fix", "note": f["description"], "done": bool(f["done_at"])})
        cal = calendar_days(db, start[:10], end[:10]) if start and end else []
        held: set[str] = set()
        loose: dict[str, dict] = {}     # calendar events that match no customer
        for c in cal:
            key = c["lead_id"] or f"gcal:{c['event_id']}"
            if c["kind"] == "3":
                held.add(key)
            if not c["lead_id"]:
                loose.setdefault(key, {"name": c["name"], "address": c["address"], "days": []})
            d = days.setdefault(key, [])
            # A crew day already says it; the calendar line would only repeat it.
            if any(x["date"] == c["date"] and x["task"] not in ("fix", "calendar") for x in d):
                continue
            if not any(x["date"] == c["date"] and x["task"] == "calendar" for x in d):
                d.append({"date": c["date"], "task": "calendar", "note": c["note"]})
        added = _added(db)
        hidden = set(_hidden(db).get(start[:10], []))
        ids = list(dict.fromkeys([*days, *added]))
        leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(ids)).all()} if ids else {}
        jobs = {j.lead_id: j for j in db.query(CompanyCamJob).filter(CompanyCamJob.lead_id.in_(ids)).all()} if ids else {}
        cleaned = _cleaned(db, ids)
        pw = _pw_photos(db, ids)
        facts = pin_facts(db, ids, jobs)
        settings = get_settings()
        key = settings.google_maps_browser_key or settings.google_maps_api_key
        looked_up = 0
        pins = []
        for lid in ids:
            lead = leads.get(lid)
            if not lead and lid in loose:
                ev = loose[lid]
                pt = _CAL_GEO.get(ev["address"]) if ev["address"] in _CAL_GEO else False
                if pt is False and ev["address"].strip() and looked_up < _GEOCODE_CAP:
                    looked_up += 1
                    try:
                        geo = geocode_address(_street(ev["address"]), "", api_key=key)
                    except Exception:  # noqa: BLE001
                        geo = None
                    pt = (float(geo["lat"]), float(geo["lng"])) if geo and _in_area(geo.get("lat"), geo.get("lng")) else None
                    _CAL_GEO[ev["address"]] = pt
                pt = pt or None
                pins.append({
                    "lead_id": lid, "name": ev["name"], "address": ev["address"],
                    "lat": pt[0] if pt else None, "lng": pt[1] if pt else None,
                    "status": "pending", "days": sorted(days.get(lid, []), key=lambda x: x["date"]),
                    "added": False, "hidden": lid in hidden, "held": lid in held, "from_calendar": True,
                    "fence_age": "", "package": "", "color": "", "color_status": "none",
                })
                continue
            if not lead:
                continue
            if not _in_area(lead.lat, lead.lng) and (lead.address or "").strip() and looked_up < _GEOCODE_CAP:
                looked_up += 1
                try:
                    geo = geocode_address(_street(lead.address), lead.zip_code or "", api_key=key)
                except Exception:  # noqa: BLE001
                    geo = None
                if geo and _in_area(geo.get("lat"), geo.get("lng")):
                    lead.lat, lead.lng = float(geo["lat"]), float(geo["lng"])
                    lead.geocoded_at = datetime.now(timezone.utc).isoformat()
                    db.commit()
            ok = _in_area(lead.lat, lead.lng)
            pins.append({
                "lead_id": lid, "name": lead.contact_name or "", "address": lead.address or "",
                "lat": float(lead.lat) if ok else None, "lng": float(lead.lng) if ok else None,
                "status": map_status(jobs.get(lid), lid in cleaned, pw.get(lid)),
                "days": sorted(days.get(lid, []), key=lambda x: x["date"]),
                "added": lid in added,
                "hidden": lid in hidden,
                "held": lid in held,
                **_color_for_tasks(facts.get(lid, {"fence_age": "", "package": "", "color": "", "color_status": "in_person"}), days.get(lid, [])),
            })
        return {"pins": pins, "can_edit": user.get("role") == "admin"}
    finally:
        db.close()


class PinBody(BaseModel):
    lead_id: str


@router.post("/pm-hq/map/pins")
def add_pin(body: PinBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        if not db.query(Lead).filter(Lead.id == body.lead_id).first():
            raise HTTPException(404, "Customer not found")
        ids = _added(db)
        if body.lead_id not in ids:
            _save_added(db, [*ids, body.lead_id])
        return {"ok": True}
    finally:
        db.close()


@router.delete("/pm-hq/map/pins/{lead_id}")
def remove_pin(lead_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        _save_added(db, [i for i in _added(db) if i != lead_id])
        return {"ok": True}
    finally:
        db.close()


class HideBody(BaseModel):
    lead_id: str
    start: str          # the Monday the map is showing
    hidden: bool = True


@router.post("/pm-hq/map/hide")
def hide_pin(body: HideBody, user: dict = Depends(require_admin)):
    """Take any pin off this week's map, or put it back. The job itself is untouched."""
    db = get_db()
    try:
        week = body.start[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", week):
            raise HTTPException(400, "Which week? Send the Monday as YYYY-MM-DD")
        data = _hidden(db)
        ids = [i for i in data.get(week, []) if i != body.lead_id]
        if body.hidden:
            ids.append(body.lead_id)
        data[week] = ids
        _save_hidden(db, data)
        return {"ok": True}
    finally:
        db.close()
