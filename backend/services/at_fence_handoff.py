"""A&T's leads who ask about a fence become Sterling leads (Alan, 2026-12-21:
"anytime anybody inquires anything about fence staining or mentions anything
about fence ... in the A&T's account, they automatically need to move over to
the Sterling ... Don't send them the first message, but just have them ready").

Every minute, for each A&T's GHL account the server has a key for:

  1. One search for the conversations that changed since last time.
  2. Each person who wrote to A&T's is read. Only THEIR words count (A&T's
     own texts don't), and only words about a fence: fence / fencing / cerca,
     or stain without a driveway, patio, concrete, oil or rust beside it
     (A&T's washes oil stains off driveways; that is not a fence).
  3. A person who did:
       * gets a Sterling GHL contact (found by phone if there is one already,
         else made), source "A&T's Pressure Washing", no tags;
       * goes on New lead with what they told A&T's filled in, the same way a
         person who texts Sterling does (services/inbound_lead.make): card on
         Sterling Sales / New Lead, the usual new-lead alert, the call clock.
  4. Each A&T's contact is moved once. Somebody already a Sterling lead is
     not moved again; Alan gets one text saying they asked A&T's.

  5. A minute later (5:30 AM to 10 PM Houston) Sterling texts them once: we
     got your message at A&T's, we're the sister company that does the
     fence staining, send us your address and sides (only what's missing).

That intro is the only thing it sends. It never adds a tag, never starts a
follow-up and never touches the A&T's contact. Off switches in system_config:
`at_fence_handoff_on` (the whole move), `at_fence_intro_text_on` (the text).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

SOURCE = "A&T's Pressure Washing"
DONE_KEY = "at_fence_handoffs"          # {A&T contact id: {status, lead_id, sterling_id, at}}
CURSOR_KEY = "at_fence_cursor_ms:"      # + location id
FIRST_LOOK_BACK = timedelta(hours=24)   # first run after a deploy looks back a day
KEEP = 3000

_FENCE = re.compile(r"\b(fence|fences|fencing|fenced|cerca|cercas|cerco)\b", re.I)
_STAIN = re.compile(r"\bstain(s|ed|ing)?\b", re.I)
_HARD = re.compile(r"\b(driveway|drive way|concrete|patio|sidewalk|garage|oil|rust|roof|siding|brick|pavers?|"
                   r"carpet|couch|clothes|shirt)\b", re.I)
_TEXT_KINDS = ("SMS", "FACEBOOK", "INSTAGRAM", "WHATSAPP", "LIVE_CHAT", "WEBCHAT", "EMAIL")


def about_fence(text: str) -> bool:
    """Their own words mention a fence (or staining that isn't a hard surface)."""
    t = text or ""
    if _FENCE.search(t):
        return True
    return bool(_STAIN.search(t)) and not _HARD.search(t)


SISTER_LINE = ("We're the sister company of A&T's Pressure Washing, and we handle all of their "
               "fence staining.")


INTRO_SWITCH = "at_fence_intro_text_on"   # sales_flags.AT_FENCE_INTRO_TEXT


def intro_text(first: str, have_address: bool, have_sides: bool) -> str:
    """Sterling's first text to somebody who asked A&T's (Alan, 2026-12-21:
    "we got your text over at our A&T's ... we are the sister company ...
    could you please provide us with your address and then which sides").
    Asks only for what we don't have yet."""
    hi = f"Hi {first.strip()}!" if (first or "").strip() else "Hi!"
    want = [w for w, have in (("your address", have_address), ("which sides of the fence you'd like stained", have_sides))
            if not have]
    ask = (f"Could you send us {' and '.join(want)}? Then we'll get your quote right over to you."
           if want else "We'll get your quote right over to you.")
    return (f"{hi} This is Amy with Sterling Fence Staining. We got your message over at A&T's Pressure Washing. "
            f"We're their sister company and handle all of their fence staining. {ask}")


def queue_intro(db, lead_id: str, first: str, facts: dict, now: datetime) -> bool:
    """Queue the intro on the dashboard's first-text outbox: one minute out,
    5:30 AM to 10 PM Houston, never twice in 24 hours, and only while the
    first-text and master send switches are on (services/first_text.py)."""
    import uuid
    from database import Lead, SalesOutbox
    from services import first_text, sales_flags
    if not sales_flags.is_on(db, INTRO_SWITCH):
        return False
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None or getattr(lead, "do_not_contact", False) or not lead.ghl_contact_id:
        return False
    if first_text._texted_recently(db, lead, now):
        return False
    body = intro_text(first, bool(facts.get("address") or (lead.address or "").strip()),
                      bool(facts.get("fence_sides") or facts.get("sides_wanted")))
    stamp = now.isoformat()
    db.add(SalesOutbox(
        id=str(uuid.uuid4()), idempotency_key=f"{first_text.KIND}:{lead.id}:{stamp}", kind=first_text.KIND,
        lead_id=lead.id,
        payload=json.dumps({"kind": "at_intro", "body": body, "contact_id": lead.ghl_contact_id,
                            "location_id": lead.ghl_location_id, "form": "A&T's Pressure Washing"}),
        status="pending", attempts=0, next_attempt_at=first_text.send_at(now).isoformat(),
        created_at=stamp, updated_at=stamp,
    ))
    db.commit()
    return True


def came_from_at(db, lead) -> bool:
    """The lead first asked A&T's (moved here by this file, or copied over by
    hand with source "A&T's Pressure Washing"). Never raises."""
    try:
        fd = json.loads(lead.form_data or "{}")
        came = fd.get("came_in") or {}
        if isinstance(came, dict) and came.get("how") == "at":
            return True
        from database import Contact
        if lead.ghl_contact_id:
            row = db.query(Contact.source).filter(Contact.ghl_contact_id == lead.ghl_contact_id).first()
            if row is not None and (row[0] or "").strip().lower() == SOURCE.lower():
                return True
    except Exception as e:  # noqa: BLE001
        logger.warning("at_fence_handoff: came_from_at failed: %s", e)
    return False


def estimate_text(db, lead, url: str, brand: str = "Sterling Fence Staining") -> str:
    """The text that carries the estimate link. A&T's customers are told who
    we are first (Alan, 2026-12-21: "make sure the customer knows what
    they're receiving"), so a Sterling name on a quote they asked A&T's for
    doesn't read like a stranger or a scam."""
    if brand == "Sterling Fence Staining" and came_from_at(db, lead):
        return f"Here it is!\n{brand} - Your Estimate\n\n{SISTER_LINE}\n\n{url}"
    return f"Here it is!\n{brand} - Your Estimate\n\n{url}"


def unconfirmed_estimate_text(db, lead, url: str, sender_sub: str, sender_name: str) -> str:
    """One text with the scope and link, shared by immediate and scheduled delivery."""
    from services.greeting import names, who
    from services.walkthrough import SPOKEN, spoken_name

    customer = who(lead)
    if not re.fullmatch(r"(?:(?:Mr|Mrs|Ms|Dr)\. )?[A-Za-z][A-Za-z'-]{1,39}", customer):
        customer = "there"
    rep = spoken_name(db, sender_sub) or names(sender_name)[0]
    rep = SPOKEN.get(rep.lower(), rep)
    intro = (f"it's {rep} with Sterling Fence Staining." if re.fullmatch(r"[A-Za-z][A-Za-z'-]{1,39}", rep)
             else "this is Sterling Fence Staining.")
    sister = f" {SISTER_LINE}" if came_from_at(db, lead) else ""
    return (f"Hi {customer}, {intro}{sister} "
            "Since we couldn't confirm which sides you wanted stained, we based your estimate on the "
            "inside of your fence only. If you'd like to change which sections we stain, just let me know. "
            f"We'll update the estimate, and the price may change. Thanks!\n\n{url}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def is_on(db) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, sales_flags.AT_FENCE_HANDOFF)


def _done(db) -> dict:
    from database import SystemConfig
    try:
        d = json.loads(SystemConfig.get(db, DONE_KEY, "{}") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _mark(db, at_cid: str, **info) -> None:
    from database import SystemConfig
    d = _done(db)
    d[at_cid] = {**info, "at": _now().isoformat()}
    if len(d) > KEEP:
        d = dict(sorted(d.items(), key=lambda kv: str(kv[1].get("at") or ""))[-KEEP:])
    SystemConfig.set(db, DONE_KEY, json.dumps(d))
    db.commit()


def _theirs(rows: list[dict]) -> tuple[list[dict], str]:
    """(their messages with words, the whole conversation as text)."""
    mine, convo = [], []
    for m in sorted(rows, key=lambda m: str(m.get("dateAdded") or "")):
        kind, body = str(m.get("messageType") or "").upper(), (m.get("body") or "").strip()
        if not body or not any(k in kind for k in _TEXT_KINDS) or "REACTION" in kind:
            continue
        inbound = str(m.get("direction") or "").lower() == "inbound"
        convo.append(f"{'Them' if inbound else 'A&T'}: {body[:400]}")
        if inbound:
            mine.append(m)
    return mine, "\n".join(convo)


def _alan(text: str) -> None:
    try:
        from services.after_pay_hooks import alert_alan
        alert_alan(text)
    except Exception as e:  # noqa: BLE001
        logger.warning("at_fence_handoff: alert to Alan failed: %s", e)


def handoff(db, at_cid: str, at_loc: str, *, now: datetime | None = None) -> dict:
    """One A&T's contact. Returns what happened; never sends the customer anything."""
    from config import get_settings
    from database import Lead
    from services import ghl, inbound_lead
    from services.name_match import phone_key
    now = now or _now()
    if not at_cid or at_cid in _done(db):
        return {"status": "ignored", "reason": "already handled"}
    rows = inbound_lead._messages(at_cid, at_loc)
    theirs, convo = _theirs(rows)
    said = "\n".join((m.get("body") or "").strip()[:1500] for m in theirs)
    if not theirs:
        return {"status": "ignored", "reason": "nothing from them"}
    if not about_fence(said):
        # Spam to A&T's is deleted like Sterling's. Read once per new message.
        last = str(theirs[-1].get("id") or theirs[-1].get("dateAdded") or "")
        if _spam_read.get(at_cid) != last:
            _spam_read[at_cid] = last
            from services import spam_filter
            contact = ghl.get_contact(at_cid, at_loc) or {}
            gone = spam_filter.check_new(db, at_cid, at_loc, said, name=inbound_lead._real_name(contact),
                                         phone=contact.get("phone") or "", contact=contact)
            if gone.get("deleted"):
                _mark(db, at_cid, status="spam deleted", why=gone.get("why") or "")
                return {"status": "spam deleted", "why": gone.get("why")}
        return {"status": "ignored", "reason": "not about a fence"}
    contact = ghl.get_contact(at_cid, at_loc)
    if not contact:
        return {"status": "error", "reason": "A&T's contact not found"}
    name = inbound_lead._real_name(contact) or "Someone"
    if inbound_lead._someone_we_know(db, contact, "") == "on the team":
        _mark(db, at_cid, status="on the team")
        return {"status": "ignored", "reason": "on the team"}
    if contact.get("dnd"):
        _mark(db, at_cid, status="opted out")
        return {"status": "ignored", "reason": "opted out"}
    phone, email = (contact.get("phone") or "").strip(), (contact.get("email") or "").strip()
    if not phone and not email:
        _mark(db, at_cid, status="no phone or email")
        _alan(f"{name} asked A&T's about their fence, but there's no phone or email to copy to Sterling. "
              f"Open them in A&T's GHL.")
        return {"status": "ignored", "reason": "no phone or email"}
    loc = get_settings().ghl_location_id
    pk = phone_key(phone) if phone else ""
    if pk:
        ours = (db.query(Lead).filter(Lead.phone_key == pk, Lead.ghl_location_id == loc,
                                      Lead.pipeline_version != "contact").first())
        if ours is not None:
            _mark(db, at_cid, status="already a Sterling lead", lead_id=ours.id)
            _alan(f"{ours.contact_name or name} asked A&T's about their fence. They're already a Sterling lead, "
                  f"so nothing was moved. They said: {said[:160]}")
            return {"status": "already ours", "lead_id": ours.id}
    try:
        facts = inbound_lead._read(said, name, before=convo)
    except Exception as e:  # noqa: BLE001 - a failed read still moves them, just less filled in
        logger.warning("at_fence_handoff: read failed for %s: %s", at_cid, e)
        facts = inbound_lead.clean({"who": "lead"}, said)
    if facts.get("who") == "not_lead":
        from services import spam_filter
        gone = spam_filter.check_new(db, at_cid, at_loc, said, name=name if name != "Someone" else "",
                                     phone=phone, contact=contact)
        if gone.get("deleted"):
            _mark(db, at_cid, status="spam deleted", why=gone.get("why") or "")
            return {"status": "spam deleted", "why": gone.get("why")}
        _mark(db, at_cid, status="not a lead", why=facts.get("why") or "")
        _alan(f"{name} mentioned a fence to A&T's but doesn't look like a customer ({facts.get('why') or 'not sure'}), "
              f"so nothing was copied to Sterling. They said: {said[:160]}")
        return {"status": "not a lead"}
    sid = ghl.upsert_contact(loc, name=name if name != "Someone" else "", phone=phone, email=email,
                             address=(contact.get("address1") or "").strip(),
                             zip_code=(contact.get("postalCode") or "").strip(), source=SOURCE)
    if not sid:
        return {"status": "error", "reason": "Sterling contact not made"}     # tried again next minute
    sterling = ghl.get_contact(sid, loc) or {"id": sid, "phone": phone, "email": email,
                                             "firstName": contact.get("firstName") or "",
                                             "lastName": contact.get("lastName") or "",
                                             "dateAdded": now.isoformat()}
    at = _parse(theirs[0].get("dateAdded")) or now
    out = inbound_lead.make(sterling, loc, facts, how="at", said=said, at=at)
    if out.get("status") == "ok":
        _mark(db, at_cid, status="moved", sterling_id=sid, lead_id=out.get("lead_id") or "")
        try:
            queue_intro(db, out.get("lead_id") or "", facts.get("first") or sterling.get("firstName")
                        or contact.get("firstName") or "", facts, now)
        except Exception as e:  # noqa: BLE001 - the move stands even if the text can't be queued
            db.rollback()
            logger.warning("at_fence_handoff: intro not queued for %s: %s", at_cid, e)
        from services.activity_log import log_event
        log_event(out.get("lead_id"), "at_fence_handoff",
                  f"Came from A&T's Pressure Washing. They told A&T's: {said[:300]}",
                  {"at_contact_id": at_cid, "at_location_id": at_loc})
    elif out.get("status") == "ignored":
        _mark(db, at_cid, status=out.get("reason") or "ignored", sterling_id=sid)
    return {**out, "sterling_id": sid}


_fails: dict[str, int] = {}
_spam_read: dict[str, str] = {}          # A&T's contact -> their last message already read for spam
MAX_FAILS = 3
PER_MINUTE = 40


def sweep(db, *, now: datetime | None = None) -> int:
    """Every minute: who wrote to A&T's since last time, oldest first. Returns
    how many moved. A contact that fails is tried again on the next minutes,
    then given up on (and Alan is told) so it can't hold up everyone else."""
    from database import SystemConfig
    from services import ghl
    from services.contact_mirror import at_accounts
    if not is_on(db):
        return 0
    now = now or _now()
    moved = 0
    for at_loc, _label in at_accounts():
        key = CURSOR_KEY + at_loc
        try:
            since = int(SystemConfig.get(db, key, "") or 0)
        except Exception:  # noqa: BLE001
            since = 0
        if not since:
            since = int((now - FIRST_LOOK_BACK).timestamp() * 1000)
        try:
            convs = ghl.recent_conversations(at_loc, since - 60_000)   # a minute of overlap
        except Exception as e:  # noqa: BLE001
            logger.warning("at_fence_handoff: search failed for %s: %s", at_loc, e)
            continue
        convs = sorted(convs, key=lambda c: int(c.get("lastMessageDate") or 0))[:PER_MINUTE]
        cursor = since
        for c in convs:
            stamp = int(c.get("lastMessageDate") or 0)
            cid = c.get("contactId") or ""
            if cid and cid not in _done(db):
                try:
                    out = handoff(db, cid, at_loc, now=now)
                except Exception as e:  # noqa: BLE001
                    db.rollback()
                    out = {"status": "error", "reason": str(e)[:120]}
                if out.get("status") == "error":
                    _fails[cid] = _fails.get(cid, 0) + 1
                    logger.warning("at_fence_handoff: %s -> %s (try %s)", cid, out, _fails[cid])
                    if _fails[cid] < MAX_FAILS:
                        break                       # cursor stays before them: tried again next minute
                    _fails.pop(cid, None)
                    _mark(db, cid, status="gave up", why=out.get("reason") or "")
                    _alan(f"Someone asked A&T's about their fence but copying them to Sterling failed 3 times "
                          f"({out.get('reason') or 'unknown'}). Check A&T's conversations.")
                elif out.get("status") == "ok":
                    moved += 1
            cursor = max(cursor, stamp)
        SystemConfig.set(db, key, str(cursor))
        db.commit()
    return moved
