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
BEFORE = timedelta(hours=24)               # how long before the estimate a walkthrough still counts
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
    """The newest walkthrough call around the estimate send (`anchor`), or
    None. {"at": datetime, "by": dashboard username or "", "recording_id"}."""
    from database import CallRecording, CallTranscript, User
    if not lead_id or anchor is None:
        return None
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    lo, hi = anchor - BEFORE, anchor + AFTER
    rows = (db.query(CallRecording.id, CallRecording.created_at, CallRecording.recorded_by, CallTranscript.full_text)
            .join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
            .filter(CallRecording.lead_id == lead_id, CallRecording.is_voicemail.isnot(True))
            .all())
    best = None
    for rid, created, by, text in rows:
        at = _parse(created)
        if at is None or not (lo <= at <= hi) or packages_said(text) < NEED:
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
