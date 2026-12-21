"""Live facts for Sequence B: what the preview screen and the engine both
feed into services/sequence_b_blueprint.preview(). One function each, so
the screen and the sender can't judge "ready" differently.

Reads only; sends nothing.
"""
from __future__ import annotations

import re
from typing import Optional

from services import sequence_b_blueprint as bp


def assets_ready(db) -> dict:
    """asset key -> ready, from the blueprint's recorded checks plus the few
    live settings (portrait URL, #14 shelf photos)."""
    from services import owner_letter
    tg = bp.ASSETS["testimonial_graphic"]
    out = {"owner_portrait": bool(owner_letter.portrait_url(db)),
           "testimonial_graphic": bool(tg.get("review_verified") and tg.get("permission"))}
    fi = bp.ASSETS["fence_inspector_photo"]
    out["fence_inspector_photo"] = bool(fi.get("path") and fi.get("sha256") and fi.get("permission"))
    k7 = bp.ASSETS["klarna_07_image"]
    out["klarna_07_image"] = bool(k7.get("path") and k7.get("sha256") and k7.get("owner_approved"))
    ss = bp.ASSETS["stain_samples_photo"]
    out["stain_samples_photo"] = bool(ss.get("path") and ss.get("sha256") and ss.get("permission"))
    try:
        from services import inventory_upgrade as iu
        out["inventory_colors"] = all(
            (c.get("photo") or {}).get("approved") for c in iu.INVENTORY_UPGRADE_2026_12["colors"].values())
    except Exception:  # noqa: BLE001 - module missing = not ready
        out["inventory_colors"] = False
    try:
        from services import project_examples
        out["project_photos"] = project_examples.has_photo_examples(db)   # #3: an approved job with a picture
    except Exception:  # noqa: BLE001
        out["project_photos"] = False
    return out


def article_url() -> str:
    art = bp.ASSETS["article_protect_investment"]
    return art["url"] if art.get("check") == "ok" else ""


def video_url(db) -> str:
    from database import SystemConfig
    return (SystemConfig.get(db, "sequence_b_video_url", "") or "").strip()


def _booking_draft(lead) -> dict:
    import json
    try:
        raw = getattr(lead, "form_data", None)
        fd = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    draft = (fd or {}).get("booking_draft") if isinstance(fd, dict) else None
    return draft if isinstance(draft, dict) else {}


def booking_color(lead) -> str:
    """The stain color written on the lead's booking, when it is a real color
    name ("Shown in person", "TBD" and blanks are not). What was written
    down beats what a call reader heard."""
    from services.project_examples import color_key
    name = str(_booking_draft(lead).get("color") or "").strip()
    return name if color_key(name) else ""


def booking_tier(lead) -> str:
    """The package on the lead's booking ("signature"), "" when none."""
    return str(_booking_draft(lead).get("tier") or "").strip().lower()


_STATE_ZIP = re.compile(r"^(tx|texas)\b", re.I)


def city_from_address(address: str) -> str:
    """'123 Oak St, Cypress, TX 77429' -> 'Cypress'. "" when unsure (the
    blueprint then leaves the city out rather than guess)."""
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    if len(parts) >= 3 and _STATE_ZIP.match(parts[-1]):
        c = parts[-2]
        return c if re.fullmatch(r"[A-Za-z .'-]{2,40}", c) else ""
    return ""



def _greeting_name(lead) -> str:
    """"Mr. Cullen" when a Mr./Mrs. is on file (the call listener heard how they
    sound, they typed it, or staff set it) and we have a last name; else "" so
    the follow-up says the first name. Never guessed from the name (greeting.py).
    Alan, 2026-12-10: Mr./Mrs. plus the LAST name, like the bills."""
    from services import greeting
    try:
        if not greeting.label(lead):
            return ""
        out = greeting.who(lead)
        return out if " " in out else ""
    except Exception:  # noqa: BLE001 - a bad name = the first name
        return ""


def lead_facts(db, lead, *, assets: Optional[dict] = None, anchor=None, agent: str = "",
               now=None) -> "bp.LeadFacts":
    """`anchor` = when the estimate went out. With it, the walkthrough wording
    is used when somebody explained the packages on a call around that time
    (services.walkthrough); without it, the safe no-walkthrough wording.
    The same calls say whether the color samples were explained (#3)."""
    email = (getattr(lead, "contact_email", "") or "").strip()
    walked, color, match = False, "unknown", None
    if anchor is not None:
        try:
            from services import walkthrough
            walked = walkthrough.find(db, getattr(lead, "id", ""), anchor) is not None
            color = walkthrough.color_explained(db, getattr(lead, "id", ""), anchor)
        except Exception:  # noqa: BLE001 - a failed lookup falls back to the safe wording
            walked, color = False, "unknown"
    liked = ""
    try:                               # #3: the color they liked first, then same age, then closest area
        from services import project_examples
        liked = booking_color(lead)
        if not liked and anchor is not None:
            from services import walkthrough
            liked = walkthrough.color_liked(db, getattr(lead, "id", ""), anchor)
        # v20 (Alan 2026-12-13): fence ages are the AI's sensible read of each whole conversation,
        # the featured job's real town and real finish day, worded from the send moment (now).
        from services import fence_age_ai
        theirs = fence_age_ai.read(db, getattr(lead, "id", ""))
        match = project_examples.great_idea_pick(db, theirs, project_examples.job_city(lead),
                                                 color=liked, package=booking_tier(lead), now=now,
                                                 exclude_lead=getattr(lead, "id", ""))
    except Exception:  # noqa: BLE001 - no match = the plain color text
        match = None
    deadline, promo_why = promotion_deadline(db, now, sent=estimate_sent_at(db, lead))
    try:
        est_url, est_why = estimate_link(db, lead, now)
    except Exception as e:  # noqa: BLE001 - a failed lookup never sends a guessed link
        est_url, est_why = "", f"estimate lookup failed: {str(e)[:80]}"
    return bp.LeadFacts(
        promotion_deadline=deadline,
        promotion_blocked=promo_why,
        estimate_url=est_url,
        estimate_blocked=est_why,
        walkthrough=walked,
        color_explained=color,
        color_liked=liked,
        project_match=match,
        name=getattr(lead, "contact_name", "") or "",
        greeting_name=_greeting_name(lead),
        city=city_from_address(getattr(lead, "address", "") or ""),
        agent=agent,                  # the caller who owns the call task, never invented
        email_usable=bool(email and "@" in email),
        assets_ready=assets if assets is not None else assets_ready(db),
        video_url=video_url(db),
        article_url=article_url(),
        days_since_estimate=_days_since(anchor, now),
    )


# #7 (Alan 2026-12-14): the free second coat deadline comes from the estimate's
# own countdown (services/second_coat.py) and must match an approved promotion
# live in the Promotion Manager. Which promotion goes with which countdown:
PROMO_FOR_DEAL = {"Christmas": "christmas-2026", "New Year's": "new-years-2026",
                  "January 31": "second-coat-january-2027"}


def estimate_sent_at(db, lead) -> str:
    """When the customer's latest estimate link was made: the same link the
    texts send and the same date their estimate page counts the deal from.
    "" when there is none."""
    from database import Proposal
    from sqlalchemy.orm import defer
    lid = getattr(lead, "id", "")
    if not lid:
        return ""
    try:
        p = (db.query(Proposal).options(defer(Proposal.pdf_data)).filter(Proposal.lead_id == lid)
             .order_by(Proposal.created_at.desc()).first())
    except Exception:  # noqa: BLE001 - unknown = a new estimate's deal
        return ""
    return (p.created_at or "") if p is not None else ""


def promotion_deadline(db, now=None, sent=None) -> tuple[str, str]:
    """("December 25", "") when the free second coat runs today (Houston) in BOTH
    the estimate countdown and the Promotion Manager, and they agree on which
    one; else ("", why). Read at send time, never stored at enrollment, never
    rolled forward to a date nobody approved. `sent` = when their estimate
    went out: one sent before Dec 21 keeps Christmas (Alan, 2026-12-21)."""
    from services import promotions, second_coat
    deal = second_coat.deal(now, sent)
    if deal is None:
        return "", "the estimate countdown has no free second coat today"
    kept = deal is not second_coat.deal(now)       # an older estimate keeping its own deal
    try:
        if kept:
            promo = promotions.live_by_id(db, PROMO_FOR_DEAL.get(deal.get("occasion", ""), ""), now)
        else:
            promo = promotions.active(db, now)
    except Exception:  # noqa: BLE001 - an unreadable Promotion Manager = no offer
        promo = None
    if not promo:
        return "", "no approved promotion is live in the Promotion Manager"
    if "second coat" not in (promo.get("benefit") or "").lower():
        return "", f"the live promotion ({promo.get('name') or promo.get('promo_id')}) is not the free second coat"
    want = PROMO_FOR_DEAL.get(deal.get("occasion", ""))
    if not want or promo.get("promo_id") != want:
        return "", (f"the Promotion Manager has '{promo.get('promo_id')}' but the estimate countdown says "
                    f"book by {deal.get('weekday_date')}")
    words = second_coat.deadline_words(now, sent)
    return (words, "") if words else ("", "the estimate countdown has no free second coat today")


def booked(db, lead) -> bool:
    """A held day or a job on the calendar (paid or not): #7's "book by" ask
    never goes to someone already booked."""
    from database import Booking, ScheduledJob
    lid = getattr(lead, "id", "")
    if not lid:
        return False
    if db.query(Booking.token).filter(Booking.lead_id == lid, Booking.status != "cancelled").first():
        return True
    return db.query(ScheduledJob.id).filter(
        ScheduledJob.lead_id == lid,
        ScheduledJob.status.notin_(("cancelled", "canceled"))).first() is not None


def estimate_link(db, lead, now=None) -> tuple[str, str]:
    """(url, "") for the customer's own latest estimate (/p/<token>) when it
    can be sent today: it is this lead's, its estimate is this lead's, it is
    the interactive page (packages + Klarna checkout). An old one still goes
    (Alan, 2026-12-14): the quoted price never ends, so the page shows the
    three packages at the price they were quoted and Klarna checkout works.
    Else ("", why). Never makes a new estimate or a new page."""
    from database import Estimate, Proposal
    from sqlalchemy.orm import defer
    lid = getattr(lead, "id", "")
    if not lid:
        return "", "no lead"
    if booked(db, lead):
        return "", "already booked (held day or job on the calendar)"
    p = (db.query(Proposal).options(defer(Proposal.pdf_data)).filter(Proposal.lead_id == lid)
         .order_by(Proposal.created_at.desc()).first())
    if p is None or not (p.token or "").strip():
        return "", "no estimate sent"
    est = db.query(Estimate).filter(Estimate.id == p.estimate_id).first()
    if est is None or (est.lead_id or "") != lid:
        return "", "the latest estimate doesn't belong to this customer"
    if (p.proposal_version or "") != "interactive":
        return "", "the estimate is the old PDF page (no packages to pick, no Klarna checkout)"
    from config import proposal_link
    url = proposal_link(p.token, getattr(lead, "division", None))
    if not url.startswith("https://"):
        return "", "the estimate link is not https"
    return url, ""


def _days_since(anchor, now=None) -> Optional[int]:
    """#12: Houston calendar days from the estimate going out to today
    (30 = the real one-month anniversary). None when the date is unknown."""
    if anchor is None:
        return None
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("America/Chicago")
    a = anchor if anchor.tzinfo else anchor.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return (now.astimezone(tz).date() - a.astimezone(tz).date()).days


def offer_snapshot(db) -> Optional[dict]:
    try:
        from services import promotions
        return promotions.active(db)
    except Exception:  # noqa: BLE001 - no promotions table = no offer
        return None
