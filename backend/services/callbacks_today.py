"""Call-backs due today, on the Hit List for the whole phone team (Alan,
2026-12-10).

Alan: a call-back is only booked when the customer asked for a call on a
specific day or time (or we promised one); everything else is covered by
the automatic follow-ups. Those booked call-backs go on the daily board so
the VAs can make them too, and come off the board the moment the call is
made.

Two sources, one list:
  * Stella's reminders to Alan (lead.form_data["callback_reminders"]: owed,
    not cancelled, not done), see services/callback_reminder.py
  * a VA's own call-backs (lead.form_data["va_callback"]), see
    services/va_callbacks.py
Off the board when: an outbound call to that customer after the call-back
was set (va_callbacks._call_after), "Called" pressed on the board, or the
deal closed. Reads only, except mark_done.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime

from clock import CENTRAL, now_utc, parse_iso

logger = logging.getLogger(__name__)


def _form(lead) -> dict:
    try:
        fd = json.loads(lead.form_data or "{}") if isinstance(lead.form_data, str) else (lead.form_data or {})
    except ValueError:
        return {}
    return fd if isinstance(fd, dict) else {}


def _open_reminders(lead) -> list[dict]:
    """Stella's reminders still owed on this lead: owed, with a time, not
    cancelled, not marked done."""
    from services.callback_reminder import DONE_KEY
    out = []
    for rec in _form(lead).get(DONE_KEY) or []:
        if not isinstance(rec, dict) or not rec.get("owed") or not rec.get("when"):
            continue
        if rec.get("cancelled_at") or rec.get("done_at"):
            continue
        out.append(rec)
    return out


def _names(db) -> dict[str, str]:
    from database import User
    return {(u.username or "").lower(): (u.display_name or u.username or "") for u in db.query(User).all()}


def due_today(db, now: datetime | None = None) -> list[dict]:
    """Every call-back due by the end of today (Houston) that nobody has made
    yet, oldest first: {"lead_id", "name", "phone", "ghl_contact_id",
    "ghl_location_id", "to", "to_name", "when", "why", "overdue", "source"}."""
    from database import Lead
    from services import va_callbacks
    from services.callback_reminder import deal_closed
    now = now or now_utc()
    today = now.astimezone(CENTRAL).date()
    names = _names(db)
    items: list[dict] = []
    for r in va_callbacks.due_for(db, None, now):
        items.append({**r, "to_name": names.get((r.get("to") or "").lower(), r.get("to") or ""), "source": "va"})
    for lead in db.query(Lead).filter(Lead.form_data.like('%"callback_reminders"%')).all():
        recs = _open_reminders(lead)
        if not recs or deal_closed(db, lead):
            continue
        rec = max(recs, key=lambda r: r.get("when") or "")      # the newest call decides: one per customer
        when = parse_iso(rec["when"])
        if not when or when.astimezone(CENTRAL).date() > today:
            continue
        since = parse_iso(rec.get("at") or "") or when
        if va_callbacks._call_after(db, lead.id, since):
            continue                                             # called since: off the board on its own
        items.append({"lead_id": lead.id, "name": lead.contact_name or "", "phone": lead.contact_phone or "",
                      "ghl_contact_id": lead.ghl_contact_id or "", "ghl_location_id": lead.ghl_location_id or "",
                      "to": "alan", "to_name": names.get("alan", "Alan"), "when": rec["when"],
                      "why": rec.get("why") or "", "overdue": when < now, "source": "stella"})
    items.sort(key=lambda r: parse_iso(r["when"]) or now)
    return items


def mark_done(db, lead, by: str) -> int:
    """"Called" on the board: the VA call-back and every open Stella reminder
    on this lead are marked done. Returns how many. Commits."""
    from services import va_callbacks
    from services.callback_reminder import DONE_KEY
    n = 1 if va_callbacks.mark_done(db, lead, by, "marked") else 0
    fd = _form(lead)
    stamp = now_utc().isoformat()
    changed = False
    for rec in fd.get(DONE_KEY) or []:
        if (isinstance(rec, dict) and rec.get("owed") and rec.get("when")
                and not rec.get("cancelled_at") and not rec.get("done_at")):
            rec["done_at"] = stamp
            rec["done_by"] = by or ""
            changed = True
            n += 1
    if changed:
        lead.form_data = json.dumps(fd)
        db.commit()
    return n
