"""Project examples: the content piggy bank (Phase 2D, 2026-12-02).

Finished jobs written down in PUBLIC-SAFE terms so reps and follow-up texts
can say "we just did a cedar fence in <area>, Signature, Desert Tan" without
anyone inventing a job. Rules:

  * Only rows a person approved (approved_for_public) are ever returned by
    find_examples() or rendered into a template.
  * Only PUBLIC_FIELDS leave this module: area (neighbourhood/city/zip),
    wood, age, color, brand, package, scope, sq ft, completion date, repairs,
    photo/video references. Never a name, street address, phone, email, lead
    or job id, or an exact price. The price band is included only when
    sales_flags `project_examples_price_band_on` is on.
  * {{project_example}} in a follow-up step resolves to one approved example
    (services/followup_engine step 3c). With `project_examples_on` off, or no
    approved example, the step is SKIPPED, never sent with a blank or made-up
    example.
  * Facts carry a source per field (recorded | unknown); nothing is guessed.
  * Nothing is imported from production; staff add rows by hand.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

PUBLIC_FIELDS = ("id", "neighbourhood", "city", "zip_code", "wood_type", "fence_age", "stain_color",
                 "stain_brand", "package", "scope", "sqft", "completed_on", "repairs", "assets")
PRICE_FIELD = "price_band"
EDITABLE_FIELDS = ("job_id", "lead_id", "neighbourhood", "city", "zip_code", "wood_type", "fence_age",
                   "stain_color", "stain_brand", "package", "scope", "sqft", "price_band", "completed_on",
                   "repairs")
SOURCES = ("recorded", "unknown")
PACKAGES = ("essential", "signature", "legacy")

# Something that looks like a street address ("123 Oak St"), a phone or an
# email must never sit in a public field.
_STREETISH = re.compile(r"\b\d{2,6}\s+[A-Za-z]")
_PHONEISH = re.compile(r"\d{3}\D{0,2}\d{3}\D{0,2}\d{4}")
_EMAILISH = re.compile(r"\S+@\S+")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _flag(db, key: str) -> bool:
    from services import sales_flags
    return sales_flags.is_on(db, key)


def _clean(field: str, value):
    if value is None:
        return None if field == "sqft" else ""
    if field == "sqft":
        try:
            v = float(value)
        except (TypeError, ValueError):
            raise ValueError("sqft must be a number")
        return v if v > 0 else None
    v = str(value).strip()[:300]
    if field in ("neighbourhood", "city", "scope", "repairs", "wood_type", "stain_color", "stain_brand"):
        if _STREETISH.search(v) or _PHONEISH.search(v) or _EMAILISH.search(v):
            raise ValueError(f"{field} looks like it holds an address, phone or email; keep it to the area only")
    if field == "zip_code" and v and not re.fullmatch(r"\d{5}", v):
        raise ValueError("zip_code is 5 digits")
    if field == "package" and v:
        v = v.lower()
        if v not in PACKAGES:
            raise ValueError(f"package is one of {PACKAGES}")
    return v


def upsert(db, data: dict, *, actor: str, example_id: str = "", commit: bool = True):
    """Create or edit an example. Editing an approved example un-approves
    it: a changed fact needs a fresh look before it is public again."""
    from database import ProjectExample
    row = db.query(ProjectExample).filter(ProjectExample.id == example_id).first() if example_id else None
    now = _now()
    if row is None:
        row = ProjectExample(id=str(uuid.uuid4()), created_by=actor or "", created_at=now, assets_json="[]",
                             facts_source_json="{}")
        db.add(row)
    changed = False
    for f in EDITABLE_FIELDS:
        if f in data:
            val = _clean(f, data[f]) if f not in ("job_id", "lead_id") else str(data[f] or "")
            if getattr(row, f) != val:
                setattr(row, f, val)
                changed = True
    if "assets" in data:
        assets = []
        for a in data.get("assets") or []:
            kind = str((a or {}).get("kind") or "").lower()
            ref = str((a or {}).get("ref") or "").strip()
            if kind in ("photo", "video") and ref:
                assets.append({"kind": kind, "ref": ref[:500]})
        row.assets_json = json.dumps(assets)
        changed = True
    sources = json.loads(row.facts_source_json or "{}")
    for f, src in (data.get("sources") or {}).items():
        if f in EDITABLE_FIELDS and src in SOURCES:
            sources[f] = src
    # Anything with no value is 'unknown', whatever was claimed.
    for f in EDITABLE_FIELDS:
        if f in ("job_id", "lead_id"):
            continue
        if getattr(row, f) in (None, ""):
            sources[f] = "unknown"
        else:
            sources.setdefault(f, "unknown")
    row.facts_source_json = json.dumps(sources, sort_keys=True)
    if changed and row.approved_for_public:
        row.approved_for_public = False
        row.approved_by = ""
        row.approved_at = ""
    row.updated_at = now
    db.flush()
    if commit:
        db.commit()
    return row


def approve(db, example_id: str, *, actor: str, approved: bool = True, commit: bool = True):
    from database import ProjectExample
    row = db.query(ProjectExample).filter(ProjectExample.id == example_id).first()
    if row is None:
        raise ValueError("No such example")
    if approved and not (row.city or row.neighbourhood or row.zip_code):
        raise ValueError("Give the example an area (neighbourhood, city or zip) before approving it")
    row.approved_for_public = bool(approved)
    row.approved_by = actor if approved else ""
    row.approved_at = _now() if approved else ""
    row.updated_at = _now()
    if commit:
        db.commit()
    return row


def staff_dict(row) -> dict:
    """Everything, for the staff screen (internal links included)."""
    return {
        **public_dict(row, include_price=True),
        "job_id": row.job_id or "", "lead_id": row.lead_id or "",
        "sources": json.loads(row.facts_source_json or "{}"),
        "approved_for_public": bool(row.approved_for_public), "approved_by": row.approved_by or "",
        "approved_at": row.approved_at or "", "created_by": row.created_by or "",
        "created_at": row.created_at or "", "updated_at": row.updated_at or "",
    }


def public_dict(row, *, include_price: bool = False) -> dict:
    """ONLY the public-safe fields. Never a lead/job link, name, address,
    phone, email or exact price."""
    out = {}
    for f in PUBLIC_FIELDS:
        if f == "assets":
            out["assets"] = json.loads(row.assets_json or "[]")
        else:
            v = getattr(row, f)
            out[f] = v if v is not None else ("" if f != "sqft" else None)
    if include_price:
        out[PRICE_FIELD] = row.price_band or ""
    return out


def find_examples(db, near_zip: str | None = None, package: str | None = None, color: str | None = None,
                  wood: str | None = None, limit: int = 3) -> list[dict]:
    """Approved examples only, best match first: same zip, then the same
    3-digit zip area, then package / color / wood matches, then the most
    recently finished. Public-safe fields only."""
    from database import ProjectExample
    rows = db.query(ProjectExample).filter(ProjectExample.approved_for_public.is_(True)).all()
    near_zip = (near_zip or "").strip()[:5]

    def score(r):
        s = 0
        if near_zip and r.zip_code:
            if r.zip_code == near_zip:
                s += 8
            elif r.zip_code[:3] == near_zip[:3]:
                s += 4
        if package and (r.package or "").lower() == package.lower():
            s += 2
        if color and color.lower() in (r.stain_color or "").lower():
            s += 2
        if wood and wood.lower() in (r.wood_type or "").lower():
            s += 1
        return (s, r.completed_on or "")

    rows.sort(key=score, reverse=True)
    include_price = _flag(db, "project_examples_price_band_on")
    return [public_dict(r, include_price=include_price) for r in rows[:max(0, int(limit or 0))]]


def render_example(ex: dict) -> str:
    """One plain sentence from public fields only, e.g. 'a cedar fence in
    Cypress (77429), Signature package, Desert Tan'. '' when there's no area."""
    area = ex.get("neighbourhood") or ex.get("city") or ""
    if ex.get("zip_code"):
        area = f"{area} ({ex['zip_code']})" if area else ex["zip_code"]
    if not area:
        return ""
    wood = (ex.get("wood_type") or "").strip()
    parts = [f"a {wood} fence in {area}" if wood else f"a fence in {area}"]
    if ex.get("package"):
        parts.append(f"{str(ex['package']).capitalize()} package")
    if ex.get("stain_color"):
        parts.append(str(ex["stain_color"]))
    if ex.get("price_band"):
        parts.append(str(ex["price_band"]))
    return ", ".join(parts)


def example_text_for_lead(db, lead) -> str:
    """What {{project_example}} becomes for this lead: one approved example
    near them, or '' (the engine then skips the step). '' whenever
    `project_examples_on` is off."""
    if not _flag(db, "project_examples_on"):
        return ""
    found = find_examples(db, near_zip=getattr(lead, "zip_code", "") or "", limit=1)
    return render_example(found[0]) if found else ""


# ── Follow-up 3: a finished fence of the same age, with a picture ────────
RECENT_DAYS = 90          # "recently completed" is only said inside this


def age_bracket(age: str) -> str:
    """The customer's fence-age answer as a bracket, or "" when they never
    said or didn't know (never guessed: a blank is not "1-6 years" here)."""
    s = str(age or "").lower().strip()
    if not s or "know" in s or "sure" in s or s in ("didn't say", "unknown", "n/a"):
        return ""
    from services.estimator import parse_age_bracket
    if not any(k in s for k in ("brand new", "less than 6", "1-6", "1\u20136", "6-15", "6\u201315", "15", "older")):
        return ""
    return parse_age_bracket(s)


JOB_PHOTO = "job-photo:"       # an asset ref to one of our own job photos (company_cam_photos.id)


def _public_base() -> str:
    """The https site customers' phones can reach ("" in local dev)."""
    try:
        from config import get_settings
        base = (get_settings().frontend_url or "").rstrip("/")
    except Exception:  # noqa: BLE001
        base = ""
    return base if base.startswith("https://") else ""


def photo_ids(row) -> list[str]:
    """The job photos an example uses, in the order they are sent."""
    try:
        assets = json.loads(row.assets_json or "[]")
    except ValueError:
        return []
    return [str(a["ref"])[len(JOB_PHOTO):] for a in assets
            if isinstance(a, dict) and a.get("kind") == "photo" and str(a.get("ref") or "").startswith(JOB_PHOTO)]


def _photo_refs(row) -> list[tuple[str, str]]:
    """(asset ref, public picture address) for each photo of an example, in
    order: its own job photos through /api/public/example-photo (approved
    examples only), or an https link typed in by hand. A job photo has no
    address in local dev (no https site), so it is left out there."""
    try:
        assets = json.loads(row.assets_json or "[]")
    except ValueError:
        return []
    base, out = _public_base(), []
    for a in assets:
        ref = str((a or {}).get("ref") or "") if isinstance(a, dict) else ""
        if not isinstance(a, dict) or a.get("kind") != "photo":
            continue
        if ref.startswith("https://"):
            out.append((ref, ref))
        elif ref.startswith(JOB_PHOTO) and base:
            out.append((ref, f"{base}/api/public/example-photo/{ref[len(JOB_PHOTO):]}.jpg"))
    return out


def _photos(row) -> list[str]:
    """Public picture addresses for an example (see _photo_refs)."""
    return [url for _, url in _photo_refs(row)]


def after_photo_refs(db, row, after_ids: set[str] | None = None) -> list[str]:
    """The refs of an example's AFTER photos only (Alan 2026-12-10: the text
    carries the finished fence, not the before-and-after). A job photo is an
    after photo when its section is stain_after; a hand-typed link can't be
    told apart. When none can be told apart, the last photo (add_from_job
    keeps the after photo last)."""
    refs = [ref for ref, _ in _photo_refs(row)] or photo_refs_all(row)
    if not refs:
        return []
    ids = [r[len(JOB_PHOTO):] for r in refs if r.startswith(JOB_PHOTO)]
    done: set[str] = set()
    if ids and after_ids is not None:        # looked up already, for many jobs in one trip
        done = {i for i in ids if i in after_ids}
    elif ids and db is not None:
        try:
            from database import CompanyCamPhoto
            done = {pid for (pid,) in db.query(CompanyCamPhoto.id).filter(
                CompanyCamPhoto.id.in_(ids), CompanyCamPhoto.section == "stain_after").all()}
        except Exception:  # noqa: BLE001 - can't tell: fall back to the last photo
            done = set()
    out = [r for r in refs if r.startswith(JOB_PHOTO) and r[len(JOB_PHOTO):] in done]
    return out or [refs[-1]]


def _after_ids(db, rows) -> set[str] | None:
    """Which of these jobs' photos are after photos, in one trip (the follow-up
    track was slow: one database trip per job). None = couldn't tell: each
    job asks on its own."""
    ids = sorted({ref[len(JOB_PHOTO):] for r in rows for ref in photo_refs_all(r) if ref.startswith(JOB_PHOTO)})
    if not ids or db is None:
        return set() if not ids else None
    try:
        from database import CompanyCamPhoto
        out: set[str] = set()
        for i in range(0, len(ids), 500):
            out |= {pid for (pid,) in db.query(CompanyCamPhoto.id).filter(
                CompanyCamPhoto.id.in_(ids[i:i + 500]), CompanyCamPhoto.section == "stain_after").all()}
        return out
    except Exception:  # noqa: BLE001
        return None


def photo_refs_all(row) -> list[str]:
    """Every photo asset ref of an example, address or not."""
    try:
        assets = json.loads(row.assets_json or "[]")
    except ValueError:
        return []
    return [str(a.get("ref") or "") for a in assets if isinstance(a, dict) and a.get("kind") == "photo"
            and str(a.get("ref") or "")]


def after_photos(db, row) -> list[str]:
    """Public picture addresses of an example's after photos (after_photo_refs)."""
    by_ref = dict(_photo_refs(row))
    return [by_ref[r] for r in after_photo_refs(db, row) if r in by_ref]


def photo_is_public(db, photo_id: str) -> bool:
    """True only for a job photo that an APPROVED example uses."""
    from database import ProjectExample
    if not photo_id:
        return False
    return any(photo_id in photo_ids(r)
               for r in db.query(ProjectExample).filter(ProjectExample.approved_for_public.is_(True)).all())


AGE_LABEL = {"brand_new": "Brand new", "1_6yr": "1 to 6 years", "6_15yr": "6 to 15 years", "15plus": "15 years or older"}


# Towns follow-up 3 may name: big areas most Houston people know (Alan,
# 2026-12-10: "not like a really small city. Spring is perfect").
BIG_AREAS = ("Houston", "Cypress", "Katy", "Spring", "Tomball", "The Woodlands", "Conroe", "Magnolia",
             "Humble", "Kingwood", "Atascocita", "Sugar Land", "Missouri City", "Pearland", "League City",
             "Friendswood", "Richmond", "Fulshear", "Baytown")
# A small town is named as the big area next to it.
NEAR_BIG = {"montgomery": "Conroe", "willis": "Conroe", "porter": "Kingwood", "new caney": "Kingwood",
            "brookshire": "Katy", "hockley": "Cypress", "waller": "Cypress", "hempstead": "Cypress",
            "pinehurst": "Tomball", "rosharon": "Pearland", "manvel": "Pearland", "stafford": "Sugar Land",
            "rosenberg": "Richmond", "wharton": "Richmond", "crosby": "Baytown", "channelview": "Houston",
            "bellaire": "Houston", "west university place": "Houston", "jersey village": "Houston",
            "pasadena": "Houston", "deer park": "Houston", "south houston": "Houston", "galena park": "Houston"}
# The big areas next to each big area, closest first (follow-up 3 picks a
# picture from the customer's own area, then next door, then the newest).
NEXT_DOOR = {
    "Houston": ("Cypress", "Spring", "Katy", "Sugar Land", "Missouri City", "Pearland", "Humble"),
    "Cypress": ("Tomball", "Katy", "Houston", "Spring"),
    "Katy": ("Cypress", "Fulshear", "Richmond", "Sugar Land", "Houston"),
    "Spring": ("The Woodlands", "Tomball", "Humble", "Cypress", "Houston"),
    "Tomball": ("Cypress", "Magnolia", "Spring", "The Woodlands"),
    "The Woodlands": ("Spring", "Conroe", "Magnolia", "Tomball"),
    "Conroe": ("The Woodlands", "Magnolia", "Spring"),
    "Magnolia": ("Tomball", "The Woodlands", "Conroe"),
    "Humble": ("Atascocita", "Kingwood", "Spring", "Houston"),
    "Kingwood": ("Atascocita", "Humble"),
    "Atascocita": ("Humble", "Kingwood", "Baytown"),
    "Sugar Land": ("Missouri City", "Richmond", "Katy", "Houston"),
    "Missouri City": ("Sugar Land", "Pearland", "Houston", "Richmond"),
    "Pearland": ("Friendswood", "Missouri City", "Houston", "League City"),
    "League City": ("Friendswood", "Pearland"),
    "Friendswood": ("Pearland", "League City"),
    "Richmond": ("Sugar Land", "Fulshear", "Katy", "Missouri City"),
    "Fulshear": ("Katy", "Richmond"),
    "Baytown": ("Atascocita", "Houston"),
}


def broad_area(name: str) -> str:
    """'HOUSTON' -> 'Houston', 'Willis' -> 'Conroe'; "" for anything else."""
    n = " ".join(str(name or "").split()).lower()
    for big in BIG_AREAS:
        if n == big.lower():
            return big
    return NEAR_BIG.get(n, "")


def job_city(lead) -> str:
    """The area to name in the text: the town on the address, else the town
    for the zip (the list Alan approved for say_it, 2026-11-11), always as a
    big area (BIG_AREAS). "" when neither is known; never guessed."""
    from services.say_it import area_for
    from services.sequence_b_live import city_from_address
    import re
    from types import SimpleNamespace
    address = getattr(lead, "address", "") or ""
    city = broad_area(city_from_address(address)) or broad_area(area_for(lead))
    if not city:                     # a wrong zip field: try the zip written in the address
        m = re.findall(r"\b(\d{5})\b", address)
        if m and not address.strip().startswith(m[-1]):
            city = broad_area(area_for(SimpleNamespace(zip_code=m[-1], address="")))
    return city


def candidates(db) -> dict:
    """Finished jobs that could go in the piggy bank: every job with after
    photos, with its fence age, city and the example made from it (if any).
    Staff screen only (names included)."""
    from database import CompanyCamJob, CompanyCamPhoto, Lead, ProjectExample
    from services import company_cam
    photos: dict[str, dict] = {}
    for pid, lead_id, section, at in (db.query(CompanyCamPhoto.id, CompanyCamPhoto.lead_id, CompanyCamPhoto.section,
                                               CompanyCamPhoto.uploaded_at)
                                      .filter(CompanyCamPhoto.section.in_(("stain_after", "clean_before", "stain_before")))
                                      .order_by(CompanyCamPhoto.uploaded_at.asc()).all()):
        d = photos.setdefault(lead_id, {"after": [], "before": [], "last": ""})
        if section == "stain_after":
            d["after"].append(pid)
            d["last"] = max(d["last"], at or "")
        else:
            d["before"].append(pid)
    by_lead = {r.lead_id: r for r in db.query(ProjectExample).filter(ProjectExample.lead_id != "").all()}
    jobs = {j.lead_id: j for j in db.query(CompanyCamJob).all()}
    out = []
    for lead_id, d in photos.items():
        if not d["after"]:
            continue
        lead = db.query(Lead).filter(Lead.id == lead_id).first()
        if lead is None:
            continue
        job = jobs.get(lead_id)
        age = company_cam.fence_age(db, lead)
        ex = by_lead.get(lead_id)
        out.append({
            "lead_id": lead_id, "name": lead.contact_name or "", "city": job_city(lead),
            "fence_age": age, "bracket": age_bracket(age),
            "color": (getattr(job, "final_color", "") or getattr(job, "color", "") or "") if job else "",
            "package": (getattr(job, "package", "") or "") if job else "",
            "finished_on": (d["last"] or "")[:10],
            "after": d["after"], "before": d["before"],
            "example": ({"id": ex.id, "approved": bool(ex.approved_for_public), "photos": photo_ids(ex),
                         "city": ex.city or ""} if ex is not None else None),
        })
    out.sort(key=lambda j: j["finished_on"], reverse=True)
    approved = {k: 0 for k in AGE_LABEL}
    for j in out:
        if j["example"] and j["example"]["approved"] and j["bracket"] in approved:
            approved[j["bracket"]] += 1
    return {"jobs": out, "brackets": [{"key": k, "label": v, "approved": approved[k],
                                       "jobs": sum(1 for j in out if j["bracket"] == k)} for k, v in AGE_LABEL.items()],
            "age_unknown": sum(1 for j in out if not j["bracket"])}


def add_from_job(db, lead_id: str, photos: list[str], *, actor: str):
    """Make (or change) the example for one finished job from its own
    record: city, fence age, color, package, finish day and the picked
    photos. Never approved here; changing an approved one un-approves it."""
    from database import CompanyCamJob, CompanyCamPhoto, Lead, ProjectExample
    from services import company_cam
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None:
        raise ValueError("Customer not found")
    picked = []
    for pid in photos or []:
        p = db.query(CompanyCamPhoto.id, CompanyCamPhoto.section, CompanyCamPhoto.uploaded_at).filter(
            CompanyCamPhoto.id == pid, CompanyCamPhoto.lead_id == lead_id).first()
        if p is None:
            raise ValueError("That photo isn't from this job")
        picked.append(p)
    if not any((p.section or "") == "stain_after" for p in picked):
        raise ValueError("Pick at least one after photo")
    if len(picked) > 2:
        raise ValueError("Two photos at most (a before and an after)")
    picked.sort(key=lambda p: 0 if (p.section or "").endswith("_before") else 1)     # before first, then after
    city = job_city(lead)
    if not city:
        raise ValueError("This job has no city or known zip on its address, and the text names the city")
    job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead_id).first()
    done = max((p.uploaded_at or "") for p in picked if (p.section or "") == "stain_after")[:10]
    pkg = ((getattr(job, "package", "") or "") if job else "").lower()
    ex = db.query(ProjectExample).filter(ProjectExample.lead_id == lead_id).first()
    data = {"lead_id": lead_id, "city": city, "fence_age": company_cam.fence_age(db, lead),
            "stain_color": ((getattr(job, "final_color", "") or getattr(job, "color", "") or "") if job else ""),
            "package": pkg if pkg in PACKAGES else "", "completed_on": done,
            "wood_type": (getattr(job, "wood_type", "") or "") if job else "",
            "assets": [{"kind": "photo", "ref": JOB_PHOTO + p.id} for p in picked],
            "sources": {f: "recorded" for f in ("city", "fence_age", "stain_color", "package", "completed_on", "wood_type")}}
    return upsert(db, data, actor=actor, example_id=ex.id if ex is not None else "")


def remove(db, example_id: str) -> bool:
    from database import ProjectExample
    row = db.query(ProjectExample).filter(ProjectExample.id == example_id).first()
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def has_photo_examples(db) -> bool:
    from database import ProjectExample
    return any(_photos(r) for r in db.query(ProjectExample).filter(ProjectExample.approved_for_public.is_(True)).all())


# A stain color name as a key that survives the ways it gets written and
# said ("Cedar Naturaltone", "cedar natural tone", "Chocolate Chips",
# "Chocolate Chip · Valspar · Solid"): letters only, known aliases folded.
_COLOR_ALIASES = {"chocolatechips": "chocolatechip", "cedarnaturaltonebehrcolor": "cedarnaturaltone",
                  "redwoodnaturaltones": "redwoodnaturaltone"}
_NOT_A_COLOR = ("", "tbd", "showninperson", "other", "unknown", "none", "na")


def color_key(name: str) -> str:
    """'Chocolate Chip · Valspar · Solid' -> 'chocolatechip'; "" when it is
    not a color name ("Shown in person", "TBD", blank)."""
    s = re.sub(r"\(.*?\)", "", str(name or "").split("·")[0]).lower()
    k = re.sub(r"[^a-z]", "", s)
    k = _COLOR_ALIASES.get(k, k)
    return "" if k in _NOT_A_COLOR else k


def match_for(db, age: str, area: str = "", *, color: str = "", package: str = "", same_age_only: bool = False,
              today=None) -> dict | None:
    """The approved piggy bank job follow-up 3 shows (Alan, 2026-12-10).

    The color the customer said they liked comes first: any approved job in
    that color (Kenneth liked Chocolate Chip, so he gets a Chocolate Chip
    fence). Then the same fence age; when the age is unknown or no job has
    it, any age (same_age False, so the text never says "same age"). Within
    that: the customer's own big area, then the areas next door, then the
    newest finished. Only approved jobs with a picture and a big area to
    name. The words name the CUSTOMER's area when we know it ("say_city",
    Alan 2026-12-10: "just say his area"), else the job's. The picture is
    the after photo only. {"id", "city", "say_city", "recent", "photos",
    "same_age", "color", "how"} or None."""
    from database import ProjectExample
    today = today or datetime.now(timezone.utc).date()
    rows = []
    for r in db.query(ProjectExample).filter(ProjectExample.approved_for_public.is_(True)).all():
        city = broad_area(r.city or "") or broad_area(r.neighbourhood or "")
        photos = _photos(r)
        if city and photos:
            rows.append((r, city, photos))
    rows.sort(key=lambda t: t[0].completed_on or "", reverse=True)        # newest first
    ck = color_key(color)
    colored = [t for t in rows if ck and color_key(t[0].stain_color) == ck]
    pkg = str(package or "").strip().lower()
    if colored and pkg in PACKAGES:      # the same color looks different solid vs semi-transparent: same package first
        colored.sort(key=lambda t: 0 if (t[0].package or "").lower() == pkg else 1)
    pool_rows = colored or rows
    want = age_bracket(age)
    same = [t for t in pool_rows if want and age_bracket(t[0].fence_age) == want]
    if same_age_only and not same:
        return None
    pool = same or pool_rows
    if not pool:
        return None
    home = broad_area(area)
    best, how = None, "newest"
    for t in pool:
        if home and t[1] == home:
            best, how = t, "same area"
            break
    if best is None:
        for near in NEXT_DOOR.get(home, ()):
            best = next((t for t in pool if t[1] == near), None)
            if best is not None:
                how = "next door"
                break
    if best is None:
        best = pool[0]
    recent = False
    try:
        done = datetime.strptime((best[0].completed_on or "")[:10], "%Y-%m-%d").date()
        recent = 0 <= (today - done).days <= RECENT_DAYS
    except ValueError:
        recent = False
    return {"id": best[0].id, "city": best[1], "say_city": home or best[1], "recent": recent,
            "photos": after_photos(db, best[0])[:1], "same_age": bool(same),
            "color": (best[0].stain_color or "").split("·")[0].strip() if colored else "", "how": how}


def match_for_age(db, age: str, *, today=None) -> dict | None:
    """An approved job of the same fence age (newest), or None."""
    return match_for(db, age, "", same_age_only=True, today=today)


def set_job_color(db, lead_id: str, color: str, *, actor: str) -> str:
    """Fix the color a finished job was stained (Alan, 2026-12-10: "make it so
    I can change the name of the color on the piggy bank"). Saved as the
    job's final color, so the job page and the piggy bank say the same.
    The color written at booking (job.color, may hold a mix and gallons)
    is left alone."""
    from database import CompanyCamJob
    name = " ".join(str(color or "").split())[:120]
    if not name:
        raise ValueError("Type the color")
    job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == lead_id).first()
    if job is None:
        raise ValueError("No job for this customer")
    job.final_color = name
    db.commit()
    import logging
    logging.getLogger(__name__).info(f"piggy bank: job color for {lead_id} set to {name!r} by {actor}")
    return name


FENCE_AGES = ("Brand new (less than 6 months)", "1-6 years", "6-15 years", "Older than 15 years")


def set_job_age(db, lead_id: str, age: str, *, actor: str) -> dict:
    """Fix a customer's fence age everywhere (Alan, 2026-12-10: Delores Brown
    "put her wrong fence age ... when i make that change it changes
    everything related to her"). Written to the customer's own answer
    (lead form), the fence age on every estimate of theirs, and their
    piggy bank entry, so follow-ups and the piggy bank read the same age.
    Prices already sent are NOT changed. Also copied to the GHL contact's
    fence-age field (best effort)."""
    from database import Estimate, Lead, ProjectExample
    if age not in FENCE_AGES:
        raise ValueError("Pick one of: " + ", ".join(FENCE_AGES))
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    if lead is None:
        raise ValueError("No customer found")
    try:
        fd = json.loads(lead.form_data or "{}") if isinstance(lead.form_data, str) else dict(lead.form_data or {})
    except (ValueError, TypeError):
        fd = {}
    if not isinstance(fd, dict):
        fd = {}
    was = str(fd.get("fence_age") or "")
    fd["fence_age"] = age
    lead.form_data = json.dumps(fd)
    estimates = 0
    for est in db.query(Estimate).filter(Estimate.lead_id == lead_id).all():
        try:
            inp = json.loads(est.inputs or "{}") or {}
        except (ValueError, TypeError):
            inp = {}
        if isinstance(inp, dict) and inp.get("fence_age") != age:
            inp["fence_age"] = age
            est.inputs = json.dumps(inp)
            estimates += 1
    examples = 0
    for ex in db.query(ProjectExample).filter(ProjectExample.lead_id == lead_id).all():
        if ex.fence_age != age:
            ex.fence_age = age
            examples += 1
    db.commit()
    import logging
    logging.getLogger(__name__).info(f"piggy bank: fence age for {lead_id} {was!r} -> {age!r} by {actor} "
                                     f"({estimates} estimates, {examples} examples)")
    try:
        from api.leads import _push_estimate_inputs_to_ghl
        _push_estimate_inputs_to_ghl(db, lead, {"fence_age": age})
    except Exception as e:  # noqa: BLE001 - GHL copy never fails the save
        logging.getLogger(__name__).warning(f"piggy bank: GHL fence age copy for {lead_id} failed: {e}")
    return {"fence_age": age, "bracket": age_bracket(age), "estimates": estimates, "examples": examples}


# ── Follow-up 3 v20: "I have a great idea for your fence" (Alan, 2026-12-13) ──
# The text names the featured job's REAL town and the real Houston day its
# staining was finished ("last Tuesday in League City"). Fence ages are the
# AI's sensible read of each conversation (services/fence_age_ai); "about
# the same age as yours" only when the two estimates are close. The day,
# town and after photo are never guessed: a job failing one is skipped.

HOUSTON_TZ = "America/Chicago"
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def _houston(ts):
    """A stored time (ISO text or datetime, UTC when no zone) -> Houston datetime, or None."""
    from zoneinfo import ZoneInfo
    if ts is None or ts == "":
        return None
    if isinstance(ts, str):
        try:
            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(ZoneInfo(HOUSTON_TZ))


def relative_day(finished, now) -> str:
    """How a person says when the job was finished, counted from the send
    moment in Houston: "today", "yesterday", "earlier this week", "last
    Tuesday" (last week's Tuesday, at most 7 days ago), "last week", else
    "on November 19" (", 2025" when another year). "" for a day in the future.
    `finished` is a date (Houston) or a time; `now` a time."""
    from datetime import date as _date
    n = _houston(now)
    if n is None:
        return ""
    if isinstance(finished, datetime) or isinstance(finished, str):
        f = _houston(finished)
        if f is None or f > n:                 # "today" only once it's really done
            return ""
        f = f.date()
    elif isinstance(finished, _date):
        f = finished
    else:
        return ""
    today = n.date()
    delta = (today - f).days
    if delta < 0:
        return ""
    if delta == 0:
        return "today"
    if delta == 1:
        return "yesterday"
    week_start = today - timedelta(days=today.weekday())          # weeks start on Monday
    if f >= week_start:
        return "earlier this week"
    if f >= week_start - timedelta(days=7):
        return f"last {_WEEKDAYS[f.weekday()]}" if delta <= 7 else "last week"
    day = f"{_MONTHS[f.month - 1]} {f.day}"
    return f"on {day}" if f.year == today.year else f"on {day}, {f.year}"


def project_city(db, row) -> str:
    """The featured job's real town: the town written on its address, else
    the town for its zip (say_it's list). An example typed by hand (no
    customer) uses the town a person typed and approved. "" = unknown."""
    lead = None
    if getattr(row, "lead_id", ""):
        from database import Lead
        lead = db.query(Lead).filter(Lead.id == row.lead_id).first()
    if lead is not None:
        from services.say_it import area_for
        from services.sequence_b_live import city_from_address
        c = city_from_address(getattr(lead, "address", "") or "")
        if c:
            return " ".join(w[:1].upper() + w[1:].lower() for w in c.split())
        return area_for(lead) or ""
    return " ".join(str(row.city or "").split())


def finish_moment(db, row, photo_ref: str):
    """(Houston date staining was finished, why-not). For one of our jobs:
    the day the job was marked finished (company_cam_jobs.completed_at, in
    Houston time), and only when the after photo the text carries was taken
    that same Houston day (else the photo may be a touch-up or another day,
    so the job is skipped). An example typed by hand: the finish day a person
    typed and approved."""
    from datetime import date as _date
    if photo_ref.startswith(JOB_PHOTO) and getattr(row, "lead_id", ""):
        from database import CompanyCamJob, CompanyCamPhoto
        job = db.query(CompanyCamJob).filter(CompanyCamJob.lead_id == row.lead_id).first()
        done = _houston(getattr(job, "completed_at", None)) if job is not None else None
        if done is None:
            return None, "job not marked finished"
        p = db.query(CompanyCamPhoto.taken_at, CompanyCamPhoto.uploaded_at).filter(
            CompanyCamPhoto.id == photo_ref[len(JOB_PHOTO):]).first()
        shot = _houston((p.taken_at or p.uploaded_at) if p is not None else None)
        if shot is None or shot.date() != done.date():
            return None, "the photo's day and the finish day don't match"
        return done, ""
    try:
        return _date.fromisoformat(str(row.completed_on or "")[:10]), ""
    except ValueError:
        return None, "no finish day"


def great_idea_pool(db, now=None, *, ai_budget: int = 5) -> list[dict]:
    """Every approved job follow-up 3 could show, with the facts the text
    states, each one checked: an after photo, the real town and the real
    finish day. Jobs failing a check are left out (`skipped` says why on the
    preview). Each job's fence age is the same AI read as a customer's
    (services/fence_age_ai), from that job's own customer conversation;
    at most `ai_budget` jobs not read before are read per call (the rest
    show no age until a later call reads them). Newest finish first."""
    from database import ProjectExample
    from services import fence_age_ai
    now = now or datetime.now(timezone.utc)
    out = []
    budget = [max(0, int(ai_budget))]
    rows = db.query(ProjectExample).filter(ProjectExample.approved_for_public.is_(True)).all()
    after_ids = _after_ids(db, rows)
    for r in rows:
        refs = after_photo_refs(db, r, after_ids)
        urls = dict(_photo_refs(r))
        item = {"id": r.id, "lead_id": r.lead_id or "", "color": (r.stain_color or "").split("·")[0].strip(),
                "package": (r.package or "").lower(), "wood": r.wood_type or "", "bucket": r.fence_age or ""}
        ref = refs[0] if refs else ""
        if not ref or ref not in urls:
            out.append({**item, "skipped": "no after photo customers can open"})
            continue
        city = project_city(db, r)
        if not city:
            out.append({**item, "skipped": "no town on the job's address or zip"})
            continue
        done, why = finish_moment(db, r, ref)
        if done is None:
            out.append({**item, "skipped": why})
            continue
        rel = relative_day(done, now)
        if not rel:
            out.append({**item, "skipped": "finish day is after the send time"})
            continue
        age = fence_age_ai.FenceAge(why="typed by hand, no conversation")
        if r.lead_id:
            age = fence_age_ai.read(db, r.lead_id, allow_ai=False)
            if not age.known and age.why == "not read yet" and budget[0] > 0:
                budget[0] -= 1
                age = fence_age_ai.read(db, r.lead_id)
        finish_day = done.date() if isinstance(done, datetime) else done
        out.append({**item, "skipped": "", "city": city, "area": broad_area(city), "photo": urls[ref],
                    "photo_ref": ref, "finished_on": finish_day.isoformat(), "relative_day": rel,
                    "age": age, "age_at_finish": age.years_on(finish_day)})
    out.sort(key=lambda x: x.get("finished_on", ""), reverse=True)
    return out


ROUGH_HOW = ("rough", "range", "install_year", "house")


def about_same_age(a, b) -> bool:
    """Two estimated ages close enough to say "about the same age": within a
    year, or 15% of the older one for old fences (14 and 16 are alike, 2 and
    4 aren't). Both new counts."""
    if a is None or b is None:
        return False
    return abs(a - b) <= max(1.0, 0.15 * max(a, b))


def date_fromiso(s: str):
    from datetime import date as _date
    return _date.fromisoformat(s[:10])


def great_idea_pick(db, theirs, area: str = "", *, color: str = "", package: str = "", now=None,
                    exclude_lead: str = "", ai_budget: int = 5) -> dict | None:
    """The job follow-up 3 shows this customer.

    Their fence age known (`theirs`, a fence_age_ai.FenceAge): the job
    closest in age (comparing theirs today with the job's when it was
    stained), then the newest finish, then the closest town. Version "A"
    ("about the same age as yours") only when the two are about the same
    age; otherwise "B".
    Age unknown: the color they liked first, then the newest finish, then
    the closest town ("B").
    `job_age` is the shown job's estimated age (version A says it: "Here's an
    8-year-old fence ..."), None when unknown. None overall when no job passes the checks (the plain
    color text goes)."""
    now = now or datetime.now(timezone.utc)
    send_day = _houston(now).date()
    pool = [j for j in great_idea_pool(db, now, ai_budget=ai_budget)
            if not j["skipped"] and not (exclude_lead and j["lead_id"] == exclude_lead)]
    if not pool:
        return None
    home = broad_area(area)
    near = NEXT_DOOR.get(home, ())

    def closeness(j):
        if home and j["area"] == home:
            return 0
        if j["area"] in near:
            return 1 + near.index(j["area"])
        return 99

    ck = color_key(color)
    pkg = str(package or "").strip().lower()

    def color_rank(j):
        if not ck or color_key(j["color"]) != ck:
            return 2
        return 0 if (pkg in PACKAGES and j["package"] == pkg) else 1

    def newest(j):
        return -date_fromiso(j["finished_on"]).toordinal()

    mine = theirs.years_on(send_day) if theirs is not None and getattr(theirs, "known", False) else None
    aged = [j for j in pool if j["age_at_finish"] is not None]
    if mine is not None and aged:
        def gap(j):
            return 0 if about_same_age(mine, j["age_at_finish"]) else abs(mine - j["age_at_finish"])
        best = min(aged, key=lambda j: (gap(j), newest(j), closeness(j), color_rank(j)))
        same = about_same_age(mine, best["age_at_finish"])
        how = "about the same fence age" if same else "the closest fence age"
    else:
        best = min(pool, key=lambda j: (color_rank(j), newest(j), closeness(j)))
        same = False
        how = "the color they liked" if color_rank(best) < 2 else "the newest finished job"
    cl = closeness(best)
    how += ", " + ("their own area" if cl == 0 else "the area next door" if cl < 99 else "another area")
    ja = best["age_at_finish"]
    return {"id": best["id"], "version": "A" if same else "B", "city": best["city"],
            "relative_day": best["relative_day"], "finished_on": best["finished_on"], "photos": [best["photo"]],
            "how": how, "same_age": same,
            "job_age": (0 if ja < 1 else int(round(ja))) if ja is not None else None,
            # "a roughly 8-year-old fence" unless the job's customer said a plain number.
            "job_age_rough": best["age"].how in ROUGH_HOW,
            "color": best["color"],
            "facts": {"job_age": best["age"].as_dict(), "their_age": theirs.as_dict() if theirs is not None else {},
                      "their_age_now": round(mine, 1) if mine is not None else None,
                      "job_age_at_finish": round(ja, 1) if ja is not None else None,
                      "town": best["city"], "finished_on": best["finished_on"]}}


def warm_job_ages(db) -> dict:
    """Read (and keep) the fence age of every approved job, so follow-up 3
    has every job's age before customer sends need it. Jobs already read and
    unchanged cost nothing. {"jobs", "known", "unknown", "failed"}."""
    from database import ProjectExample
    from services import fence_age_ai
    out = {"jobs": 0, "known": 0, "unknown": 0, "failed": 0}
    leads = [r[0] for r in db.query(ProjectExample.lead_id).filter(
        ProjectExample.approved_for_public.is_(True), ProjectExample.lead_id != "").all() if r[0]]
    for lead_id in dict.fromkeys(leads):
        out["jobs"] += 1
        age = fence_age_ai.read(db, lead_id)
        if age.known:
            out["known"] += 1
        elif age.why == "AI read didn't run":
            out["failed"] += 1
        else:
            out["unknown"] += 1
    return out
