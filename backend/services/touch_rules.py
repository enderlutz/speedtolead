"""Decision rules for Sequence B manual calls and the #4 email (handoff
2026-12-05 §6 and §5 #4). Pure functions: they say what should happen next;
the engine does it. No database, no sends.

Manual call, timed (#2: 2 open hours to call, one reminder halfway). Full-day calls
(#12; owner 2026-12-05; #7 was one until 2026-12-14) use day_call_decision below: same outcome rules,
but the whole working day to call, one afternoon reminder, the backup text
at the end-of-day cutoff.
Outcome rules:
  * call not allowed (text-only / known unavailable) -> permitted text at
    due, no VA penalty; nothing allowed -> suppressed, logged
  * verified answer or verified voicemail -> done, no automatic text
  * verified no answer AND no voicemail -> the matching text right away
    (a valid attempt)
  * call in progress -> wait for the outcome
  * attempt with an unknown provider outcome -> reconcile, never treated
    as a voicemail and never followed by a blind text
  * never attempted: reminder at +reminder, backup text at +grace and the
    task counts as missed
  A button click is not a call: only provider-verified attempts count.

#4 email:
  * no usable permitted email -> text version at due (if texts allowed)
  * accepted / pending / delivered / opened -> done, never a fallback
  * unknown / timeout -> reconcile with GHL, never a blind retry or text
  * confirmed terminal failure (failed, bounced, rejected, undelivered)
    -> one text alternative if still allowed and not already sent
  * complaint (spam report) -> stop email; no text pushed on top
  * no open / no reply -> nothing (never a fallback for silence)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

VERIFIED_DONE = ("answered", "voicemail")
NO_VM = "no_answer_no_voicemail"
IN_PROGRESS = "in_progress"


@dataclass
class Decision:
    action: str          # wait | remind | send_backup | done | reconcile | suppress | send_email | send_text
    reason: str = ""
    va_missed: bool = False


def call_decision(*, due: datetime, now: datetime, reminder: timedelta, grace: timedelta,
                  attempts: list[dict], call_allowed: bool, sms_allowed: bool,
                  reminded: bool = False, backup_sent: bool = False,
                  remind_at: Optional[datetime] = None, backup_at: Optional[datetime] = None) -> Decision:
    """attempts: [{"outcome": answered|voicemail|no_answer_no_voicemail|
    in_progress|unknown, "at": datetime}] — provider-verified only.
    `remind_at` / `backup_at`: the paused-clock moments from contact_hours
    (open hours only); without them it is plain due + reminder / grace."""
    remind_at = remind_at or due + reminder
    backup_at = backup_at or due + grace
    if backup_sent:
        return Decision("done", "backup_already_sent")
    if not call_allowed:
        if sms_allowed:
            return Decision("send_backup", "calls_not_allowed")
        return Decision("suppress", "no_allowed_channel")
    outcomes = [a.get("outcome", "") for a in attempts]
    if any(o in VERIFIED_DONE for o in outcomes):
        return Decision("done", next(o for o in outcomes if o in VERIFIED_DONE))
    if IN_PROGRESS in outcomes:
        return Decision("wait", "call_in_progress")
    if NO_VM in outcomes:
        if sms_allowed:
            return Decision("send_backup", "no_voicemail")
        return Decision("done", "no_voicemail_text_not_allowed")
    if outcomes:  # only unknown outcomes so far
        return Decision("reconcile", "attempt_outcome_unknown")
    if now >= backup_at:
        if sms_allowed:
            return Decision("send_backup", "missed_never_attempted", va_missed=True)
        return Decision("suppress", "missed_never_attempted_text_not_allowed", va_missed=True)
    if now >= remind_at and not reminded:
        return Decision("remind", "reminder_due")
    return Decision("wait", "before_due" if now < due else "within_grace")


def attempt_timeliness(due: datetime, grace: timedelta, first_attempt_at: Optional[datetime]) -> str:
    """VA measure: on_time (by due), late (within grace), missed. No silent
    tolerance: due + 3 minutes is late unless the owner approves one."""
    if first_attempt_at is None:
        return "missed"
    if first_attempt_at <= due:
        return "on_time"
    if first_attempt_at <= due + grace:
        return "late"
    return "missed"


TERMINAL_EMAIL = ("failed", "bounced", "hard_bounce", "rejected", "undelivered")
ACCEPTED_EMAIL = ("accepted", "pending", "queued", "sent", "delivered", "opened", "clicked")


def email_decision(*, email_usable: bool, sms_allowed: bool, state: Optional[str],
                   text_sent: bool = False) -> Decision:
    """What #4 does next. state = None (nothing sent yet) or the latest
    provider status of the email."""
    if text_sent:
        return Decision("done", "text_alternative_sent")
    if state is None:
        if email_usable:
            return Decision("send_email", "")
        return Decision("send_text", "no_usable_email") if sms_allowed else Decision("suppress", "no_allowed_channel")
    st = (state or "").strip().lower()
    if st in ACCEPTED_EMAIL:
        return Decision("done", st)
    if st == "complained":
        return Decision("suppress", "email_complaint")
    if st in TERMINAL_EMAIL:
        return Decision("send_text", f"email_{st}") if sms_allowed else Decision("done", f"email_{st}_text_not_allowed")
    return Decision("reconcile", "email_outcome_unknown")


def day_call_decision(*, now: datetime, times: dict, attempts: list[dict], call_allowed: bool,
                      sms_allowed: bool, reminded: bool = False, backup_sent: bool = False) -> Decision:
    """Full-day call task (#12). `times` = contact_hours.day_call_times()
    for the task's day. Answered / voicemail -> done; no answer + no
    voicemail -> text right away; in progress -> wait (even past the
    cutoff); unknown -> reconcile; never attempted -> one reminder in the
    afternoon, then the backup at the cutoff and the task counts as missed."""
    if backup_sent:
        return Decision("done", "backup_already_sent")
    if now < times["open"]:
        return Decision("wait", "before_open")
    if not call_allowed:
        if sms_allowed:
            return Decision("send_backup", "calls_not_allowed")
        return Decision("suppress", "no_allowed_channel")
    outcomes = [a.get("outcome", "") for a in attempts]
    if any(o in VERIFIED_DONE for o in outcomes):
        return Decision("done", next(o for o in outcomes if o in VERIFIED_DONE))
    if IN_PROGRESS in outcomes:
        return Decision("wait", "call_in_progress")
    if NO_VM in outcomes:
        if sms_allowed:
            return Decision("send_backup", "no_voicemail")
        return Decision("done", "no_voicemail_text_not_allowed")
    if outcomes:
        return Decision("reconcile", "attempt_outcome_unknown")
    if now >= times["cutoff"]:
        if sms_allowed:
            return Decision("send_backup", "missed_never_attempted", va_missed=True)
        return Decision("suppress", "missed_never_attempted_text_not_allowed", va_missed=True)
    if now >= times["reminder"] and not reminded:
        return Decision("remind", "reminder_due")
    return Decision("wait", "within_day")
