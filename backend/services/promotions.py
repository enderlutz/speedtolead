"""Promotion Manager (handoff 2026-12-05 §7).

One source for every offer a follow-up may mention. A promotion speaks only
through its approved clauses (sales_promotions.clauses_json); a step whose
clause is missing uses its no-offer wording. Resolved at execution time,
never at enrollment, and snapshotted on what was sent.

Never invents a discount or deadline, never rolls an expired offer forward,
and a promotion counts only when the owner approved it and today is inside
its dates (Houston time).

CHRISTMAS_2026 below is the owner-described December offer with the exact
approved sentences. It is a DRAFT definition for the preview screen and for
the owner to approve; nothing writes it to production.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Optional

from zoneinfo import ZoneInfo

CENTRAL = ZoneInfo("America/Chicago")
LIVE_STATUSES = ("scheduled", "active")


def _houston_midnight(y: int, m: int, d: int) -> str:
    return datetime(y, m, d, tzinfo=CENTRAL).astimezone(timezone.utc).isoformat()


CHRISTMAS_2026 = {
    "promo_id": "christmas-2026",
    "name": "Christmas fence restoration special",
    "benefit": "Second coat of stain at no additional cost",
    "conditions": "Book by Friday, December 25, 2026 ($250 deposit). Terms confirmed by Alan 2026-12-10.",
    "scope": "Every fence staining package, Essential (clear) too (Alan, 2026-12-10). The second coat is really extra: we normally put on one coat.",
    "eligible": [],
    "starts_at": _houston_midnight(2026, 11, 27),
    # Ends when the New Year's version takes over (Alan, 2026-12-10): from
    # Dec 22 nothing says "by Christmas" any more.
    "ends_at": _houston_midnight(2026, 12, 22),
    "clauses": {
        "vm_initial": "We also have a Christmas special going on right now, which I've included in your estimate.",
        # #9, a friendly heads-up, never a pitch (Alan, 2026-12-10).
        "s9_sms": "we're doing a free second coat of stain for anyone who books by Christmas.",
    },
}

# The same free second coat, deadline moved to New Year's (Alan, 2026-12-10):
# from Tuesday Dec 22 the deal is "book by Thursday, December 31".
NEW_YEARS_2026 = {
    "promo_id": "new-years-2026",
    "name": "New Year's fence restoration special",
    "benefit": "Second coat of stain at no additional cost",
    "conditions": "Book by Thursday, December 31, 2026 ($250 deposit). Terms confirmed by Alan 2026-12-10.",
    "scope": "Every fence staining package, Essential (clear) too (Alan, 2026-12-10). The second coat is really extra: we normally put on one coat.",
    "eligible": [],
    "starts_at": _houston_midnight(2026, 12, 22),
    "ends_at": _houston_midnight(2027, 1, 1),       # through Dec 31, Houston
    "clauses": {
        "vm_initial": "We also have a New Year's special going on right now, which I've included in your estimate.",
        "s9_sms": "we're doing a free second coat of stain for anyone who books by New Year's.",
    },
}


# January example from the approved #12 script (2026-12-05). PLANNED ONLY:
# never saved or approved here, never live; the owner approves the real
# terms and every sentence in the Promotion Manager first. Used only by the
# preview screen to show #12's offer wording.
NEW_YEAR_2027_EXAMPLE = {
    "promo_id": "new-year-2027",
    "name": "New Year's fence restoration special",
    "benefit": "Second coat of stain at no additional cost",
    "conditions": "Book by January 31, 2027. PLANNED: terms, dates and wording not approved.",
    "scope": "Fence staining packages (verify product suitability for a second coat)",
    "eligible": [],
    "starts_at": _houston_midnight(2027, 1, 1),
    "ends_at": _houston_midnight(2027, 2, 1),
    "clauses": {
        "s12_call": "We're currently running our New Year's fence restoration special, where we're including a "
                    "second coat of stain at no additional cost for homeowners who book by January 31.",
        "s12_vm": "our New Year's fence restoration special. We're including a second coat of stain at no "
                  "additional cost for homeowners who book by January 31.",
        "s12_backup": "We're currently running our New Year's fence restoration special, which includes a second "
                      "coat of stain at no additional cost when you book by January 31.",
    },
}


def _parse(s: str) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def snapshot(row) -> dict:
    """What a sent message records about the offer it used."""
    try:
        clauses = json.loads(row.clauses_json or "{}")
    except Exception:
        clauses = {}
    return {"id": row.id, "promo_id": row.promo_id, "version": row.version, "name": row.name,
            "benefit": row.benefit, "ends_at": row.ends_at, "clauses": clauses}


def is_live(row, now: Optional[datetime] = None, project_type: str = "") -> bool:
    now = now or datetime.now(timezone.utc)
    if (row.status or "") not in LIVE_STATUSES or not (row.approved_at or "").strip():
        return False
    start, end = _parse(row.starts_at), _parse(row.ends_at)
    if start is None or end is None or not (start <= now < end):
        return False
    try:
        eligible = json.loads(row.eligible_json or "[]")
    except Exception:
        eligible = []
    return not eligible or (project_type or "") in eligible


def active(db, now: Optional[datetime] = None, project_type: str = "") -> Optional[dict]:
    """The approved promotion in force right now (newest version of the
    latest-starting promotion), as a snapshot. None = say no offer."""
    from database import SalesPromotion
    now = now or datetime.now(timezone.utc)
    rows = db.query(SalesPromotion).filter(SalesPromotion.status.in_(LIVE_STATUSES)).all()
    # #14's inventory upgrade is its own promotion, never the seasonal offer
    # that #7/#9/#12 speak (no stacking unless the owner approves it).
    live = [r for r in rows if is_live(r, now, project_type)
            and not (r.promo_id or "").startswith("inventory-upgrade")]
    if not live:
        return None
    # Only the newest version of each promotion speaks.
    newest: dict[str, object] = {}
    for r in live:
        cur = newest.get(r.promo_id)
        if cur is None or (r.version or 0) > (cur.version or 0):
            newest[r.promo_id] = r
    best = max(newest.values(), key=lambda r: (_parse(r.starts_at), r.version or 0))
    return snapshot(best)


def create_version(db, data: dict, *, actor: str) -> object:
    """A new draft version (a change never edits an existing row)."""
    from database import SalesPromotion
    promo_id = (data.get("promo_id") or "").strip() or str(uuid.uuid4())
    prev = (db.query(SalesPromotion).filter(SalesPromotion.promo_id == promo_id)
            .order_by(SalesPromotion.version.desc()).first())
    row = SalesPromotion(
        id=str(uuid.uuid4()), promo_id=promo_id, version=(prev.version + 1) if prev else 1,
        name=data.get("name", ""), benefit=data.get("benefit", ""), conditions=data.get("conditions", ""),
        scope=data.get("scope", ""), eligible_json=json.dumps(data.get("eligible") or []),
        starts_at=data.get("starts_at", ""), ends_at=data.get("ends_at", ""),
        clauses_json=json.dumps(data.get("clauses") or {}), status="draft",
        history_json=json.dumps([{"at": _now(), "by": actor, "what": "created draft"}]),
        created_by=actor, created_at=_now(),
    )
    db.add(row)
    return row


def approve(db, row, *, actor: str, owner: bool) -> None:
    """Owner-only: a draft becomes scheduled (it speaks once its dates arrive)."""
    if not owner:
        raise PermissionError("only the owner approves promotions")
    row.status = "scheduled"
    row.approved_by = actor
    row.approved_at = _now()
    hist = json.loads(row.history_json or "[]")
    hist.append({"at": _now(), "by": actor, "what": "approved"})
    row.history_json = json.dumps(hist)
