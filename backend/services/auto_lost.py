"""Closed lost on its own (Alan, 2026-12-13: "these things should be automated
... the system will put them on closed lost so we don't have to do it manually
and stops their automations").

What moves a customer to Closed lost, with no one pressing anything:
  * they hired someone else / already had it done   -> hired_competitor
  * they're doing it themselves                     -> diy
  * a clear, final no                               -> not_interested
  * they asked us to stop (STOP text or in words)   -> opted_out
  * the phone number can't take texts               -> invalid_contact
  * a person marked the lead a duplicate            -> duplicate

Calls, texts and emails all count (emails land as messages). The objection
reader (services/objections.py) spots the words; before anyone is closed a
second AI read of the WHOLE conversation has to agree it's a final no
(the reader alone tags "I may do it myself, it just depends" and "not
interested at the moment" as high confidence). "Too expensive", "not right
now", "let me think about it" never close anyone: those stay on follow-ups.

Never touched: anyone with money on record (Alan: a paid customer who cancels
stays Closed Won at what they paid), anyone already won/closed or booked.
Older leads from before the Sales board (no stage yet) count too and land
on the board in Closed lost (2026-12-17). Moving to Closed lost stops every
follow-up (sales_stage.transition) and every call-back; GHL's deal is set to
Lost; "asked us to stop" (hospice, dying and "why do you keep calling me"
included) is also do-not-contact and Do Not Disturb in GHL.
Alan gets one text per close with the reason, the customer's
words and the lead link; "Put back" on the lead page undoes it, with the
follow-ups left paused for a person to resume (never on the board card).
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

import clock

logger = logging.getLogger(__name__)

ACTOR = "auto_lost"
OPEN_STAGES = ("new_lead", "info_needed", "estimate_sent")
FRESH = timedelta(days=7)                 # only act on something said this week
# objection category -> Closed lost reason
FROM_OBJECTION = {"went_elsewhere": "hired_competitor", "diy": "diy",
                  "not_interested": "not_interested", "opt_out": "opted_out"}
# The red pills on a Closed lost card (Alan 2026-12-14): one per saved reason,
# primary first. A reason that isn't saved is never made up.
BADGE_LABEL = {"hired_competitor": "Hired someone else", "hired_someone_else": "Hired someone else",
               "already_completed": "Already completed", "diy": "DIY", "not_interested": "Not interested",
               "sold_property": "Sold property", "opted_out": "Opted out", "price": "Price",
               "invalid_contact": "Can't get texts", "duplicate": "Duplicate", "spam": "Spam"}
# Audit events that carry a loss's evidence: the closer's own, and a reviewed
# batch import (Closed Lost cleanup, approved list by list).
LOSS_EVENTS = ("auto_lost", "lost_import")


def badge_labels(keys) -> list[str]:
    """Reason keys -> pill words, primary first, each once."""
    out: list[str] = []
    for k in keys or []:
        k = str(k or "").strip()
        if not k:
            continue
        word = BADGE_LABEL.get(k) or k.replace("_", " ").capitalize()
        if word not in out:
            out.append(word)
    return out


def loss_keys(lead, info: dict | None) -> list[str]:
    """The saved reasons for a closed lead: the evidence row's badges, else its
    one closed_reason. Empty when nothing was saved."""
    keys = [str(k) for k in ((info or {}).get("badges") or []) if k]
    primary = (info or {}).get("reason") or getattr(lead, "closed_reason", "") or ""
    if primary and primary not in keys:
        keys.insert(0, primary)
    return keys


REASON_WORDS = {"hired_competitor": "hired someone else", "diy": "doing it themselves",
                "not_interested": "said no, not interested", "opted_out": "asked us to stop",
                "invalid_contact": "the phone number can't get texts", "duplicate": "a duplicate lead"}
# A carrier's "this number can't take a text", never a passing outage.
_BAD_NUMBER = re.compile(r"\b(invalid|not a valid|not a mobile|non-?mobile|landline|unassigned|"
                         r"does not exist|disconnected|not in service|unreachable destination)\b", re.I)

CHECK_PROMPT = """You read one customer's whole conversation with Sterling Fence Staining (calls, texts and emails, oldest first) and decide ONE thing: has the customer made a FINAL decision not to buy from us?

FINAL means a clear, settled decision, said plainly, and nothing later in the conversation walks it back:
- they hired another company or the work is already done ("we went with someone else", "I already got it stained")
- they are doing it themselves, decided ("we're doing it ourselves", "I'm gonna do it myself")
- a plain no ("no thank you", "I'm not interested", "please cancel")
- they asked us to stop contacting them ("take me off your list", "stop texting me")
- they are upset that we keep calling or texting ("why do you keep calling me"), or they or a family member say they are in hospice, dying, gravely ill, or that the person has passed away: reason "opted_out", even if they never say the word stop

NOT final (answer final=false):
- maybe / might / probably / it depends / not sure / thinking about it / "I may do it myself"
- a time limit: "not right now", "at the moment", "at this point", "this year", "after the holidays", "for now"
- price: too expensive, over budget, asked for a discount, comparing quotes
- needs to ask a spouse or family, HOA, neighbours, waiting on something
- they said no once but later showed interest again, asked a question, or booked
- you can't tell who said it, or Sterling said it, not the customer

When in doubt, final=false. A wrong close stops all follow-ups with a customer who might still buy.

Answer JSON only:
{"final": true|false, "reason": "hired_competitor" | "diy" | "not_interested" | "opted_out" | "none", "quote": "<the customer's exact words that settle it, max 200 chars, or empty>", "why": "<one short sentence>"}"""


def _now() -> datetime:
    return clock.now_utc()


def _on_board(lead) -> bool:
    """Open on the Sales board, or an older lead from before the board
    existed (blank stage, still open). Alan 2026-12-17: "for any residential
    customer ... the reason she wasn't on it is because we didn't have the
    sales board at the time." Closing one puts it on the board in Closed lost."""
    stage = (getattr(lead, "sales_stage", "") or "").strip()
    if stage in OPEN_STAGES:
        return True
    # "contact" = a phone contact copied from GHL (another fence company, a
    # supplier, a worker), not a homeowner's lead.
    return stage == "" and (getattr(lead, "status", "") or "") not in ("won", "booked", "archived", "contact")


def _has_money(db, lead) -> bool:
    try:
        from services import sale_lifecycle as sl
        return bool(sl.has_recorded_money(db, lead))
    except Exception:  # noqa: BLE001 - can't tell: never close
        return True


def final_check(db, lead) -> dict:
    """Second read: does the whole conversation say this is a final no?
    {"final": bool, "reason", "quote", "why"}; any failure = not final."""
    from services import fence_age_ai
    from services.call_intent import ask_claude_json
    text, _ = fence_age_ai.conversation(db, lead.id)
    if not text:
        return {"final": False, "reason": "none", "quote": "", "why": "no conversation"}
    res = ask_claude_json(CHECK_PROMPT, text, max_tokens=300)
    p = (res or {}).get("parsed") if (res or {}).get("ok") else None
    if not isinstance(p, dict):
        return {"final": False, "reason": "none", "quote": "", "why": "AI read failed"}
    reason = str(p.get("reason") or "none")
    final = p.get("final") is True and reason in REASON_WORDS
    return {"final": final, "reason": reason if final else "none",
            "quote": str(p.get("quote") or "")[:200], "why": str(p.get("why") or "")[:300]}


def close(db, lead, reason: str, *, quote: str = "", source: str = "", alert: bool = True) -> bool:
    """Move an open board customer to Closed lost. False = left alone."""
    from database import FollowUpRun
    from services import sales_stage as ss
    from services import sales_flags
    if lead is None or reason not in REASON_WORDS:
        return False
    if not sales_flags.is_on(db, sales_flags.AUTO_CLOSED_LOST):
        return False
    if not _on_board(lead) or _has_money(db, lead):
        return False
    frm = lead.sales_stage or ""
    # what the follow-ups looked like, so "Put back" can restore them
    runs = [{"id": r.id, "next_due_at": r.next_due_at or "", "status": r.status}
            for r in db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id, FollowUpRun.family != "",
                                                  FollowUpRun.status.in_(("active", "deferred"))).all()]
    if not ss.transition(db, lead, "closed", actor=ACTOR, reason=reason, commit=False):
        return False
    ss.audit(db, lead.id, actor=ACTOR, event="auto_lost", from_value=frm, to_value="closed",
             reason=json.dumps({"reason": reason, "quote": quote[:200], "source": source, "runs": runs})[:4000])
    db.commit()
    logger.info("auto_lost: %s -> closed (%s) %s", lead.id, reason, quote[:80])
    _wrap_up(db, lead, reason, quote)
    if alert:
        _tell_alan(lead, reason, quote)
    return True


def _wrap_up(db, lead, reason: str, quote: str) -> None:
    """Everything around the stage (Alan 2026-12-17, a customer in hospice
    kept getting calls): call-backs off, GHL's deal matches the board, and
    "asked us to stop" is do-not-contact everywhere. Each step on its own;
    a failure never undoes the close."""
    from services import callback_reminder, va_callbacks, ghl
    from services import sales_stage as ss
    why = f"Closed lost: {REASON_WORDS.get(reason, reason)}"
    for step in (lambda: callback_reminder.cancel_pending(db, lead, why),
                 lambda: va_callbacks.mark_done(db, lead, ACTOR, how="closed_lost")):
        try:
            step()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("auto_lost wrap-up step failed for %s", lead.id)
    loc = getattr(lead, "ghl_location_id", "") or None
    if reason == "opted_out":
        try:
            from services import contact_restrictions
            contact_restrictions.record_preference(db, lead, "stop", actor=ACTOR, reason=(quote or why)[:500],
                                                   source=ACTOR, commit=False)
            fd = json.loads(lead.form_data or "{}")
            said = f' They said: "{quote[:160]}"' if quote else ""
            line = (f"{clock.now_ct().strftime('%m/%d %I:%M %p')} (system): DO NOT CONTACT. Asked us to stop.{said} "
                    "Closed lost, call-backs cancelled, Do Not Disturb on in GHL.")
            fd["notes"] = ((fd.get("notes") or "").rstrip() + "\n\n" + line).strip()
            lead.form_data = json.dumps(fd)
            db.commit()
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("auto_lost do-not-contact failed for %s", lead.id)
        if getattr(lead, "ghl_contact_id", ""):
            ghl.set_dnd(lead.ghl_contact_id, loc)
    # Dashboard-owned leads reach GHL through the sales outbox; an older
    # GHL-run lead's deal is set to Lost here so both boards match.
    if not ss.is_dashboard_owned(lead) and getattr(lead, "ghl_opportunity_id", ""):
        ghl.update_opportunity(lead.ghl_opportunity_id, location_id=loc, status="lost")


def _tell_alan(lead, reason: str, quote: str) -> None:
    from config import get_settings
    from services.after_pay_hooks import alert_alan
    name = (getattr(lead, "contact_name", "") or "A customer").strip()
    words = f' They said: "{quote[:160]}"' if quote else ""
    link = f"{get_settings().frontend_url.rstrip('/')}/leads/{lead.id}"
    if reason == "opted_out":
        alert_alan(f"Moved to Closed lost: {name}, {REASON_WORDS.get(reason, reason)}.{words} "
                   f"Do not contact: follow-ups and call-backs stopped, Do Not Disturb on in GHL. {link}")
        return
    alert_alan(f"Moved to Closed lost: {name}, {REASON_WORDS.get(reason, reason)}.{words} "
               f"Follow-ups and call-backs stopped. Wrong? Open the lead and tap Put back (follow-ups stay paused until you resume them): {link}")


def from_objections(db, lead, tags: list[dict], *, check=None) -> bool:
    """After the objection reader: a fresh, high-confidence lost tag on an
    open board customer gets the whole-conversation check, then closes."""
    if lead is None or not _on_board(lead):
        return False
    now = _now()
    hits = []
    for t in tags:
        if t.get("category") not in FROM_OBJECTION or (t.get("confidence") or "high") != "high":
            continue
        said = t.get("said_at")
        if isinstance(said, datetime) and now - said > FRESH:
            continue
        hits.append(t)
    if not hits or _has_money(db, lead):
        return False
    from services import sales_flags
    if not sales_flags.is_on(db, sales_flags.AUTO_CLOSED_LOST):
        return False
    verdict = (check or final_check)(db, lead)
    if not verdict.get("final"):
        logger.info("auto_lost: %s kept open (%s)", lead.id, verdict.get("why", ""))
        return False
    return close(db, lead, verdict["reason"], quote=verdict.get("quote") or str(hits[0].get("quote") or ""),
                 source="objection_reader")


def on_stop_keyword(db, lead, body: str) -> bool:
    """A STOP text is already final: no AI needed."""
    return close(db, lead, "opted_out", quote=(body or "").strip()[:200], source="stop_text")


def on_send_failure(db, lead, error: str) -> bool:
    """A text that failed because the number can't take texts at all, on a
    customer who has never texted us back."""
    if lead is None or not _BAD_NUMBER.search(error or ""):
        return False
    from database import Message
    replied = db.query(Message.id).filter(Message.lead_id == lead.id, Message.direction == "inbound",
                                          Message.message_type.in_(("SMS", "sms", "TYPE_SMS"))).first()
    if replied is not None:
        return False
    return close(db, lead, "invalid_contact", quote=(error or "")[:200], source="delivery_failed")


def on_duplicate(db, lead) -> bool:
    """A person marked this lead a duplicate of another: the copy leaves the board."""
    return close(db, lead, "duplicate", source="marked_duplicate", alert=False)


# Never undone from a button (Alan 2026-12-14): a STOP and a number that
# can't take texts stay closed; fixing those is a person's job on the lead.
NO_PUT_BACK = ("opted_out", "invalid_contact")


def _loss_row(db, lead):
    from database import SalesAuditLog
    row = (db.query(SalesAuditLog).filter(SalesAuditLog.lead_id == lead.id, SalesAuditLog.event.in_(LOSS_EVENTS))
           .order_by(SalesAuditLog.at.desc()).first())
    if row is None:
        return None, {}
    try:
        info = json.loads(row.reason or "{}")
    except ValueError:
        info = {}
    return row, (info if isinstance(info, dict) else {})


def put_back_info(db, lead) -> dict | None:
    """What the lead page shows for a Closed lost: every saved reason, the
    customer's own words, when and where they said it, who moved it, the
    stage it came from and whether it can be put back. Automatic and reviewed
    (imported) closes carry their evidence; a manual close shows its one saved
    reason and who moved it. None = not closed, or nothing saved at all."""
    from database import SalesAuditLog
    if lead is None or (lead.sales_stage or "") != "closed":
        return None
    row, info = _loss_row(db, lead)
    if row is None:
        manual = (db.query(SalesAuditLog).filter(SalesAuditLog.lead_id == lead.id, SalesAuditLog.event == "stage",
                                                 SalesAuditLog.to_value == "closed")
                  .order_by(SalesAuditLog.at.desc()).first())
        if manual is None and not (lead.closed_reason or ""):
            return None
        reason = lead.closed_reason or ""
        return {"reason": reason, "words": REASON_WORDS.get(reason, reason.replace("_", " ")),
                "badges": badge_labels(loss_keys(lead, None)), "quote": "", "said_at": "", "channel": "",
                "at": (manual.at if manual else "") or "", "moved_by": (manual.actor if manual else "") or "",
                "kind": "manual", "from_stage": (manual.from_value if manual else "") or "",
                "can_put_back": False}
    reason = info.get("reason") or lead.closed_reason or ""
    keys = loss_keys(lead, info)
    return {"reason": reason, "words": REASON_WORDS.get(reason, reason.replace("_", " ")),
            "badges": badge_labels(keys), "quote": info.get("quote") or "",
            "said_at": info.get("said_at") or "", "channel": info.get("channel") or "",
            "at": row.at or "", "moved_by": "the system" if row.actor == ACTOR else (row.actor or ""),
            "kind": "automatic" if row.event == "auto_lost" else "reviewed",
            "from_stage": row.from_value or "estimate_sent",
            "can_put_back": not any(k in NO_PUT_BACK for k in keys)}


def put_back(db, lead, *, actor: str) -> bool:
    """Undo the last automatic close: back to the stage it was on. Its
    follow-ups come back PAUSED (Alan 2026-12-14: a stray tap must not start
    texting someone who said no); a person resumes them on the lead's
    follow-up panel. STOP and can't-text closes are never put back here."""
    from database import FollowUpRun, SalesAuditLog
    from services import sales_stage as ss
    if lead is None or (lead.sales_stage or "") != "closed":
        return False
    row, info = _loss_row(db, lead)
    if row is None:
        return False
    if any(k in NO_PUT_BACK for k in loss_keys(lead, info)):
        return False
    frm = row.from_value or "estimate_sent"
    if not ss.transition(db, lead, frm, actor=actor, reason="put back after automatic Closed lost",
                         override=True, commit=False):
        return False
    lead.closed_reason = ""
    soon = (_now() + timedelta(minutes=10)).astimezone(timezone.utc)
    for r in info.get("runs") or []:
        run = db.query(FollowUpRun).filter(FollowUpRun.id == r.get("id")).first()
        if run is None or run.status != "stopped":
            continue
        due = clock.parse_iso(r.get("next_due_at") or "")
        if due is not None and due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        run.status = "paused"
        run.paused_reason = "put back after automatic Closed lost: a person resumes it"
        run.completed_at = ""
        run.next_due_at = (due if due is not None and due > soon else soon).isoformat()
    ss.audit(db, lead.id, actor=actor, event="auto_lost_undone", from_value="closed", to_value=frm,
             reason="put back")
    db.commit()
    return True
