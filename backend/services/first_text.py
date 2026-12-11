"""The first text to a new form lead, sent by the dashboard instead of GHL
(Alan, 2026-12-10: "maybe we don't even have go high level send that one ...
all we do maybe is we just have webhooks ... to let us know that a lead came
in, and then the dashboard actually does that").

GHL's only job is to tell us a form was filled: a GHL workflow with P01's
triggers posts the contact to /webhook/ghl/form-fill. The dashboard then

  1. makes the lead from the GHL contact (form answers, priced like any lead),
  2. puts its card on Sterling Sales / New Lead (one card per person: a
     second form keeps the card they have),
  3. sends the first text, word for word what GHL's P01 sends today, one
     minute after the fill inside P01's window (5:30 AM to 10 PM Houston;
     a fill outside it waits for 5:30 AM),
  4. texts Alan the new-lead details (P01's step 3) plus the usual alerts,
  5. texts Alan "<name> REPLIED TO INTRO" on their first reply (P01's
     after-reply step).

One first text per person per 24 hours (Patrick Cullen 12/10 filled two
forms 27 minutes apart and got two). A form filled again after that is a new
lead again and gets it again, as GHL's re-entry does today.

Everything is behind `dashboard_first_text_on` (off by default) and the
follow-up master switch: off = the webhook is ignored and nothing pending is
sent. Pending texts live in sales_outbox (kind "first_text").
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

HOUSTON = ZoneInfo("America/Chicago")
KIND = "first_text"
DELAY = timedelta(minutes=1)            # P01: Wait 1 minute
WINDOW_START = dtime(5, 30)             # P01's advance window, Sun-Sat
WINDOW_END = dtime(22, 0)
ONE_PER = timedelta(hours=24)

# The two texts P01 sends today (copied from the texts that went out,
# 2026-10-18 to 2026-12-10). {first} = the contact's first name as GHL has it.
TEXT_SIDES = ("Hi {first}! this is Amy with Sterling Fence Staining, Sister company of A&T's "
              "Pressure Washing. I just received your information! To build your personalized "
              "estimate would you just like the inside facing sides of the fence stained? Or do you "
              "want to also add the front sides and possibly another outside facing side?")
TEXT_QUESTIONS = ("Hi {first}! this is Amy with Sterling Fence Staining. I just received your "
                  "information! While we build your quote do you have any questions or anything "
                  "else you'd like us to know?")
# Sterling B's wording (its forms have had no leads in 60 days; its .jpeg is
# not sent).
TEXT_PLAIN = ("Hi {first}! this is Amy with Sterling Fence Staining. I just received your "
              "information! To build your personalized estimate would you just like the inside "
              "facing sides of the fence stained? Or do you want to also add the front sides and "
              "possibly another outside facing side?")
TEXTS = {"sides": TEXT_SIDES, "questions": TEXT_QUESTIONS, "plain": TEXT_PLAIN}

# P01 trigger "NEW QUESTIONS REPAIR SIDES" (its branch 2).
QUESTIONS_FORMS = {
    "1091141733739110",   # STERLING LEAD FORM V1 20% OFF | FREE SECOND COAT
    "3478980402281275",   # STERLING LEAD FORM V1 20% OFF | OCTOBER
}
# Forms only "New lead from fb (sterling B)" listens to.
PLAIN_FORMS = {
    "1585548483358125",   # ... AUGUST | 2026
    "4016553565306303",   # STERLING LEAD FORM V1 CFEMALE VOICE
    "1346338053753627",   # STERLING LEAD FORM V1 CALENDAR-copy
    "2625944267822236",   # STERLING LEAD FORM V1 CALENDAR
    "1534584504202168",   # STERLING LEAD FORM V1-copy-copy
    "870332292290141",    # STERLING LEAD FORM V1-copy
    "1596099835868226",   # ... SEPTEMBER| 2026 BUDGET-copy
}
# Every other P01 form and website leads get P01's branch-1 text.


def _now() -> datetime:
    return datetime.now(timezone.utc)


def is_on(db) -> bool:
    from services import sales_flags
    try:
        return (sales_flags.is_on(db, sales_flags.DASHBOARD_FIRST_TEXT)
                and sales_flags.is_on(db, sales_flags.FOLLOWUP_MASTER))
    except Exception:  # noqa: BLE001 - fail safe: off
        return False


# ── pure helpers ─────────────────────────────────────────────────────────

def form_of(contact: dict) -> tuple[str, str]:
    """(form id, form name) of the contact's latest form fill."""
    for k in ("lastAttributionSource", "attributionSource"):
        a = (contact or {}).get(k) or {}
        fid = str(a.get("formId") or "").strip()
        if fid:
            return fid, str(a.get("formName") or "").strip()
    return "", ""


def text_kind(contact: dict) -> str:
    fid, _ = form_of(contact)
    if fid in QUESTIONS_FORMS:
        return "questions"
    if fid in PLAIN_FORMS:
        return "plain"
    return "sides"


def first_text(kind: str, first_name: str) -> str:
    return TEXTS.get(kind, TEXT_SIDES).replace("{first}", (first_name or "").strip())


def send_at(filled: datetime) -> datetime:
    """One minute after the fill, moved into 5:30 AM - 10 PM Houston."""
    due = (filled + DELAY).astimezone(HOUSTON)
    if due.time() < WINDOW_START:
        due = due.replace(hour=5, minute=30, second=0, microsecond=0)
    elif due.time() >= WINDOW_END:
        due = (due + timedelta(days=1)).replace(hour=5, minute=30, second=0, microsecond=0)
    return due.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return None


# ── the form fill ────────────────────────────────────────────────────────

def form_fill_soon(contact_id: str, location_id: str = "") -> bool:
    """Webhook entry: handle the fill off the request thread."""
    contact_id = (contact_id or "").strip()
    if not contact_id:
        return False
    threading.Thread(target=_safe_handle, args=(contact_id, location_id), daemon=True,
                     name="first-text").start()
    return True


_handle_lock = threading.Lock()


def _safe_handle(contact_id: str, location_id: str) -> None:
    try:
        with _handle_lock:   # two pings for one fill must not make two leads
            handle_form_fill(contact_id, location_id)
    except Exception as e:  # noqa: BLE001
        logger.error("first_text: form fill for %s failed: %s", contact_id, e)


def handle_form_fill(contact_id: str, location_id: str = "", *, now: datetime | None = None) -> dict:
    from config import get_settings
    from database import Lead, get_db
    from services import ghl
    settings = get_settings()
    loc = settings.ghl_location_id
    if location_id and location_id != loc:
        return {"status": "ignored", "reason": "not the Sterling location"}
    now = now or _now()
    db = get_db()
    try:
        if not is_on(db):
            return {"status": "ignored", "reason": "switch off"}
        contact = ghl.get_contact(contact_id, loc)
        if not contact:
            return {"status": "error", "reason": "contact not found"}
        lead = db.query(Lead).filter(Lead.ghl_contact_id == contact_id).first()
        is_new = lead is None or (lead.pipeline_version or "") == "contact"
        if is_new:
            lead = _make_lead(db, contact, loc, shadow=lead)
        _record_fill(db, lead, contact, now)
        card = _ensure_card(db, lead)
        queued = _queue_text(db, lead, contact, now)
        db.commit()
        _after(lead.id, contact_id, loc, is_new)
        logger.info("first_text: %s lead %s (card %s, text %s)", "new" if is_new else "repeat",
                    lead.id, card or "-", queued or "skipped")
        return {"status": "ok", "lead_id": lead.id, "new": is_new, "card": card, "text": queued}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _make_lead(db, contact: dict, location_id: str, shadow=None):
    """The poller's new-lead build (services/poller.py), from the contact
    alone: GHL makes no card any more."""
    from config import get_settings
    from database import Estimate, Lead
    from services.estimator import calculate_estimate, determine_kanban_column
    from services.form_answers import resolve_custom_fields
    from services.new_pricing import uplift_for_new_lead
    from services.on_call import added_by_team
    from types import SimpleNamespace
    contact_id = contact.get("id") or ""
    name = (contact.get("contactName") or contact.get("name")
            or f"{contact.get('firstName') or ''} {contact.get('lastName') or ''}".strip())
    phone = contact.get("phone") or ""
    email = contact.get("email") or ""
    addr = contact.get("address1") or ""
    city, state, postal = contact.get("city") or "", contact.get("state") or "", contact.get("postalCode") or ""
    full_address = f"{addr}, {city}, {state} {postal}".strip(", ") if (city and state) else addr
    if not postal and full_address:
        from services.geocoder import extract_zip
        postal = extract_zip(full_address)
    form_data = resolve_custom_fields(contact.get("customFields") or [], location_id)
    added = contact.get("dateAdded") or ""
    ghl_created = str(added).replace("Z", "+00:00") if added else _iso(_now())
    lead_id = shadow.id if shadow is not None else str(uuid.uuid4())
    if shadow is not None:
        uplift_pct = float(shadow.price_uplift_pct or 0)
    else:
        uplift_pct = uplift_for_new_lead(db.connection(), SimpleNamespace(
            id=lead_id, phone_key="", contact_phone=phone, contact_email=email,
            ghl_contact_id=contact_id, ghl_created_at=ghl_created))
    low, high, breakdown, meta = calculate_estimate("fence_staining", form_data, postal,
                                                    1.0 + uplift_pct / 100.0)
    approval_status = meta.get("approval_status", "red")
    approval_reason = meta.get("approval_reason", "")
    now = _iso(_now())
    fields = dict(
        added_by=added_by_team(contact), ghl_contact_id=contact_id, ghl_location_id=location_id,
        location_label=get_settings().ghl_location_1_label, contact_name=name, contact_phone=phone,
        contact_email=email, address=full_address, zip_code=postal, service_type="fence_staining",
        status="estimated" if low > 0 else "new",
        kanban_column=determine_kanban_column({**form_data, "address": full_address},
                                              approval_status, postal, approval_reason),
        priority=meta.get("priority") or "MEDIUM",
        # A lead whose only card is on Sterling Sales (as a call-in after
        # Send, services/sales_outbox.py): v2, no A card.
        pipeline_version="v2", division="fence", form_data=json.dumps(form_data),
        ghl_opportunity_id="", ghl_pipeline_stage_id="", ghl_created_at=ghl_created,
        dashboard_synced_at=now, updated_at=now,
    )
    if shadow is not None:
        for k, v in fields.items():
            setattr(shadow, k, v)
        lead = shadow
    else:
        lead = Lead(id=lead_id, created_at=ghl_created, price_uplift_pct=uplift_pct, **fields)
        db.add(lead)
    db.add(Estimate(
        id=str(uuid.uuid4()), lead_id=lead_id, service_type="fence_staining", status="pending",
        inputs=json.dumps({**form_data, **{f"_{k}": v for k, v in meta.items()}}),
        breakdown=json.dumps(breakdown), estimate_low=low, estimate_high=high,
        tiers=json.dumps(meta.get("tiers", {})), approval_status=approval_status,
        approval_reason=approval_reason, created_at=now,
    ))
    db.flush()
    return lead


def _record_fill(db, lead, contact: dict, now: datetime) -> None:
    """Keep every fill on the lead (form_data.form_fills), so a repeat fill
    shows on the lead the way GHL's second card used to."""
    try:
        fd = json.loads(lead.form_data or "{}")
    except Exception:  # noqa: BLE001
        fd = {}
    fid, fname = form_of(contact)
    fills = list(fd.get("form_fills") or [])
    fills.append({"at": _iso(now), "form_id": fid, "form": fname})
    fd["form_fills"] = fills[-20:]
    lead.form_data = json.dumps(fd)


def _ensure_card(db, lead) -> str:
    """One Sterling Sales card per person. A card they already have stays
    where it is (a second form never pulls a priced lead back to New Lead)."""
    from services import ghl
    from services import pipeline_stages as ps
    from services.sales_stage import audit
    pid = ps.sales_pipeline_id(db)
    new_stage = ps.SALES_STAGE_NEW_LEAD
    opp = lead.sales_opp_id or ""
    if not opp:
        opp = ghl.find_opportunity_for_contact(lead.ghl_location_id or "", pid, lead.ghl_contact_id or "") or ""
    if not opp:
        opp = ghl.create_opportunity(location_id=lead.ghl_location_id, pipeline_id=pid,
                                     pipeline_stage_id=new_stage, contact_id=lead.ghl_contact_id,
                                     name=lead.contact_name or "Fence staining") or ""
        if not opp:
            logger.warning("first_text: Sterling Sales card not made for %s", lead.id)
            return ""
    lead.sales_opp_id = opp
    if not (lead.sales_stage or ""):
        lead.sales_stage = "new_lead"
        lead.sales_stage_at = _iso(_now())
        audit(db, lead.id, actor="first_text", event="stage", from_value="", to_value="new_lead",
              reason="form fill")
    return opp


def _texted_recently(db, lead, now: datetime) -> bool:
    from database import Message, SalesOutbox
    since = _iso(now - ONE_PER)
    if (db.query(SalesOutbox.id)
            .filter(SalesOutbox.kind == KIND, SalesOutbox.lead_id == lead.id,
                    SalesOutbox.created_at >= since, SalesOutbox.status != "cancelled")
            .first()) is not None:
        return True
    from services.intake import is_intro_text
    rows = (db.query(Message.body)
            .filter(Message.lead_id == lead.id, Message.direction == "outbound",
                    Message.created_at >= since)
            .all())
    return any(is_intro_text(b) for (b,) in rows)


def _queue_text(db, lead, contact: dict, now: datetime) -> str:
    from database import SalesOutbox
    if getattr(lead, "do_not_contact", False) or contact.get("dnd"):
        return ""
    if _texted_recently(db, lead, now):
        return ""
    kind = text_kind(contact)
    body = first_text(kind, contact.get("firstName") or "")
    due = send_at(now)
    stamp = _iso(now)
    db.add(SalesOutbox(
        id=str(uuid.uuid4()), idempotency_key=f"{KIND}:{lead.id}:{stamp}", kind=KIND, lead_id=lead.id,
        payload=json.dumps({"kind": kind, "body": body, "contact_id": lead.ghl_contact_id,
                            "location_id": lead.ghl_location_id, "form": form_of(contact)[1]}),
        status="pending", attempts=0, next_attempt_at=_iso(due), created_at=stamp, updated_at=stamp,
    ))
    db.flush()
    return kind


def _after(lead_id: str, contact_id: str, location_id: str, is_new: bool) -> None:
    """Alerts and the on-call clock, as the poller does for a new card."""
    from database import Lead, get_db
    db = get_db()
    try:
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None:
            return
        d = lead.to_dict()
    finally:
        db.close()
    steps = [
        ("dashboard note", lambda: __import__("services.notifications", fromlist=["x"])
         .pin_dashboard_link_note(lead_id, contact_id, location_id or None)),
        ("new-lead alert", lambda: __import__("services.notifications", fromlist=["x"])
         .notify_new_lead(d, board_label="Sales board (Sterling Sales)", full_alan=True)),
        ("needs-estimate tag", lambda: __import__("services.ghl", fromlist=["x"])
         .add_contact_tag(contact_id, "new lead - needs estimate", location_id=location_id or None)),
    ]
    if not d.get("added_by"):
        steps.append(("on-call clock", lambda: __import__("services.on_call", fromlist=["x"])
                      .start_clock(lead_id)))
    if is_new:
        steps.append(("name check", lambda: __import__("services.name_from_email", fromlist=["x"])
                      .check_lead_soon(lead_id)))
    for label, fn in steps:
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            logger.warning("first_text: %s failed for %s: %s", label, lead_id, e)


# ── the sender (every minute) ────────────────────────────────────────────

def send_due(db, *, now: datetime | None = None, limit: int = 20) -> int:
    """Send the first texts that are due. Switch off = nothing is sent (the
    rows wait). Returns how many went out."""
    from database import Lead, SalesOutbox
    from services import ghl
    if not is_on(db):
        return 0
    now = now or _now()
    rows = (db.query(SalesOutbox)
            .filter(SalesOutbox.kind == KIND, SalesOutbox.status == "pending",
                    SalesOutbox.next_attempt_at <= _iso(now))
            .order_by(SalesOutbox.next_attempt_at.asc()).limit(limit).all())
    sent = 0
    for row in rows:
        p = json.loads(row.payload or "{}")
        lead = db.query(Lead).filter(Lead.id == row.lead_id).first()
        if lead is None or getattr(lead, "do_not_contact", False):
            row.status, row.last_error = "cancelled", "lead gone or do not contact"
            continue
        # Hours passed (a restart, a long outage): send only inside the window.
        if send_at(now - DELAY) > now + timedelta(seconds=1):
            row.next_attempt_at = _iso(send_at(now - DELAY))
            continue
        ok = ghl.send_sms(p.get("contact_id") or lead.ghl_contact_id, p.get("body") or "",
                          location_id=p.get("location_id") or lead.ghl_location_id or None,
                          idempotency_key=row.idempotency_key)
        row.attempts = (row.attempts or 0) + 1
        row.updated_at = _iso(_now())
        if ok:
            row.status, row.sent_at, row.last_error = "sent", _iso(_now()), ""
            sent += 1
            try:
                from services.activity_log import log_event
                log_event(lead.id, "first_text_sent", "First text sent by the dashboard",
                          {"kind": p.get("kind"), "form": p.get("form")})
            except Exception:  # noqa: BLE001
                pass
        elif row.attempts >= 3:
            row.status, row.last_error = "failed", str(ghl.last_send_error() or "send failed")[:240]
        else:
            row.next_attempt_at = _iso(_now() + timedelta(minutes=2))
    db.commit()
    return sent


# ── their first reply ────────────────────────────────────────────────────

def on_reply(db, lead) -> bool:
    """First reply after a dashboard first text (within its 24 hours): text
    Alan, as P01's after-reply step did. Once per first text."""
    from database import SalesOutbox
    if lead is None:
        return False
    since = _iso(_now() - ONE_PER)
    row = (db.query(SalesOutbox)
           .filter(SalesOutbox.kind == KIND, SalesOutbox.lead_id == lead.id,
                   SalesOutbox.status == "sent", SalesOutbox.sent_at >= since)
           .order_by(SalesOutbox.sent_at.desc()).first())
    if row is None or (row.last_error or "") == "replied":
        return False
    row.last_error = "replied"   # marker: the reply alert went out
    db.flush()
    try:
        from config import get_settings
        from services.ghl import send_sms
        s = get_settings()
        if s.owner_ghl_contact_id:
            send_sms(s.owner_ghl_contact_id,
                     f"{lead.contact_name or 'A new lead'} REPLIED TO INTRO- check convo before you send estimate")
    except Exception as e:  # noqa: BLE001
        logger.warning("first_text: reply alert failed for %s: %s", lead.id, e)
    return True
