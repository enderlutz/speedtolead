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
    return bp.LeadFacts(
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
