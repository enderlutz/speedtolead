"""Pull the right customers' calls and texts within a minute (Alan,
2026-10-19: "I'm seeing customers I called earlier today ... it's not
pulling the conversation I had with them").

The old pollers walk every customer in turn: texts 60 every 5 minutes out of
~2,500 (a round takes ~3.5 hours), calls 160 every 10 minutes out of ~2,000
(~2 hours). A call made at 2 PM could wait hours while August leads got
checked first, so its transcript, and the "call me back at 5" in it, came in
too late to matter.

This flips it: ask GHL which conversations changed, and pull only those.
  * every minute: one search for conversations with a new message or call
    since the last look (first run after a deploy looks back to midnight,
    which is the catch-up)
  * instantly: a GHL workflow can ping /webhook/ghl/activity
  * on demand: opening a profile, opening the estimate, and 5 minutes before
    a promised call-back
Each customer is pulled now and again 3 minutes later, because GHL attaches
a call's recording a minute or two after the call ends. The old rotation
keeps running underneath as the safety net.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from config import get_settings
from database import Lead, SystemConfig, get_db

logger = logging.getLogger(__name__)

RECHECK_SECONDS = 180          # the recording lands after the call
MIN_GAP_SECONDS = 30           # don't pull one customer twice in 30 s
_lock = threading.Lock()
_due: dict[str, float] = {}    # lead_id -> when to pull (epoch seconds)
_last_pull: dict[str, float] = {}
_cursor_ms: dict[str, int] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def want(lead_id: str, delay: float = 0.0, *, again: bool = False) -> None:
    """Queue a customer to be pulled `delay` seconds from now (and once more
    after RECHECK_SECONDS when `again`)."""
    if not lead_id:
        return
    t = time.time() + delay
    with _lock:
        _due[lead_id] = min(_due.get(lead_id, t), t)
    if again:
        with _lock:
            _due[lead_id + "|again"] = time.time() + delay + RECHECK_SECONDS


NEW_LEAD_AGAIN_SECONDS = 45     # GHL's card can land after the form webhook
# Texts from people who aren't leads (crew, vendors, spam, a VA replying
# "on") also ping as "someone we don't have". A full lead pull at most this
# often keeps those from hammering GHL; a real form fill still lands in
# seconds because its own ping comes first (Alan, 2026-10-19).
NEW_LEAD_MIN_GAP_SECONDS = 120
_new_lead_pending = threading.Event()
_new_lead_last = [0.0]


# A form fill: pull just that person, now and every few seconds until GHL has
# made their card (it can lag the form by up to a minute or two). Linda Crump
# (2026-10-21) took 3 minutes because each "instant" pull re-read every card
# in both pipelines, waited out a 2-minute gap after any crew text, and
# retried only once. Seconds after the ping, measured from the ping.
ONE_CONTACT_TRIES = (0, 5, 10, 20, 30, 45, 60, 90, 120, 180)
NOT_A_LEAD_FOR_SECONDS = 6 * 3600   # crew/vendor texters: don't retry for 6 h
_one_pending: set[str] = set()
_not_a_lead: dict[str, float] = {}


def _have_contact(contact_id: str) -> bool:
    db = get_db()
    try:
        return db.query(Lead.id).filter(Lead.ghl_contact_id == contact_id).first() is not None
    finally:
        db.close()


def new_contact_soon(contact_id: str) -> bool:
    """Someone we don't have pinged (a form fill, or a crew/vendor text).
    Pull that one contact until they show up; give up after 3 minutes and
    remember them for 6 hours so a crew member's texts cost nothing."""
    contact_id = (contact_id or "").strip()
    if not contact_id:
        return new_lead_soon()
    now = time.time()
    with _lock:
        if contact_id in _one_pending or _not_a_lead.get(contact_id, 0) > now:
            return False
        _one_pending.add(contact_id)

    def run():
        from services.poller import poll_one_contact
        t0 = time.time()
        found = False
        try:
            for at in ONE_CONTACT_TRIES:
                wait = t0 + at - time.time()
                if wait > 0:
                    time.sleep(wait)
                try:
                    poll_one_contact(contact_id)
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"fast_sync: one-contact pull failed for {contact_id}: {e}")
                if _have_contact(contact_id):
                    found = True
                    logger.info(f"fast_sync: new contact {contact_id} in after {time.time() - t0:.0f}s")
                    break
        finally:
            with _lock:
                _one_pending.discard(contact_id)
                if not found:
                    _not_a_lead[contact_id] = time.time() + NOT_A_LEAD_FOR_SECONDS
                    for k in [k for k, v in _not_a_lead.items() if v < time.time()]:
                        _not_a_lead.pop(k, None)

    threading.Thread(target=run, daemon=True, name="new-contact-pull").start()
    return True


def new_lead_soon() -> bool:
    """A form fill from someone we don't have yet (Alan, 2026-10-19: "go high
    level just tells you a new lead came in"): run the lead pull now instead
    of waiting up to 5 minutes, and once more shortly after in case GHL made
    the card a little later. Several webhooks at once share one run."""
    if _new_lead_pending.is_set():
        return False
    _new_lead_pending.set()
    # Too soon after the last pull: wait out the gap rather than drop it, so
    # a real lead right behind a crew text is late by two minutes at most.
    wait = max(0.0, NEW_LEAD_MIN_GAP_SECONDS - (time.time() - _new_lead_last[0]))

    def run():
        from services.poller import poll_ghl_contacts
        try:
            if wait:
                time.sleep(wait)
            for i in range(2):
                if i:
                    time.sleep(NEW_LEAD_AGAIN_SECONDS)
                _new_lead_last[0] = time.time()
                try:
                    poll_ghl_contacts()
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"fast_sync: instant lead pull failed: {e}")
        finally:
            _new_lead_pending.clear()

    threading.Thread(target=run, daemon=True, name="new-lead-pull").start()
    return True


def want_contact(db, contact_id: str, *, again: bool = True) -> str:
    lead = db.query(Lead.id).filter(Lead.ghl_contact_id == contact_id).first() if contact_id else None
    if lead:
        want(lead[0], again=again)
        return lead[0]
    return ""


def not_a_lead_yet(db, contact_id: str, location_id: str = "") -> bool:
    """Somebody who texted or called and isn't a lead: read what they said and
    make them one (services/inbound_lead.py). Does nothing for a real lead or
    with the switch off."""
    if not contact_id:
        return False
    from services import inbound_lead
    row = db.query(Lead.pipeline_version).filter(Lead.ghl_contact_id == contact_id).first()
    if (row is not None and (row[0] or "") != "contact") or not inbound_lead.is_on(db):
        return False
    return inbound_lead.soon(contact_id, location_id)


def pull(lead_id: str, *, force: bool = False) -> dict:
    """Texts first (a voicemail is only a text-side record), then calls,
    which hands any new recording to the transcriber."""
    if not force and time.time() - _last_pull.get(lead_id, 0) < MIN_GAP_SECONDS:
        return {"skipped": True}
    _last_pull[lead_id] = time.time()
    db = get_db()
    out = {"messages": 0, "recordings": 0}
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead or not (lead.ghl_contact_id or "").strip():
            return out
        try:
            from services.poller import _sync_messages_for_lead
            out["messages"] = _sync_messages_for_lead(db, lead)
            lead.messages_checked_at = _now_iso()
            db.commit()
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning("fast sync: texts failed for %s: %s", lead_id, e)
        try:
            from services.email_replies import recheck_lead
            recheck_lead(db, lead_id)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning("fast sync: emails failed for %s: %s", lead_id, e)
        try:
            from services.call_poller import _ingest_calls_for_lead
            out["recordings"] = int(_ingest_calls_for_lead(db, lead).get("new_recordings", 0))
            lead.calls_checked_at = _now_iso()
            db.commit()
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning("fast sync: calls failed for %s: %s", lead_id, e)
    finally:
        db.close()
    if out["messages"]:
        try:
            from services.inbound_lead import texts_in
            texts_in(lead_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("fast sync: filling in from texts failed for %s: %s", lead_id, e)
    return out


def _midnight_ms() -> int:
    from services.on_call import HOUSTON
    local = datetime.now(HOUSTON).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(local.timestamp() * 1000)


def _locations(db) -> list[str]:
    s = get_settings()
    from services.ghl import loc2_pulls_paused
    locs = [x for x in (s.ghl_location_id, s.ghl_location_id_2) if x and not loc2_pulls_paused(x)]
    return list(dict.fromkeys(locs))


def find_changed() -> int:
    """One GHL search per location: who had a call or text since last time."""
    from services import ghl
    db = get_db()
    n = 0
    try:
        for loc in _locations(db):
            since = _cursor_ms.get(loc) or _midnight_ms()
            try:
                convs = ghl.recent_conversations(loc, since - 60_000)    # a minute of overlap
            except Exception as e:  # noqa: BLE001
                logger.warning("fast sync: search failed for %s: %s", loc, e)
                continue
            newest = since
            for c in convs:
                newest = max(newest, int(c.get("lastMessageDate") or 0))
                if want_contact(db, c.get("contactId") or ""):
                    n += 1
                not_a_lead_yet(db, c.get("contactId") or "", loc)
            _cursor_ms[loc] = newest
        return n
    finally:
        db.close()


def callbacks_coming_up() -> int:
    """Pull a promised call-back 5 minutes before it's due, so whoever calls
    sees the latest texts."""
    from datetime import timedelta
    db = get_db()
    try:
        now = datetime.now(timezone.utc)
        soon = (now + timedelta(minutes=6)).isoformat()
        rows = db.query(Lead.id).filter(Lead.callback_at != "", Lead.callback_at <= soon,
                                        Lead.callback_at >= now.isoformat(), Lead.callback_alerted_at == "").all()
        for (lid,) in rows:
            want(lid)
        return len(rows)
    finally:
        db.close()


def run_due(max_pulls: int = 20) -> int:
    now = time.time()
    with _lock:
        ready = sorted((t, k) for k, t in _due.items() if t <= now)[:max_pulls]
        for _, k in ready:
            _due.pop(k, None)
    for _, k in ready:
        pull(k.split("|")[0], force=k.endswith("|again"))
    return len(ready)


# ── Call-backs with a time ─────────────────────────────────────────────────

TALK_SECONDS = 30


# Names callers use on the phone → their login (Alan, 2026-10-19: "Clarence,
# it should be me that's following up with him"). Amy is Olga's call name.
CALL_NAMES = {"alan": "alanbonner", "allen": "alanbonner", "amy": "olga", "olga": "olga",
              "lily": "Geoconda", "gioconda": "Geoconda", "geoconda": "Geoconda"}


def caller_of(db, recording_id: str, text: str) -> str:
    """Who made the call: the GHL login on the recording, else "this is
    Alan" in the first moments of the transcript. "" when unknown."""
    import re
    from database import CallRecording, User
    rec = db.query(CallRecording.recorded_by).filter(CallRecording.id == recording_id).first()
    uid = (rec[0] if rec else "") or ""
    if uid:
        u = db.query(User).filter(User.ghl_user_id == uid).first()
        if u:
            return u.username
    m = re.search(r"\b(?:this is|it's|my name is)\s+(alan|allen|amy|olga|lily|gioconda|geoconda)\b", (text or "")[:1200], re.I)
    return CALL_NAMES.get(m.group(1).lower(), "") if m else ""


def update_callbacks(db, lead_ids=None, hours: int = 36) -> int:
    """Read each customer's calls (newest first, last day and a half) for a
    call-back with a time. The newest call that HAS one sets it. A later
    call without one leaves it alone (Alan, 2026-10-19, Clarence: he called
    back to confirm something, the 7 PM call still stood). The caller commits."""
    from datetime import timedelta
    from database import CallRecording, CallTranscript
    from services.callback_promise import find_callback_time
    now = datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).isoformat()
    q = (db.query(CallRecording.id, CallRecording.lead_id, CallRecording.created_at, CallTranscript.full_text)
         .join(CallTranscript, CallTranscript.recording_id == CallRecording.id)
         .filter(CallRecording.is_voicemail.is_(False), CallRecording.duration_seconds >= TALK_SECONDS,
                 CallRecording.created_at >= since)
         .order_by(CallRecording.created_at.desc()))
    if lead_ids is not None:
        q = q.filter(CallRecording.lead_id.in_(list(lead_ids)))
    seen: set[str] = set()
    n = 0
    for rid, lid, created, text in q.all():
        if not lid or lid in seen:
            continue
        p = find_callback_time(text or "", created)
        if not p:
            continue
        seen.add(lid)                                   # newest call with a time wins
        lead = db.query(Lead).filter(Lead.id == lid).first()
        if not lead or lead.callback_source == rid:
            continue
        if p["at"] < now - timedelta(hours=2):
            continue                                    # long gone, nothing to remind
        lead.callback_source = rid
        lead.callback_at = p["at"].astimezone(timezone.utc).isoformat()
        when = p["at"].strftime("%-I:%M %p").replace(":00 ", " ")
        day = "" if p["at"].date() == datetime.now(p["at"].tzinfo).date() else p["at"].strftime(" %a %-m/%-d")
        lead.callback_note = (f"said they'd call you at {when}{day}" if p["they_call"]
                              else f"asked for a call at {when}{day}")
        lead.callback_alerted_at = ""
        lead.callback_owner = caller_of(db, rid, text)
        _promised_task(db, lead)
        n += 1
    return n


def _promised_task(db, lead) -> None:
    """Closer routing (sprint 2026-12-01): a call-back a closer promised is a
    promised_callback task for that closer. Off with the switch."""
    try:
        from services import on_call as oc
        if not lead.callback_owner or not oc.routing_on(db):
            return
        from database import User
        u = db.query(User).filter(User.username == lead.callback_owner).first()
        if u is None or u.disabled or not oc._is_closer(u):
            return
        from services.sales_tasks import create_task
        t = create_task(db, lead.id, "promised_callback", assigned_to=u.username, due_at=lead.callback_at,
                        note=lead.callback_note or "")
        t.assigned_to, t.due_at, t.note = u.username, lead.callback_at, lead.callback_note or ""
    except Exception as e:  # noqa: BLE001 - never breaks the minute loop
        logger.warning("fast sync: promised_callback task failed for %s: %s", lead.id, e)


CALLBACKS_TO_VAS_KEY = "callbacks_to_vas"


def alert_due_callbacks(db) -> int:
    """At the promised time, text Alan. Once per promise. The caller commits.

    Alan (2026-11-07), after one of these reached a VA on WhatsApp: "I only
    want them coming to me" for now, so nobody else gets it. system_config
    callbacks_to_vas = "1" brings back the old routing (the person who
    promised the call, or whoever is on call). Name and what was promised
    only: no phone, no link, like every other 📞 text."""
    from datetime import timedelta
    from services import on_call as oc
    now = datetime.now(timezone.utc)
    rows = db.query(Lead).filter(Lead.callback_at != "", Lead.callback_at <= now.isoformat(),
                                 Lead.callback_at >= (now - timedelta(hours=2)).isoformat(),
                                 Lead.callback_alerted_at == "").all()
    to_vas = SystemConfig.get(db, CALLBACKS_TO_VAS_KEY, "0") == "1"
    routing = oc.routing_on(db) if rows else False
    for lead in rows:
        text = f"📞 CALL NOW ❗❗❗ {lead.contact_name or 'A customer'} {lead.callback_note}."
        people = []
        if routing and lead.callback_owner:
            # Closer routing (sprint 2026-12-01): a call-back a closer
            # promised goes to that closer, Alan or Amy alike.
            from database import User
            owner = db.query(User).filter(User.username == lead.callback_owner).first()
            if owner is not None and not owner.disabled and oc._is_closer(owner):
                oc.closer_message(db, owner, text)
                lead.callback_alerted_at = now.isoformat()
                continue
        if to_vas:
            from database import User
            owner = db.query(User).filter(User.username == lead.callback_owner).first() if lead.callback_owner else None
            people = [owner] if owner and (owner.phone or owner.ghl_contact_id) else oc.on_call_now(db, now)
        if people:
            for u in people:
                oc.message_person(db, u, text)
        else:
            oc._alan(text)
        lead.callback_alerted_at = now.isoformat()
    return len(rows)


def minute(db) -> dict:
    """Everything the every-minute loop does, in order."""
    changed = find_changed()
    soon = callbacks_coming_up()
    found = update_callbacks(db)
    db.commit()
    alerted = alert_due_callbacks(db)
    db.commit()
    first = 0
    try:
        from services.first_text import send_due
        first = send_due(db)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning(f"fast_sync: first texts failed: {e}")
    thanked = 0
    try:
        from services import paid_thanks
        thanked = paid_thanks.send_due(db)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning(f"fast_sync: thank-you texts failed: {e}")
    missed = 0
    try:
        from services.first_text import sweep_missed
        missed = sweep_missed(db)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning(f"fast_sync: missed-ping sweep failed: {e}")
    at_moved = 0
    try:
        from services.at_fence_handoff import sweep as at_fence_sweep
        at_moved = at_fence_sweep(db)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning(f"fast_sync: A&T fence hand-off failed: {e}")
    from services import missed_call
    silent = missed_call.minute(db)
    return {"changed": changed, "callbacks_soon": soon, "callbacks_found": found, "callbacks_alerted": alerted,
            "first_texts": first, "thank_yous": thanked, "missed_pings": missed, "at_fence_moved": at_moved,
            "missed_call_texts": silent}
