"""Speed to lead: someone is on call for new leads every hour 8 AM–8 PM
(Alan, 2026-10-19).

A new lead goes to whoever is on the schedule right now:
  * the lead is assigned to them in GHL, so GHL's phone app notifies them on
    the phone they call from;
  * they get a WhatsApp (the VAs have Honduran numbers) or a text with the
    customer and a link to the profile;
  * everybody still gets the usual new-lead copy (notify_new_lead).
The 5-minute clock starts then; everyone else on the team hears whose lead it
is ("not yours"). The first outbound call GHL logs for that lead stops it, or
the person taps "I called". At 5 minutes with no call, the whole team and
Alan hear about it. Ten minutes before a shift, its person gets a reminder.

Outside 8–8 nobody is woken: the lead waits, and at 8 AM everything that came
in overnight goes to whoever is on first, with one list, and the clock starts
then. A repeat form fill counts as a new lead (Alan's rule), so it starts a
fresh clock.
"""
from __future__ import annotations

import json
import uuid
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import or_

from config import get_settings

logger = logging.getLogger(__name__)

HOUSTON = ZoneInfo("America/Chicago")
OPEN_MIN, CLOSE_MIN = 8 * 60, 20 * 60
LATE_AFTER = timedelta(minutes=5)
MORNING = "__morning__"          # oncall_to for a lead that arrived after hours
REFILL_WINDOW = timedelta(minutes=30)   # a repeat form fill this recent starts a clock
REMIND_BEFORE = 10                      # minutes before a shift starts


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(iso: str) -> datetime | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def in_hours(when: datetime) -> bool:
    local = when.astimezone(HOUSTON)
    m = local.hour * 60 + local.minute
    return OPEN_MIN <= m < CLOSE_MIN


def on_call_now(db, when: datetime | None = None) -> list:
    """The people on the schedule at `when` (Users), quietest first so two
    people on at once share the leads."""
    from database import Lead, OnCallShift, User
    when = when or now_utc()
    local = when.astimezone(HOUSTON)
    day, m = local.strftime("%Y-%m-%d"), local.hour * 60 + local.minute
    shifts = db.query(OnCallShift).filter(OnCallShift.date == day).all()
    names = {s.username for s in shifts if (s.start_min or 0) <= m < (s.end_min or 0)}
    if not names:
        return []
    users = [u for u in db.query(User).filter(User.username.in_(names)).all() if not u.disabled]
    since = _iso(when - timedelta(hours=12))
    load = {u.username: db.query(Lead.id).filter(Lead.oncall_to == u.username, Lead.oncall_at >= since).count()
            for u in users}
    return sorted(users, key=lambda u: (load.get(u.username, 0), u.username.lower()))


def my_shift(db, username: str, when: datetime | None = None) -> dict:
    """The person's own shifts today and the one they're in (Alan,
    2026-10-19: "show me my schedule and how much time is left")."""
    from database import OnCallShift
    when = when or now_utc()
    local = when.astimezone(HOUSTON)
    day, m = local.strftime("%Y-%m-%d"), local.hour * 60 + local.minute
    rows = (db.query(OnCallShift).filter(OnCallShift.date == day, OnCallShift.username == username)
            .order_by(OnCallShift.start_min).all())
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    shifts = [{"start_min": s.start_min, "end_min": s.end_min,
               "starts_at": _iso(midnight + timedelta(minutes=s.start_min)),
               "ends_at": _iso(midnight + timedelta(minutes=s.end_min))} for s in rows]
    current = next((s for s in shifts if s["start_min"] <= m < s["end_min"]), None)
    upcoming = next((s for s in shifts if s["start_min"] > m), None)
    return {"date": day, "shifts": shifts, "current": current, "next": upcoming}


def _form(lead) -> dict:
    try:
        return json.loads(lead.form_data or "{}") if isinstance(lead.form_data, str) else (lead.form_data or {})
    except ValueError:
        return {}


def lead_card(lead) -> str:
    fd = _form(lead)
    link = f"{get_settings().frontend_url}/leads/{lead.id}"
    bits = [b for b in (str(fd.get("fence_height") or "").strip(), str(fd.get("fence_age") or "").strip(),
                        str(fd.get("service_timeline") or "").strip()) if b]
    lines = [f"{lead.contact_name or 'New lead'} · {lead.contact_phone or 'no phone'}",
             lead.address or "No address yet"]
    if bits:
        lines.append(" · ".join(bits))
    lines.append(f"Profile: {link}")
    return "\n".join(lines)


def ensure_contact(db, user) -> str:
    """The person's own GHL contact, created from their phone the first time,
    so we can WhatsApp/text them through GHL. The caller commits."""
    if user.ghl_contact_id or not user.phone:
        return user.ghl_contact_id or ""
    from services import ghl
    cid = ghl.upsert_contact(get_settings().ghl_location_id, name=user.display_name or user.username, phone=user.phone)
    if cid:
        user.ghl_contact_id = cid
    return cid or ""


# People who get only the plain new-lead WhatsApp from notify_new_lead and
# none of the on-call messages (5-minute alarms, "not yours", shift
# reminders). Alan, 2026-11-06, for Olga.
NEW_LEAD_ONLY_USERS = {"olga"}

# People who get nothing automated at all, not even new leads: everything
# comes to Alan instead. Alan, 2026-11-07, after a CALL-BACK NOW reached
# Gioconda on WhatsApp: "I don't want Geo getting anything at the moment
# yet." system_config alerts_off_users = "name,name" replaces this list;
# "none" turns it off for everyone.
ALERTS_OFF_USERS = {"geoconda"}
ALERTS_OFF_KEY = "alerts_off_users"


def alerts_off(db, user) -> bool:
    from database import SystemConfig
    raw = (SystemConfig.get(db, ALERTS_OFF_KEY, "") or "").strip().lower()
    if raw == "none":
        return False
    names = {n.strip() for n in raw.split(",") if n.strip()} or ALERTS_OFF_USERS
    return (user.username or "").lower() in names


VA_ALARMS_KEY = "va_alarms"


def alarm_people(db, skip=()) -> list:
    """Who gets the loud on-call messages: the 5-minute "nobody has called"
    alarm and "it's X's, not yours". Alan, 2026-11-06: not the VAs ("it's
    just annoying crap that they don't need right now"), so admins only
    until system_config va_alarms is "1"."""
    from database import SystemConfig
    team = _team(db, skip=skip)
    if SystemConfig.get(db, VA_ALARMS_KEY, "0") == "1":
        return team
    if routing_on(db):
        # Both closers are equal (sprint 2026-12-01): a VA who is a closer
        # hears the alarms too. The follow-up specialist never does.
        return [u for u in team if (u.role or "") != "va" or _is_closer(u)]
    return [u for u in team if (u.role or "") != "va"]


def message_person(db, user, text: str, force: bool = False) -> bool:
    """WhatsApp or text one team member. `force` skips the alert mutes, for a
    message Alan turned on for that person on purpose (Stella's call reviews)."""
    from services import ghl
    if (not force and (user.username or "").lower() in NEW_LEAD_ONLY_USERS
            and not (_is_closer(user) and routing_on(db))):
        return True  # handled: she gets the plain new-lead message instead
    if not force and alerts_off(db, user):
        logger.info("on call: %s gets no automated messages right now (alerts_off_users)", user.username)
        return True  # handled: Alan hears about it through his own alerts
    cid = ensure_contact(db, user)
    if not cid:
        logger.warning("on call: %s has no phone / GHL contact to alert", user.username)
        return False
    try:
        if (user.alert_channel or "whatsapp") == "sms":
            return bool(ghl.send_sms(cid, text))
        ok = bool(ghl.send_whatsapp(cid, text))
        if ok:
            import threading
            threading.Thread(target=_check_whatsapp, args=(user.display_name or user.username, cid, text),
                             daemon=True, name="wa-check").start()
        return ok
    except Exception as e:  # noqa: BLE001
        logger.warning("on call: alert to %s failed: %s", user.username, e)
        return False


# WhatsApp accepts the send and fails it a few seconds later when the person
# hasn't written to us in 24 hours (Olga, 2026-10-20). We used to text Alan
# "X isn't getting WhatsApp alerts" each time; on every new lead that was too
# much (Alan, 2026-11-02: "it's so annoying… I'd rather not have that"). Now
# it's only logged.
WA_CHECK_AFTER_SECONDS = 25


def _check_whatsapp(name: str, cid: str, text: str) -> str:
    """'failed' (logged), 'ok', or '' when it couldn't tell."""
    import time
    from services import ghl
    time.sleep(WA_CHECK_AFTER_SECONDS)
    try:
        convs = ghl.get_conversations(cid)
        msgs = ghl.get_conversation_messages(convs[0]["id"]) if convs else []
    except Exception as e:  # noqa: BLE001
        logger.warning("on call: WhatsApp check for %s failed: %s", name, e)
        return ""
    mine = next((m for m in msgs if m.get("messageType") == "TYPE_WHATSAPP" and m.get("direction") == "outbound"
                 and (m.get("body") or "").strip()[:80] == text.strip()[:80]), None)
    if not mine:
        return ""
    if mine.get("status") != "failed":
        return "ok"
    logger.warning("on call: WhatsApp alert to %s failed (%s): %s", name,
                   (mine.get("error") or "not delivered")[:120], text[:120])
    return "failed"


def _alan(text: str) -> None:
    try:
        from services.after_pay_hooks import alert_alan
        alert_alan(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("on call: alert to Alan failed: %s", e)


# ── Closer routing (sprint 2026-12-01, WS-BE1) ──────────────────────────
# Everything below is reached only when sales_flags closer_routing_on is on.
# Alan and Amy are EQUAL closers: closer alerts go to both, a new lead goes to
# whoever is Available (fewest open tasks first), and a lead nobody claimed or
# called in 3 minutes is offered to the other closer. Never the follow-up
# specialist.

REOFFER_AFTER = timedelta(minutes=3)
REOFFER_MARK = "[re-offered]"
OWNER_USERNAME = "alanbonner"


# How a closer is named to the team: Olga texts and calls as Amy.
CLOSER_NAMES = {"olga": "Amy", "alanbonner": "Alan"}


def closer_name(username: str, display: str = "") -> str:
    return CLOSER_NAMES.get((username or "").lower()) or display or username or ""


def routing_on(db) -> bool:
    try:
        from services.sales_flags import CLOSER_ROUTING, is_on
        return is_on(db, CLOSER_ROUTING)
    except Exception:  # noqa: BLE001 - a broken read means off
        return False


def _is_closer(user) -> bool:
    return bool(getattr(user, "closer", False)) and not bool(getattr(user, "followup_specialist", False))


def _is_owner(user) -> bool:
    owner = (get_settings().owner_ghl_contact_id or "").strip()
    return ((user.username or "").lower() == OWNER_USERNAME
            or bool(owner and (user.ghl_contact_id or "") == owner))


def closer_message(db, user, text: str) -> bool:
    """One closer alert: Alan through his own SMS line, anyone else through
    WhatsApp/SMS without the new-lead-only mute (alerts_off still wins)."""
    if _is_owner(user):
        _alan(text)
        return True
    if alerts_off(db, user):
        return True
    return message_person(db, user, text, force=True)


def alert_closers(db, text: str, *, only: tuple[str, ...] | None = None, skip: tuple[str, ...] = ()) -> int:
    """Send one closer alert to every closer (or just `only`), minus `skip`.
    No closers flagged yet = Alan, as today. Returns how many got it."""
    from services.sales_tasks import closers
    people = [u for u in closers(db) if (only is None or u.username in only) and u.username not in skip]
    if not people and only is None:
        _alan(text)
        return 1
    for u in people:
        try:
            closer_message(db, u, text)
        except Exception as e:  # noqa: BLE001
            logger.warning("on call: closer alert to %s failed: %s", u.username, e)
    return len(people)


def _assign_ghl(lead, user) -> None:
    if user.ghl_user_id and lead.ghl_contact_id:
        try:
            from services import ghl
            ghl.assign_contact(lead.ghl_contact_id, user.ghl_user_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("on call: GHL assignment failed for %s: %s", lead.id, e)


def _route_new_lead(db, lead, when: datetime) -> str:
    """Closer routing for one new lead in hours. Returns who got it, or ""
    when it was offered to both. Creates/refreshes the lead's new_lead task.
    The caller commits."""
    from services import sales_tasks as st
    lead.claimed_by, lead.claimed_at = "", ""
    if st.availability_in_use(db):
        who = st.pick_closer(db)
    else:
        people = on_call_now(db, when)          # nobody uses availability yet: the schedule
        who = people[0] if people else None
    task = st.create_task(db, lead.id, "new_lead", assigned_to=who.username if who else "",
                          due_at=_iso(when + LATE_AFTER))
    task.assigned_to = who.username if who else ""
    task.note = (task.note or "").replace(REOFFER_MARK, "").strip()
    link = f"{get_settings().frontend_url}/leads/{lead.id}"
    if who is not None:
        lead.oncall_to, lead.oncall_at = who.username, _iso(when)
        _assign_ghl(lead, who)
        closer_message(db, who, "NEW LEAD for you. Call within 5 minutes.\n" + lead_card(lead))
        others = tuple(u.username for u in st.closers(db) if u.username != who.username)
        if others:
            alert_closers(db, f"New lead: {lead.contact_name or 'a customer'}. It's "
                              f"{closer_name(who.username, who.display_name)}'s. If nobody calls in 3 minutes it comes to you.\n{link}",
                          only=others)
        return who.username
    lead.oncall_to, lead.oncall_at = "", _iso(when)
    alert_closers(db, "NEW LEAD, nobody is Available. First to tap Claim gets it. Call within 5 minutes.\n"
                      + lead_card(lead))
    return ""


def _morning_routed(db, waiting: list, when: datetime) -> int:
    """8 AM with closer routing: each overnight lead goes to an Available
    closer (fewest open first), each closer gets one list of theirs. Nobody
    Available = the leads keep waiting for the first closer who is."""
    from services import sales_tasks as st
    if st.availability_in_use(db):
        if not st.available_closers(db):
            return 0
        pick = lambda: st.pick_closer(db)  # noqa: E731
    else:
        people = on_call_now(db, when)
        if not people:
            return 0
        pick = lambda: people[0]  # noqa: E731
    mine: dict[str, list] = {}
    users = {}
    for lead in waiting:
        who = pick()
        lead.claimed_by, lead.claimed_at = "", ""
        lead.oncall_to, lead.oncall_at = who.username, _iso(when)
        _assign_ghl(lead, who)
        task = st.create_task(db, lead.id, "new_lead", assigned_to=who.username, due_at=_iso(when + LATE_AFTER))
        task.assigned_to = who.username
        db.flush()
        mine.setdefault(who.username, []).append(lead)
        users[who.username] = who
    db.commit()
    for name, leads in mine.items():
        lines = [f"{i}. {l.contact_name or 'Lead'} · {l.contact_phone or ''}" for i, l in enumerate(leads, 1)]
        closer_message(db, users[name], f"Good morning! {len(leads)} lead(s) came in overnight for you. "
                                        f"Call them now, top to bottom:\n" + "\n".join(lines) +
                       f"\nList: {get_settings().frontend_url}/on-call")
    db.commit()
    return len(waiting)


def _reoffer(db, when: datetime) -> int:
    """A new lead nobody claimed or called within 3 minutes goes to the other
    closer (both hear about it), once. Never to the follow-up specialist."""
    from database import Lead, TaskFollowUp
    from services import sales_tasks as st
    cutoff, floor = _iso(when - REOFFER_AFTER), _iso(when - timedelta(hours=3))
    rows = (db.query(Lead, TaskFollowUp)
            .join(TaskFollowUp, TaskFollowUp.lead_id == Lead.id)
            .filter(TaskFollowUp.kind == "new_lead", TaskFollowUp.status == "pending",
                    Lead.oncall_at != "", Lead.oncall_at <= cutoff, Lead.oncall_at >= floor,
                    Lead.first_call_at == "", or_(Lead.claimed_by.is_(None), Lead.claimed_by == ""))
            .all())
    n = 0
    for lead, task in rows:
        if REOFFER_MARK in (task.note or ""):
            continue
        task.note = f"{task.note or ''} {REOFFER_MARK}".strip()
        link = f"{get_settings().frontend_url}/leads/{lead.id}"
        name = lead.contact_name or "a new lead"
        was = task.assigned_to or ""
        everyone = st.closers(db)
        others = [u for u in everyone if u.username != was]
        avail = {u.username for u in st.available_closers(db)}
        other = (sorted(others, key=lambda u: (u.username not in avail, u.username.lower()))[0]
                 if was and others else None)
        if other is not None:
            task.assigned_to = other.username
            lead.oncall_to = other.username
            _assign_ghl(lead, other)
            closer_message(db, other, f"NEW LEAD for you: nobody has called {name} in 3 minutes. "
                                      f"Call now.\n" + lead_card(lead))
            alert_closers(db, f"{name} went to {closer_name(other.username, other.display_name)}: "
                              f"not called or claimed in 3 minutes.\n{link}", skip=(other.username,))
        else:
            alert_closers(db, f"🚨 3 MINUTES and nobody has claimed or called {name} "
                              f"({lead.contact_phone or 'no phone'}). First to tap Claim gets it.\n{link}")
        n += 1
    db.commit()
    return n


def _team(db, skip: tuple[str, ...] = ()) -> list:
    """Everyone who gets team alerts, minus `skip` and minus Alan's own
    contact (he already hears through alert_alan / notify_new_lead)."""
    from database import User
    owner = (get_settings().owner_ghl_contact_id or "").strip()
    return [u for u in db.query(User).filter(User.role.in_(("admin", "va"))).all()
            if not u.disabled and (u.phone or u.ghl_contact_id) and u.username not in skip
            and not (owner and u.ghl_contact_id == owner)]


def _give(db, lead, user, when: datetime, *, alert: bool = True) -> None:
    """Hand a lead to one person: GHL assignment + their alert. Caller commits."""
    lead.oncall_to = user.username
    lead.oncall_at = _iso(when)
    if user.ghl_user_id and lead.ghl_contact_id:
        try:
            from services import ghl
            ghl.assign_contact(lead.ghl_contact_id, user.ghl_user_id)
        except Exception as e:  # noqa: BLE001
            logger.warning("on call: GHL assignment failed for %s: %s", lead.id, e)
    if alert:
        message_person(db, user, "NEW LEAD for you. Call within 5 minutes.\n" + lead_card(lead))
        # Everyone else knows it came in and whose it is (Alan, 2026-10-19).
        who = user.display_name or user.username
        for u in alarm_people(db, skip=(user.username,)):
            message_person(db, u, f"New lead: {lead.contact_name or 'a customer'}. It's {who}'s, not yours. "
                                  f"If nobody calls in 5 minutes you'll hear about it.")


def added_by_team(contact: dict) -> str:
    """Who typed this GHL contact in by hand ("Olga Moran"), or "" when it
    came from a form. A form or Facebook lead is created by an INTEGRATION;
    a person in the app or on the website is MOBILE_USER / WEB_USER."""
    by = (contact or {}).get("createdBy") or {}
    if str(by.get("source") or "").upper().endswith("_USER"):
        return str(by.get("sourceName") or "the team")
    return ""


def start_clock(lead_id: str, when: datetime | None = None, came_in: datetime | None = None) -> str:
    """A new lead (or a repeat form fill) arrived. Returns who got it,
    MORNING if it waits for 8 AM, or "" when nobody was on call."""
    from database import Lead, get_db
    when = when or now_utc()
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if not lead:
            return ""
        lead.first_call_at = ""
        lead.first_call_by = ""
        lead.oncall_late_at = ""
        # The clock starts when the customer filled the form (Cruz, 2026-10-19:
        # "from the moment the lead comes in"), not when we noticed: the
        # 5-minute poller can be minutes behind GHL. A repeat form fill keeps
        # its old created time, so only a recent one counts.
        came_in = came_in or _parse(lead.ghl_created_at or lead.created_at or "")
        if came_in and timedelta(0) <= when - came_in <= timedelta(minutes=30) and in_hours(came_in):
            when = came_in
        if not in_hours(when):
            lead.oncall_to, lead.oncall_at = MORNING, ""
            db.commit()
            return MORNING
        if routing_on(db):
            who = _route_new_lead(db, lead, when)
            db.commit()
            return who
        people = on_call_now(db, when)
        if people:
            _give(db, lead, people[0], when)
            db.commit()
            return people[0].username
        # In hours but nobody on the schedule: the clock still runs, and Alan
        # hears about it now rather than at 5 minutes.
        lead.oncall_to, lead.oncall_at = "", _iso(when)
        db.commit()
        # A gap in a day that has a schedule is worth a text now; a day with
        # no schedule at all just gets the usual 5-minute warning, so an
        # empty week doesn't double every alert.
        from database import OnCallShift
        day = when.astimezone(HOUSTON).strftime("%Y-%m-%d")
        if db.query(OnCallShift.id).filter(OnCallShift.date == day).first():
            _alan(f"Nobody is on call right now. New lead: {lead.contact_name or 'a customer'}. "
                  f"{get_settings().frontend_url}/leads/{lead.id}")
        return ""
    finally:
        db.close()


def record_call(db, lead, at: str, by: str) -> None:
    """Stop the clock (first call only). Caller commits."""
    if lead.first_call_at:
        return
    lead.first_call_at = at
    lead.first_call_by = by


def tick(when: datetime | None = None) -> dict:
    """Every minute: repeat form fills, shift reminders, morning hand-off,
    spot first calls in GHL, warn everyone at 5 minutes."""
    from database import CallRecording, Lead, Message, get_db
    when = when or now_utc()
    out = {"refills": 0, "reminded": 0, "morning": 0, "called": 0, "late": 0}
    for lead_id, fill in _fresh_refills(when):
        start_clock(lead_id, when, came_in=fill)
        out["refills"] += 1
    out["reminded"] = _remind_shifts(when)
    db = get_db()
    try:
        # 1. 8 AM: overnight leads go to whoever is on first, one list.
        if in_hours(when):
            # A lead somebody already called overnight doesn't need the list.
            waiting = (db.query(Lead).filter(Lead.oncall_to == MORNING, Lead.first_call_at == "")
                       .order_by(Lead.created_at).all())
            if waiting and routing_on(db):
                out["morning"] = _morning_routed(db, waiting, when)
            elif waiting:
                people = on_call_now(db, when)
                if people:
                    first = people[0]
                    for lead in waiting:
                        _give(db, lead, first, when, alert=False)
                    db.commit()
                    lines = [f"{i}. {l.contact_name or 'Lead'} · {l.contact_phone or ''}" for i, l in enumerate(waiting, 1)]
                    message_person(db, first, f"Good morning! {len(waiting)} lead(s) came in overnight. "
                                              f"Call them now, top to bottom:\n" + "\n".join(lines) +
                                   f"\nList: {get_settings().frontend_url}/on-call")
                    db.commit()
                    out["morning"] = len(waiting)

        # 2. First calls GHL has logged (any outbound call to that contact).
        # After-hours leads (MORNING) have no clock start, so their call counts
        # from when they came in. Without this, an overnight lead someone
        # called before 8 AM, or on a day nobody was on the schedule, never
        # got marked called (2026-11-12).
        routing = routing_on(db)
        since = _iso(when - timedelta(days=2))
        open_leads = (db.query(Lead).filter(Lead.first_call_at == "", or_(
            (Lead.oncall_at != "") & (Lead.oncall_at >= since),
            (Lead.oncall_to == MORNING) & (Lead.oncall_at == "") & (Lead.created_at >= since))).all())
        for lead in open_leads:
            start = lead.oncall_at or lead.created_at
            msg = (db.query(Message)
                   .filter(Message.lead_id == lead.id, Message.direction == "outbound",
                           Message.message_type.ilike("%CALL%"), Message.created_at >= start)
                   .order_by(Message.created_at).first())
            rec = (db.query(CallRecording)
                   .filter(CallRecording.lead_id == lead.id, CallRecording.call_direction == "outbound",
                           CallRecording.created_at >= start)
                   .order_by(CallRecording.created_at).first())
            hits = [x for x in ((msg.created_at if msg else ""), (rec.created_at if rec else "")) if x]
            if hits:
                by = lead.oncall_to if lead.oncall_to and lead.oncall_to != MORNING else "GHL"
                record_call(db, lead, min(hits), by)
                out["called"] += 1
                if routing:
                    from services.sales_tasks import finish_pending
                    finish_pending(db, lead.id, "new_lead", "called")
        db.commit()

        # 2a. Closer routing: re-offer a lead nobody claimed or called in 3 min.
        if routing:
            try:
                out["reoffered"] = _reoffer(db, when)
            except Exception as e:  # noqa: BLE001
                db.rollback()
                logger.warning("on call: re-offer failed: %s", e)

        # 2b. VA call-backs (Alan, 2026-11-12): a call marks them done, and the
        # VA hears at the call-back time. Never allowed to break the tick.
        try:
            from services import va_callbacks
            out["va_callbacks_done"] = va_callbacks.auto_done(db, when)
            out["va_callbacks_sent"] = va_callbacks.notify_due(db, when)
        except Exception as e:  # noqa: BLE001
            db.rollback()
            logger.warning("on call: VA call-backs failed: %s", e)

        # 3. Five minutes, no call: Alan hears about it, always.
        cutoff, floor = _iso(when - LATE_AFTER), _iso(when - timedelta(hours=3))
        late = (db.query(Lead).filter(Lead.oncall_at != "", Lead.oncall_at <= cutoff, Lead.oncall_at >= floor,
                                      Lead.first_call_at == "", Lead.oncall_late_at == "").all())
        from database import User
        names = {u.username: (u.display_name or u.username) for u in db.query(User).all()} if late else {}
        for lead in late:
            lead.oncall_late_at = _iso(when)
            who = names.get(lead.oncall_to, lead.oncall_to) if lead.oncall_to else "nobody on call"
            _alan(f"5 minutes, no call yet: {lead.contact_name or 'a lead'} ({lead.contact_phone or 'no phone'}). "
                  f"On call: {who}. {get_settings().frontend_url}/leads/{lead.id}")
            # Everybody, loud (Alan, 2026-10-19: "it needs to tell everybody").
            for u in alarm_people(db):
                message_person(db, u, f"🚨 5 MINUTES and nobody has called {lead.contact_name or 'a new lead'} "
                                      f"({lead.contact_phone or 'no phone'}). It's {who}'s. Anyone free: call now.\n"
                                      f"{get_settings().frontend_url}/leads/{lead.id}")
            out["late"] += 1
        db.commit()
        return out
    finally:
        db.close()


def _fresh_refills(when: datetime) -> list[tuple[str, datetime]]:
    """Customers we already had who filled the form again in the last half
    hour and haven't been handed out for it (Joaquin Newton, 2026-10-19: the
    clock only ever started for brand-new leads). The fill counts once the
    intake text follows the card (services/intake.py)."""
    from database import Lead, Message, get_db
    from services.intake import latest_intake
    out = []
    db = get_db()
    try:
        ids = {lid for (lid,) in db.query(Message.lead_id).filter(
            Message.message_type == "TYPE_ACTIVITY_OPPORTUNITY", Message.body == "Opportunity created",
            Message.created_at >= _iso(when - REFILL_WINDOW)).all() if lid}
        for lead in db.query(Lead).filter(Lead.id.in_(ids)).all() if ids else []:
            if lead.status in ("archived", "contact") or lead.oncall_to == MORNING:
                continue
            fill = latest_intake(db, lead)
            if not fill or not timedelta(0) <= when - fill <= REFILL_WINDOW:
                continue
            born = _parse(lead.created_at or "")
            if born and fill - born < timedelta(hours=24):
                continue                        # the first fill: handed out when it was made
            started = _parse(lead.oncall_at or "")
            if started and started >= fill - timedelta(minutes=1):
                continue                        # already handed out for this fill
            out.append((lead.id, fill))
        return out
    finally:
        db.close()


def _remind_shifts(when: datetime) -> int:
    """Ten minutes before a shift starts, its person hears about it, once.
    A shift that just continues an earlier one the same day doesn't count."""
    from database import OnCallShift, User, get_db
    day, m = _local(when)
    db = get_db()
    sent = 0
    try:
        shifts = db.query(OnCallShift).filter(OnCallShift.date == day).all()
        for s in shifts:
            if s.reminded_at or not (m < s.start_min <= m + REMIND_BEFORE):
                continue
            s.reminded_at = _iso(when)
            if any(o.username == s.username and o.end_min == s.start_min for o in shifts):
                continue
            u = db.query(User).filter(User.username == s.username).first()
            if u and not u.disabled:
                message_person(db, u, f"Heads up: you're on call {fmt_min(s.start_min)}–{fmt_min(s.end_min)}, "
                                      f"starting in {s.start_min - m} minutes. Reply \"on\" here when you're ready.\n"
                                      f"{get_settings().frontend_url}/on-call")
                sent += 1
        db.commit()
        return sent
    finally:
        db.close()


def won_lead_ids(db, lead_ids: set[str]) -> set[str]:
    """Leads that paid: a paid QuickBooks invoice or a paid pay link."""
    if not lead_ids:
        return set()
    from database import Lead, PayLink, QuickbooksInvoice
    won = {p.lead_id for p in db.query(PayLink.lead_id).filter(
        PayLink.lead_id.in_(lead_ids), PayLink.status == "paid", PayLink.kind != "extra").all()}
    won |= {q.lead_id for q in db.query(QuickbooksInvoice.lead_id).filter(
        QuickbooksInvoice.lead_id.in_(lead_ids), QuickbooksInvoice.amount_paid > 0).all() if q.lead_id}
    names = {(l.contact_name or "").strip().lower(): l.id for l in db.query(Lead.id, Lead.contact_name)
             .filter(Lead.id.in_(lead_ids - won)).all() if l.contact_name}
    if names:
        for q in db.query(QuickbooksInvoice.customer_name).filter(QuickbooksInvoice.amount_paid > 0).all():
            lid = names.get((q.customer_name or "").strip().lower())
            if lid:
                won.add(lid)
    return won


def lead_log(db, start: datetime, end: datetime) -> list[dict]:
    """Every lead handed out in the range, with its time to first call and a
    flag: on time (≤5 min), late, missed (nothing within an hour), or still
    waiting. Admin only (Cruz, 2026-10-19: "a flag that this person wasn't
    contacted")."""
    from database import Lead, Message, User
    from services.intake import fills_by_lead
    names = {u.username: (u.display_name or u.username) for u in db.query(User).all()}
    leads = (db.query(Lead).filter(Lead.oncall_at >= _iso(start), Lead.oncall_at < _iso(end))
             .order_by(Lead.oncall_at.desc()).all())
    fills = fills_by_lead(db, [l.id for l in leads]) if leads else {}
    now = now_utc()
    out = []
    for l in leads:
        a, c = _parse(l.oncall_at), _parse(l.first_call_at)
        mins = round((c - a).total_seconds() / 60, 1) if a and c else None
        # When they really filled the form (Alan, 2026-10-20): an overnight
        # lead is handed out at 8 AM, but the customer has been waiting since
        # the fill. Both numbers: minutes after the clock started, and the
        # whole wait from the fill.
        filled = max([f for f in fills.get(l.id, []) if a and f <= a + timedelta(minutes=1)],
                     default=None) or _parse(l.ghl_created_at or l.created_at or "")
        if filled and a and filled > a:
            filled = a
        waited_before = round((a - filled).total_seconds() / 60, 1) if a and filled and a - filled > timedelta(minutes=1) else 0.0
        upto = c or now
        total = round((upto - filled).total_seconds() / 60, 1) if filled else None
        so_far = round((now - a).total_seconds() / 60, 1) if a and not c else None
        # Proof the automatic text went out: our first text after the fill.
        text = None
        if filled:
            text = (db.query(Message.created_at).filter(
                Message.lead_id == l.id, Message.direction == "outbound", Message.message_type.ilike("%SMS%"),
                Message.created_at >= _iso(filled - timedelta(minutes=2)),
                Message.created_at <= _iso(filled + timedelta(hours=2))).order_by(Message.created_at).first())
        if mins is not None:
            flag = "on_time" if mins <= 5 else ("missed" if mins > 60 else "late")
        else:
            flag = "missed" if a and now - a > timedelta(hours=1) else ("late" if a and now - a > LATE_AFTER else "waiting")
        out.append({"lead_id": l.id, "name": l.contact_name or "", "phone": l.contact_phone or "",
                    "on_call": names.get(l.oncall_to, l.oncall_to or "Nobody on call"),
                    "came_in": l.oncall_at, "first_call": l.first_call_at or "", "minutes": mins,
                    "filled_at": _iso(filled) if filled else "", "waited_before_start": waited_before,
                    "minutes_total": total, "minutes_so_far": so_far,
                    "text_sent_at": text[0] if text else "",
                    "called_by": names.get(l.first_call_by, l.first_call_by or ""), "flag": flag})
    return out


def scorecard(db, start: datetime, end: datetime) -> list[dict]:
    """Per person: leads given, % called within 5 minutes, average minutes to
    the first call, missed (no call within an hour), close rate."""
    from database import Lead
    leads = db.query(Lead).filter(Lead.oncall_at >= _iso(start), Lead.oncall_at < _iso(end)).all()
    won = won_lead_ids(db, {l.id for l in leads})
    now = now_utc()
    by: dict[str, list] = {}
    for lead in leads:
        by.setdefault(lead.oncall_to or "(nobody on call)", []).append(lead)
    rows = []
    for who, ls in by.items():
        mins, fast, missed = [], 0, 0
        for l in ls:
            a, c = _parse(l.oncall_at), _parse(l.first_call_at)
            if a and c:
                m = max(0.0, (c - a).total_seconds() / 60)
                mins.append(m)
                fast += m <= 5
                missed += m > 60
            elif a and now - a > timedelta(hours=1):
                missed += 1
        n = len(ls)
        rows.append({
            "username": who, "leads": n, "called": len(mins),
            "within_5_pct": round(fast / n * 100) if n else 0,
            "avg_minutes": round(sum(mins) / len(mins), 1) if mins else None,
            "missed": missed, "won": sum(1 for l in ls if l.id in won),
            "close_pct": round(sum(1 for l in ls if l.id in won) / n * 100, 1) if n else 0,
        })
    rows.sort(key=lambda r: -r["leads"])
    return rows


# ── Breaks: "can someone cover me for 25 minutes?" (Alan, 2026-10-19) ──────

def fmt_min(m: int) -> str:
    h, mm = divmod(int(m) % (24 * 60), 60)
    return f"{(h + 11) % 12 + 1}:{mm:02d} {'AM' if h < 12 else 'PM'}"


def _local(when: datetime) -> tuple[str, int]:
    local = when.astimezone(HOUSTON)
    return local.strftime("%Y-%m-%d"), local.hour * 60 + local.minute


def request_break(db, username: str, minutes: int, when: datetime | None = None):
    """Ask the team to cover the next `minutes` of my shift. Until someone
    takes it, leads keep coming to me. The caller commits."""
    from database import OnCallBreak, OnCallShift, User
    when = when or now_utc()
    day, m = _local(when)
    mine = [s for s in db.query(OnCallShift).filter(OnCallShift.date == day, OnCallShift.username == username).all()
            if s.start_min <= m < s.end_min]
    if not mine:
        raise ValueError("You're not on call right now")
    for b in db.query(OnCallBreak).filter(OnCallBreak.date == day, OnCallBreak.username == username,
                                          OnCallBreak.status == "open").all():
        b.status = "cancelled"                      # one open ask at a time
    end = min(m + max(5, int(minutes)), max(s.end_min for s in mine))
    b = OnCallBreak(id=str(uuid.uuid4()), username=username, date=day, start_min=m, end_min=end,
                    status="open", created_at=_iso(when))
    db.add(b)
    me = db.query(User).filter(User.username == username).first()
    who = (me.display_name or username) if me else username
    text = (f"{who} needs a break: can you take new leads {fmt_min(m)}–{fmt_min(end)}?\n"
            f"Tap \"I'll take it\" on {get_settings().frontend_url}/on-call")
    for u in db.query(User).filter(User.role.in_(("admin", "va"))).all():
        if u.username != username and not u.disabled and (u.phone or u.ghl_contact_id):
            message_person(db, u, text)
    return b


def take_break(db, break_id: str, taker: str, when: datetime | None = None):
    """Someone takes the break: they're on for what's left of the window and
    the requester is back on after it. The caller commits."""
    from database import OnCallBreak, OnCallShift, User
    when = when or now_utc()
    b = db.query(OnCallBreak).filter(OnCallBreak.id == break_id).first()
    if not b or b.status != "open":
        raise ValueError("Someone already took it, or it was cancelled")
    if taker == b.username:
        raise ValueError("That's your own break")
    day, m = _local(when)
    start = max(b.start_min, m) if day == b.date else b.start_min
    if start >= b.end_min:
        b.status = "cancelled"
        raise ValueError("That break is already over")
    # Cut the window out of the requester's shifts.
    for s in db.query(OnCallShift).filter(OnCallShift.date == b.date, OnCallShift.username == b.username).all():
        if s.end_min <= start or s.start_min >= b.end_min:
            continue
        before, after = (s.start_min, start), (b.end_min, s.end_min)
        db.delete(s)
        for a, z in (before, after):
            if a < z:
                db.add(OnCallShift(id=str(uuid.uuid4()), username=b.username, date=b.date, start_min=a, end_min=z,
                                   created_by=taker, created_at=_iso(when)))
    db.add(OnCallShift(id=str(uuid.uuid4()), username=taker, date=b.date, start_min=start, end_min=b.end_min,
                       created_by=taker, created_at=_iso(when)))
    b.status, b.taken_by, b.taken_at = "taken", taker, _iso(when)
    t = db.query(User).filter(User.username == taker).first()
    me = db.query(User).filter(User.username == b.username).first()
    if me:
        message_person(db, me, f"{(t.display_name or taker) if t else taker} is covering new leads "
                               f"{fmt_min(start)}–{fmt_min(b.end_min)}. You're back on at {fmt_min(b.end_min)}.")
    return b
