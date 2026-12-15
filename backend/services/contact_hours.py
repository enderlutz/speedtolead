"""Approved contact hours for the new Sequence B (owner 2026-12-09,
replacing the 2026-12-05 handoff §6 hours).

Hours, America/Chicago (DST-safe):
  Monday-Friday   8:00 AM - 7:30 PM
  Saturday       10:00 AM - 6:00 PM
  Sunday         11:00 AM - 5:00 PM

Staffing hours are not legal permission: consent/opt-out checks stay in
services/eligibility.py and contact_restrictions. This module only answers
"when is the next moment this touch may happen".

The timed call (#2, owner 2026-12-09) runs on a PAUSED CLOCK: the clock only
counts while we are open. Estimate sent -> 1 open hour of waiting -> the call
window opens -> 2 open hours to call or leave a voicemail -> the backup text.
At closing the clock stops and it picks up at the next opening, so an
estimate at 6:30 PM on a weekday opens its call at 8:00 AM the next day and
its backup text is due at 10:00 AM. See add_open / call_window.

Pure functions, no database. The old 8-8 / Sunday 9-5 window in
eligibility.py is untouched; the live engine is off and the new sequence
uses this module.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Optional

from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")

WEEKDAY = (time(8, 0), time(19, 30))
SATURDAY = (time(10, 0), time(18, 0))
SUNDAY_STAFFED = (time(11, 0), time(17, 0))
SUNDAY_ROUTINE_START = time(11, 0)

DEFERRED_CALL_DELAY = timedelta(hours=1)  # opening + 1 h for a call moved to the next day

# Full-day call follow-ups (#12; owner 2026-12-05; #7 was one until 2026-12-14): the task opens at the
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


def add_open(start: datetime, delta: timedelta, routine: bool = True, *, end_ok: bool = False) -> datetime:
    """`start` plus `delta` of OPEN time: the clock pauses at closing and
    picks up at the next opening. UTC.

    A result that lands exactly on closing rolls to the next opening (a call
    window can't open at the moment we close), unless `end_ok`, where the
    closing moment itself is allowed (the backup text may go at closing)."""
    w = _aware(start).astimezone(CENTRAL)
    left = delta
    for _ in range(40):
        op, cl = window(w, routine)
        cur = max(w, op)
        if cur < cl:
            room = cl - cur
            if left < room or (end_ok and left == room):
                return (cur + left).astimezone(timezone.utc)
            left -= room
        w = datetime.combine(w.date() + timedelta(days=1), time(0, 0), tzinfo=CENTRAL)
    raise RuntimeError("no open time in 40 days")  # pragma: no cover


def open_left(now: datetime, until: datetime, routine: bool = True) -> timedelta:
    """Open time between `now` and `until` (zero when `until` has passed):
    what a countdown shows, so a night in between doesn't count."""
    w, u = _aware(now).astimezone(CENTRAL), _aware(until).astimezone(CENTRAL)
    total = timedelta(0)
    for _ in range(40):
        if w >= u:
            break
        op, cl = window(w, routine)
        lo, hi = max(w, op), min(cl, u)
        if hi > lo:
            total += hi - lo
        w = datetime.combine(w.date() + timedelta(days=1), time(0, 0), tzinfo=CENTRAL)
    return total


def call_window(base: datetime, wait: timedelta, grace: timedelta, routine: bool = True) -> tuple[datetime, datetime]:
    """(call opens, backup text due) for the timed call, on the paused clock. UTC."""
    opens = add_open(base, wait, routine)
    return opens, add_open(opens, grace, routine, end_ok=True)


def deferred_call_start(day: datetime, routine: bool = True) -> datetime:
    """Opening + 1 h on that Central day. UTC. (The old #2 rule; #2 now uses
    call_window.)"""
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
