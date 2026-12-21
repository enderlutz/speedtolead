"""The free second coat deal and its deadline (Alan, 2026-12-10).

Through Sunday, December 20 (Houston) the deal was "book by Christmas,
Friday, December 25". From Monday, December 21 it is the New Year's special,
"book by New Year's, Thursday, December 31" (Alan, 2026-12-21: moved up a
day from the 22nd). After December 31 there is no deal and nothing
quotes one.

Every place that speaks the deadline asks here, so they all switch on the
same day: the follow-up texts, Stella's prompts and playbook, the estimate
box and the colors page (frontend/src/lib/secondCoat.ts mirrors these dates).
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")

CHRISTMAS = {"occasion": "Christmas", "by": "Christmas, Friday, December 25",
             "weekday_date": "Friday, December 25", "last_day": date(2026, 12, 25)}
NEW_YEARS = {"occasion": "New Year's", "by": "New Year's, Thursday, December 31",
             "weekday_date": "Thursday, December 31", "last_day": date(2026, 12, 31)}
SWITCH_DAY = date(2026, 12, 21)


def today(now: Optional[datetime] = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(CENTRAL).date()


def deal(now: Optional[datetime] = None) -> Optional[dict]:
    d = today(now)
    if d < SWITCH_DAY:
        return CHRISTMAS
    if d <= NEW_YEARS["last_day"]:
        return NEW_YEARS
    return None


# Older wording (prompts, Stella's saved playbook) says Christmas; from the
# switch day it is read as New Year's. Longest phrases first.
_SWAPS = (
    ("by Christmas, Friday, December 25", "by New Year's, Thursday, December 31"),
    ("Book by Friday, December 25", "Book by Thursday, December 31"),
    ("book by Friday, December 25", "book by Thursday, December 31"),
    ("Friday, December 25", "Thursday, December 31"),
    ("Friday Dec 25", "Thursday Dec 31"),
    ("through Christmas", "through New Year's"),
    ("by Christmas", "by New Year's"),
)


def localize(text: str, now: Optional[datetime] = None) -> str:
    """Text written for the Christmas deadline, as it should read today."""
    if not text or today(now) < SWITCH_DAY:
        return text
    for old, new in _SWAPS:
        text = text.replace(old, new)
    return text


def deadline_words(now: Optional[datetime] = None) -> str:
    """The deal's last day as the #7 picture text says it ("December 25"),
    "" when no deal runs today (Houston). Same source as the estimate's
    countdown, so the text and the estimate always name the same day."""
    d = deal(now)
    if d is None:
        return ""
    last = d["last_day"]
    return f"{last:%B} {last.day}"
