"""One gate for every customer send (sales sprint 2026-12-01).

`can_send(db, lead, channel)` answers "may we message this lead on this
channel right now?" and says why not. The follow-up engine calls it before
every automated touch; the estimate send and the MCP `send_text` call it with
automated=False, which only checks the opt-outs (a person chose to send it).

Reason codes (contract, docs/audits/sprint-contracts.md):
  dnc          lead.do_not_contact (STOP reply, or someone marked it)
  dnd          the GHL contact is DND (all channels) or DND for texts
  paid         a deposit / full / balance pay link was paid          (automated)
  won          sales_stage == 'won'                                   (automated)
  closed       sales_stage == 'closed'                                (automated)
  deferred     an active follow-up run is deferred past now           (automated)
  quiet_hours  outside 8 AM-8 PM Mon-Sat / 9 AM-5 PM Sun, Central     (automated)
  daily_cap    one automated touch already went out today (Central)   (automated)
  no_email     email channel and no address on the lead or contact
  ok           send it

Channel 'call' (engine call tasks, not in the contract list) only checks
dnc, all-channel dnd, paid/won/closed and deferred: a call task is a human
touch, so quiet hours and the daily text cap don't apply.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")  # DST-safe; never a fixed offset

PAID_KINDS = ("deposit", "full", "balance")

# Quiet hours (contract): Mon-Sat 8-20, Sun 9-17, America/Chicago.
WEEKDAY_WINDOW = (8, 20)
SUNDAY_WINDOW = (9, 17)


def _now(now: Optional[datetime]) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now


def _parse(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def window_for(local_dt: datetime) -> tuple[int, int]:
    """(start_hour, end_hour) of the allowed send window on that local day."""
    return SUNDAY_WINDOW if local_dt.weekday() == 6 else WEEKDAY_WINDOW


def in_quiet_hours(now: Optional[datetime] = None) -> bool:
    local = _now(now).astimezone(CENTRAL)
    start, end = window_for(local)
    minutes = local.hour * 60 + local.minute
    return not (start * 60 <= minutes < end * 60)


def next_open_slot(now: Optional[datetime] = None) -> datetime:
    """The next moment (UTC) the quiet-hours window is open. `now` itself
    when it already is."""
    local = _now(now).astimezone(CENTRAL)
    for _ in range(8):
        start, end = window_for(local)
        start_dt = local.replace(hour=start, minute=0, second=0, microsecond=0)
        end_dt = local.replace(hour=end, minute=0, second=0, microsecond=0)
        if local < start_dt:
            return start_dt.astimezone(timezone.utc)
        if local < end_dt:
            return local.astimezone(timezone.utc)
        local = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return local.astimezone(timezone.utc)  # pragma: no cover


def central_day_bounds(now: Optional[datetime] = None) -> tuple[str, str]:
    """[start, end) of today's Central calendar day as UTC ISO strings."""
    local = _now(now).astimezone(CENTRAL)
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat()


def _contact(db, lead):
    cid = getattr(lead, "ghl_contact_id", None) or ""
    if not cid:
        return None
    from database import Contact
    try:
        return db.query(Contact).filter(Contact.ghl_contact_id == cid).first()
    except Exception:  # noqa: BLE001 - a missing mirror row is not a block
        return None


def is_paid(db, lead, now: Optional[datetime] = None) -> bool:
    """A deposit / full / balance link paid (by `now`, when given: the
    shadow simulation replays past days)."""
    from database import PayLink
    q = (db.query(PayLink.token)
         .filter(PayLink.lead_id == lead.id,
                 PayLink.kind.in_(PAID_KINDS),
                 PayLink.paid_at.isnot(None),
                 PayLink.paid_at != ""))
    if now is not None:
        q = q.filter(PayLink.paid_at <= _now(now).astimezone(timezone.utc).isoformat())
    return q.first() is not None


def deferred_until(db, lead, now: Optional[datetime] = None) -> str:
    """The latest deferred_until in the future on this lead's open runs, or ''."""
    from database import FollowUpRun
    now_iso = _now(now).astimezone(timezone.utc).isoformat()
    rows = (db.query(FollowUpRun.deferred_until)
            .filter(FollowUpRun.lead_id == lead.id,
                    FollowUpRun.status.in_(("active", "deferred")),
                    FollowUpRun.deferred_until.isnot(None),
                    FollowUpRun.deferred_until != "")
            .all())
    best: Optional[datetime] = None
    now_dt = _parse(now_iso)
    for (val,) in rows:
        d = _parse(val)
        if d and now_dt and d > now_dt and (best is None or d > best):
            best = d
    return best.astimezone(timezone.utc).isoformat() if best else ""


def automated_touches_today(db, lead, now: Optional[datetime] = None, *, count_shadow: bool = False) -> int:
    """Automated sends (followup_events outcome 'sent') to this lead on
    today's Central calendar day. count_shadow also counts would-be sends,
    so a shadow run's report honours the cap too."""
    from database import FollowUpEvent, FollowUpRun
    start, end = central_day_bounds(now)
    outcomes = ("sent", "shadow") if count_shadow else ("sent",)
    return (db.query(FollowUpEvent.id)
            .join(FollowUpRun, FollowUpRun.id == FollowUpEvent.run_id)
            .filter(FollowUpRun.lead_id == lead.id,
                    FollowUpEvent.outcome.in_(outcomes),
                    # texts/emails only: a call task is a human touch
                    FollowUpEvent.event_type.in_(("step_sent", "step_shadow")),
                    FollowUpEvent.created_at >= start,
                    FollowUpEvent.created_at < end)
            .count())


def can_send(db, lead, channel: str, *, now=None, automated: bool = True,
             count_shadow: bool = False) -> tuple[bool, str]:
    """(allowed, reason). See the module docstring for the reason codes."""
    channel = (channel or "sms").lower()
    if lead is None:
        return (False, "dnc")
    if getattr(lead, "do_not_contact", False):
        return (False, "dnc")

    contact = _contact(db, lead)
    if contact is not None:
        if getattr(contact, "dnd", False):
            return (False, "dnd")
        if channel in ("sms", "mms") and getattr(contact, "dnd_sms", False):
            return (False, "dnd")

    if channel == "email":
        addr = (getattr(lead, "contact_email", "") or "").strip()
        if not addr and contact is not None:
            addr = (getattr(contact, "email", "") or "").strip()
        if not addr:
            return (False, "no_email")

    if not automated:
        return (True, "ok")

    stage = (getattr(lead, "sales_stage", "") or "").strip().lower()
    if is_paid(db, lead, now):
        return (False, "paid")
    if stage == "won":
        return (False, "won")
    if stage == "closed":
        return (False, "closed")

    now_dt = _now(now)
    if deferred_until(db, lead, now_dt):
        return (False, "deferred")

    if channel == "call":
        return (True, "ok")

    if in_quiet_hours(now_dt):
        return (False, "quiet_hours")
    if automated_touches_today(db, lead, now_dt, count_shadow=count_shadow) >= 1:
        return (False, "daily_cap")
    return (True, "ok")
