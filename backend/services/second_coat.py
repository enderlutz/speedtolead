"""The free second coat deal and its deadline (Alan, 2026-12-10).

Through Monday, December 21 (Houston) the deal is "book by Christmas,
Friday, December 25". From Tuesday, December 22 it is "book by New Year's,
Thursday, December 31". On December 30 the deadline moves to Sunday, January 31, 2027.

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
JANUARY = {"occasion": "January 31", "by": "Sunday, January 31",
           "weekday_date": "Sunday, January 31", "last_day": date(2027, 1, 31)}
JANUARY_SWITCH = date(2026, 12, 30)
SWITCH_DAY = date(2026, 12, 22)


def today(now: Optional[datetime] = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(CENTRAL).date()


def deal(now: Optional[datetime] = None) -> Optional[dict]:
    d = today(now)
    if d < SWITCH_DAY:
        return CHRISTMAS
    if d < JANUARY_SWITCH:
        return NEW_YEARS
    if d <= JANUARY["last_day"]:
        return JANUARY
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
    active = deal(now)
    if not text or active is CHRISTMAS:
        return text
    if active is None:
        return (text.replace("second coat free through Christmas", "second coat promotion ended")
                .replace("Through Christmas we include a free second coat when you book by Friday, December 25.", "")
                .replace("a second coat of stain for free if you book by Christmas, Friday, December 25",
                         "no free second coat promotion"))
    text = text.replace("Through Christmas we include a free second coat when you book by Friday, December 25.",
                        f"Book by {active['weekday_date']} and get a free second coat.")
    if active is JANUARY:
        for old, new in (
            ("by New Year's, Thursday, December 31", "by Sunday, January 31"),
            ("by Christmas, Friday, December 25", "by Sunday, January 31"),
            ("Thursday, December 31", "Sunday, January 31"),
            ("Friday, December 25", "Sunday, January 31"),
            ("Friday Dec 25", "Sunday Jan 31"), ("Thursday Dec 31", "Sunday Jan 31"),
            ("through Christmas", "through January 31"), ("by Christmas", "by January 31"),
            ("through New Year's", "through January 31"), ("by New Year's", "by January 31"),
        ):
            text = text.replace(old, new)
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
