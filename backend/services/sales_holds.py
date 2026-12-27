"""The customer wrote back: automatic messages wait for a person (2026-12-26).

The audit found 68 automatic messages sent to 18 customers after they had said
no, "not now", or asked something nobody had answered. With `reply_hold_on`, a
reply (text or email) opens one hold per customer. While it is open,
services/eligibility answers "reply_hold" and Sequence A/B sends nothing.

A person ends it with one of:
  resume          carry on. Touches more than a day late are skipped, not sent.
  defer           nothing until the date they named, then a call-back or text
  waiting_on_us   stays held, with an owner: we owe them something
  declined        a definite no: Closed lost with a reason
  opt_out         stop everything, everywhere

This reverses the 2026-12-01 rule "a reply never pauses a sequence", which is
why it has its own switch.

An emailed "unsubscribe" is the same as a STOP text (`email_opt_out_on`), for
every customer: GoHighLevel handles STOP texts itself, but not emails.
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

logger = logging.getLogger(__name__)

RESOLUTIONS = ("resume", "defer", "waiting_on_us", "declined", "opt_out")
EMAIL_FRESH = timedelta(days=7)        # a first read of old history changes nothing

# Our own emails end "reply UNSUBSCRIBE and we will stop." If a mail app's
# quoting slips past reply_text(), that line must not read as the customer's.
_OUR_FOOTER = re.compile(r"if you'd rather not get these emails.{0,80}?we will stop\.?", re.I | re.S)
_EMAIL_STOP = re.compile(
    r"\b(unsubscribe|opt me out|opt out of (these |your |the |all )*(e-?mails?|texts?|messages?|list)|"
    r"stop (e-?mailing|contacting|messaging)|(remove|take) (me|my (e-?mail|name|address)) (from|off)|"
    # "don't contact me until January" is a date, not an opt-out
    r"(do not|don't|dont) (e-?mail|contact) me\b(?!.{0,25}\b(until|till|before|yet)))\b", re.I)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _on(db, key: str) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, key)


def hold_on(db) -> bool:
    from services import sales_flags
    return _on(db, sales_flags.REPLY_HOLD)


def reads_email(db) -> bool:
    from services import sales_flags
    return hold_on(db) or _on(db, sales_flags.EMAIL_OPT_OUT)


def current(db, lead_id: str):
    from database import SalesReplyHold
    return (db.query(SalesReplyHold)
            .filter(SalesReplyHold.lead_id == lead_id, SalesReplyHold.status != "resolved").first())


def is_held(db, lead_id: str) -> bool:
    return hold_on(db) and current(db, lead_id) is not None


def open_hold(db, lead, *, channel: str, message_ref: str = "", at: str = ""):
    """One open hold per customer; another reply refreshes it. None when the
    switch is off or there is nothing left to sell them. Commits."""
    from database import SalesReplyHold
    if lead is None or not hold_on(db) or getattr(lead, "do_not_contact", False) \
            or (lead.sales_stage or "") in ("won", "closed"):
        return None
    at = at or _now()
    row = current(db, lead.id)
    if row is None:
        row = SalesReplyHold(id=str(uuid.uuid4()), lead_id=lead.id, status="open", channel=channel,
                             message_ref=message_ref or "", opened_at=at, last_message_at=at)
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
            db.commit()
            return row
        except IntegrityError:                    # the same reply on two paths at once
            row = current(db, lead.id)
            if row is None:
                return None
    if at > (row.last_message_at or ""):
        row.last_message_at = at
        row.message_ref, row.channel = message_ref or row.message_ref, channel
        row.status = "open"                       # they wrote again: somebody reads it again
    db.commit()
    return row


def is_email_opt_out(text: str) -> bool:
    from services.followup_ai import is_stop_keyword
    words = _OUR_FOOTER.sub(" ", (text or "").replace("’", "'")).strip()
    return bool(words) and (is_stop_keyword(words) or bool(_EMAIL_STOP.search(words)))


def opt_out(db, lead, *, actor: str, words: str = "", source: str = "") -> None:
    """Stop everything for this customer: do-not-contact first, committed on
    its own, so nothing after it can leave a message going out."""
    from services import auto_lost, contact_restrictions, followup_engine
    lead.do_not_contact = True
    lead.updated_at = _now()
    db.commit()
    followup_engine.stop_runs(db, lead, "opted_out")
    contact_restrictions.record_preference(db, lead, "stop", actor=actor, reason=(words or "opted out")[:500],
                                           source=source or "staff", commit=False)
    _finish(db, lead.id, "opt_out", actor, "")
    db.commit()
    try:                                          # Closed lost, call-backs off, GHL Do Not Disturb
        closed = auto_lost.close(db, lead, "opted_out", quote=words[:200], source=source or "staff",
                                 alert=actor == "system")
        if not closed and lead.ghl_contact_id:
            from services import ghl
            ghl.set_dnd(lead.ghl_contact_id, lead.ghl_location_id or None)
    except Exception:  # noqa: BLE001 - do-not-contact is already saved
        db.rollback()
        logger.exception("opt-out wrap-up failed for %s", lead.id)


def on_email_replies(db, lead_id: str, replies: list[tuple[str, str, str]]) -> str:
    """New words from a customer's email: (at, text, ref) each. Returns what
    happened: opted_out | held | "". Never raises."""
    from database import Lead
    from services import sales_flags
    try:
        floor = datetime.now(timezone.utc) - EMAIL_FRESH
        recent = []
        for at, text, ref in replies:
            try:
                when = datetime.fromisoformat((at or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if (when if when.tzinfo else when.replace(tzinfo=timezone.utc)) >= floor:
                recent.append((at, text, ref))
        if not recent:
            return ""
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None:
            return ""
        if _on(db, sales_flags.EMAIL_OPT_OUT):
            stop = next((t for _, t, _ in recent if is_email_opt_out(t)), "")
            if stop:
                if not lead.do_not_contact:
                    opt_out(db, lead, actor="system", words=stop, source="email_reply")
                return "opted_out"
        at, _, ref = max(recent)
        if (lead.sales_owner or "") == "dashboard" and open_hold(db, lead, channel="email", message_ref=ref, at=at):
            return "held"
    except Exception:  # noqa: BLE001 - the email itself is still saved
        db.rollback()
        logger.exception("email reply hook failed for %s", lead_id)
    return ""


def _finish(db, lead_id: str, resolution: str, actor: str, note: str) -> bool:
    row = current(db, lead_id)
    if row is None:
        return False
    row.status, row.resolution, row.resolved_by, row.resolved_at = "resolved", resolution, actor, _now()
    row.note = (note or "")[:500]
    return True


def resolve(db, lead, resolution: str, *, actor: str, note: str = "", owner: str = "", until: str = "",
            channel: str = "call", reason: str = "") -> dict:
    """A person says what happens next. Raises ValueError with words for the
    screen. Commits."""
    from services import followup_engine, sales_callbacks, sales_stage
    if resolution not in RESOLUTIONS:
        raise ValueError(f"Pick one of: {', '.join(RESOLUTIONS)}")
    if resolution == "opt_out":
        opt_out(db, lead, actor=actor, words=note, source="staff")
        return {"resolution": resolution}
    if resolution == "waiting_on_us":
        row = current(db, lead.id)
        if row is None:
            raise ValueError("There is no reply waiting on this customer")
        row.status, row.owner, row.note = "waiting_on_us", owner or actor, (note or "")[:500]
        db.commit()
        return {"resolution": resolution, "owner": row.owner}
    out: dict = {"resolution": resolution}
    if resolution == "defer":
        if not until:
            raise ValueError("Pick the day they asked for")
        plan = sales_callbacks.plan(date=until, channel=channel)
        followup_engine.defer(db, lead, plan["due_at"], note or "customer asked for a later date")
        task = sales_callbacks.create_or_move(db, lead, plan, reason=note or "They asked for this day",
                                              owner=owner or actor, actor=actor)
        out["task_id"] = task.id
    elif resolution == "declined":
        close_lost(db, lead, reason, actor=actor, note=note)
    _finish(db, lead.id, resolution, actor, note)
    sales_stage.audit(db, lead.id, actor=actor, event="reply_hold_resolved", to_value=resolution, reason=note)
    db.commit()
    return out


# A definite no. "Too expensive", "not now", "asking my wife" are not here on
# purpose: a delay is a call-back or a follow-up, never a lost customer.
DECLINE_REASONS = {"hired_competitor": "Hired someone else", "diy": "Doing it themselves",
                   "not_interested": "A clear no", "out_of_area": "Outside our area",
                   "invalid_contact": "Wrong number"}


def close_lost(db, lead, reason: str, *, actor: str, note: str = "") -> None:
    """Closed lost through the normal stage change (it stops the follow-ups),
    with the open call-backs taken off. Commits."""
    from services import callback_reminder, followup_engine, sales_callbacks, sales_stage, va_callbacks
    if reason not in DECLINE_REASONS:
        raise ValueError("Pick why it's a definite no. If they only need time, set a call-back instead.")
    if (lead.sales_stage or "") != "closed":
        ok, why = sales_stage.can_transition(lead.sales_stage or "", "closed")
        if not ok:
            raise ValueError("This customer is already won or finished; Alan has to change it")
        sales_stage.transition(db, lead, "closed", actor=actor, reason=reason, commit=False)
    followup_engine.stop_runs(db, lead, "closed")
    sales_callbacks.cancel_all(db, lead.id, actor=actor, reason=f"Closed lost: {DECLINE_REASONS[reason]}")
    db.commit()
    callback_reminder.cancel_pending(db, lead, f"Closed lost: {DECLINE_REASONS[reason]}")
    va_callbacks.mark_done(db, lead, actor, how="closed_lost")
