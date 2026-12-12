"""Did somebody walk this customer through the packages, and who?

Owner 2026-12-09: "walkthrough means that we explained to them the packages",
and the person who did it is the one who makes the follow-up 2 help call.

The test, checked on three weeks of real calls (27 of 144 real calls pass;
those run 6 to 8 minutes, the rest about 47 seconds): a real call with this
customer, not a voicemail, whose transcript says at least two of the three
package names. The call review's own "Package Walkthrough" grade is not used:
it passed zero calls in the same period.

Who did it: the Go High Level user on the recording, matched to a dashboard
user by users.ghl_user_id. Read-only.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Optional

PACKAGES = ("essential", "signature", "legacy")
NEED = 2                                   # package names said on the call
BEFORE = timedelta(hours=24)               # colour/sender look-backs; find() reads every earlier call
AFTER = timedelta(hours=4)                 # the call the estimate was sent from can land a little later


def _parse(value) -> Optional[datetime]:
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def packages_said(text: str) -> int:
    low = (text or "").lower()
    return sum(1 for p in PACKAGES if re.search(rf"\b{p}\b", low))


def find(db, lead_id: str, anchor: datetime) -> Optional[dict]:
    """The newest walkthrough call on any call up to the estimate send
    (`anchor`, plus AFTER), or None. {"at": datetime, "by": dashboard username or "", "recording_id"}."""
    from database import CallRecording, CallTranscript, User
    if not lead_id or anchor is None:
        return None
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    hi = anchor + AFTER                    # every earlier call counts (Alan 2026-12-12: "all the calls")
    rows = (db.query(CallRecording.id, CallRecording.created_at, CallRecording.recorded_by, CallTranscript.full_text)
            .join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
            .filter(CallRecording.lead_id == lead_id, CallRecording.is_voicemail.isnot(True))
            .all())
    best = None
    for rid, created, by, text in rows:
        at = _parse(created)
        if at is None or at > hi or packages_said(text) < NEED:
            continue
        if best is None or at > best[0]:
            best = (at, by or "", rid)
    if best is None:
        return None
    user = ""
    if best[1]:
        u = db.query(User).filter(User.ghl_user_id == best[1]).first()
        if u is not None and not getattr(u, "disabled", False):
            user = u.username or ""
    return {"at": best[0], "by": user, "recording_id": best[2]}


# "We put color samples up against your fence after it's cleaned": the
# words real calls use (19 of 97 long calls in Nov-Dec 2026 say it).
_SAMPLES = re.compile(r"samples?\b.{0,120}\b(fence|clean\w*)|\b(clean\w*|wash\w*)\b.{0,160}\bsamples?\b", re.I | re.S)


def color_explained(db, lead_id: str, anchor: datetime, until: Optional[datetime] = None) -> str:
    """Did we explain that the color is picked from samples on the cleaned
    fence? "yes" when a real call from a day before the estimate up to now
    says so; "no" when there were real calls and none did; "unknown" when
    there was no real call to read."""
    from database import CallRecording, CallTranscript
    if not lead_id or anchor is None:
        return "unknown"
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    lo, hi = anchor - BEFORE, until or datetime.now(timezone.utc)
    seen = False
    for created, text in (db.query(CallRecording.created_at, CallTranscript.full_text)
                          .join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
                          .filter(CallRecording.lead_id == lead_id, CallRecording.is_voicemail.isnot(True)).all()):
        at = _parse(created)
        if at is None or not (lo <= at <= hi) or not (text or "").strip():
            continue
        seen = True
        if _SAMPLES.search(text):
            return "yes"
    return "no" if seen else "unknown"


# The name each caller uses with customers (Olga texts and calls as Amy,
# Geoconda as Lilly).
SPOKEN = {"olga": "Amy", "geoconda": "Lilly", "alanbonner": "Alan"}


def spoken_name(db, username: str) -> str:
    """The first name a customer hears for this dashboard user, or ""."""
    from database import User
    key = (username or "").strip().lower()
    if not key:
        return ""
    if key in SPOKEN:
        return SPOKEN[key]
    u = db.query(User).filter(User.username == username).first()
    return ((getattr(u, "display_name", "") or "").split() or [""])[0] if u is not None else ""


# Words that mean "don't call me" (owner 2026-12-09: at work, busy, on
# vacation, just text me). A plain "call me back Thursday" is NOT one: that
# customer keeps every follow-up, the help call included.
NO_CALL = re.compile(
    r"don'?t (?:call|talk|phone)|do not (?:call|phone)|stop calling|no (?:more )?(?:phone )?calls|"
    r"(?:just|only|rather|prefer(?:s)?(?: you| to| a)?) (?:send (?:me )?a )?text|text (?:me )?(?:instead|only)|text is (?:better|best|fine)|"
    r"\bat work\b|\bworking\b|\bin (?:a |an )?meetings?\b|\bbusy\b|can'?t (?:talk|take (?:a )?calls?|answer)|cannot (?:talk|answer)|"
    r"vacation|out of (?:town|the country|state)|travel(?:l)?ing|on a trip", re.I)


def no_call_reason(db, lead, anchor: datetime, opens: datetime) -> str:
    """Why the timed help call should NOT be made and only the text sent, or
    "" when the call goes ahead.

    Only the customer's own words that they can't or don't want to take a
    call count ("I'm at work, just text me", "we're on vacation this week",
    "don't call me"), said on a call around the estimate
    (call_intents.callback_phrase, written by the AI read of every call).
    A call-back set for later does not stop anything: the follow-ups run as
    normal and the call-back still happens (owner 2026-12-09)."""
    from database import CallIntent
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    lo = anchor - BEFORE
    newest = None
    for row in db.query(CallIntent).filter(CallIntent.lead_id == lead.id).all():
        at = _parse(row.call_at or row.created_at)
        phrase = (row.callback_phrase or "").strip()
        if at is None or not (lo <= at <= opens) or not NO_CALL.search(phrase):
            continue
        if newest is None or at > newest[0]:
            newest = (at, phrase)
    return f'customer said: "{newest[1][:160]}"' if newest else ""


def estimate_sender(db, lead_id: str, anchor: datetime) -> str:
    """The dashboard username that sent the estimate this run counts from
    (estimates.sent_by, the send nearest the anchor within a day), or ""."""
    from database import Estimate, User
    if not lead_id or anchor is None:
        return ""
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    best = None
    for sent_at, by in (db.query(Estimate.sent_at, Estimate.sent_by)
                        .filter(Estimate.lead_id == lead_id, Estimate.sent_by != "").all()):
        at = _parse(sent_at)
        if at is None or not (by or "").strip() or abs(at - anchor) > BEFORE:
            continue
        if best is None or abs(at - anchor) < abs(best[0] - anchor):
            best = (at, by.strip())
    if best is None:
        return ""
    u = db.query(User).filter(User.username == best[1]).first()
    return (u.username or "") if u is not None and not getattr(u, "disabled", False) else ""


# What the team calls each other (staff texts), not the customer-facing name.
STAFF = {"olga": "Olga", "geoconda": "Lilly", "alanbonner": "Alan"}


def staff_name(db, username: str) -> str:
    from database import User
    key = (username or "").strip().lower()
    if key in STAFF:
        return STAFF[key]
    u = db.query(User).filter(User.username == username).first() if key else None
    return ((getattr(u, "display_name", "") or "").split() or [username or ""])[0] if u is not None else (username or "")


def callers(db) -> list:
    """Everyone who makes customer calls: active users tied to a Go High
    Level caller (Alan, Amy, Lilly today)."""
    from database import User
    return [u for u in db.query(User).filter(User.ghl_user_id != "").order_by(User.username).all()
            if not u.disabled and (u.role or "") in ("admin", "va")]


# The color the customer said they LIKED on a real call around the estimate
# (follow-up 3 sends a finished fence in that color, Alan 2026-12-10). A
# liking phrase by the customer ("I like", "we want", "she'd go with")
# followed within 160 characters by a stain color name; the last one said
# wins (Kenneth Johnson 2026-12-10: "I like the darker one. Okay, that'll be
# the chocolate chip"). A color only listed by the rep is never taken.
_LIKES = re.compile(
    r"\b(?:i|we|she|he|they|my wife|my husband)\s*(?:'d|'ll|would|will|really|probably|think i|think we|"
    r"definitely|both)?\s*(?:like|love|want|prefer|pick|choose|go with|going with|leaning (?:to|toward|towards))\b",
    re.I)
_LIKE_WINDOW = 160


def _color_patterns() -> list[tuple[str, "re.Pattern"]]:
    from services.company_cam import STAIN_COLORS
    out = []
    for name in STAIN_COLORS:
        toks: list[str] = []
        for t in re.findall(r"[a-z]+", name.lower()):
            toks += ["natural", "tone"] if t == "naturaltone" else [t]
        out.append((name, re.compile(r"\b" + r"\s*".join(toks) + r"s?\b", re.I)))
    return out


def color_liked(db, lead_id: str, anchor: datetime, until: Optional[datetime] = None) -> str:
    """The stain color the customer said they liked on a real call from a day
    before the estimate up to now, as the crew's list spells it ("Chocolate
    Chip"), or "" when no call says so."""
    from database import CallRecording, CallTranscript
    if not lead_id or anchor is None:
        return ""
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    lo, hi = anchor - BEFORE, until or datetime.now(timezone.utc)
    calls = []
    for created, text in (db.query(CallRecording.created_at, CallTranscript.full_text)
                          .join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
                          .filter(CallRecording.lead_id == lead_id, CallRecording.is_voicemail.isnot(True)).all()):
        at = _parse(created)
        if at is None or not (lo <= at <= hi) or not (text or "").strip():
            continue
        calls.append((at, text))
    pats = _color_patterns()
    best = ""
    for _, text in sorted(calls, key=lambda c: c[0]):           # later call wins, later words win
        for m in _LIKES.finditer(text):
            window = text[m.end(): m.end() + _LIKE_WINDOW]
            hits = [(p.search(window).start(), name) for name, p in pats if p.search(window)]
            if hits:
                best = min(hits)[1]                             # the first color named after the liking
    return best
