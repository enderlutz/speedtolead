"""Days no automated follow-up goes out (2026-12-26).

The follow-up audit found 62 automatic messages on Christmas Eve and 59 on
Christmas Day: nothing knew what a holiday was. These five days are off every
year: New Year's Day, Easter Sunday, Independence Day, Thanksgiving, Christmas.
Alan can add single days ("2026-12-31, 2027-12-24") in system_config
`no_send_extra_days`.

Only the automatic Sequence A/B messages wait. A person can still text, and
an answer to something the customer just did (a form's first text, a receipt)
still goes. A held message moves to the next day we send, at most one a day
per customer, so nothing bursts afterwards.

Behind sales_flags `no_send_days_on` (off).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from clock import CENTRAL

EXTRA_KEY = "no_send_extra_days"


def easter(y: int) -> date:
    """Western Easter Sunday (the anonymous Gregorian algorithm)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (b - (b + 8) // 25 + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(y, month, day + 1)


def annual(y: int) -> dict[date, str]:
    nov1 = date(y, 11, 1)
    thanksgiving = nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)
    return {date(y, 1, 1): "New Year's Day", easter(y): "Easter Sunday", date(y, 7, 4): "Independence Day",
            thanksgiving: "Thanksgiving", date(y, 12, 25): "Christmas"}


def _extra(db) -> set[date]:
    from database import SystemConfig
    out = set()
    for part in (SystemConfig.get(db, EXTRA_KEY, "") or "").replace("\n", ",").split(","):
        try:
            out.add(date.fromisoformat(part.strip()))
        except ValueError:
            continue
    return out


def name_of(db, when: datetime) -> str:
    """The no-send day `when` falls on in Houston, or ""."""
    w = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    d = w.astimezone(CENTRAL).date()
    return annual(d.year).get(d) or ("No-send day" if d in _extra(db) else "")


def is_on(db) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, sales_flags.NO_SEND_DAYS)


def blocked(db, when: datetime) -> bool:
    return is_on(db) and bool(name_of(db, when))


def next_send_day(db, when: datetime) -> datetime:
    """Midnight (Houston) starting the first day after `when` that isn't a
    no-send day. The caller applies contact hours."""
    w = when if when.tzinfo else when.replace(tzinfo=timezone.utc)
    d = w.astimezone(CENTRAL).date()
    for _ in range(60):
        d += timedelta(days=1)
        at = datetime.combine(d, time(0, 0), tzinfo=CENTRAL)
        if not name_of(db, at):
            return at.astimezone(timezone.utc)
    return at.astimezone(timezone.utc)  # pragma: no cover - 60 no-send days in a row
