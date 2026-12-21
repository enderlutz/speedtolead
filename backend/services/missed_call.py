"""Silent callers: three texts, then the contact is deleted (Alan, 2026-12-21).

A new number calls Sterling, doesn't leave a message, and never texts. Nobody
can tell whether it was a homeowner who hung up or a robocall, and it sits in
GoHighLevel forever, making the contact list (and the "still need an
estimate" count) look bigger than it is. Alan: "we probably send them a
message ... and if they don't respond ... it just removes their contact. So
that way we don't lose any contacts."

So, for a brand-new number whose only contact with us is an incoming call
with nothing said:

  1. 15 minutes after the call (8 AM - 8 PM Houston): "Sorry we just missed
     your call. How can we help you?"
  2. A day later: "Just double checking ... we got a call from you yesterday."
  3. Three days after the first: the last one, with the day they called, and
     "If we don't hear back, we won't reach out again."
  4. A day after that, still nothing: the contact is deleted from GoHighLevel
     and the dashboard (services/spam_filter.delete, with all its safety
     checks), and the deletion is logged on Contacts -> Spam.

Any text, Facebook message or email from them, a call with something said,
an opt-out, or them becoming a lead stops everything, and nothing is deleted.
Their reply is read like any other (services/inbound_lead.py).

Only calls made after the first run count; nothing older is texted or
deleted. Sterling only. Behind `missed_call_texts_on` (services/sales_flags.py) and the
master send switch `followup_master_on`.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

KIND = "missed_call"
# Only calls after the first run count (Alan, 2026-12-21: "that would only
# start with all the newer contacts ... we wouldn't go backwards").
START_KEY = "missed_call_texts_since"
HOUSTON = ZoneInfo("America/Chicago")
WAIT = timedelta(minutes=15)          # the call poller writes down a voicemail first
LOOK_BACK = timedelta(hours=24)       # only calls this recent start the texts
NEW_NUMBER = timedelta(days=2)        # contact added this close to the call = a new number
WINDOW_START = dtime(8, 0)
WINDOW_END = dtime(20, 0)
SAID_SOMETHING = 30                   # characters of transcript = they said something
# step -> days after the first text
STEPS = (("text1", 0), ("text2", 1), ("text3", 3), ("delete", 4))
WORDS_TYPES = ("TYPE_SMS", "SMS", "TYPE_FACEBOOK", "TYPE_EMAIL", "TYPE_WHATSAPP", "TYPE_INSTAGRAM",
               "TYPE_GMB", "TYPE_LIVE_CHAT", "TYPE_WEBCHAT")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).isoformat()


def _parse(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def is_on(db) -> bool:
    from services import sales_flags
    try:
        return sales_flags.is_on(db, sales_flags.MISSED_CALL_TEXTS) and sales_flags.is_on(db, sales_flags.FOLLOWUP_MASTER)
    except Exception:  # noqa: BLE001 - fail safe: off
        return False


def in_window(d: datetime) -> datetime:
    """Moved into 8 AM - 8 PM Houston."""
    h = d.astimezone(HOUSTON)
    if h.time() < WINDOW_START:
        h = h.replace(hour=8, minute=0, second=0, microsecond=0)
    elif h.time() >= WINDOW_END:
        h = (h + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    return h.astimezone(timezone.utc)


def greeting(at: datetime) -> str:
    hour = at.astimezone(HOUSTON).hour
    return "Good morning" if hour < 12 else ("Good afternoon" if hour < 17 else "Good evening")


def day_words(d: datetime) -> str:
    h = d.astimezone(HOUSTON)
    return f"{h:%A}, {h:%B} {h.day}"


def text_for(step: str, at: datetime, call_at: datetime) -> str:
    hi = greeting(at)
    if step == "text1":
        return f"{hi}! This is Sterling Fence Staining. Sorry we just missed your call. How can we help you?"
    if step == "text2":
        return (f"{hi}! Just double checking, this is Sterling Fence Staining. We got a call from you yesterday. "
                f"Is there anything we can help you with?")
    return (f"{hi}! Just double checking one last time. This is Sterling Fence Staining, and we got a call from "
            f"you on {day_words(call_at)}. If we don't hear back, we won't reach out again.")


# ── who gets the texts ───────────────────────────────────────────────────

def _said_something(db, lead_id: str) -> bool:
    from database import CallTranscript
    from sqlalchemy import func
    return (db.query(CallTranscript.id)
            .filter(CallTranscript.lead_id == lead_id, func.length(func.coalesce(CallTranscript.full_text, "")) > SAID_SOMETHING)
            .first()) is not None


def _wrote_since(db, lead_id: str, since: str) -> bool:
    from database import Message
    from sqlalchemy import func
    return (db.query(Message.id)
            .filter(Message.lead_id == lead_id, Message.direction == "inbound",
                    Message.message_type.in_(WORDS_TYPES), Message.created_at >= since,
                    func.length(func.trim(func.coalesce(Message.body, ""))) > 0)
            .first()) is not None


def _stopped(db, lead, contact_row, call_at: str) -> str:
    """Why the texts stop for this person, or "" to keep going."""
    if lead is None:
        return "gone"
    if (lead.pipeline_version or "") != "contact":
        return "became a lead"
    if getattr(lead, "do_not_contact", False):
        return "do not contact"
    if contact_row is not None and (contact_row.dnd or contact_row.dnd_sms):
        return "opted out"
    if _wrote_since(db, lead.id, call_at):
        return "they answered"
    if _said_something(db, lead.id):
        return "they said something on a call"
    return ""


def started_at(db, now: datetime) -> datetime:
    """When the texts were first switched on. The first run stamps it."""
    from database import SystemConfig
    at = _parse(SystemConfig.get(db, START_KEY, ""))
    if at is None:
        at = now
        SystemConfig.set(db, START_KEY, _iso(now))
    return at


def _candidates(db, now: datetime) -> list[tuple]:
    """(lead, contact row, call time) for new numbers that only called."""
    from config import get_settings
    from database import Contact, Lead, Message, SalesOutbox
    loc = get_settings().ghl_location_id
    since = max(now - LOOK_BACK, started_at(db, now))
    rows = (db.query(Message.lead_id, Message.created_at)
            .join(Lead, Lead.id == Message.lead_id)
            .filter(Message.message_type == "TYPE_CALL", Message.direction == "inbound",
                    Message.created_at >= _iso(since), Message.created_at <= _iso(now - WAIT),
                    Lead.pipeline_version == "contact")
            .order_by(Message.created_at.asc()).all())
    first_call: dict[str, str] = {}
    for lead_id, at in rows:
        first_call.setdefault(lead_id, at)
    out = []
    for lead_id, at in first_call.items():
        if db.query(SalesOutbox.id).filter(SalesOutbox.kind == KIND, SalesOutbox.lead_id == lead_id).first():
            continue
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None or not lead.ghl_contact_id or (lead.ghl_location_id or loc) != loc:
            continue
        row = db.query(Contact).filter(Contact.ghl_contact_id == lead.ghl_contact_id).first()
        call_at, added = _parse(at), _parse(row.date_added if row else "")
        if row is None or not call_at or not added or abs(call_at - added) > NEW_NUMBER:
            continue                                  # somebody we've had for a while
        # Anything at all before this call (a text either way, an email) = not a stranger.
        if (db.query(Message.id)
                .filter(Message.lead_id == lead_id, Message.created_at < at,
                        Message.message_type.in_(WORDS_TYPES)).first()) is not None:
            continue
        if _stopped(db, lead, row, at):
            continue
        out.append((lead, row, call_at))
    return out


def _safe(db, lead, row) -> tuple[bool, str]:
    from services import spam_filter
    try:
        tags = json.loads(row.tags_json or "[]") if row is not None else []
    except ValueError:
        tags = []
    return spam_filter.safe_to_delete(db, lead.ghl_contact_id, {"tags": tags, "phone": row.phone if row else ""},
                                      (row.phone if row else "") or lead.contact_phone or "")


def queue(db, now: datetime | None = None) -> int:
    """Start the texts for new silent callers. Returns how many started."""
    from database import SalesOutbox
    now = now or _now()
    started = 0
    for lead, row, call_at in _candidates(db, now):
        ok, _ = _safe(db, lead, row)
        if not ok:
            continue
        first = in_window(max(now, call_at + WAIT))
        stamp = _iso(now)
        for step, days in STEPS:
            due = first if days == 0 else in_window(first + timedelta(days=days))
            db.add(SalesOutbox(
                id=str(uuid.uuid4()), idempotency_key=f"{KIND}:{lead.ghl_contact_id}:{step}", kind=KIND,
                lead_id=lead.id,
                payload=json.dumps({"step": step, "contact_id": lead.ghl_contact_id,
                                    "location_id": lead.ghl_location_id or "", "call_at": _iso(call_at)}),
                status="pending", attempts=0, next_attempt_at=_iso(due), created_at=stamp, updated_at=stamp))
        started += 1
        try:
            from services.activity_log import log_event
            log_event(lead.id, "missed_call_texts_started", "Called without a message: missed-call texts started",
                      {"call_at": _iso(call_at)})
        except Exception:  # noqa: BLE001
            pass
    db.commit()
    return started


# ── sending and deleting ─────────────────────────────────────────────────

def _cancel(db, lead_id: str, why: str) -> None:
    from database import SalesOutbox
    for r in (db.query(SalesOutbox)
              .filter(SalesOutbox.kind == KIND, SalesOutbox.lead_id == lead_id, SalesOutbox.status == "pending").all()):
        r.status, r.last_error, r.updated_at = "cancelled", why, _iso(_now())


def send_due(db, now: datetime | None = None, limit: int = 20) -> dict:
    """Send the texts that are due and delete the ones that never answered.
    Switch off = nothing happens (rows wait)."""
    from database import Contact, Lead, SalesOutbox
    from services import ghl, spam_filter
    out = {"sent": 0, "deleted": 0, "stopped": 0}
    if not is_on(db):
        return out
    now = now or _now()
    rows = (db.query(SalesOutbox)
            .filter(SalesOutbox.kind == KIND, SalesOutbox.status == "pending",
                    SalesOutbox.next_attempt_at <= _iso(now))
            .order_by(SalesOutbox.next_attempt_at.asc()).limit(limit).all())
    for r in rows:
        if r.status != "pending":                     # cancelled earlier in this loop
            continue
        p = json.loads(r.payload or "{}")
        step, cid, loc, call_at = p.get("step"), p.get("contact_id") or "", p.get("location_id") or "", p.get("call_at") or ""
        lead = db.query(Lead).filter(Lead.id == r.lead_id).first()
        row = db.query(Contact).filter(Contact.ghl_contact_id == cid).first()
        why = _stopped(db, lead, row, call_at)
        if why:
            _cancel(db, r.lead_id, why)
            out["stopped"] += 1
            continue
        if step == "delete":
            contact = ghl.get_contact(cid, loc or None)
            if contact is None:
                _cancel(db, r.lead_id, "contact not found in GoHighLevel")
                continue
            if contact.get("dnd"):
                _cancel(db, r.lead_id, "opted out")
                continue
            ok, reason = spam_filter.delete(db, cid, loc, why="called, never left a message or answered 3 texts",
                                            said="Called without leaving a message. No answer to our 3 missed-call texts.",
                                            by="missed-call texts", phone=contact.get("phone") or "", contact=contact)
            r.status = "sent" if ok else "cancelled"
            r.last_error, r.updated_at = ("" if ok else reason), _iso(_now())
            if ok:
                out["deleted"] += 1
            continue
        # A late night or a restart: only inside the window.
        if in_window(now) > now + timedelta(seconds=1):
            r.next_attempt_at = _iso(in_window(now))
            continue
        body = text_for(step, now, _parse(call_at) or now)
        ok = ghl.send_sms(cid, body, location_id=loc or None, idempotency_key=r.idempotency_key)
        r.attempts = (r.attempts or 0) + 1
        r.updated_at = _iso(_now())
        if ok:
            r.status, r.last_error = "sent", ""
            out["sent"] += 1
        elif r.attempts >= 3:
            r.status, r.last_error = "failed", str(ghl.last_send_error() or "send failed")[:240]
            _cancel(db, r.lead_id, "a text failed")   # never delete somebody we couldn't reach
        else:
            r.next_attempt_at = _iso(_now() + timedelta(minutes=2))
    db.commit()
    return out


def minute(db) -> dict:
    """The every-minute run (services/fast_sync.py). Never raises."""
    try:
        if not is_on(db):
            return {"started": 0}
        started = queue(db)
        return {"started": started, **send_due(db)}
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning("missed_call: %s", e)
        return {"error": str(e)[:120]}
