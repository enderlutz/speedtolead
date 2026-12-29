"""Sales action queue (Phase 2D, 2026-12-02): ONE ranked list of what a
person should do now. Read-only: it reads messages, calls, pay links,
payments and sales tasks and writes nothing.

Row types (PRIORITY_ORDER is the ranking; change it here):
  payment_assistance   opened the pay page / started checkout and didn't pay,
                       a payment failed, or they asked how to pay
  buying_signal        an inbound text with a date, a package, "go ahead",
                       "call me" (no money on record yet)
  promised_callback    a promised call-back that is due
  unanswered_question  their message is the last one and nobody replied
                       within UNANSWERED_AFTER_HOURS
  estimate_correction  they said the sides / house / footage is wrong, an
                       open correction request, or an estimate_correction task
  agreed_reconnect     the agreed call at the end of a no-contact period, due

Every row carries the lead's contact status (services/contact_restrictions
.channel_status: STOP, GHL DND, texts only, no calls, no contact until...).
A lead nobody may contact is still listed, greyed (blocked=True) with the
reason and NO suggested action; a "texts only" lead is never told to call.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

PRIORITY_ORDER = ("payment_assistance", "buying_signal", "promised_callback", "unanswered_question",
                  "estimate_correction", "agreed_reconnect")
TYPE_LABEL = {
    "payment_assistance": "Help them pay",
    "buying_signal": "Buying signal",
    "promised_callback": "Promised call-back due",
    "unanswered_question": "Waiting on our reply",
    "estimate_correction": "Estimate looks wrong",
    "agreed_reconnect": "Agreed reconnect due",
}
UNANSWERED_AFTER_HOURS = 2
LOOKBACK_DAYS = 14
CHECKOUT_STUCK_MINUTES = 30
PAY_VIEW_STUCK_HOURS = 4

_MONTHS = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}"
BUYING_PATTERNS = {
    "a date": re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|next week|"
                         r"this weekend|this week|availability|available|" + _MONTHS + r"|\d{1,2}/\d{1,2})\b", re.I),
    "a package": re.compile(r"\b(essential|signature|legacy)\b|\bgo with (the|that)\b|\bi('| wi)?ll take\b", re.I),
    "go ahead": re.compile(r"\b(go ahead|let'?s do it|let'?s go|book (it|us|me)|schedule (it|us|me)|"
                           r"ready to (book|start|go)|sign (me|us) up|move forward|proceed|we('| a)?re in)\b", re.I),
    "call me": re.compile(r"\b(call me|give me a call|can you call|please call|call when)\b", re.I),
}
PAY_PATTERN = re.compile(r"\b(how (do|can|should) (i|we) pay|pay (by|with|online)|payment link|pay the deposit|"
                         r"zelle|venmo|cash ?app|credit card|debit card|financ\w*|klarna|affirm|"
                         r"link (isn'?t|is not|won'?t|doesn'?t) (work|load|open)\w*)\b", re.I)
CORRECTION_PATTERN = re.compile(
    r"\b(wrong (house|address|side|sides|fence|measurement|measurements|footage|size)|"
    r"not (my|our) (house|fence|address)|"
    r"(square f(ee|oo)t(age)?|sq\.? ?ft|footage|measurements?) (is|are|seems?|looks?) (off|wrong|too (high|big|much))|"
    r"(we|i) don'?t have (a|that|the) (side|fence)|that'?s not (our|my) (fence|house))\b", re.I)


def _parse(s: str):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _age_text(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h"
    return f"{hours // 24} days"


def _snippet(body: str) -> str:
    b = " ".join((body or "").split())
    return (b[:90] + "...") if len(b) > 90 else b


def _kind_word(message_type: str) -> str:
    t = (message_type or "").upper()
    if "CALL" in t:
        return "called"
    if "EMAIL" in t:
        return "emailed"
    return "texted"


def _suggest(cs: dict, preferred: str) -> str:
    """The channel a person should use: the preferred one when allowed,
    else the first allowed of call, text, email. '' = none allowed."""
    order = [preferred] + [c for c in ("call", "sms", "email") if c != preferred]
    for ch in order:
        if cs.get(ch, {}).get("allowed"):
            return "text" if ch == "sms" else ch
    return ""


def build_queue(db, *, now: datetime | None = None, include_blocked: bool = True, limit: int = 300) -> list[dict]:
    from database import (Lead, Message, CallRecording, PayLink, SalePayment, TaskFollowUp,
                          EstimateCorrectionRequest)
    from services import sale_lifecycle as sl
    from services.contact_restrictions import channel_status

    now = now or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    since_iso = (now - timedelta(days=LOOKBACK_DAYS)).isoformat()
    rows: dict[tuple[str, str], dict] = {}

    def add(lead_id: str, typ: str, reason: str, at: str, *, assignee: str = "", preferred: str = "call",
            ref: str = "", newest: bool = False) -> None:
        if not lead_id:
            return
        key = (typ, lead_id)
        prev = rows.get(key)
        # One row per (type, lead): the oldest unmet item (it has waited
        # longest), or for things the customer SAID, their latest words.
        if prev is not None:
            if not newest and (prev["at"] or "") <= (at or ""):
                return
            if newest and (prev["at"] or "") >= (at or ""):
                return
        rows[key] = {"lead_id": lead_id, "type": typ, "type_label": TYPE_LABEL[typ], "reason": reason,
                     "at": at or "", "assignee": assignee or "", "preferred": preferred, "ref": ref}

    # ── messages: unanswered, buying signals, pay questions, corrections ──
    msgs = (db.query(Message.lead_id, Message.direction, Message.body, Message.message_type, Message.created_at)
            .filter(Message.lead_id.isnot(None), Message.lead_id != "", Message.created_at >= since_iso)
            .order_by(Message.created_at.asc()).all())
    last_in: dict[str, tuple] = {}
    last_out: dict[str, str] = {}
    inbound: dict[str, list] = {}
    for lead_id, direction, body, mtype, at in msgs:
        if (direction or "") == "outbound":
            last_out[lead_id] = max(last_out.get(lead_id, ""), at or "")
        else:
            last_in[lead_id] = (at or "", body or "", mtype or "")
            inbound.setdefault(lead_id, []).append((at or "", body or "", mtype or ""))
    for lead_id, at in (db.query(CallRecording.lead_id, CallRecording.created_at)
                        .filter(CallRecording.lead_id.isnot(None), CallRecording.created_at >= since_iso,
                                CallRecording.call_direction == "outbound").all()):
        last_out[lead_id] = max(last_out.get(lead_id, ""), at or "")

    first_unanswered: dict[str, tuple] = {}
    for lead_id, items in inbound.items():
        lo = last_out.get(lead_id, "")
        waiting = [m for m in items if m[0] > lo]
        if waiting:
            first_unanswered[lead_id] = waiting[0]
    for lead_id, (at, body, mtype) in first_unanswered.items():
        d = _parse(at)
        if d is None or (now - d) < timedelta(hours=UNANSWERED_AFTER_HOURS):
            continue
        question = "?" in (body or "")
        what = f"They {_kind_word(mtype)}" + (" a question" if question else "")
        snip = _snippet(body)
        add(lead_id, "unanswered_question", f"{what} and nobody replied yet" + (f": \"{snip}\"" if snip else "."),
            at, preferred="sms" if "CALL" not in (mtype or "").upper() else "call")

    paid_cache: dict[str, bool] = {}

    def has_money(lead) -> bool:
        if lead.id not in paid_cache:
            try:
                paid_cache[lead.id] = sl.has_recorded_money(db, lead) or sl.has_open_sale(db, lead)
            except Exception:  # noqa: BLE001
                paid_cache[lead.id] = False
        return paid_cache[lead.id]

    lead_ids = set(inbound)
    leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(lead_ids)).all()} if lead_ids else {}
    for lead_id, items in inbound.items():
        lead = leads.get(lead_id)
        if lead is None:
            continue
        for at, body, mtype in items:
            if not body:
                continue
            snip = _snippet(body)
            if CORRECTION_PATTERN.search(body):
                add(lead_id, "estimate_correction", f"They say the estimate is wrong: \"{snip}\"", at, newest=True)
            if has_money(lead):
                continue
            if PAY_PATTERN.search(body):
                add(lead_id, "payment_assistance", f"They asked about paying: \"{snip}\"", at, newest=True)
                continue
            hits = [name for name, rx in BUYING_PATTERNS.items() if rx.search(body)]
            if hits:
                add(lead_id, "buying_signal", f"They mentioned {', '.join(hits)}: \"{snip}\"", at, newest=True)

    # ── pay links: opened / started checkout, not paid ───────────────────
    for link in (db.query(PayLink).filter(PayLink.status == "open",
                                          (PayLink.checkout_started_at.isnot(None)) | (PayLink.first_viewed_at.isnot(None)))
                 .all()):
        from services.after_pay_hooks import bank_pending
        if bank_pending(link):
            continue  # paid by bank, still clearing: nothing to chase
        started = _parse(link.checkout_started_at or "")
        viewed = _parse(link.last_viewed_at or link.first_viewed_at or "")
        amount = f"${(link.amount_cents or 0) / 100:,.0f}"
        if started and (now - started) >= timedelta(minutes=CHECKOUT_STUCK_MINUTES):
            add(link.lead_id, "payment_assistance",
                f"Started paying the {amount} {link.kind} but didn't finish.", link.checkout_started_at or "",
                ref=link.token)
        elif viewed and (now - viewed) >= timedelta(hours=PAY_VIEW_STUCK_HOURS) and \
                (now - viewed) <= timedelta(days=LOOKBACK_DAYS):
            add(link.lead_id, "payment_assistance",
                f"Opened the {amount} {link.kind} pay page and didn't pay.",
                link.first_viewed_at or link.last_viewed_at or "", ref=link.token)
    for p in db.query(SalePayment).filter(SalePayment.status == "failed").all():
        add(p.lead_id, "payment_assistance",
            f"A ${(p.amount_cents or 0) / 100:,.0f} payment failed ({p.source} {p.method or ''}).".replace(" )", ")"),
            p.updated_at or p.created_at or "", ref=p.payment_key)

    # ── sales tasks ───────────────────────────────────────────────────────
    for t in (db.query(TaskFollowUp)
              .filter(TaskFollowUp.status == "pending",
                      TaskFollowUp.kind.in_(("promised_callback", "agreed_reconnect", "estimate_correction")))
              .all()):
        if t.kind in ("promised_callback", "agreed_reconnect") and (t.due_at or "") > now_iso:
            continue
        note = _snippet(t.note or "")
        if t.kind == "promised_callback":
            reason = "We promised to call back" + (f": {note}" if note else ".")
        elif t.kind == "agreed_reconnect":
            reason = "Their no-contact period is over; the agreed call is first."
        else:
            reason = "Staff marked the estimate wrong" + (f": {note}" if note else ".")
        add(t.lead_id, t.kind, reason, t.due_at or t.created_at or "", assignee=t.assigned_to or "",
            ref=t.id, preferred="call")
    for cr in (db.query(EstimateCorrectionRequest)
               .filter(EstimateCorrectionRequest.resolved_at.is_(None)).all()):
        add(cr.lead_id, "estimate_correction", f"They asked to fix the estimate: \"{_snippet(cr.text)}\"",
            cr.requested_at or "", ref=cr.id)

    # ── finish: names, owners, contact status, ranking ───────────────────
    all_ids = {r["lead_id"] for r in rows.values()}
    leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(all_ids)).all()} if all_ids else {}
    out = []
    for r in rows.values():
        lead = leads.get(r["lead_id"])
        if lead is None:
            continue
        cs = channel_status(db, lead, now)
        suggestion = _suggest(cs, r.pop("preferred"))
        blocked = bool(getattr(lead, "do_not_contact", False)) or not suggestion
        d = _parse(r["at"])
        minutes = max(0, int((now - d).total_seconds() // 60)) if d else 0
        r.update({
            "contact_name": lead.contact_name or "",
            "owner": lead.deal_owner or lead.claimed_by or "",
            "sales_stage": lead.sales_stage or "",
            "age_minutes": minutes,
            "age_text": _age_text(minutes) if d else "",
            "suggested_action": "" if blocked else suggestion,
            "blocked": blocked,
            "blocked_reason": (cs.get("summary") or "No way to reach them") if blocked else "",
            "contact_status": cs.get("summary") or "",
            "channels": {ch: {"allowed": cs[ch]["allowed"], "why": cs[ch]["words"]} for ch in ("sms", "email", "call")},
            "priority": PRIORITY_ORDER.index(r["type"]) + 1,
        })
        if blocked and not include_blocked:
            continue
        out.append(r)
    out.sort(key=lambda r: (r["blocked"], r["priority"], -r["age_minutes"]))
    return out[:max(0, int(limit or 0))]
