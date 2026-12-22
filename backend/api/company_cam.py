"""Company Cam — job-site documentation, one record per customer.

The crew's screen: what we're staining, how much stain to bring, what the
fence looked like before and after, and what they heard while they were
there. See services/company_cam.py for why this hangs off the lead rather
than off a scheduled job.
"""
from __future__ import annotations

import json
import re
import logging
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel

from sqlalchemy import func

from database import (
    CompanyCamJob,
    CompanyCamPhoto,
    Lead,
    User,
    get_db,
)
from api.auth import get_current_user
from services import hoa_card
from services.company_cam import (
    CLEANER_CHECKLIST,
    CREW_TASKS,
    PW_FINISH_CHOICES,
    PW_FINISH_KEYS,
    PW_SERVICES,
    PW_TASK,
    is_pw_job,
    normalize_pw_services,
    job_pw_sections, pw_custom_of, pw_notes_of, set_pw_items,
    pw_sections,
    pw_services_of,
    valid_section,
    COLOR_AREA_SUGGESTIONS,
    COLOR_STATUSES,
    SECTION_KEYS,
    SECTIONS,
    SQFT_PER_GALLON,
    STAINER_CHECKLIST,
    cleaner_color_actions,
    coverage_stats,
    bleach_stats,
    bleach_suggestion,
    customer_previously_stained,
    estimate_options,
    stain_label,
    stain_options,
    stained_answer,
    fence_age,
    measure_options,
    sold_package,
    sqft_per_gallon,
    color_options,
    derive_from_estimate,
    estimate_sides,
    filter_checklist,
    gallons_for,
    normalize_color_plan,
    upsell_options,
)

router = APIRouter()

def _sees_all(user: dict) -> bool:
    """The office (admins, VAs, anyone who sees prices) sees every job; the
    crew sees only the jobs they're on."""
    if user.get("role") in ("admin", "va"):
        return True
    from api.permissions import require_perm
    try:
        require_perm("see_prices")(user)
        return True
    except HTTPException:
        return False


def extra_stains(job: CompanyCamJob | None) -> list[dict]:
    """The other stains used on a job: [{"stain_id", "gallons"}]."""
    try:
        v = json.loads((job.extra_stains_json if job else "") or "[]")
    except (ValueError, TypeError):
        return []
    return [{"stain_id": str(x.get("stain_id") or ""), "gallons": float(x.get("gallons") or 0)}
            for x in (v if isinstance(v, list) else []) if isinstance(x, dict)]


def clean_extra_stains(db, raw: list) -> list[dict]:
    """Keep the lines with a real shelf stain (not bleach) and some gallons.
    Picked but not filled in yet stays as a 0 line so the screen keeps it."""
    from database import StainInventoryItem
    ok = {i.id for i in db.query(StainInventoryItem).filter(StainInventoryItem.finish_type != "bleach").all()}
    out = []
    for x in raw or []:
        if not isinstance(x, dict):
            continue
        sid = str(x.get("stain_id") or "")
        try:
            g = float(x.get("gallons") or 0)
        except (TypeError, ValueError):
            g = 0.0
        if sid and sid not in ok:
            raise HTTPException(400, "That stain isn't on the shelf list")
        if g < 0 or g > 60:
            raise HTTPException(400, "Gallons should be between 0 and 60")
        out.append({"stain_id": sid, "gallons": round(g, 2)})
    return out[:10]


def _crew_entries(job: CompanyCamJob | None) -> list[dict]:
    """[{"username": "ChrisMoran", "date": "2026-10-16", "task": "cleaning"}].
    Older rows hold bare usernames; they read as no day and no task yet."""
    try:
        v = json.loads((job.crew_json if job else "") or "[]")
    except (ValueError, TypeError):
        v = []
    out = []
    for x in v if isinstance(v, list) else []:
        if isinstance(x, str) and x.strip():
            out.append({"username": x.strip(), "date": "", "task": "", "pay_type": "", "pay": 0.0})
        elif isinstance(x, dict) and str(x.get("username") or "").strip():
            try:
                order = int(x.get("order") or 0)
            except (TypeError, ValueError):
                order = 0
            out.append({"username": str(x["username"]).strip(), "date": str(x.get("date") or "")[:10],
                        # Pressure washing is the third (Alan, 2026-10-19).
                        "task": x.get("task") if x.get("task") in CREW_TASKS else "",
                        # Which job comes first that day (PM HQ, Alan 2026-10-18). 0 = not set.
                        "order": order,
                        # A helper rides with the main tech (Alan, 2026-10-18: Alfredo goes
                        # with Jose and translates); their order follows the tech's.
                        "helper": bool(x.get("helper")),
                        **_pay_of(x)})
    return out


# How each person on a job is paid (Alan, 2026-10-17): a flat amount ("I told
# Brent $100"), or hourly at a rate. Pay belongs to a LINE — one person, one
# day, one task — not to the person (Alan, 2026-10-28: Chris cleans for a
# flat price on Monday and helps stain by the hour on Thursday, on the same
# job). "included" is a day that's part of a flat already on another line of
# the job (clean Monday + stain Tuesday for one flat $200: Monday flat 200,
# Tuesday included), so nothing counts twice. Stored on the crew entry, never
# in the job everyone on it can read: the office sees every line, a crew
# member sees only their own.
PAY_TYPES = ("flat", "hourly", "included")


def pay_key(e: dict) -> str:
    """The line a pay belongs to: who, which day, which task."""
    return f"{e['username']}|{e.get('date') or ''}|{e.get('task') or ''}"


def effective_order(entries: list[dict], e: dict) -> int:
    """A helper's place in the day is the main tech's on that job."""
    if not e.get("helper"):
        return e.get("order") or 0
    leads = [x.get("order") or 0 for x in entries if x["date"] == e["date"] and not x.get("helper") and x.get("order")]
    return min(leads) if leads else (e.get("order") or 0)


from services.crew_extras import extra_earned, extra_of  # noqa: E402


def _pay_of(x: dict) -> dict:
    kind = x.get("pay_type") if x.get("pay_type") in PAY_TYPES else ""
    try:
        amount = round(float(x.get("pay") or 0), 2)
    except (TypeError, ValueError):
        amount = 0.0
    out = {"pay_type": kind, "pay": amount if kind and kind != "included" else 0.0}
    # Two-part flat pay (Alan, 2026-12-13): "+$30 if you clean" on top of
    # the part for going. Only on flat lines; travels with the pay.
    if kind == "flat":
        try:
            extra = round(float(x.get("pay_extra") or 0), 2)
        except (TypeError, ValueError):
            extra = 0.0
        if extra > 0:
            out["pay_extra"] = extra
            out["pay_extra_label"] = str(x.get("pay_extra_label") or "").strip()[:40]
            if isinstance(x.get("pay_extra_done"), bool):
                out["pay_extra_done"] = x["pay_extra_done"]
    return out


def _public_crew(entries: list[dict]) -> list[dict]:
    return [{k: e[k] for k in ("username", "date", "task", "helper")} for e in entries]


def default_pay(db, entries: list[dict]) -> list[dict]:
    """Pay on a job defaults to the worker's hourly rate (Alan, 2026-10-20)
    until the office sets something else, so "Pay not set" only shows when
    there's no rate on file either. In memory only: nothing is written."""
    missing = {e["username"].lower() for e in entries if not e.get("pay_type")}
    if not missing:
        return entries
    users = db.query(User).filter(func.lower(User.username).in_(missing)).all()
    rates = {u.username.lower(): float(u.hourly_rate or 0) for u in users}
    # Day-rate workers (2026-12-20) show their day rate as the line's flat pay.
    days = {u.username.lower(): float(getattr(u, "day_rate", 0) or 0) for u in users}
    out = []
    for e in entries:
        k = e["username"].lower()
        if not e.get("pay_type") and days.get(k, 0) > 0:
            out.append({**e, "pay_type": "flat", "pay": days[k], "day_rate": True})
            continue
        rate = rates.get(k, 0.0)
        out.append({**e, "pay_type": "hourly", "pay": rate} if not e.get("pay_type") and rate > 0 else e)
    return out


def _crew_pay(db, job: CompanyCamJob | None, user: dict) -> dict:
    """Pay per line, keyed "username|date|task" (and, for older screens, by
    username alone: that person's first line). Every line for the office,
    only your own for the crew. Crew pay only, never the job's price."""
    me = (user.get("sub") or "").lower()
    office = _sees_all(user)
    out: dict = {}
    for e in default_pay(db, _crew_entries(job)):
        if not (office or e["username"].lower() == me):
            continue
        pay = {"pay_type": e["pay_type"], "pay": e["pay"]}
        out[pay_key(e)] = pay
        out.setdefault(e["username"], pay)
    return out


def _crew_of(job: CompanyCamJob | None) -> list[str]:
    return [e["username"] for e in _crew_entries(job)]


def _pw_view(job: CompanyCamJob | None, user: dict) -> bool:
    """Does this person get the pressure-washing screen? Yes when their own
    task on the job (today's, or any day's when they're not on it today) is
    pressure washing, or the job is washing only (Alan, 2026-10-19)."""
    if job is None:
        return False
    entries = _crew_entries(job)
    me = (user.get("sub") or "").lower()
    mine = [e for e in entries if e["username"].lower() == me]
    if mine:
        from api.pm_calendar import _today_ct
        today = [e for e in mine if e["date"] == _today_ct()]
        if any(e["task"] == PW_TASK for e in (today or mine)):
            return True
    return is_pw_job(job, entries)

def _crew_options(db) -> list[dict]:
    """Crew accounts (not admins or VAs), so the office can put them on a job."""
    from database import User
    return [{"username": u.username, "name": u.display_name or u.username}
            # Not the social media account either (Alan, 2026-10-18: Alec isn't crew).
            for u in db.query(User).filter(User.role.notin_(["admin", "va", "social"])).order_by(User.display_name).all()
            if not getattr(u, "disabled", False)]


def _has_fix_there(db, lead_id: str, sub: str) -> bool:
    """A job to fix at this customer on this worker: still open, or done
    within the last week."""
    from database import FixJob
    if not sub or not lead_id:
        return False
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    for f in db.query(FixJob).filter(FixJob.lead_id == lead_id).all():
        if (f.username or "").lower() == sub.lower() and (not f.done_at or (f.date or "") >= since or (f.done_at or "") >= since):
            return True
    return False


def crew_guard(lead_id: str, user: dict = Depends(get_current_user)) -> dict:
    """Every Company Cam call: the Company Cam permission, and for the crew,
    being on this job."""
    from api.permissions import require_perm
    require_perm("company_cam")(user)
    if _sees_all(user):
        return user
    db = get_db()
    try:
        job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead_id).first()
        if (user.get("sub") or "").lower() in {c.lower() for c in _crew_of(job)}:
            return user
        # A job to fix there is theirs too (Alan, 2026-11-03: the fix worker
        # opened the customer's job from the fix card and couldn't upload).
        if _has_fix_there(db, lead_id, str(user.get("sub") or "")):
            return user
        raise HTTPException(403, "This job isn't assigned to you. Ask the office.")
    finally:
        db.close()

logger = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 12 * 1024 * 1024
STORAGE_BUCKET = "company-cam"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _actor(user: dict | None) -> str:
    u = user or {}
    return str(u.get("name") or u.get("sub") or "")


def _runs(job: CompanyCamJob) -> list[dict]:
    from services.job_runs import normalize_runs
    return normalize_runs(_json_list(getattr(job, "runs_json", "") or "[]"))


def _runs_payload(db, job: CompanyCamJob, lead: Lead) -> dict:
    """The per-run measurements for the job page and the crew card. Only a
    confirmed (booked) job gets them; `job_confirmed` False hides the editor."""
    from services.job_runs import stain_lookup, summarize
    runs = _runs(job)
    summary = summarize(runs, stain_lookup(db)) if runs else None
    finish_ok = bool(job.runs_finish_confirmed_at)
    return {
        "job_confirmed": (lead.status or "") == "closed",
        "runs": runs,
        "summary": summary,
        "verified_at": job.runs_verified_at or "", "verified_by": job.runs_verified_by or "",
        "finish_confirmed_at": job.runs_finish_confirmed_at or "", "finish_confirmed_by": job.runs_finish_confirmed_by or "",
        # The material list is ready to load only when every input is in and
        # the finish is confirmed.
        "ready_to_load": bool(summary and summary["ready"] and finish_ok),
    }


def sync_runs_to_sides(db, job: CompanyCamJob, lead: Lead) -> bool:
    """Line the runs up with the scope's current fence sides. Inside + outside
    on a side = that side's footage counted twice; a side taken off the scope
    stops counting. The job's sq ft follows once every coated run is measured.
    Returns True when something changed (the caller commits)."""
    from services.company_cam import estimate_sides
    from services.job_runs import apply_side_changes, finishes_of, stain_lookup, summarize
    runs = _runs(job)
    if not runs:
        return False
    now = sorted(estimate_sides(db, lead))
    try:
        basis = json.loads(job.runs_sides_basis) if job.runs_sides_basis else None
    except (ValueError, TypeError):
        basis = None
    if basis is None:
        # First look since runs existed: take today's sides as the starting point.
        job.runs_sides_basis = json.dumps(now)
        return True
    if sorted(basis) == now:
        return False
    new = apply_side_changes(runs, basis, now)
    if finishes_of(new) != finishes_of(runs):
        job.runs_finish_confirmed_at = ""
        job.runs_finish_confirmed_by = ""
    job.runs_json = json.dumps(new)
    job.runs_sides_basis = json.dumps(now)
    summary = summarize(new, stain_lookup(db))
    if summary["measured"] and summary["total_sqft"] > 0:
        job.sqft = float(summary["total_sqft"])
        job.sqft_edited = True
        if job.measure_confirmed_at and job.measure_height:
            job.measure_feet = round(summary["total_sqft"] / job.measure_height)
    if summary["ready"] and not job.gallons_edited:
        job.gallons_needed = summary["gallons_total"]
    job.updated_at = _now()
    return True


def _gallons_now(db, job: CompanyCamJob) -> float:
    """Gallons that follow the footage. With runs: the sum per product once
    every input is in, otherwise what was there (never a single-rate guess
    over mixed finishes). Without runs: the single total ÷ coverage, as before."""
    runs = _runs(job)
    if not runs:
        return gallons_for(job.sqft, sqft_per_gallon(db, job))
    from services.job_runs import stain_lookup, summarize
    s = summarize(runs, stain_lookup(db))
    return s["gallons_total"] if s["ready"] else float(job.gallons_needed or 0)


def _lead_or_404(db, lead_id: str) -> Lead:
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if not lead:
        raise HTTPException(404, "Lead not found")
    return lead


def _get_or_create(db, lead: Lead) -> CompanyCamJob:
    """The record is created on first open, seeded from the estimate.

    Seeding happens once. After that an estimate revision never silently
    rewrites a number the crew has corrected on site.
    """
    job = (
        db.query(CompanyCamJob)
        .filter(CompanyCamJob.lead_id == lead.id)
        .first()
    )
    if job:
        # Made before the estimate had its footage (Alan, 2026-11-02: "you
        # have the square footage of this customer's job"): fill it in now,
        # and the gallons from it, unless the office typed their own.
        if float(job.sqft or 0) <= 0 and not getattr(job, "sqft_edited", False):
            sqft = float(derive_from_estimate(db, lead.id).get("sqft") or 0)
            if sqft > 0:
                job.sqft = sqft
                if not getattr(job, "gallons_edited", False) and float(job.gallons_needed or 0) <= 0:
                    job.gallons_needed = gallons_for(sqft, sqft_per_gallon(db, job))
                db.commit()
        return job

    derived = derive_from_estimate(db, lead.id)
    sqft = float(derived.get("sqft") or 0)
    job = CompanyCamJob(
        id=str(uuid.uuid4()),
        lead_id=lead.id,
        sqft=sqft,
        gallons_needed=gallons_for(sqft),
        package=str(derived.get("package") or ""),
        color=str(getattr(lead, "color_choice", "") or ""),
        created_at=_now(),
        updated_at=_now(),
    )
    db.add(job)
    db.commit()
    return job


def _import_scope_photo(db, lead: Lead) -> None:
    """Carry the fence scope drawing across automatically.

    Alan's rule: if a scope drawing exists it should already be here when the
    crew opens the tab; only if there isn't one should anybody be asked to
    add a photo or write the scope out. Idempotent — the scope section holds
    at most one imported drawing.
    """
    if not getattr(lead, "has_fence_scope_export", False):
        return
    already = (
        db.query(CompanyCamPhoto)
        .filter(
            CompanyCamPhoto.lead_id == lead.id,
            CompanyCamPhoto.section == "fence_scope",
            CompanyCamPhoto.uploaded_by == "auto:fence-scope",
        )
        .first()
    )
    if already:
        # Saved again since (Save, don't send, or a new send): the crew gets
        # the drawing as it is now.
        if (lead.fence_scope_updated_at or "") > (already.uploaded_at or "") and lead.fence_scope_export_image:
            already.image_data = lead.fence_scope_export_image
            already.has_image_data = True
            already.storage_url = ""
            already.mime = lead.fence_scope_export_mime or "image/png"
            already.uploaded_at = _now()
            db.commit()
        return
    data = lead.fence_scope_export_image
    if not data:
        return
    db.add(CompanyCamPhoto(
        id=str(uuid.uuid4()),
        lead_id=lead.id,
        section="fence_scope",
        seq=1,
        side="",
        note="Imported from the Fence Scope tab",
        storage_url="",
        image_data=data,
        has_image_data=True,
        mime=getattr(lead, "fence_scope_export_mime", None) or "image/png",
        uploaded_at=_now(),
        uploaded_by="auto:fence-scope",
    ))
    db.commit()


def _photo_dict(p: CompanyCamPhoto) -> dict:
    return {
        "id": p.id,
        "section": p.section,
        "seq": int(p.seq or 1),
        "side": p.side or "",
        "note": p.note or "",
        "note_by": p.note_by or "",
        "note_at": p.note_at or "",
        "is_damage": bool(p.is_damage),
        # Left off the customer's job-done page (unticked on the invoice).
        "customer_hidden": bool(p.customer_hidden),
        # Ticked onto the job-done page from outside the after photos.
        "customer_shown": bool(p.customer_shown),
        # The customer's crop, fractions of the photo ("" = whole photo).
        "customer_crop": p.customer_crop or "",
        # A Storage url is served straight from the CDN; anything else comes
        # back through our own endpoint.
        "url": p.storage_url or f"/api/company-cam/{p.lead_id}/photos/{p.id}/image",
        "from_storage": bool(p.storage_url),
        "uploaded_at": p.uploaded_at or "",
        "uploaded_by": p.uploaded_by or "",
        # Every photo shows a time (Alan, 2026-10-20); older ones only have the upload's.
        "taken_at": p.taken_at or p.uploaded_at or "",
        # The worker typed that time, adding photos they forgot (2026-11-02).
        "time_typed": bool(p.time_typed),
    }


def _taken_at(raw: str, now: datetime) -> str:
    """The phone's camera time as UTC ISO, or "" when it's missing or
    impossible (in the future, or before the phone could have been there)."""
    try:
        d = datetime.fromisoformat((raw if isinstance(raw, str) else "").strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if d.tzinfo is None:
        return ""
    d = d.astimezone(timezone.utc)
    if d > now + timedelta(minutes=5) or d < now - timedelta(days=365):
        return ""
    return d.isoformat()


# How far back a worker can type a time on photos they forgot (2026-11-02).
TYPED_DAYS = 7


def _taken_at_typed(raw: str) -> str:
    """A time the worker typed: not in the future, at most a week back."""
    now = datetime.now(timezone.utc)
    t = _taken_at(raw, now)
    if not t:
        raise HTTPException(400, "Put the day and time you took these")
    if datetime.fromisoformat(t) < now - timedelta(days=TYPED_DAYS):
        raise HTTPException(400, f"That's more than {TYPED_DAYS} days ago. Ask Alan to add them.")
    return t


def _json_list(raw: str | None) -> list:
    """A stored JSON array, or an empty list — never an exception."""
    try:
        v = json.loads(raw or "[]")
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


REPAIR_KEYS = ("pickets", "rotboard", "cap", "rail", "posts")


def _repairs(job: CompanyCamJob, raw: str | None = None) -> dict:
    """{"counts": {...}, "picket_type": "pine", "post_type": "post6",
    "prices": {"pickets": 10, ...}, "mode": "final" | ""}. `prices` is the
    price each that was agreed (none = the price list); `mode` "final" on
    the crew's count means it replaces the office's plan (Alan and Chris,
    2026-10-22: the phone call is a starting point, the fence is the count)."""
    try:
        v = json.loads((job.repairs_json if raw is None else raw) or "{}") or {}
    except (ValueError, TypeError):
        v = {}
    counts = v.get("counts") if isinstance(v.get("counts"), dict) else {}
    prices = v.get("prices") if isinstance(v.get("prices"), dict) else {}
    return {"counts": {k: int(counts.get(k) or 0) for k in REPAIR_KEYS},
            "picket_type": v.get("picket_type") if v.get("picket_type") in ("pine", "cedar") else "pine",
            "post_type": v.get("post_type") if v.get("post_type") in ("post6", "post7", "post8") else "post6",
            "prices": {k: float(prices[k]) for k in REPAIR_KEYS if isinstance(prices.get(k), (int, float)) and prices[k] > 0},
            "mode": "final" if v.get("mode") == "final" else ""}


_MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?k?", re.I)


def _bleach_payload(db, job, age: str) -> dict:
    stats = bleach_stats(db, age)
    return {**stats, "suggest": bleach_suggestion(float(job.sqft or 0), stats)}


def _no_money(d: dict) -> dict:
    """The crew never sees a job's price or costs (Alan, 2026-10-19: "make
    sure none of my employees can see job costs"). Money fields are already
    left out; this catches a dollar figure typed into a note ("the customer
    agreed $400 for the repairs" sat in Jerry Tullos's repair notes)."""
    return {k: _crew_safe(v) for k, v in d.items()}


def _crew_safe(v):
    """Every piece of text the crew gets, nested ones too (the colour plan,
    the washing notes), with prices, "Price:" lines and proposal links taken
    out (Alan, 2026-11-23: "they shouldn't be able to see the price on any
    notes"). Numbers that aren't text (their own pay, repair counts) pass."""
    from services.role_sanitizer import sanitize_for_worker
    if isinstance(v, str):
        return sanitize_for_worker(_MONEY.sub("", v)) if ("$" in v or "rice" in v or "http" in v) else v
    if isinstance(v, list):
        return [_crew_safe(x) for x in v]
    if isinstance(v, dict):
        return {k: _crew_safe(x) for k, x in v.items()}
    return v


def _job_dict(job: CompanyCamJob, per_gallon: float | None = None, user: dict | None = None) -> dict:
    d = _job_dict_raw(job, per_gallon)
    return _no_money(d) if user is not None and not _sees_all(user) else d


def _job_dict_raw(job: CompanyCamJob, per_gallon: float | None = None) -> dict:
    upsells = _json_list(job.upsells_json)
    per_gallon = per_gallon or SQFT_PER_GALLON
    return {
        "lead_id": job.lead_id,
        "sqft": float(job.sqft or 0),
        "sqft_edited": bool(job.sqft_edited),
        "gallons_needed": float(job.gallons_needed or 0),
        "gallons_edited": bool(job.gallons_edited),
        "sqft_per_gallon": per_gallon,
        "package": job.package or "",
        "color_plan": _json_list(job.color_plan_json),
        "color": job.color or "",
        "color_confirmed": bool(job.color_confirmed),
        "color_shown_at": job.color_shown_at or "",
        "color_shown_by": job.color_shown_by or "",
        "scope_explanation": job.scope_explanation or "",
        "cleaning_notes": job.cleaning_notes or "",
        "staining_notes": job.staining_notes or "",
        "briefing": job.briefing or "",
        "upsells": [str(u) for u in upsells],
        "upsell_notes": job.upsell_notes or "",
        "actual_sqft": float(job.actual_sqft or 0),
        "stain_gallons_used": float(job.stain_gallons_used or 0),
        "extra_stains": extra_stains(job),
        "stain_gallons_bought": float(job.stain_gallons_bought or 0),
        "bleach_gallons_used": float(job.bleach_gallons_used or 0),
        "bleach_gallons_to_bring": float(job.bleach_gallons_to_bring or 0),
        "final_color": job.final_color or "",
        "final_stain_id": job.final_stain_id or "",
        "previously_stained": job.previously_stained or "",
        "wood_type": job.wood_type or "",
        "color_all_sides": job.color_all_sides or "",
        "repairs": _repairs(job),
        "repair_notes": job.repair_notes or "",
        "picket_ft": float(getattr(job, "picket_length_ft", 0) or 0),
        "pickets_marked_at": job.pickets_marked_at or "",
        "pickets_marked_by": job.pickets_marked_by or "",
        "extras": _repairs(job, job.extras_json or ""),
        "extras_confirmed_at": job.extras_confirmed_at or "",
        "measure_feet": job.measure_feet or 0,
        "measure_height": job.measure_height or 0,
        "measure_confirmed_at": job.measure_confirmed_at or "",
        "measure_confirmed_by": job.measure_confirmed_by or "",
        "extras_confirmed_by": job.extras_confirmed_by or "",
        "cleaner_checklist": _json_list(job.cleaner_checklist_json),
        "stainer_checklist": _json_list(job.stainer_checklist_json),
        "neighbor_interested": bool(job.neighbor_interested),
        "neighbor_status": job.neighbor_status or "",
        "crew": _public_crew(_crew_entries(job)),
        "neighbor_sent_at": job.neighbor_sent_at or "",
        "neighbor_first_name": job.neighbor_first_name or "",
        "neighbor_last_name": job.neighbor_last_name or "",
        "neighbor_phone": job.neighbor_phone or "",
        "neighbor_project": job.neighbor_project or "",
        "neighbor_notes": job.neighbor_notes or "",
        "almost_done_sent_at": job.almost_done_sent_at or "",
        "almost_done_sent_by": job.almost_done_sent_by or "",
        "almost_done_how": job.almost_done_how or "",
        "completed_at": job.completed_at or "",
        "completed_by": job.completed_by or "",
        "no_cleaning": bool(getattr(job, "no_cleaning", False)),
        "pw_services": pw_services_of(job),
        "pw_custom": pw_custom_of(job),
        "pw_notes": pw_notes_of(job),
        "pw_finished_how": getattr(job, "pw_finished_how", "") or "",
        "pw_bleach_gallons": float(getattr(job, "pw_bleach_gallons", 0) or 0),
        "updated_at": job.updated_at or "",
    }


def _blockers(job: CompanyCamJob, photos: list[CompanyCamPhoto], has_sides: bool = False) -> list[str]:
    """What still has to happen before this job is properly documented.

    Shown as a checklist rather than enforced, because a crew standing in
    somebody's garden must never be locked out of saving what they have.
    """
    by_section: dict[str, int] = {}
    for p in photos:
        by_section[p.section] = by_section.get(p.section, 0) + 1

    out = []
    # HOA / commercial card (2026-12-22): only the photo leaving the job.
    from sqlalchemy.orm import object_session
    from services import hoa_card
    sess = object_session(job)
    if sess is not None and hoa_card.is_on(sess, job.lead_id):
        if not by_section.get("stain_after"):
            out.append("Leaving the job: one photo.")
        return out
    # A washing job has no scope, stain or sides: what's owed is a before and
    # an after for each service the office picked (Alan, 2026-10-19).
    if is_pw_job(job, _crew_entries(job)):
        services = pw_services_of(job)
        if not services:
            out.append("No services picked yet: the office ticks what we're washing.")
        for sec in job_pw_sections(job):
            if not by_section.get(sec["key"]):
                out.append(f"{sec['label']} photos.")
        return out
    # Alan's rule: a scope photo, or failing that a written scope. One or the
    # other is mandatory so nobody arrives not knowing the job. The sides
    # picked on the estimate count too (Alan, 2026-11-02: "we did put the
    # sides we're staining").
    if not by_section.get("fence_scope") and not (job.scope_explanation or "").strip() and not has_sides:
        out.append("Fence scope: add a photo, or write out what we're doing.")
    if not getattr(job, "no_cleaning", False):
        if not by_section.get("clean_before"):
            out.append("Before-cleaning photos: every side of the fence, plus any damage.")
        if not by_section.get("clean_after"):
            out.append("After-cleaning photos: every side.")
    if not by_section.get("stain_after"):
        out.append("After-staining photos: every side, plus any damage.")
    plan = _json_list(job.color_plan_json)
    if not plan and not (job.color or "").strip():
        out.append("No stain colour recorded — say where the customer is on colour.")
    # Not a blocker when a colour is still being chosen: that is a legitimate
    # state the cleaner resolves on site. It becomes the cleaner's action list
    # instead, which is the whole point of tracking it per area.
    if float(job.gallons_needed or 0) <= 0:
        out.append("No stain quantity yet — check the square footage.")
    return out


@router.get("/company-cam/{lead_id}/pay-history", dependencies=[Depends(crew_guard)])
def pay_history(lead_id: str, user: dict = Depends(get_current_user)):
    """Every change to anyone's pay on this job, newest first (Alan,
    2026-10-28: "keep a history in case this happens again"). Office only."""
    if not _sees_all(user):
        raise HTTPException(403, "Only the office sees pay history")
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        from services.crew_pay_history import history_for_lead
        return {"history": history_for_lead(db, lead_id)}
    finally:
        db.close()


@router.get("/company-cam/{lead_id}", dependencies=[Depends(crew_guard)])
def get_company_cam(lead_id: str, user: dict = Depends(get_current_user)):
    """The whole record. Creates it on first open and imports the scope."""
    from api.permissions import require_perm
    require_perm("company_cam")(user)
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        # A stain picked before the label carried brand and opacity (Yogi,
        # 2026-10-15): fill the label in, so "every side" names it, and let
        # gallons follow the solid/165 math unless typed in by hand.
        if job.final_stain_id:
            from database import StainInventoryItem
            item = db.query(StainInventoryItem).filter(StainInventoryItem.id == job.final_stain_id).first()
            if item and job.final_color != stain_label(item):
                job.final_color = stain_label(item)
                job.color = job.final_color
                if job.color_all_sides == "yes":
                    job.color_plan_json = json.dumps(normalize_color_plan([{"area": "Every side", "sides": estimate_sides(db, lead),
                                                                             "status": "confirmed", "colors": [job.final_color]}]))
                db.commit()
        if sync_runs_to_sides(db, job, lead):
            db.commit()
        if not job.gallons_edited and job.sqft:
            g = _gallons_now(db, job)
            if g != job.gallons_needed:
                job.gallons_needed = g
                db.commit()
        # The package they bought, filled in once if nobody picked one.
        if not job.package:
            sold = sold_package(db, lead_id)
            if sold:
                job.package = sold
                db.commit()
        _import_scope_photo(db, lead)
        age = fence_age(db, lead)
        photos = (
            db.query(CompanyCamPhoto)
            .filter(CompanyCamPhoto.lead_id == lead_id)
            .order_by(CompanyCamPhoto.section, CompanyCamPhoto.seq)
            .all()
        )
        # Some jobs show the crew only today's photos (2026-12-20); the
        # office sees them all.
        from api.job_visits import shown_to_crew, today, today_only
        if not _sees_all(user) and today_only(db, lead_id):
            day = today()
            photos = [p for p in photos if shown_to_crew(p, day)]
        grouped: dict[str, list[dict]] = {k: [] for k in SECTION_KEYS}
        for p in photos:
            grouped.setdefault(p.section, []).append(_photo_dict(p))
        return {
            "job": _job_dict(job, sqft_per_gallon(db, job), user),
            "sections": SECTIONS,
            "photos": grouped,
            "upsell_options": upsell_options(),
            "color_statuses": COLOR_STATUSES,
            "color_areas": COLOR_AREA_SUGGESTIONS,
            # What's on the shelf first, then the colours we usually use.
            "color_options": color_options(db),
            # The sides the customer bought, as the estimator last saved them.
            # The colour map lights these up; the rest stay tappable so a
            # crew can add an on-site upsell without going back to the
            # estimate.
            "estimate_sides": estimate_sides(db, lead),
            "cleaner_checklist": CLEANER_CHECKLIST,
            "stainer_checklist": STAINER_CHECKLIST,
            "almost_done_default": _almost_done_text(job, lead) if _sees_all(user) else _crew_safe(_almost_done_text(job, lead)),
            # What the cleaner has to settle on site. Derived, never stored,
            # so it cannot drift from the plan it describes.
            "cleaner_actions": _crew_safe(cleaner_color_actions(_json_list(job.color_plan_json))) if not _sees_all(user) else cleaner_color_actions(_json_list(job.color_plan_json)),
            "blockers": _blockers(job, photos, bool(estimate_sides(db, lead))),
            # How old the fence is, from the estimate (read-only here), and
            # what a gallon has covered on our jobs, overall and on fences
            # this old (Alan, 2026-10-15).
            "fence_age": age,
            "coverage": coverage_stats(db, age, job.final_stain_id or "", stained_answer(job, lead), job.wood_type or ""),
            # What a gallon of bleach cleans, and how much to bring once we've
            # learned it (Alan, 2026-10-19).
            "bleach": _bleach_payload(db, job, age),
            "stain_options": stain_options(db),
            # What the customer said on the form ("No", "Yes", "I don't
            # know"), shown until someone confirms it on site.
            "customer_previously_stained": customer_previously_stained(lead),
            "estimate_options": estimate_options(db, lead_id),
            # Crew accounts the office can put on this job.
            "crew_options": _crew_options(db) if _sees_all(user) else [],
            # Pay per person on the job: all of it for the office, yours only for crew.
            "crew_pay": _crew_pay(db, job, user),
            "measure_options": measure_options(db, lead_id),
            # Per-run, per-face measurements (confirmed jobs only).
            "runs": _runs_payload(db, job, lead),
            "customer": {
                "name": lead.contact_name or "",
                "phone": lead.contact_phone or "",
                "address": lead.address or "",
                "do_not_contact": bool(lead.do_not_contact),
            },
            # Pressure washing (Alan, 2026-10-19): every service the office
            # can tick, the before/after sections of the ticked ones, whether
            # this person gets the washing screen, and the two ways to finish.
            "pw_service_options": PW_SERVICES + [{"key": k, "label": v} for k, v in pw_custom_of(job).items()],
            "pw_sections": job_pw_sections(job),
            "pw_mode": _pw_view(job, user),
            "pw_finish_choices": PW_FINISH_CHOICES,
            # HOA / commercial card (2026-12-22): the short card and its
            # four photo steps instead of the house job's.
            "hoa_card": hoa_card.is_on(db, lead_id),
            "hoa_sections": hoa_card.SECTIONS,
        }
    finally:
        db.close()


class HoaCardBody(BaseModel):
    on: bool


@router.post("/company-cam/{lead_id}/hoa-card", dependencies=[Depends(crew_guard)])
def set_hoa_card(lead_id: str, body: HoaCardBody, user: dict = Depends(get_current_user)):
    """Office: mark a job HOA / commercial (the short card) or back to a
    house job. Photos and counts are never touched."""
    if not _sees_all(user):
        raise HTTPException(403, "Only the office changes the job type")
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        hoa_card.set_on(db, lead_id, body.on)
        db.commit()
        return {"hoa_card": hoa_card.is_on(db, lead_id)}
    finally:
        db.close()


class CompanyCamPatch(BaseModel):
    sqft: float | None = None
    # Sent with sqft by "Confirm real measurement": the traced feet and the
    # height, so the job says who confirmed it and when.
    measure_feet: float | None = None
    measure_height: float | None = None
    # Drops a manual gallon override and goes back to following the footage.
    recalc_gallons: bool | None = None
    gallons_needed: float | None = None
    package: str | None = None
    color: str | None = None
    color_confirmed: bool | None = None
    scope_explanation: str | None = None
    cleaning_notes: str | None = None
    staining_notes: str | None = None
    briefing: str | None = None
    upsells: list[str] | None = None
    upsell_notes: str | None = None
    # Dollars in, cents stored.
    final_price: float | None = None
    color_plan: list[dict] | None = None
    actual_sqft: float | None = None
    stain_gallons_used: float | None = None
    # [{"stain_id", "gallons"}]: other stains used besides the main one.
    extra_stains: list[dict] | None = None
    stain_gallons_bought: float | None = None
    bleach_gallons_used: float | None = None
    bleach_gallons_to_bring: float | None = None
    pw_bleach_gallons: float | None = None
    final_color: str | None = None
    # A Stain Inventory id, or "" to clear. Sets final_color from it.
    final_stain_id: str | None = None
    # "yes" | "no" | "" (not confirmed).
    previously_stained: str | None = None
    # "pine" | "cedar" | "other" | "" — the cleaner checks on site.
    wood_type: str | None = None
    # "yes" | "no" | "" — the chosen stain covers every side in the scope.
    color_all_sides: str | None = None
    # {"counts": {"pickets": 15, ...}, "picket_type": "pine", "post_type": "post6"}
    repairs: dict | None = None
    repair_notes: str | None = None
    # True: the cleaner agreed the exact pickets with the customer and marked them.
    pickets_marked: bool | None = None
    # The picket length measured on site, feet (6 or 8 usually). 0 = not measured.
    picket_ft: float | None = None
    # Extra repairs the customer agreed to on site (same shape as repairs).
    # Changing them un-confirms; extras_confirmed=True is "the customer said yes".
    extras: dict | None = None
    extras_confirmed: bool | None = None
    # The sides we're staining, changed from Company Cam (management view).
    # Saved on the lead, where the Estimate tab keeps them.
    fence_sides: list[str] | None = None
    cleaner_checklist: list[str] | None = None
    stainer_checklist: list[str] | None = None
    neighbor_interested: bool | None = None
    # "none" | "details" | "no_details" | ""
    neighbor_status: str | None = None
    # True: send what the crew wrote down to Alan (and make the friend a lead).
    neighbor_send: bool | None = None
    # Crew on this job (office only): usernames, or {username, date, task}
    # with task "cleaning" | "staining".
    crew: list | None = None
    # One line's pay on this job: {"username", "date", "task", "pay_type":
    # flat|hourly|included|"", "pay"}. Without date and task, every line that
    # person has on the job (older screens).
    crew_pay: dict | None = None
    neighbor_first_name: str | None = None
    neighbor_last_name: str | None = None
    neighbor_phone: str | None = None
    neighbor_project: str | None = None
    neighbor_notes: str | None = None
    no_cleaning: bool | None = None
    # Pressure-washing services on the job (office only): keys from PW_SERVICES.
    pw_services: list[str] | None = None
    # The same list with labels and a note each (Alan, 2026-10-21): a typed
    # service ("Back patio") and "all the pavers in the back" for the crew.
    pw_items: list[dict] | None = None


@router.patch("/company-cam/{lead_id}", dependencies=[Depends(crew_guard)])
def update_company_cam(
    lead_id: str, body: CompanyCamPatch, user: dict = Depends(get_current_user)
):
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        # The lines as they were, so every pay change is written down.
        pay_before = [dict(e) for e in _crew_entries(job)]

        if body.sqft is not None:
            job.sqft = max(0.0, float(body.sqft))
            job.sqft_edited = True
            # Gallons follow the area unless somebody has overridden them
            # directly — otherwise correcting the footage would silently
            # leave the crew with the old stain order.
            if not job.gallons_edited:
                job.gallons_needed = _gallons_now(db, job)
        if body.measure_feet is not None and body.measure_height is not None and body.measure_feet > 0 and body.measure_height > 0:
            job.measure_feet = float(body.measure_feet)
            job.measure_height = float(body.measure_height)
            job.sqft = round(job.measure_feet * job.measure_height)
            job.sqft_edited = True
            if not job.gallons_edited:
                job.gallons_needed = _gallons_now(db, job)
            job.measure_confirmed_at = _now()
            job.measure_confirmed_by = _actor(user)
        if body.gallons_needed is not None:
            job.gallons_needed = max(0.0, float(body.gallons_needed))
            job.gallons_edited = True
        if body.recalc_gallons:
            job.gallons_edited = False
            job.gallons_needed = _gallons_now(db, job)
        if body.final_price is not None:
            job.final_price_cents = max(0, int(round(float(body.final_price) * 100)))
        if body.color_plan is not None:
            job.color_plan_json = json.dumps(normalize_color_plan(body.color_plan))
        for field in ("actual_sqft", "stain_gallons_used",
                      "stain_gallons_bought", "bleach_gallons_used", "bleach_gallons_to_bring", "pw_bleach_gallons"):
            v = getattr(body, field)
            if v is not None:
                setattr(job, field, max(0.0, float(v)))
        if body.cleaner_checklist is not None:
            job.cleaner_checklist_json = json.dumps(
                filter_checklist(body.cleaner_checklist, "cleaner"))
        if body.stainer_checklist is not None:
            job.stainer_checklist_json = json.dumps(
                filter_checklist(body.stainer_checklist, "stainer"))
        for field in (
            "package", "color", "scope_explanation", "final_color",
            "cleaning_notes", "staining_notes", "briefing", "upsell_notes", "neighbor_notes",
            "neighbor_first_name", "neighbor_last_name", "neighbor_phone",
            "neighbor_project",
        ):
            v = getattr(body, field)
            if v is not None:
                setattr(job, field, str(v))
        for field in ("color_confirmed", "neighbor_interested"):
            v = getattr(body, field)
            if v is not None:
                setattr(job, field, bool(v))
        # Ticked straight on the flag with no status (Greg Moore, 2026-10-07:
        # Alan never heard about it). Treated as "yes, no details".
        if body.neighbor_interested and not (job.neighbor_status or "") and not job.neighbor_sent_at:
            job.neighbor_status, job.neighbor_sent_at = "no_details", _now()
            neighbor_alert_flag = "no_details"
        else:
            neighbor_alert_flag = ""
        if body.final_stain_id is not None:
            sid = body.final_stain_id.strip()
            if sid:
                from database import StainInventoryItem
                item = db.query(StainInventoryItem).filter(StainInventoryItem.id == sid).first()
                if not item:
                    raise HTTPException(400, "That stain isn't in the inventory")
                # Legacy is a solid (Alan, 2026-11-12: Oscar Chavez's Legacy
                # job got saved as Chocolate Chip semi-transparent). A
                # see-through stain on a Legacy job is a wrong tap, so it's
                # refused; if the customer really changed, the office changes
                # the package first.
                pkg = (body.package or job.package or "").strip().lower()
                if pkg == "legacy" and (item.finish_type or "") in ("semi_transparent", "transparent", "clear"):
                    raise HTTPException(400, "This is a Legacy job, so the stain is a solid. Pick the solid version of the color, or ask the office.")
                # Colour, brand and opacity, never the name alone.
                job.final_color = stain_label(item)
                job.color = job.final_color
                job.color_confirmed = True
            job.final_stain_id = sid
            # Solid covers 175 sq ft a gallon, the rest 165: gallons follow.
            if not job.gallons_edited:
                job.gallons_needed = _gallons_now(db, job)
        if body.no_cleaning is not None:
            if not _sees_all(user):
                raise HTTPException(403, "Only the office decides a fence doesn't need cleaning")
            job.no_cleaning = bool(body.no_cleaning)
        if body.pw_services is not None:
            if not _sees_all(user):
                raise HTTPException(403, "Only the office picks the services")
            job.pw_services_json = json.dumps(normalize_pw_services(body.pw_services))
        if body.pw_items is not None:
            if not _sees_all(user):
                raise HTTPException(403, "Only the office picks the services")
            set_pw_items(job, body.pw_items)
        if body.previously_stained is not None:
            v = body.previously_stained.strip().lower()
            if v not in ("yes", "no", ""):
                raise HTTPException(400, "Previously stained is yes, no, or blank")
            job.previously_stained = v
        if body.wood_type is not None:
            v = body.wood_type.strip().lower()
            if v not in ("pine", "cedar", "other", ""):
                raise HTTPException(400, "Wood is pine, cedar, other, or blank")
            job.wood_type = v
        def clean_repairs(raw: dict) -> str:
            counts = raw.get("counts") if isinstance(raw.get("counts"), dict) else {}
            clean = {}
            for k in REPAIR_KEYS:
                try:
                    n = int(counts.get(k) or 0)
                except (TypeError, ValueError):
                    n = 0
                if n < 0 or n > 2000:
                    raise HTTPException(400, f"{k} has to be between 0 and 2000")
                clean[k] = n
            prices = raw.get("prices") if isinstance(raw.get("prices"), dict) else {}
            clean_prices = {}
            for k in REPAIR_KEYS:
                try:
                    p = round(float(prices.get(k)), 2) if prices.get(k) not in (None, "") else 0
                except (TypeError, ValueError):
                    p = 0
                if p < 0 or p > 5000:
                    raise HTTPException(400, f"The price for {k} has to be between $0 and $5,000")
                if p:
                    clean_prices[k] = p
            out = {
                "counts": clean,
                "picket_type": raw.get("picket_type") if raw.get("picket_type") in ("pine", "cedar") else "pine",
                "post_type": raw.get("post_type") if raw.get("post_type") in ("post6", "post7", "post8") else "post6",
            }
            if clean_prices:
                out["prices"] = clean_prices
            if raw.get("mode") == "final":
                out["mode"] = "final"
            return json.dumps(out)
        newly_confirmed = False
        if body.extras is not None:
            v = clean_repairs(body.extras or {})
            if v != (job.extras_json or ""):
                job.extras_json = v
                job.extras_confirmed_at = ""
                job.extras_confirmed_by = ""
        if body.extras_confirmed is not None:
            if body.extras_confirmed:
                ex = _repairs(job, job.extras_json or "")
                # A final count of zero is real ("nothing needed after all");
                # an add-on with nothing in it isn't.
                if ex["mode"] != "final" and not any(ex["counts"].values()):
                    raise HTTPException(400, "Count the extra repairs first")
                newly_confirmed = not job.extras_confirmed_at
                job.extras_confirmed_at = _now()
                job.extras_confirmed_by = _actor(user)
            else:
                job.extras_confirmed_at = ""
                job.extras_confirmed_by = ""
        if body.repairs is not None:
            job.repairs_json = clean_repairs(body.repairs or {})
        if body.repair_notes is not None:
            job.repair_notes = body.repair_notes.strip()[:2000]
        if body.pickets_marked is not None:
            job.pickets_marked_at = _now() if body.pickets_marked else ""
            job.pickets_marked_by = _actor(user) if body.pickets_marked else ""
        if body.picket_ft is not None:
            try:
                pf = float(body.picket_ft)
            except (TypeError, ValueError):
                raise HTTPException(400, "Picket length has to be a number of feet")
            if pf and not 3 <= pf <= 12:
                raise HTTPException(400, "Picket length has to be between 3 and 12 ft")
            job.picket_length_ft = round(pf, 1)
        if body.crew is not None:
            if not _sees_all(user):
                raise HTTPException(403, "Only the office puts crew on a job")
            from database import User
            names = {u.username.lower(): u.username for u in db.query(User).all()}
            # The crew list comes back without pay (nobody's pay is in the
            # shared job), so keep what each person was already set to.
            old_lines = _crew_entries(job)
            # Pay stays with its line when the list is re-sent; a line that
            # changed day or task falls back to that person's pay on the same
            # task, then to any of their lines.
            old_pay = {pay_key(e): _pay_of(e) for e in old_lines}
            old_task_pay = {(e["username"], e["task"]): _pay_of(e) for e in reversed(old_lines)}
            old_any_pay = {e["username"]: _pay_of(e) for e in reversed(old_lines)}
            # The day's running order set in PM HQ stays when the profile saves.
            old_order = {(e["username"], e["date"]): e["order"] for e in _crew_entries(job)}
            old_helper = {(e["username"], e["date"]): e["helper"] for e in _crew_entries(job)}
            entries = []
            for c in body.crew:
                e = {"username": c} if isinstance(c, str) else dict(c or {})
                name = names.get(str(e.get("username") or "").lower())
                day = str(e.get("date") or "")[:10]
                task = e.get("task") if e.get("task") in CREW_TASKS else ""
                # Several days per person are allowed (PM HQ, Alan 2026-10-18:
                # clean Monday, stain Tuesday); the same day and task twice isn't.
                if not name or any(x["username"] == name and x["date"] == day and x["task"] == task for x in entries):
                    continue
                if day:
                    try:
                        datetime.strptime(day, "%Y-%m-%d")
                    except ValueError:
                        raise HTTPException(400, "The day isn't a real date")
                # The job page can mark someone a helper now (Alan, 2026-10-25:
                # "it doesn't let me add a helper there on Shelley's").
                helper = bool(e["helper"]) if "helper" in e else old_helper.get((name, day), False)
                entries.append({"username": name, "date": day, "task": task, "order": old_order.get((name, day), 0),
                                "helper": helper,
                                **(old_pay.get(f"{name}|{day}|{task}") or old_task_pay.get((name, task))
                                   or old_any_pay.get(name) or {"pay_type": "", "pay": 0.0})})
            job.crew_json = json.dumps(entries)
        if body.crew_pay is not None:
            if not _sees_all(user):
                raise HTTPException(403, "Only the office sets crew pay")
            who = str(body.crew_pay.get("username") or "").lower()
            line_day = str(body.crew_pay.get("date") or "")[:10]
            line_task = str(body.crew_pay.get("task") or "")
            one_line = "date" in body.crew_pay or "task" in body.crew_pay
            entries = _crew_entries(job)
            hits = [e for e in entries if e["username"].lower() == who
                    and (not one_line or (e["date"] == line_day and e["task"] == line_task))]
            if not hits:
                raise HTTPException(400, "Put them on the job first, then set their pay")
            pay = _pay_of(body.crew_pay)
            if pay["pay"] < 0 or pay["pay"] > 5000:
                raise HTTPException(400, "Pay has to be between $0 and $5,000")
            for hit in hits:  # one line, or (older screens) every line that person has on the job
                # A screen that doesn't send the extra keeps the one already set
                # (still flat); sending pay_extra 0 takes it off.
                keep = ({k: hit[k] for k in ("pay_extra", "pay_extra_label", "pay_extra_done") if k in hit}
                        if "pay_extra" not in body.crew_pay and pay["pay_type"] == "flat" else {})
                for k in ("pay_extra", "pay_extra_label", "pay_extra_done"):
                    hit.pop(k, None)
                hit.update(pay)
                hit.update(keep)
            job.crew_json = json.dumps(entries)
        neighbor_alert = neighbor_alert_flag
        if body.neighbor_status is not None:
            v = body.neighbor_status.strip().lower()
            if v not in ("none", "details", "no_details", ""):
                raise HTTPException(400, "Neighbour or friend is none, details, no_details or blank")
            if v != (job.neighbor_status or ""):
                job.neighbor_status = v
                job.neighbor_interested = v in ("details", "no_details")
                job.neighbor_sent_at = ""
                if v == "no_details":
                    job.neighbor_sent_at = _now()
                    neighbor_alert = "no_details"
        if body.neighbor_send:
            if not (job.neighbor_phone or "").strip() and not (job.neighbor_first_name or "").strip():
                raise HTTPException(400, "Put in at least their name or their number")
            job.neighbor_status = "details"
            job.neighbor_interested = True
            job.neighbor_sent_at = _now()
            neighbor_alert = "details"
        if body.fence_sides is not None:
            from api.permissions import require_perm
            require_perm("see_prices")(user)  # office only, not the crew
            from services.company_cam import normalize_sides
            try:
                fd = json.loads(lead.form_data or "{}") if isinstance(lead.form_data, str) else dict(lead.form_data or {})
            except (ValueError, TypeError):
                fd = {}
            fd["fence_sides"] = normalize_sides(body.fence_sides)
            lead.form_data = json.dumps(fd)
            sync_runs_to_sides(db, job, lead)
            # One stain on every side follows the new sides.
            if job.color_all_sides == "yes" and job.final_color:
                job.color_plan_json = json.dumps(normalize_color_plan([{"area": "Every side", "sides": fd["fence_sides"],
                                                                         "status": "confirmed", "colors": [job.final_color]}]))
        if body.color_all_sides is not None:
            v = body.color_all_sides.strip().lower()
            if v not in ("yes", "no", ""):
                raise HTTPException(400, "Every side is yes, no, or blank")
            job.color_all_sides = v
        # One stain on every side: the colour plan is just that, so the
        # cleaner and stainer see one confirmed row covering the scope.
        if job.color_all_sides == "yes" and job.final_color and (body.color_all_sides is not None or body.final_stain_id is not None):
            job.color_plan_json = json.dumps(normalize_color_plan([{"area": "Every side", "sides": estimate_sides(db, lead),
                                                                     "status": "confirmed", "colors": [job.final_color]}]))
        if body.upsells is not None:
            valid = {o["key"] for o in upsell_options()}
            job.upsells_json = json.dumps([u for u in body.upsells if u in valid])

        # The shelf follows the gallons the moment the crew types them, not
        # at "Job done" (Alan, 2026-11-13: Brent typed 2 gal at Courtney's and
        # the shelf still said 5). Every later change re-syncs: what this job
        # took goes back, the new amount comes off, so 3 then 3.5 = 3.5 used.
        if body.extra_stains is not None:
            job.extra_stains_json = json.dumps(clean_extra_stains(db, body.extra_stains))
        if any(v is not None for v in (
                body.stain_gallons_used, body.extra_stains, body.bleach_gallons_used, body.final_stain_id,
                body.final_color if job.stain_gallons_used else None)):
            from api.materials import apply_job_materials, reverse_job_materials
            reverse_job_materials(db, job, _actor(user))
            apply_job_materials(db, job, _actor(user))

        if body.crew is not None or body.crew_pay is not None:
            from services.crew_pay_history import record_pay_changes
            record_pay_changes(db, job.lead_id, pay_before, _crew_entries(job), _actor(user), source="job page")
        job.updated_at = _now()
        db.commit()
        if newly_confirmed:
            _extras_confirmed(db, lead, job)
        if neighbor_alert:
            _neighbor_to_alan(db, lead, job, neighbor_alert, _actor(user))
        photos = (
            db.query(CompanyCamPhoto)
            .filter(CompanyCamPhoto.lead_id == lead_id).all()
        )
        return {"job": _job_dict(job, sqft_per_gallon(db, job), user), "blockers": _blockers(job, photos, bool(estimate_sides(db, lead))),
                "estimate_sides": estimate_sides(db, lead), "crew_pay": _crew_pay(db, job, user),
                # Ticking a service or a washing day can switch the screen.
                "pw_mode": _pw_view(job, user), "pw_sections": job_pw_sections(job)}
    finally:
        db.close()


class RunsBody(BaseModel):
    # The whole list of runs (see services/job_runs.py). None = leave them.
    runs: list[dict] | None = None
    # True: the cleaner checked the measurements on site. False: un-verify.
    verify: bool | None = None
    # True: every face's product, finish and colour is settled (office only).
    confirm_finish: bool | None = None


@router.put("/company-cam/{lead_id}/runs", dependencies=[Depends(crew_guard)])
def save_runs(lead_id: str, body: RunsBody, user: dict = Depends(get_current_user)):
    """Per-run measurements on a confirmed job (Alan, 2026-11-23).

    The office traces each run once and picks the stain per face; the cleaner
    can correct lengths and heights on site and verify them, but only the
    office changes a finish. Changing a measurement un-verifies; changing a
    finish un-confirms the finish. Never touches the estimate or the price."""
    from services.job_runs import FACES, finishes_of, measurements_of, normalize_runs, stain_lookup, summarize
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        if (lead.status or "") != "closed":
            raise HTTPException(409, "Run measurements are only for a confirmed job")
        job = _get_or_create(db, lead)
        office = _sees_all(user)
        before = _runs(job)
        runs = before
        if body.runs is not None:
            runs = normalize_runs(body.runs)
            if not office:
                # The crew corrects measurements, never finishes.
                old = {r["id"]: r for r in before}
                for r in runs:
                    o = old.get(r["id"])
                    for f in FACES:
                        if o is None:
                            if r["faces"][f]["state"] == "coat":
                                raise HTTPException(403, "Only the office picks the stain for a face")
                        elif r["faces"][f] != o["faces"][f]:
                            raise HTTPException(403, "Only the office changes which faces get coated or the stain")
            if measurements_of(runs) != measurements_of(before):
                job.runs_verified_at = ""
                job.runs_verified_by = ""
            if finishes_of(runs) != finishes_of(before):
                job.runs_finish_confirmed_at = ""
                job.runs_finish_confirmed_by = ""
            job.runs_json = json.dumps(runs)
            from services.company_cam import estimate_sides
            job.runs_sides_basis = json.dumps(sorted(estimate_sides(db, lead)))
        summary = summarize(runs, stain_lookup(db)) if runs else None
        if body.verify is not None:
            if body.verify:
                if not summary or not summary["measured"]:
                    raise HTTPException(400, "Every coated run needs a length and a height before it can be verified")
                job.runs_verified_at = _now()
                job.runs_verified_by = _actor(user)
            else:
                job.runs_verified_at = ""
                job.runs_verified_by = ""
        if body.confirm_finish is not None:
            if not office:
                raise HTTPException(403, "Only the office confirms the finish")
            if body.confirm_finish:
                if not summary or summary["pending"]["faces"] or not summary["materials"]:
                    raise HTTPException(400, "Pick the stain for every coated face first")
                job.runs_finish_confirmed_at = _now()
                job.runs_finish_confirmed_by = _actor(user)
            else:
                job.runs_finish_confirmed_at = ""
                job.runs_finish_confirmed_by = ""
        # The job's footage follows the runs once every coated run is
        # measured; gallons follow only when every input is in.
        if summary and summary["measured"] and summary["total_sqft"] > 0:
            job.sqft = float(summary["total_sqft"])
            job.sqft_edited = True
        if summary and summary["ready"] and not job.gallons_edited:
            job.gallons_needed = summary["gallons_total"]
        job.updated_at = _now()
        db.commit()
        return {"runs": _runs_payload(db, job, lead), "job": _job_dict(job, sqft_per_gallon(db, job), user)}
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/color-shown", dependencies=[Depends(crew_guard)])
def mark_color_shown(lead_id: str, user: dict = Depends(get_current_user)):
    """The cleaner showed the customer the colour in person.

    Separate from `color_confirmed` on purpose: confirmed means we have a
    colour on file, shown means somebody physically held it up at the fence.
    Alan wants that done even when the colour is already confirmed.
    """
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        job.color_shown_at = _now()
        job.color_shown_by = _actor(user)
        job.updated_at = _now()
        db.commit()
        return {"job": _job_dict(job, user=user)}
    finally:
        db.close()


def _store_photo(db, lead_id: str, section: str, data: bytes, mime: str, user: dict | None, *,
                 side: str = "", note: str = "", is_damage: bool = False, uploaded_by: str | None = None,
                 taken_at: str = "", time_typed: bool = False) -> CompanyCamPhoto:
    """Adds a photo to a section, next in line. Storage first; a BLOB when it
    isn't configured, which is how local dev runs. Never lose the photo over
    a missing env var. The caller commits."""
    last = (
        db.query(CompanyCamPhoto)
        .filter(CompanyCamPhoto.lead_id == lead_id, CompanyCamPhoto.section == section)
        .order_by(CompanyCamPhoto.seq.desc())
        .first()
    )
    seq = int(last.seq or 0) + 1 if last else 1
    photo_id = str(uuid.uuid4())
    url = ""
    try:
        from services.supabase_storage import upload_image

        ext = (mime.split("/")[-1] or "jpg").replace("jpeg", "jpg")
        # No ":" in a Storage path (a job to fix is keyed "fix:<id>").
        url = upload_image(STORAGE_BUCKET, f"{lead_id.replace(':', '_')}/{section}/{photo_id}.{ext}", data, mime) or ""
    except Exception as e:
        logger.warning(f"Company Cam: Storage upload failed for {photo_id}: {e}")
    photo = CompanyCamPhoto(
        id=photo_id, lead_id=lead_id, section=section, seq=seq,
        side=side or "", note=note or "", is_damage=bool(is_damage),
        note_by=(uploaded_by or _actor(user)) if (note or "").strip() else "",
        note_at=_now() if (note or "").strip() else "",
        storage_url=url, image_data=None if url else data, has_image_data=not url,
        mime=mime, uploaded_at=_now(), uploaded_by=uploaded_by or _actor(user), taken_at=taken_at or "",
        uploaded_sub="" if uploaded_by else str((user or {}).get("sub") or ""),
        time_typed=bool(time_typed and taken_at),
    )
    db.add(photo)
    return photo


# Every picture we already hold for this customer, to drop into a section
# instead of taking a new one (Alan, 2026-10-15: "pull them all, we'll cut
# the fat later"): the scope drawing and its photo and drone view, every
# numbered drawing, and the Measure & capture shots.
def _library(db, lead: Lead) -> list[dict]:
    from database import FenceScopeVersion, LeadMeasurement

    out: list[dict] = []
    if lead.has_fence_scope_export:
        out.append({"key": "scope:export", "label": "Fence scope drawing (latest)", "group": "Fence scope"})
    if getattr(lead, "has_fence_scope_ai", False):
        out.append({"key": "scope:ai", "label": "Drone view (latest)", "group": "Fence scope"})
    if getattr(lead, "has_fence_scope_source", False):
        out.append({"key": "scope:source", "label": "Scope photo (latest)", "group": "Fence scope"})
    vers = (db.query(FenceScopeVersion).filter(FenceScopeVersion.lead_id == lead.id)
            .order_by(FenceScopeVersion.version_no.desc()).all())
    for v in vers:
        n = v.version_no
        if v.mms_mime:
            out.append({"key": f"ver:{v.id}:drawing", "label": f"Drawing {n}" + (" (sent)" if v.sent_at else ""), "group": "Numbered drawings"})
        if v.ai_mime:
            out.append({"key": f"ver:{v.id}:ai", "label": f"Drawing {n} drone view", "group": "Numbered drawings"})
        if v.source_mime:
            out.append({"key": f"ver:{v.id}:source", "label": f"Drawing {n} photo", "group": "Numbered drawings"})
    for m in (db.query(LeadMeasurement).filter(LeadMeasurement.lead_id == lead.id, LeadMeasurement.has_image.is_(True))
              .order_by(LeadMeasurement.seq).all()):
        out.append({"key": f"meas:{m.id}", "label": m.label or f"Measure & capture · Photo {m.seq}", "group": "Measure & capture"})
    if getattr(lead, "has_measurement_image", False):
        out.append({"key": "lead:measurement", "label": "Measurement photo", "group": "Measure & capture"})
    return out


def _library_image(db, lead: Lead, key: str) -> tuple[bytes, str]:
    from database import FenceScopeVersion, LeadMeasurement

    data, mime = None, "image/png"
    if key == "scope:export":
        data, mime = lead.fence_scope_export_image, lead.fence_scope_export_mime
    elif key == "scope:ai":
        data, mime = lead.fence_scope_ai_image, lead.fence_scope_ai_mime
    elif key == "scope:source":
        data, mime = lead.fence_scope_source_image, lead.fence_scope_source_mime
    elif key == "lead:measurement":
        data, mime = lead.measurement_image_data, lead.measurement_mime
    elif key.startswith("ver:"):
        parts = key.split(":")
        v = db.query(FenceScopeVersion).filter(FenceScopeVersion.id == parts[1], FenceScopeVersion.lead_id == lead.id).first() if len(parts) == 3 else None
        if v:
            data, mime = {"drawing": (v.mms_image, v.mms_mime), "ai": (v.ai_image, v.ai_mime),
                          "source": (v.source_image, v.source_mime)}.get(parts[2], (None, ""))
    elif key.startswith("meas:"):
        m = db.query(LeadMeasurement).filter(LeadMeasurement.id == key[5:], LeadMeasurement.lead_id == lead.id).first()
        if m:
            data, mime = m.image_data, m.mime
    if not data:
        raise HTTPException(404, "That picture isn't there any more")
    return bytes(data), mime or "image/png"


@router.get("/company-cam/{lead_id}/library", dependencies=[Depends(crew_guard)])
def photo_library(lead_id: str, user: dict = Depends(get_current_user)):
    del user
    db = get_db()
    try:
        return _library(db, _lead_or_404(db, lead_id))
    finally:
        db.close()


@router.get("/company-cam/{lead_id}/library/image", dependencies=[Depends(crew_guard)])
def photo_library_image(lead_id: str, key: str, user: dict = Depends(get_current_user)):
    del user
    db = get_db()
    try:
        data, mime = _library_image(db, _lead_or_404(db, lead_id), key)
        return Response(content=data, media_type=mime, headers={"Cache-Control": "private, max-age=300"})
    finally:
        db.close()


class FromLibraryBody(BaseModel):
    key: str
    section: str


@router.post("/company-cam/{lead_id}/photos/from-library", dependencies=[Depends(crew_guard)])
def photo_from_library(lead_id: str, body: FromLibraryBody, user: dict = Depends(get_current_user)):
    if not valid_section(body.section):
        raise HTTPException(400, f"Unknown section. Expected one of: {', '.join(SECTION_KEYS)}, or a washing service's before/after")
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        label = next((i["label"] for i in _library(db, lead) if i["key"] == body.key), "")
        data, mime = _library_image(db, lead, body.key)
        photo = _store_photo(db, lead_id, body.section, data, mime, user, note=label)
        db.commit()
        return _photo_dict(photo)
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/photos", dependencies=[Depends(crew_guard)])
async def upload_photo(
    lead_id: str,
    file: UploadFile = File(...),
    section: str = Form(...),
    side: str = Form(""),
    note: str = Form(""),
    is_damage: bool = Form(False),
    taken_at: str = Form(""),
    time_typed: bool = Form(False),
    user: dict = Depends(get_current_user),
):
    if not valid_section(section):
        raise HTTPException(400, f"Unknown section. Expected one of: {', '.join(SECTION_KEYS)}, or a washing service's before/after")
    data = await file.read()
    if not data:
        raise HTTPException(400, "That file was empty")
    if len(data) > MAX_PHOTO_BYTES:
        raise HTTPException(400, f"Photo is over {MAX_PHOTO_BYTES // (1024*1024)}MB")

    typed = time_typed is True   # a Form default when called directly
    db = get_db()
    try:
        _lead_or_404(db, lead_id)
        photo = _store_photo(db, lead_id, section, data, file.content_type or "image/jpeg", user,
                             side=side, note=note, is_damage=is_damage,
                             taken_at=_taken_at_typed(taken_at) if typed else _taken_at(taken_at, datetime.now(timezone.utc)),
                             time_typed=typed)
        db.commit()
        return _photo_dict(photo)
    finally:
        db.close()


class PhotoPatch(BaseModel):
    side: str | None = None
    note: str | None = None
    is_damage: bool | None = None
    customer_hidden: bool | None = None
    customer_shown: bool | None = None
    # {"x","y","w","h"} as fractions, or {} to show the whole photo again.
    customer_crop: dict | None = None


@router.patch("/company-cam/{lead_id}/photos/{photo_id}", dependencies=[Depends(crew_guard)])
def update_photo(
    lead_id: str, photo_id: str, body: PhotoPatch,
    user: dict = Depends(get_current_user),
):
    db = get_db()
    try:
        p = (
            db.query(CompanyCamPhoto)
            .filter(CompanyCamPhoto.id == photo_id, CompanyCamPhoto.lead_id == lead_id)
            .first()
        )
        if not p:
            raise HTTPException(404, "Photo not found")
        if body.side is not None:
            p.side = str(body.side)
        if body.note is not None and str(body.note) != (p.note or ""):
            p.note = str(body.note)[:1000]
            p.note_by = _actor(user) if p.note.strip() else ""
            p.note_at = _now() if p.note.strip() else ""
        if body.is_damage is not None:
            p.is_damage = bool(body.is_damage)
        if body.customer_hidden is not None:
            p.customer_hidden = bool(body.customer_hidden)
        if body.customer_shown is not None:
            p.customer_shown = bool(body.customer_shown)
        if body.customer_crop is not None:
            from services.photo_crop import clean_crop
            p.customer_crop = clean_crop(body.customer_crop)
        db.commit()
        return _photo_dict(p)
    finally:
        db.close()


@router.get("/company-cam/{lead_id}/photos/{photo_id}/image", dependencies=[Depends(crew_guard)])
def get_photo_image(lead_id: str, photo_id: str, user: dict = Depends(get_current_user)):
    """Serves the fallback bytes. Storage-backed photos never reach here."""
    db = get_db()
    try:
        p = (
            db.query(CompanyCamPhoto)
            .filter(CompanyCamPhoto.id == photo_id, CompanyCamPhoto.lead_id == lead_id)
            .first()
        )
        if not p or not p.image_data:
            raise HTTPException(404, "No image stored for this photo")
        # A photo never changes under its id, so the browser can keep it.
        return Response(content=p.image_data, media_type=p.mime or "image/jpeg", headers=_PHOTO_CACHE)
    finally:
        db.close()


# Fence Photos → By customer opened in ~30 s (Alan, 2026-12-04, Krista Patton:
# 32 photos, 27 MB, every grid square pulling the full original). The grid now
# asks for a small preview; the full photo loads only when one is tapped.
_PHOTO_CACHE = {"Cache-Control": "private, max-age=2592000, immutable"}
_THUMB_SIDE = 480
_THUMB_MAX = 1500  # ~40 KB each → ~60 MB at most in memory
_thumbs: "OrderedDict[str, bytes]" = OrderedDict()
_thumbs_lock = threading.Lock()


def make_thumb(data: bytes, side: int = _THUMB_SIDE) -> bytes | None:
    """A small upright JPEG of a photo; None when the bytes aren't an image."""
    from io import BytesIO
    from PIL import Image, ImageOps
    try:
        try:
            import pillow_heif  # iPhone HEIC; optional
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        im = Image.open(BytesIO(data))
        im = ImageOps.exif_transpose(im)
        im.thumbnail((side, side))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        out = BytesIO()
        im.save(out, "JPEG", quality=72, optimize=True)
        return out.getvalue()
    except Exception:
        logger.warning("thumbnail failed", exc_info=True)
        return None


@router.get("/company-cam/{lead_id}/photos/{photo_id}/thumb", dependencies=[Depends(crew_guard)])
def get_photo_thumb(lead_id: str, photo_id: str, user: dict = Depends(get_current_user)):
    """A small preview of a stored photo, for photo grids."""
    key = f"{lead_id}/{photo_id}"
    with _thumbs_lock:
        hit = _thumbs.get(key)
        if hit is not None:
            _thumbs.move_to_end(key)
    if hit is None:
        db = get_db()
        try:
            p = (
                db.query(CompanyCamPhoto)
                .filter(CompanyCamPhoto.id == photo_id, CompanyCamPhoto.lead_id == lead_id)
                .first()
            )
            if not p or not p.image_data:
                raise HTTPException(404, "No image stored for this photo")
            data, mime = p.image_data, p.mime or "image/jpeg"
        finally:
            db.close()
        hit = make_thumb(data)
        if hit is None:  # not something Pillow can read: send the original
            return Response(content=data, media_type=mime, headers=_PHOTO_CACHE)
        with _thumbs_lock:
            _thumbs[key] = hit
            while len(_thumbs) > _THUMB_MAX:
                _thumbs.popitem(last=False)
    return Response(content=hit, media_type="image/jpeg", headers=_PHOTO_CACHE)


@router.get("/public/job-photo/{name}")
def public_job_photo(name: str):
    """One finished-fence photo by its id, for a "here's one near you" text
    (Alan, 2026-11-02). Only after photos; nothing else about the customer
    rides along, and the id can't be guessed. Ends in .jpg so phones show it."""
    from fastapi.responses import RedirectResponse
    photo_id = name[:-4] if name.lower().endswith(".jpg") else name
    db = get_db()
    try:
        p = db.query(CompanyCamPhoto).filter(CompanyCamPhoto.id == photo_id).first()
        if not p or not (p.section or "").endswith("_after"):
            raise HTTPException(404, "No such photo")
        if p.storage_url:
            return RedirectResponse(p.storage_url)
        if not p.image_data:
            raise HTTPException(404, "No such photo")
        return Response(content=p.image_data, media_type=p.mime or "image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
    finally:
        db.close()


@router.get("/public/example-photo/{name}")
def public_example_photo(name: str):
    """One piggy bank picture for a follow-up text. Only a photo that an
    APPROVED example uses is ever served; sized down for a picture text.
    Nothing else about the customer rides along."""
    from fastapi.responses import RedirectResponse
    from services import project_examples as pe
    photo_id = name[:-4] if name.lower().endswith(".jpg") else name
    db = get_db()
    try:
        if not pe.photo_is_public(db, photo_id):
            raise HTTPException(404, "No such photo")
        p = db.query(CompanyCamPhoto).filter(CompanyCamPhoto.id == photo_id).first()
        if p is None:
            raise HTTPException(404, "No such photo")
        if p.image_data:
            data = make_thumb(p.image_data, side=1600) or p.image_data
            return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=86400"})
        if p.storage_url:
            return RedirectResponse(p.storage_url)
        raise HTTPException(404, "No such photo")
    finally:
        db.close()


@router.delete("/company-cam/{lead_id}/photos/{photo_id}", dependencies=[Depends(crew_guard)])
def delete_photo(lead_id: str, photo_id: str, user: dict = Depends(get_current_user)):
    db = get_db()
    try:
        p = (
            db.query(CompanyCamPhoto)
            .filter(CompanyCamPhoto.id == photo_id, CompanyCamPhoto.lead_id == lead_id)
            .first()
        )
        if not p:
            raise HTTPException(404, "Photo not found")
        db.delete(p)
        db.commit()
        return {"ok": True, "deleted": photo_id}
    finally:
        db.close()


# The text the crew fires when they're nearly done. Fixed wording, like the
# review SMS, so it's auditable and consistent whoever presses it.
# Texted from the crew's own phone, so it says who it's from (Alan,
# 2026-10-15: they copy it into their own texts, not through GHL).
def _almost_done_text(job, lead) -> str:
    """The washing crew's text talks about the washing, not a fence (Alan,
    2026-10-19)."""
    tpl = PW_ALMOST_DONE_TEMPLATE if job is not None and is_pw_job(job, _crew_entries(job)) else ALMOST_DONE_TEMPLATE
    return tpl.format(first_name=_first_name(lead.contact_name))


PW_ALMOST_DONE_TEMPLATE = (
    "Hey {first_name}, this is the crew from Sterling. We're almost finished "
    "with your pressure washing and will be heading out shortly. If you're "
    "home, come take a look and make sure you're completely happy with "
    "everything. If you're not home, just reply and I'll send you photos of "
    "everything before we go."
)

ALMOST_DONE_TEMPLATE = (
    "Hey {first_name}, this is the crew from Sterling Fence Staining. We're "
    "almost finished with your fence and will be heading out shortly. If "
    "you're home, come take a look and make sure you're completely happy "
    "with everything. If you're not home, just reply and I'll send you "
    "videos of the finished fence before we go."
)


def _first_name(name: str | None) -> str:
    n = (name or "").strip()
    return n.split()[0] if n else "there"


class AlmostDoneBody(BaseModel):
    """An edited message. Blank falls back to the template."""
    message: str | None = None


@router.post("/company-cam/{lead_id}/almost-done", dependencies=[Depends(crew_guard)])
def send_almost_done(
    lead_id: str,
    body: AlmostDoneBody | None = None,
    user: dict = Depends(get_current_user),
):
    """Tell the customer we're 20-30 minutes out from finishing.

    The point is to catch them while the crew is still on site, so a problem
    gets fixed then and there instead of becoming a callback.
    """
    from services import ghl
    from services.activity_log import log_event

    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)

        # Last gate before a message leaves. Checked here rather than trusted
        # to the button being disabled — the same rule as fence_scope.py:839.
        if lead.do_not_contact:
            raise HTTPException(
                400, "This customer asked not to be contacted, so nothing was sent."
            )
        if not lead.ghl_contact_id:
            raise HTTPException(400, "No GHL contact id on this lead")
        if not lead.contact_phone:
            raise HTTPException(400, "No phone number on this lead")
        # Sent once per job. A crew refreshing the page must not text the
        # customer twice; clearing it is a deliberate act.
        if (job.almost_done_sent_at or "").strip():
            raise HTTPException(
                400,
                f"Already sent at {job.almost_done_sent_at[:16].replace('T', ' ')} UTC "
                f"by {job.almost_done_sent_by or 'someone'}.",
            )

        # The crew edits the wording for the customer in front of them, so
        # whatever they approved is what gets sent. Length-capped: a single
        # SMS segment is 160 chars and GHL will split beyond that, but the
        # template is already longer than one segment, so the cap only exists
        # to stop a runaway paste.
        edited = (body.message or "").strip() if body else ""
        message = edited[:900] or _almost_done_text(job, lead)
        ok = ghl.send_sms(
            lead.ghl_contact_id, message, location_id=lead.ghl_location_id or None
        )
        if not ok:
            err = ghl.last_send_error() if hasattr(ghl, "last_send_error") else "unknown"
            log_event(lead_id, "almost_done_sms_failed",
                      f"Almost-done SMS failed: {err}", {"actor": _actor(user)})
            raise HTTPException(502, f"GHL send failed: {err}")

        job.almost_done_sent_at = _now()
        job.almost_done_sent_by = _actor(user)
        job.almost_done_how = "ghl"
        job.updated_at = _now()
        db.commit()
        log_event(lead_id, "almost_done_sms_sent",
                  "Told the customer we're almost finished",
                  {"actor": _actor(user), "edited": bool(edited)})
        return {"ok": True, "message": message, "job": _job_dict(job, user=user)}
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/almost-done/reset", dependencies=[Depends(crew_guard)])
def reset_almost_done(lead_id: str, user: dict = Depends(get_current_user)):
    """Clear the send lock — for a genuine second visit, or a misfire."""
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        job.almost_done_sent_at = ""
        job.almost_done_sent_by = ""
        job.almost_done_how = ""
        job.updated_at = _now()
        db.commit()
        return {"job": _job_dict(job, user=user)}
    finally:
        db.close()


def _extras_confirmed(db, lead: Lead, job: CompanyCamJob) -> None:
    """The customer said yes to extra repairs on site: the calendar event
    shows them and Alan is told to add them to the invoice. Never raises."""
    from services.company_cam import site_extras
    from services.after_pay_hooks import alert_alan, money
    ex = site_extras(job)
    if not ex["lines"]:
        return
    counted = [l for l in ex["lines"] if l["qty"] > 0 and l["unit_cents"] > 0]
    what = "; ".join(f"{l['qty']} × {l['name']} @ {money(l['unit_cents'] / 100)}" for l in counted) or "no repairs needed"
    try:
        from api.booking import _active, sync_calendar
        b = _active(db, lead.id)
        if b is not None:
            sync_calendar(db, lead, b)
    except Exception as e:  # noqa: BLE001
        logger.warning("extras: calendar update failed for %s: %s", lead.id, e)
    try:
        if ex.get("final"):
            diff = ex["total_cents"]
            change = ("no change to their bill" if not diff else
                      f"their bill goes UP {money(diff / 100)}" if diff > 0 else f"their bill goes DOWN {money(-diff / 100)}")
            low = f" ⚠ Priced below what was agreed: {', '.join(ex['below'])}." if ex.get("below") else ""
            alert_alan(f"{lead.contact_name or 'A customer'}: {job.extras_confirmed_by or 'the crew'} counted the repairs on site "
                       f"with the customer: {what} = {money(ex['final_cents'] / 100)}. Agreed on the phone: {money(ex['planned_cents'] / 100)}, "
                       f"so {change}.{low} It's ready on their invoice (Payment links).")
        else:
            alert_alan(f"{lead.contact_name or 'A customer'} agreed on site to {what} = {money(ex['total_cents'] / 100)}. "
                       f"Confirmed by {job.extras_confirmed_by or 'the crew'}. It's ready to add on their invoice (Payment links).")
    except Exception as e:  # noqa: BLE001
        logger.warning("extras: alert failed for %s: %s", lead.id, e)


def _neighbor_to_alan(db, lead: Lead, job: CompanyCamJob, kind: str, who: str) -> None:
    """Someone else wants a quote. With details, the friend becomes a lead
    marked as referred by this customer (no automatic text: the friend never
    said yes to one). Without, Alan is told to ask the customer. Never raises."""
    from services.after_pay_hooks import alert_alan
    name = lead.contact_name or "A customer"
    try:
        if kind == "no_details":
            alert_alan(f"{name} mentioned a neighbour or friend who wants a quote, but {who or 'the crew'} didn't get their info. "
                       f"Call {name} ({lead.contact_phone or 'no number'}) and ask who it is.")
            return
        friend = f"{job.neighbor_first_name or ''} {job.neighbor_last_name or ''}".strip() or "Someone"
        phone = (job.neighbor_phone or "").strip()
        if phone:
            from database import ReferralClaim
            from services import referrals
            code = referrals.code_for(db, lead)
            new = referrals.make_lead(db, lead, code, friend, phone, "")
            db.add(ReferralClaim(id=str(uuid.uuid4()), code=code, referrer_lead_id=lead.id, lead_id=new.id,
                                 name=friend, phone=phone, address="", created_at=_now()))
            db.commit()
        alert_alan(f"{name}'s {('neighbour or friend')} wants a quote: {friend}, {phone or 'no number'}"
                   + (f", wants: {job.neighbor_project}" if job.neighbor_project else "")
                   + (f". Note: {job.neighbor_notes}" if job.neighbor_notes else "")
                   + f". From {who or 'the crew'}." + (" They're in Contacts under Referrals." if phone else ""))
    except Exception as e:  # noqa: BLE001
        logger.warning("neighbour alert failed for %s: %s", lead.id, e)


class AlmostDoneMarkBody(BaseModel):
    how: str  # "walked" | "texted"


@router.post("/company-cam/{lead_id}/almost-done/mark", dependencies=[Depends(crew_guard)])
def mark_almost_done(lead_id: str, body: AlmostDoneMarkBody, user: dict = Depends(get_current_user)):
    """The crew walked it with the customer, or texted them from their own
    phone. Nothing is sent from here."""
    how = (body.how or "").strip().lower()
    if how not in ("walked", "texted"):
        raise HTTPException(400, "How is walked or texted")
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        job.almost_done_sent_at = _now()
        job.almost_done_sent_by = _actor(user)
        job.almost_done_how = how
        job.updated_at = _now()
        db.commit()
        return {"job": _job_dict(job, user=user)}
    finally:
        db.close()


def last_after_photo_at(db, lead_id: str) -> str:
    """When the crew uploaded their last after photo on this job ("" if none).
    After photos mean finished (Alan): the crew often skips "I'm finished"."""
    from sqlalchemy import func
    return db.query(func.max(CompanyCamPhoto.uploaded_at)).filter(
        CompanyCamPhoto.lead_id == lead_id, CompanyCamPhoto.section.like("%\\_after", escape="\\")).scalar() or ""


class DoneBody(BaseModel):
    # Pressure washing: "home_happy" | "called_sent_photos" (PW_FINISH_CHOICES).
    how: str | None = None


@router.post("/company-cam/{lead_id}/done", dependencies=[Depends(crew_guard)])
def mark_job_done(lead_id: str, body: DoneBody | None = None, user: dict = Depends(get_current_user)):
    """The crew is finished and packing up (Alan, 2026-10-16). Ticks "Job
    done" on the customer journey and tells Alan the invoice can go.

    On a pressure-washing job "I'm finished" first asks how the customer
    signed off (Alan, 2026-10-19): home and happy, or called and sent photos
    of everything. Required there, and kept with the stamp."""
    from services.activity_log import log_event
    how = ((body.how if body else None) or "").strip()
    if how and how not in PW_FINISH_KEYS:
        raise HTTPException(400, "Finished how? Customer home and happy, or called and sent photos")
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        if not job.completed_at and not how and _pw_view(job, user):
            raise HTTPException(400, "Say how the customer signed off first: home and happy, or called and sent photos")
        if not job.completed_at:
            job.completed_at = _now()
            # Marked from the office after the fact (Alan, 2026-11-12): the job
            # finished when the crew took their last after photo, not when
            # someone in the office clicked.
            if (user or {}).get("role") in ("admin", "va"):
                last = last_after_photo_at(db, lead_id)
                if last:
                    job.completed_at = last
            job.completed_by = _actor(user)
            job.pw_finished_how = how
            job.updated_at = _now()
            # The stain and bleach used come off the shelf, priced at the
            # running average cost (Alan, 2026-10-19).
            try:
                from api.materials import apply_job_materials
                apply_job_materials(db, job, job.completed_by)
            except Exception as e:  # noqa: BLE001 — never block "Job done" on costing
                logger.warning("job done: materials not logged for %s: %s", lead_id, e)
            db.commit()
            log_event(lead_id, "company_cam_job_done", f"Job done, marked by {job.completed_by}",
                      {"actor": job.completed_by})
            try:
                # Alan and Olga: it's in the Invoice Queue's Ready for invoice
                # now, with what's left to collect (Alan, 2026-10-23).
                from api.invoice_queue import alert_ready
                note = ""
                if how:
                    note = next(c["label"] for c in PW_FINISH_CHOICES if c["key"] == how) + "."
                elif job.stain_gallons_used:
                    note = f"Used {job.stain_gallons_used:g} gallons of stain."
                alert_ready(lead_id, note, "pressure washing" if how else "fence", db=db)
            except Exception as e:  # noqa: BLE001
                logger.warning("job done: alert failed for %s: %s", lead_id, e)
        photos = db.query(CompanyCamPhoto).filter(CompanyCamPhoto.lead_id == lead_id).all()
        return {"job": _job_dict(job, user=user), "blockers": _blockers(job, photos, bool(estimate_sides(db, lead)))}
    finally:
        db.close()


@router.post("/company-cam/{lead_id}/done/reset", dependencies=[Depends(crew_guard)])
def reset_job_done(lead_id: str, user: dict = Depends(get_current_user)):
    """Undo a "Job done" tapped by mistake."""
    db = get_db()
    try:
        lead = _lead_or_404(db, lead_id)
        job = _get_or_create(db, lead)
        job.completed_at = ""
        job.completed_by = ""
        job.pw_finished_how = ""
        from api.materials import reverse_job_materials
        reverse_job_materials(db, job, _actor(user))
        job.updated_at = _now()
        db.commit()
        return {"job": _job_dict(job, user=user)}
    finally:
        db.close()


@router.get("/company-cam-jobs")
def company_cam_jobs(q: str = "", user: dict = Depends(get_current_user)):
    """The crew's Company Cam list (Alan, 2026-10-15): customers with a
    booked day or a Company Cam record, soonest first, or any customer by
    name or address. Names, addresses and days only; no prices."""
    from api.permissions import require_perm
    require_perm("company_cam")(user)
    from database import Booking
    db = get_db()
    try:
        out: dict[str, dict] = {}
        term = (q or "").strip()
        if term:
            like = f"%{term}%"
            for lead in (db.query(Lead).filter((Lead.contact_name.ilike(like)) | (Lead.address.ilike(like)))
                         .order_by(Lead.created_at.desc()).limit(25).all()):
                out[lead.id] = {"lead_id": lead.id, "name": lead.contact_name or "", "address": lead.address or "", "date": ""}
        else:
            for b in db.query(Booking).filter(Booking.status != "cancelled").all():
                out.setdefault(b.lead_id, {"lead_id": b.lead_id, "date": b.date})
            for j in db.query(CompanyCamJob).order_by(CompanyCamJob.updated_at.desc()).limit(60).all():
                out.setdefault(j.lead_id, {"lead_id": j.lead_id, "date": ""})
            leads = {l.id: l for l in db.query(Lead).filter(Lead.id.in_(list(out))).all()} if out else {}
            for lid, row in list(out.items()):
                lead = leads.get(lid)
                if not lead:
                    out.pop(lid)
                    continue
                row.update({"name": lead.contact_name or "", "address": lead.address or ""})
        if not _sees_all(user):
            me = (user.get("sub") or "").lower()
            mine: dict[str, list[dict]] = {}
            for j in db.query(CompanyCamJob).all():
                for e in _crew_entries(j):
                    if e["username"].lower() == me:
                        mine.setdefault(j.lead_id, []).append(e)
            out = {k: v for k, v in out.items() if k in mine}
            if not term:
                for lid in set(mine) - set(out):
                    lead = db.query(Lead).filter(Lead.id == lid).first()
                    if lead:
                        out[lid] = {"lead_id": lid, "name": lead.contact_name or "", "address": lead.address or "", "date": ""}
            # The crew's own day and task, one row per day they're on the job
            # (clean Monday, stain Tuesday = two rows), with their own pay
            # (flat or hourly, never the job's price).
            rows = []
            jobs_by_lead = {j.lead_id: j for j in db.query(CompanyCamJob).filter(CompanyCamJob.lead_id.in_(list(mine))).all()} if mine else {}
            for lid, row in out.items():
                for e in mine[lid]:
                    extra, extra_label = extra_of(e)
                    rows.append({**row, "date": e["date"] or row.get("date", ""), "task": e["task"],
                                 "order": effective_order(_crew_entries(jobs_by_lead.get(lid)), e),
                                 "pay_type": e["pay_type"], "pay": e["pay"],
                                 **({"pay_extra": extra, "pay_extra_label": extra_label,
                                     "pay_extra_earned": extra_earned(db, lid, e)} if extra else {})})
            # Stops that aren't a customer (Alan, 2026-12-13: Inventory, $20).
            from api.crew_tasks import tasks_between
            for t in tasks_between(db, "0000-00-00", "9999-99-99", me):
                rows.append({"lead_id": "", "name": t.title or "", "address": "", "date": t.work_date,
                             "task": "other", "task_id": t.id, "task_note": t.note or "",
                             "task_done": bool(t.done_at), "order": t.sort_order or 0,
                             "pay_type": "flat" if (t.pay or 0) > 0 else "", "pay": round(float(t.pay or 0), 2)})
            # Their jobs to fix (Alan, 2026-11-02: a customer's trash-wood pickup never
            # showed on Jose's calendar; fix jobs only lived on PM HQ). An
            # open one on a day that went by, or with no day, shows today
            # until it's done: "stop by on the way".
            from database import FixJob
            from api.job_visits import today as houston_today
            day0 = houston_today()
            for f in db.query(FixJob).filter(FixJob.done_at == "").all():
                if (f.username or "").lower() != me:
                    continue
                lead = db.query(Lead).filter(Lead.id == f.lead_id).first() if f.lead_id else None
                rows.append({"lead_id": f.lead_id or "", "name": (lead.contact_name if lead else "") or f.name or "",
                             "address": (lead.address if lead else "") or "",
                             "date": f.date if f.date and f.date >= day0 else day0, "task": "fix",
                             "fix_id": f.id, "fix_note": f.description or "", "any_day": not f.date,
                             # After the day's jobs: a stop on the way, never first.
                             "order": 1000, "pay_type": "", "pay": 0.0})
        else:
            rows = list(out.values())
        # Within a day, the order the office set in PM HQ (unset ones last).
        rows.sort(key=lambda r: (r["date"] == "", r["date"] or "", r.get("order") or 999, r["name"].lower()))
        return rows
    finally:
        db.close()


@router.get("/stain-coverage")
def stain_coverage(user: dict = Depends(get_current_user)):
    """The coverage file: sq ft a gallon for each stain, fence age and prior
    stain, from every finished job with gallons recorded."""
    del user
    from services.company_cam import coverage_file
    db = get_db()
    try:
        return coverage_file(db)
    finally:
        db.close()
