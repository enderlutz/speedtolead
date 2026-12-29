"""One gate for every customer send (sales sprint 2026-12-01).

`can_send(db, lead, channel)` answers "may we message this lead on this
channel right now?" and says why not. The follow-up engine calls it before
every automated touch; the estimate send and the MCP `send_text` call it with
automated=False, which only checks the opt-outs (a person chose to send it).

Reason codes (contract, docs/audits/sprint-contracts.md):
  dnc          lead.do_not_contact (STOP reply, or someone marked it)
  dnd          the GHL contact is DND (all channels) or DND for texts
  paid         ANY money on record: Stripe/hand-marked pay links, lead
               deposits (QuickBooks or hand-marked), paid QuickBooks
               invoices, jobs marked paid, the sale ledger  (automated)
               (Phase 2A: it used to see Stripe pay links only)
  won          sales_stage == 'won', or a live won sale (override)    (automated)
  closed       sales_stage == 'closed'                                (automated)
  completed    sales_stage == 'campaign_completed'                    (automated)
  restricted   an explicit customer restriction ("don't contact me
               until Monday", "texts only", "no calls", a GHL DND row)
               covers this channel now (send-level; the campaign
               calendar does not move)              (automated; person-sent
               too when sales_flags channel_prefs_on)
  awaiting_reconnect  a no-contact period ended but the agreed human
               reconnect hasn't been attempted yet (brief §18.6)      (automated)
  deferred     an active follow-up run is deferred past now           (automated)
  reply_hold   they wrote back and nobody has said what happens next
               (services/sales_holds.py; reply_hold_on)               (automated)
  holiday      one of the owner's no-send days (no_send_days_on)      (automated)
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
    """Any money from this customer on record (by `now`, when given: the
    shadow simulation replays past days). Phase 2A: every source, not just
    Stripe pay links (services/sale_lifecycle.has_recorded_money)."""
    from services import sale_lifecycle as sl
    now_iso = _now(now).astimezone(timezone.utc).isoformat() if now is not None else ""
    return sl.has_recorded_money(db, lead, now_iso)


def active_restriction(db, lead, channel: str, now: Optional[datetime] = None, *, rows=None) -> str:
    """'restricted' when an explicit customer restriction covers `channel`
    right now, 'awaiting_reconnect' when it ended but the agreed human
    reconnect task is still pending, else ''. Read-only. `rows`: this lead's
    active and needs_review restrictions when a list already loaded them."""
    from database import ContactRestriction, TaskFollowUp
    now_iso = _now(now).astimezone(timezone.utc).isoformat()
    rows = rows if rows is not None else (db.query(ContactRestriction)
            .filter(ContactRestriction.lead_id == lead.id,
                    ContactRestriction.status.in_(("active", "needs_review")))
            .all())
    ch = "call" if channel == "call" else ("email" if channel == "email" else "sms")
    for r in rows:
        chans = {c.strip() for c in (r.channels or "all").split(",") if c.strip()}
        covers = "all" in chans or ch in chans
        if r.kind == "channel_only":
            # "texts only": every OTHER channel is restricted, with no end.
            if ch not in chans and "all" not in chans:
                return "restricted"
            continue
        if r.kind == "channel_block":
            # Phase 2D: "no calls" / "no texts" / STOP / GHL DND: the listed
            # channels are blocked from starts_at, with no end unless `until`.
            if covers and (r.starts_at or "") <= now_iso and (not r.until or now_iso < r.until):
                return "restricted"
            continue
        if r.status == "needs_review" and covers:
            return "restricted"          # ambiguous: hold until a person reads it
        if covers and (r.starts_at or "") <= now_iso and (not r.until or now_iso < r.until):
            return "restricted"
        if covers and r.until and now_iso >= r.until and r.reconnect_task_id:
            t = db.query(TaskFollowUp.status).filter(TaskFollowUp.id == r.reconnect_task_id).first()
            if t is not None and t[0] == "pending":
                return "awaiting_reconnect"
    return ""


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
        # Phase 2D: with channel_prefs_on, a person-sent text/email also
        # honours recorded preferences ("texts only", "no texts", "don't
        # contact me until Monday"). Off = today's behaviour (opt-outs only).
        try:
            from services import sales_flags
            if sales_flags.is_on(db, sales_flags.CHANNEL_PREFS) and \
                    active_restriction(db, lead, channel, now) == "restricted":
                return (False, "restricted")
        except Exception:  # noqa: BLE001 - an unreadable restriction never blocks a person's send
            pass
        return (True, "ok")

    stage = (getattr(lead, "sales_stage", "") or "").strip().lower()
    if is_paid(db, lead, now):
        return (False, "paid")
    if stage == "won":
        return (False, "won")
    try:
        from services import sale_lifecycle as sl
        if sl.has_open_sale(db, lead):
            return (False, "won")       # won by override, money not in yet
    except Exception:  # noqa: BLE001 - an unreadable ledger blocks (safe side)
        return (False, "won")
    if stage == "closed":
        return (False, "closed")
    if stage == "campaign_completed":
        return (False, "completed")

    now_dt = _now(now)
    restriction = active_restriction(db, lead, channel, now_dt)
    if restriction:
        return (False, restriction)
    if deferred_until(db, lead, now_dt):
        return (False, "deferred")

    if channel == "call":
        return (True, "ok")

    from services import no_send_days, sales_holds
    if sales_holds.is_held(db, lead.id):
        return (False, "reply_hold")
    if no_send_days.blocked(db, now_dt):
        return (False, "holiday")
    if in_quiet_hours(now_dt):
        return (False, "quiet_hours")
    if automated_touches_today(db, lead, now_dt, count_shadow=count_shadow) >= 1:
        return (False, "daily_cap")
    return (True, "ok")
