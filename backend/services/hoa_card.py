"""The HOA / commercial job card (Alan, 2026-12-22).

House jobs keep their card. A job the office marks HOA / commercial gets a
short card instead: a photo at the storage unit, a photo on arrival at the
job (check in), the repair counter, a photo leaving the job (check out), and
a photo back at the storage unit. The storage photos also save the time and
where the phone was (services/crew_day.py), for anyone on the job that day,
paid by the hour or by the day. Hours fill in from the first and last photo
of the day, so storage to storage.

Stored as system_config "hoa_card_jobs" = ["<lead_id>", ...]. Turning it on
also sets the job to one before and one after photo to check in and out.
"""
from __future__ import annotations

import json

from database import CompanyCamJob, SystemConfig

KEY = "hoa_card_jobs"
PHOTO_MIN_KEY = "photo_min_jobs"   # same key as api/job_visits.py

STORAGE_START = "storage_start"
STORAGE_END = "storage_end"
STORAGE_SECTIONS = (STORAGE_START, STORAGE_END)

# The four photo steps, in order. stain_before / stain_after are the usual
# check-in and check-out sections, so check-in, check-out and "who was here"
# keep working the same way.
SECTIONS: list[dict] = [
    {"key": STORAGE_START, "label": "At the storage unit", "who": "Start of the day",
     "hint": "One photo when you get to the storage unit in the morning. It saves the time and where you are.",
     "wants_damage": False},
    {"key": "stain_before", "label": "At the job", "who": "When you get there",
     "hint": "One photo when you get to the job. That checks you in.", "wants_damage": True},
    {"key": "stain_after", "label": "Leaving the job", "who": "Before you leave",
     "hint": "One photo before you leave the job. Then tap Check out.", "wants_damage": True},
    {"key": STORAGE_END, "label": "Back at the storage unit", "who": "End of the day",
     "hint": "One photo when you're back at the storage unit. It saves the time and where you are.",
     "wants_damage": False},
]


def _ids(db) -> list[str]:
    try:
        v = json.loads(SystemConfig.get(db, KEY, "") or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def is_on(db, lead_id: str) -> bool:
    return bool(lead_id) and lead_id in _ids(db)


def set_on(db, lead_id: str, on: bool) -> None:
    """Mark or unmark a job HOA / commercial. Not committed here."""
    ids = [x for x in _ids(db) if x != lead_id]
    if on:
        ids.append(lead_id)
    SystemConfig.set(db, KEY, json.dumps(ids))
    if on:
        try:
            mins = json.loads(SystemConfig.get(db, PHOTO_MIN_KEY, "") or "{}") or {}
        except (TypeError, ValueError):
            mins = {}
        if not isinstance(mins, dict):
            mins = {}
        mins[lead_id] = 1
        SystemConfig.set(db, PHOTO_MIN_KEY, json.dumps(mins))


def on_crew_today(db, username: str, day: str) -> bool:
    """Is this person on an HOA / commercial job's crew list for this day?"""
    ids = _ids(db)
    if not ids or not username:
        return False
    who = username.lower()
    for job in db.query(CompanyCamJob).filter(CompanyCamJob.lead_id.in_(ids)).all():
        try:
            crew = json.loads(job.crew_json or "[]")
        except (TypeError, ValueError):
            continue
        for c in crew if isinstance(crew, list) else []:
            if isinstance(c, dict) and str(c.get("username") or "").lower() == who and c.get("date") == day:
                return True
    return False
