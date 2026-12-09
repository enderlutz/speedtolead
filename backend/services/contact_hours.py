"""Approved contact hours for the new Sequence B (handoff 2026-12-05 §6).

Staffed hours, America/Chicago (DST-safe):
  Monday-Friday   9:00 AM - 7:00 PM
  Saturday       10:00 AM - 5:00 PM
  Sunday         10:00 AM - 5:00 PM staffed, but ROUTINE follow-ups no
                 earlier than 12:05 PM (a customer's own request or a brand
                 new inquiry may be handled from 10:00 AM)

Staffing hours are not legal permission: consent/opt-out checks stay in
services/eligibility.py and contact_restrictions. This module only answers
"when is the next moment this touch may happen".

Deferred manual calls (#2 handoff §6): a call that can't happen today starts
one hour after opening the next allowed day (weekday 10:00, Saturday 11:00,
Sunday 1:05 PM), and only when the whole grace window fits before closing.

Pure functions, no database. The old 8-8 / Sunday 9-5 window in
eligibility.py is untouched; the live engine is off and the new sequence
uses this module.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Optional

from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")

WEEKDAY = (time(9, 0), time(19, 0))
SATURDAY = (time(10, 0), time(17, 0))
SUNDAY_STAFFED = (time(10, 0), time(17, 0))
SUNDAY_ROUTINE_START = time(12, 5)

DEFERRED_CALL_DELAY = timedelta(hours=1)  # opening + 1 h for a call moved to the next day

# Full-day call follow-ups (#7, #12; owner 2026-12-05): the task opens at the
# day's opening, one team reminder in the afternoon, the backup text 15 min
# before closing, the daily report at closing. PROPOSED times, to confirm
# before anything is switched on. #2 keeps its own 15 / 30 min rule.
DAY_CALL_BACKUP_BEFORE_CLOSE = timedelta(minutes=15)
DAY_CALL_REMINDER = {"weekday": time(16, 0), "saturday": time(15, 0), "sunday": time(15, 0)}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def window(local_day: datetime, routine: bool = True) -> tuple[datetime, datetime]:
    """(open, close) on the Central calendar day of `local_day`, as aware
    Central datetimes."""
    d = local_day.astimezone(CENTRAL)
    wd = d.weekday()
    if wd < 5:
        start, end = WEEKDAY
    elif wd == 5:
        start, end = SATURDAY
    else:
        start, end = SUNDAY_STAFFED
        if routine:
            start = SUNDAY_ROUTINE_START
    day = d.date()
    return (datetime.combine(day, start, tzinfo=CENTRAL), datetime.combine(day, end, tzinfo=CENTRAL))


def is_open(when: datetime, routine: bool = True, need: timedelta = timedelta(0)) -> bool:
    """True when [when, when + need] fits inside that day's window."""
    w = _aware(when).astimezone(CENTRAL)
    start, end = window(w, routine)
    return start <= w < end and w + need <= end


def next_open(when: datetime, routine: bool = True, need: timedelta = timedelta(0)) -> datetime:
    """`when` itself if it is open (with room for `need`), else the next
    opening. Returned in UTC."""
    w = _aware(when).astimezone(CENTRAL)
    for _ in range(9):
        start, end = window(w, routine)
        cand = max(w, start)
        if cand < end and cand + need <= end:
            return cand.astimezone(timezone.utc)
        w = datetime.combine(w.date() + timedelta(days=1), time(0, 0), tzinfo=CENTRAL)
    raise RuntimeError("no open window in 9 days")  # pragma: no cover


def deferred_call_start(day: datetime, routine: bool = True) -> datetime:
    """Opening + 1 h on that Central day (weekday 10:00, Sat 11:00, Sun 1:05 PM). UTC."""
    start, _ = window(day, routine)
    return (start + DEFERRED_CALL_DELAY).astimezone(timezone.utc)


def call_slot(due: datetime, grace: timedelta, routine: bool = True) -> datetime:
    """When a manual call task with a backup grace window really becomes due.

    Due inside the window with the whole grace fitting before closing: the
    due time stands. Otherwise (after hours, or too close to closing for
    the grace): the next allowed day at opening + 1 h, provided the grace
    fits there. UTC."""
    due = _aware(due)
    if is_open(due, routine, need=grace):
        return due.astimezone(timezone.utc)
    local = due.astimezone(CENTRAL)
    start, _ = window(local, routine)
    # Before opening on the same day: that morning's deferred start.
    day = local if local < start else datetime.combine(local.date() + timedelta(days=1), time(0, 0), tzinfo=CENTRAL)
    for _ in range(9):
        cand = deferred_call_start(day, routine)
        if is_open(cand, routine, need=grace):
            return cand
        day = datetime.combine(day.astimezone(CENTRAL).date() + timedelta(days=1), time(0, 0), tzinfo=CENTRAL)
    raise RuntimeError("no call slot in 9 days")  # pragma: no cover


def describe(when: Optional[datetime]) -> str:
    """'Sat Dec 5, 11:00 AM' (Central), for the preview screen."""
    if when is None:
        return ""
    w = _aware(when).astimezone(CENTRAL)
    return w.strftime("%a %b %-d, %-I:%M %p")


def day_call_times(day, routine: bool = True) -> dict:
    """{open, reminder, cutoff, report} (UTC) for a full-day call task on
    that Central calendar day (a date or datetime)."""
    if not isinstance(day, datetime):
        day = datetime.combine(day, time(12, 0), tzinfo=CENTRAL)
    local = _aware(day).astimezone(CENTRAL)
    start, end = window(local, routine)
    wd = local.weekday()
    rem_t = DAY_CALL_REMINDER["weekday" if wd < 5 else ("saturday" if wd == 5 else "sunday")]
    reminder = datetime.combine(local.date(), rem_t, tzinfo=CENTRAL)
    utc = lambda d: d.astimezone(timezone.utc)  # noqa: E731
    return {"open": utc(start), "reminder": utc(reminder),
            "cutoff": utc(end - DAY_CALL_BACKUP_BEFORE_CLOSE), "report": utc(end)}
