"""Two-part flat pay and non-customer crew stops (Alan, 2026-12-13).

Two-part pay: a flat line can carry an extra that only counts once the work
is done ("$25 for going, +$30 if you clean"). Stored on the crew entry as
pay (the part for going), pay_extra and pay_extra_label. The extra counts
when the task's after photos are on the job (after-cleaning photos for a
cleaning line, after-staining for staining) from that day on, unless the
office set pay_extra_done by hand.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Chicago")
EXTRA_SECTION = {"cleaning": "clean_after", "staining": "stain_after"}
DEFAULT_LABEL = {"cleaning": "If you clean", "staining": "If you stain",
                 "repairs": "If you finish", "pressure_washing": "If you finish"}


def extra_of(c: dict) -> tuple[float, str]:
    """(extra dollars, label) on a flat line; (0, "") when there's none."""
    if (c.get("pay_type") or "") != "flat":
        return 0.0, ""
    try:
        amt = round(float(c.get("pay_extra") or 0), 2)
    except (TypeError, ValueError):
        amt = 0.0
    if amt <= 0:
        return 0.0, ""
    label = str(c.get("pay_extra_label") or "").strip() or DEFAULT_LABEL.get(c.get("task") or "", "If you finish")
    return amt, label


def _day(ts: str) -> str:
    try:
        return datetime.fromisoformat((ts or "").replace("Z", "+00:00")).astimezone(TZ).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def extra_earned(db, lead_id: str, c: dict) -> bool:
    """Has the extra on this line been earned?"""
    if isinstance(c.get("pay_extra_done"), bool):
        return c["pay_extra_done"]
    section = EXTRA_SECTION.get(c.get("task") or "")
    if not section or not lead_id:
        return False
    from database import CompanyCamPhoto
    day = str(c.get("date") or "")
    for taken, uploaded in (db.query(CompanyCamPhoto.taken_at, CompanyCamPhoto.uploaded_at)
                            .filter(CompanyCamPhoto.lead_id == lead_id, CompanyCamPhoto.section == section).all()):
        d = _day(taken or "") or _day(uploaded or "")
        if d and (not day or d >= day):
            return True
    return False


def line_pay(db, lead_id: str, c: dict) -> float:
    """What a flat line pays right now: the part for going, plus the extra once earned."""
    try:
        base = round(float(c.get("pay") or 0), 2)
    except (TypeError, ValueError):
        base = 0.0
    amt, _ = extra_of(c)
    return round(base + (amt if amt and extra_earned(db, lead_id, c) else 0.0), 2)
