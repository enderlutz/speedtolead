"""The first text to a new form lead, sent by the dashboard instead of GHL
(Alan, 2026-12-10: "maybe we don't even have go high level send that one ...
all we do maybe is we just have webhooks ... to let us know that a lead came
in, and then the dashboard actually does that").

Nothing anyone sees changes (Alan, 2026-12-10: "we don't experience any
difference ... the forms are connected to the same first message"). GHL's
new workflow is P01 with the same triggers and the same branches; it keeps
P01's tag, Alan's detailed new-lead text, Olga's alerts and the reply
alerts. Only two steps move here: it no longer makes a Board A card, and in
place of "wait 1 minute + SMS 1" it posts the contact to
/webhook/ghl/form-fill with text=sides (branch 1 and website leads) or
text=questions (branch 2), so GHL's own branch still picks the text. The
dashboard then

  1. makes the lead from the GHL contact (form answers, priced like any lead),
  2. puts its card on Sterling Sales / New Lead (one card per person: a
     second form keeps the card they have),
  3. sends that text, word for word what P01 sends today, one minute after
     the fill inside P01's window (5:30 AM to 10 PM Houston; a fill outside
     it waits for 5:30 AM),
  4. sends the usual dashboard new-lead alerts, as the poller does today.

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

def form_fill_soon(contact_id: str, location_id: str = "", kind: str = "") -> bool:
    """Webhook entry: handle the fill off the request thread."""
    contact_id = (contact_id or "").strip()
    if not contact_id:
        return False
    threading.Thread(target=_safe_handle, args=(contact_id, location_id, kind), daemon=True,
                     name="first-text").start()
    return True


_handle_lock = threading.Lock()


def _safe_handle(contact_id: str, location_id: str, kind: str = "") -> None:
    try:
        with _handle_lock:   # two pings for one fill must not make two leads
            handle_form_fill(contact_id, location_id, kind=kind)
    except Exception as e:  # noqa: BLE001
        logger.error("first_text: form fill for %s failed: %s", contact_id, e)


def handle_form_fill(contact_id: str, location_id: str = "", *, kind: str = "",
                     now: datetime | None = None, send_text: bool = True) -> dict:
    """`kind` is the text GHL's branch picked ("sides" or "questions"); when
    GHL sends none, the contact's latest form decides, as P01's triggers do."""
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
        came_back = "" if is_new else _came_back(db, lead, contact)
        _record_fill(db, lead, contact, now)
        card = _ensure_card(db, lead)
        if not is_new and card and not came_back.startswith("HOLD"):
            _back_to_new_lead(db, lead, card)
        queued = _queue_text(db, lead, contact, now, kind) if send_text else ""
        db.commit()
        _after(lead.id, contact_id, loc, is_new, came_back=came_back)
        logger.info("first_text: %s lead %s (card %s, text %s)", "new" if is_new else "repeat",
                    lead.id, card or "-", queued or "skipped")
        return {"status": "ok", "lead_id": lead.id, "new": is_new, "card": card, "text": queued}
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _make_lead(db, contact: dict, location_id: str, shadow=None, answers: dict | None = None):
    """The poller's new-lead build (services/poller.py), from the contact
    alone: GHL makes no card any more. `answers` = what they told us in a text
    or a call (services/inbound_lead.py); a form answer wins over it."""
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
    for k, v in (answers or {}).items():
        if not form_data.get(k):
            form_data[k] = v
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


def price_again(lead, est, form_data: dict) -> None:
    """Re-price an estimate nobody has touched yet, after more answers came in."""
    from services.estimator import calculate_estimate, determine_kanban_column
    from services.new_pricing import multiplier
    low, high, breakdown, meta = calculate_estimate(lead.service_type, form_data, lead.zip_code or "", multiplier(lead))
    est.inputs = json.dumps({**form_data, **{f"_{k}": v for k, v in meta.items()}})
    est.breakdown, est.tiers = json.dumps(breakdown), json.dumps(meta.get("tiers", {}))
    est.estimate_low, est.estimate_high = low, high
    est.approval_status = meta.get("approval_status", "red")
    est.approval_reason = meta.get("approval_reason", "")
    lead.kanban_column = determine_kanban_column({**form_data, "address": lead.address}, est.approval_status,
                                                 lead.zip_code or "", est.approval_reason)
    lead.status = "estimated" if low > 0 else lead.status
    lead.priority = meta.get("priority") or lead.priority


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


def _ensure_card(db, lead, why: str = "form fill") -> str:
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
              reason=why)
    return opp


# ── a repeat fill (Alan, 2026-12-12) ─────────────────────────────────────
# Someone already in the system fills a form again: they are a new lead
# again. Their Sales card goes back to New Lead (from any column), any A/B
# follow-ups still running stop (the new estimate starts B again at
# follow-up 1), and the new-lead alert says they came back and where they
# were. Even a second fill within 24 hours alerts and moves the card; only
# the first text keeps its one-per-24-hours rule. Two holds, where nothing
# moves and the alert says why: a paying customer (a won sale) and anyone
# who opted out.

_STAGE_WORDS = {"new_lead": "New lead", "info_needed": "Information needed",
                "estimate_sent": "Estimate sent", "won": "Won", "closed": "Closed lost",
                "campaign_completed": "Campaign completed"}


def _came_back(db, lead, contact: dict) -> str:
    """Words for the alert. Starts with "HOLD" when the card must not move."""
    if getattr(lead, "do_not_contact", False) or contact.get("dnd"):
        return "HOLD: opted out, not moved and not texted"
    try:
        from services import sale_lifecycle as sl
        if sl.has_open_sale(db, lead):
            return "HOLD: already a paying customer, not moved. New project?"
    except Exception as e:  # noqa: BLE001
        logger.warning("first_text: sale check for %s failed: %s", lead.id, e)
    stage = _STAGE_WORDS.get(lead.sales_stage or "", "")
    sent = ""
    try:
        from database import Estimate
        rows = (db.query(Estimate.sent_at).filter(Estimate.lead_id == lead.id)
                .filter(Estimate.sent_at.isnot(None)).filter(Estimate.sent_at != "").all())
        if rows:
            last = max(_parse(r[0]) or datetime.min.replace(tzinfo=timezone.utc) for r in rows)
            if last.year > 1:
                sent = "estimate sent " + last.astimezone(HOUSTON).strftime("%-m/%-d")
    except Exception:  # noqa: BLE001
        pass
    was = ", ".join(x for x in (stage, sent) if x)
    return f"was: {was}" if was else "was already in the system"


def _back_to_new_lead(db, lead, opp: str) -> None:
    """Card to New Lead on the Sales board, open follow-ups stopped."""
    from services import ghl
    from services import pipeline_stages as ps
    from services import sales_stage as ss
    try:
        from services import followup_engine
        followup_engine.stop_runs(db, lead, "came_back")
    except Exception as e:  # noqa: BLE001
        logger.warning("first_text: stopping follow-ups for %s failed: %s", lead.id, e)
    if (lead.sales_stage or "") != "new_lead":
        ss.transition(db, lead, "new_lead", actor="first_text", reason="came back: new form fill",
                      override=True, commit=False)
    try:
        ghl.update_opportunity_stage(opp, ps.SALES_STAGE_NEW_LEAD, lead.ghl_location_id or None)
    except Exception as e:  # noqa: BLE001
        logger.warning("first_text: moving card %s to New Lead failed: %s", opp, e)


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


def _queue_text(db, lead, contact: dict, now: datetime, kind: str = "") -> str:
    from database import SalesOutbox
    if getattr(lead, "do_not_contact", False) or contact.get("dnd"):
        return ""
    if _texted_recently(db, lead, now):
        return ""
    kind = kind if kind in TEXTS else text_kind(contact)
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


def _after(lead_id: str, contact_id: str, location_id: str, is_new: bool,
           came_back: str = "", how: str = "", talked: bool = False) -> None:
    """Alerts and the on-call clock, as the poller does for a new card. The
    "new lead - needs estimate" tag and Alan's detailed text stay in GHL."""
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
         .notify_new_lead(d, board_label="Sales board (Sterling Sales)", came_back=came_back, how=how)),
    ]
    if not d.get("added_by") and not talked:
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


# ── the safety net (Alan, 2026-12-12: "we aren't missing any leads") ────
# Once GHL stops making cards, the poller can't see a new form lead: the
# only way in is the form-fill ping. If that ping is set up wrong (or GHL
# drops it), the lead would get no card and no first text. So every minute
# the dashboard reads the newest GHL contacts; a form lead added 3+ minutes
# ago that the ping never brought in gets its card and its first text from
# here, and Alan gets a text saying the ping is broken.

GRACE = timedelta(minutes=3)
LOOK_BACK = timedelta(minutes=60)
RECENT = 100                       # one GHL call: the newest 100 contacts

WEBSITE_TAG = "website-lead"

_warned: dict[str, datetime] = {}   # contact id -> when Alan was told (one text per miss)


def is_intake_lead(contact: dict) -> bool:
    """Any form, every form (Alan, 2026-12-12: "every single form"), plus
    website leads. Only brand-new contacts are looked at, so a past customer
    filling the review form is not a new lead."""
    fid, _ = form_of(contact)
    if fid:
        return True
    return WEBSITE_TAG in [str(t).strip().lower() for t in (contact.get("tags") or [])]


def _came_in(db, contact_id: str) -> bool:
    """True once the form-fill path (ping or this net) recorded the fill."""
    from database import Lead
    lead = db.query(Lead).filter(Lead.ghl_contact_id == contact_id).first()
    if lead is None:
        return False
    try:
        return bool(json.loads(lead.form_data or "{}").get("form_fills"))
    except Exception:  # noqa: BLE001
        return False


def _ghl_already_texted(contact_id: str, location_id: str) -> bool:
    """GHL sent its own intro (the old P01 still running): don't send a second."""
    from services import ghl
    from services.intake import is_intro_text
    for conv in ghl.get_conversations(contact_id, location_id) or []:
        for m in ghl.get_conversation_messages(conv.get("id") or "", location_id) or []:
            if str(m.get("direction") or "").lower() == "outbound" and is_intro_text(m.get("body")):
                return True
    return False


def _tell_alan(text: str) -> None:
    try:
        from services.after_pay_hooks import alert_alan
        alert_alan(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("first_text: alert to Alan failed: %s", e)


def _switched_on_at(db) -> datetime | None:
    """When dashboard_first_text_on was last set: leads from before it came
    in through GHL's old P01 and are not misses."""
    from database import SystemConfig
    from services import sales_flags
    row = db.query(SystemConfig).filter(SystemConfig.key == sales_flags.DASHBOARD_FIRST_TEXT).first()
    return _parse(row.updated_at) if row is not None and row.updated_at else None


def sweep_missed(db, *, now: datetime | None = None) -> int:
    """Catch form leads the ping never brought in. Returns how many."""
    from config import get_settings
    from services import ghl
    if not is_on(db):
        return 0
    now = now or _now()
    since = _switched_on_at(db)
    loc = get_settings().ghl_location_id
    contacts = ghl.get_contacts(loc, max_contacts=RECENT)
    for k in [k for k, t in _warned.items() if now - t > LOOK_BACK * 2]:
        _warned.pop(k, None)
    caught = 0
    for c in contacts:
        cid = str(c.get("id") or "")
        added = _parse(c.get("dateAdded") or "")
        if not cid or added is None or not (now - LOOK_BACK <= added <= now - GRACE):
            continue
        if since is None or added < since:
            continue
        if cid in _warned or not is_intake_lead(c) or _came_in(db, cid):
            continue
        name = (c.get("contactName") or f"{c.get('firstName') or ''} {c.get('lastName') or ''}").strip() or "A new lead"
        ghl_texted = _ghl_already_texted(cid, loc)
        try:
            out = handle_form_fill(cid, loc, now=now, send_text=not ghl_texted)
        except Exception as e:  # noqa: BLE001
            out = {"status": "error", "reason": str(e)[:120]}
        _warned[cid] = now
        if out.get("status") == "ok":
            caught += 1
            did = ("put them on New lead. GHL had already sent the first text."
                   if ghl_texted else "put them on New lead and sent the first text itself.")
            _tell_alan(f"\u26a0\ufe0f {name} filled a form but GHL's ping never reached the dashboard. "
                       f"The dashboard caught it 3 minutes later and {did} Check the GHL workflow.")
        else:
            _tell_alan(f"\u26a0\ufe0f {name} filled a form but GHL's ping never reached the dashboard, "
                       f"and the dashboard couldn't add them ({out.get('reason') or 'unknown'}). "
                       f"Text them and add them by hand.")
        logger.warning("first_text: missed ping for %s -> %s", cid, out)
    return caught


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
