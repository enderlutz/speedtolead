"""The free second coat deal and its deadline (Alan, 2026-12-10).

Through Sunday, December 20 (Houston) the deal was "book by Christmas,
Friday, December 25". Estimates sent from Monday, December 21 get the New
Year's special, "book by New Year's, Thursday, December 31" (Alan,
2026-12-21). Estimates sent before December 21 KEEP the Christmas special:
they still say December 25, and after the 25th they have no deal (Alan,
2026-12-21: "everybody else needs to stay on the Christmas special"). After
December 31 there is no deal and nothing quotes one.

`sent` = when the customer's estimate went out. Without it (an estimate not
sent yet, the staff preview) the deal is the one a new estimate gets today.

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


def sent_day(sent) -> Optional[date]:
    """The Houston day an estimate went out (a datetime or an ISO string),
    None when unknown."""
    if not sent:
        return None
    if isinstance(sent, str):
        try:
            sent = datetime.fromisoformat(sent.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(sent, datetime):
        return (sent if sent.tzinfo else sent.replace(tzinfo=timezone.utc)).astimezone(CENTRAL).date()
    return sent if isinstance(sent, date) else None


def deal(now: Optional[datetime] = None, sent=None) -> Optional[dict]:
    d = today(now)
    s = sent_day(sent)
    if s is not None and s < SWITCH_DAY:
        # Sent while it was the Christmas special: it stays Christmas.
        return CHRISTMAS if d <= CHRISTMAS["last_day"] else None
    if d < SWITCH_DAY:
        return CHRISTMAS
    if d <= NEW_YEARS["last_day"]:
        return NEW_YEARS
    return None


# Older wording (prompts, Stella's saved playbook) says Christmas; for a
# New Year's estimate it is read as New Year's. Longest phrases first.
_SWAPS = (
    ("by Christmas, Friday, December 25", "by New Year's, Thursday, December 31"),
    ("Book by Friday, December 25", "Book by Thursday, December 31"),
    ("book by Friday, December 25", "book by Thursday, December 31"),
    ("Friday, December 25", "Thursday, December 31"),
    ("Friday Dec 25", "Thursday Dec 31"),
    ("through Christmas", "through New Year's"),
    ("by Christmas", "by New Year's"),
)


def localize(text: str, now: Optional[datetime] = None, sent=None) -> str:
    """Text written for the Christmas deadline, as it should read today for
    an estimate sent on `sent` (no `sent` = a new estimate)."""
    if not text or deal(now, sent) is not NEW_YEARS:
        return text
    for old, new in _SWAPS:
        text = text.replace(old, new)
    return text


def deadline_words(now: Optional[datetime] = None, sent=None) -> str:
    """The deal's last day as the #7 picture text says it ("December 25"),
    "" when no deal runs today (Houston). Same source as the estimate's
    countdown, so the text and the estimate always name the same day."""
    d = deal(now, sent)
    if d is None:
        return ""
    last = d["last_day"]
    return f"{last:%B} {last.day}"


def stella_note(now: Optional[datetime] = None) -> str:
    """While both deadlines are running (Dec 21-25), tells Stella which
    customer gets which one."""
    if not (SWITCH_DAY <= today(now) <= CHRISTMAS["last_day"]):
        return ""
    return ("\n\nFREE SECOND COAT DEADLINE (Alan, 2026-12-21): a customer whose estimate went out before "
            "Monday, December 21 keeps the Christmas special, book by Friday, December 25. A customer whose "
            "estimate went out December 21 or later gets the New Year's special, book by Thursday, December 31. "
            "Go by the date their estimate was sent.")
