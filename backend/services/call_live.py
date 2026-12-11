"""Is someone on the phone with this customer right now? (Alan, 2026-12-10)

Patrick Cullen: the estimate went out at 7:09 PM in the middle of a 9-minute
call (7:06 to 7:15), so follow-up 1's "thanks for your time" came due while
Alan was still talking to him. The thank-you should go 5 minutes after the
call ENDS, not 5 minutes after Send.

GHL makes the call's record (a TYPE_CALL message) when the call starts and
marks it "completed" (or no-answer, busy...) with its length when it ends.
So a fresh read of the customer's conversation tells us:
  * a call with no final status yet  -> still on the phone: wait
  * a call that ended                -> its end = start + length
  * no recent call                   -> nobody is on the phone
A record that never closes (GHL glitch) stops holding after MAX_CALL, and
a failed GHL read holds nothing, so a follow-up is never stuck for good.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

logger = logging.getLogger(__name__)

FINAL = {"completed", "no-answer", "no_answer", "busy", "failed", "canceled", "cancelled",
         "voicemail", "missed", "declined", "rejected"}
RECENT = timedelta(hours=3)        # only calls started in the last 3 hours count
MAX_CALL = timedelta(minutes=90)   # an "open" call older than this is a stuck record
RECHECK = timedelta(minutes=1)     # while a call is on, look again in a minute


def _parse(s) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def call_state(messages: list[dict], now: datetime) -> dict:
    """{"on_call": bool, "ended_at": datetime|None} from a conversation's
    messages (any order). ended_at = when the latest recent call ended."""
    on_call, ended = False, None
    for m in messages or []:
        if (m.get("messageType") or "").upper() != "TYPE_CALL":
            continue
        start = _parse(m.get("dateAdded"))
        if start is None or now - start > RECENT:
            continue
        meta = (m.get("meta") or {}).get("call") or {}
        status = str(meta.get("status") or m.get("status") or "").strip().lower()
        if status in FINAL:
            secs = int(meta.get("duration") or 0)
            end = start + timedelta(seconds=secs) if secs else (_parse(m.get("dateUpdated")) or start)
            ended = end if ended is None or end > ended else ended
        elif now - start < MAX_CALL:
            on_call = True
    return {"on_call": on_call, "ended_at": ended}


def _messages(lead) -> list[dict]:
    from services.ghl import get_conversation_messages, get_conversations, loc2_pulls_paused
    contact_id = (getattr(lead, "ghl_contact_id", "") or "").strip()
    location_id = (getattr(lead, "ghl_location_id", "") or "").strip() or None
    if not contact_id or loc2_pulls_paused(location_id):
        return []
    out: list[dict] = []
    for convo in get_conversations(contact_id, location_id) or []:
        if convo.get("id"):
            out += get_conversation_messages(convo["id"], location_id) or []
    return out


def hold_until(lead, now: datetime, *, after_call: timedelta) -> Optional[datetime]:
    """When a follow-up that should go `after_call` after the call ends may
    go, or None when there's nothing to wait for. Still on the phone = look
    again in a minute. Any error = None (never block a follow-up on GHL)."""
    try:
        st = call_state(_messages(lead), now)
    except Exception as e:  # noqa: BLE001
        logger.warning("call_live: call check failed for %s: %s", getattr(lead, "id", "?"), e)
        return None
    if st["on_call"]:
        return now + RECHECK
    if st["ended_at"] is not None and st["ended_at"] + after_call > now:
        return st["ended_at"] + after_call
    return None
