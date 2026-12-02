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
from datetime import datetime, timezone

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
