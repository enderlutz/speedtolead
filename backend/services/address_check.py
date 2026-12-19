"""Mistyped addresses, caught once per address (Alan, 2026-12-18).

A customer's lead said "24816 bramblewod lane, 77429". The house is 24816 Bramblewood
Ln, Waller 77484. Google Maps fixes that by itself; the dashboard's map
didn't, and landed on a country road. Every lead's address is now checked
with Google once each time it changes:

- ok:      Google's house is the one typed. Only the map point is saved.
- fixed:   the same house number and a near spelling of the street, inside
           the Houston area. With the switch on, the lead and the GHL contact
           get Google's address and ZIP, and what they typed is kept.
- suggest: the same as fixed, but the switch is off. The lead page asks
           "Did they mean ...?" with a one-tap "Use it".
- check:   Google found a house but not clearly the same one (another house
           number, a different street, outside Houston). Asked, never changed.
- not_found: Google has no house for it. The lead page says to check it.

A different house number is never "fixed": that's a different house.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

ACTOR = "address check"

_SUFFIX = {
    "lane": "ln", "drive": "dr", "street": "st", "road": "rd", "court": "ct", "circle": "cir",
    "boulevard": "blvd", "avenue": "ave", "trail": "trl", "place": "pl", "parkway": "pkwy",
    "terrace": "ter", "cove": "cv", "highway": "hwy", "bend": "bnd", "hollow": "holw",
    "crossing": "xing", "point": "pt", "ridge": "rdg", "springs": "spgs", "square": "sq",
    "freeway": "fwy", "expressway": "expy",
    "north": "n", "south": "s", "east": "e", "west": "w",
}
SAME_STREET = 0.75   # spelling closeness for "the same street, mistyped"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm(street: str) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", (street or "").lower()).split()
    return " ".join(_SUFFIX.get(w, w) for w in words)


_UNIT = re.compile(r"\s*(?:#\s*|\b(?:apt|apartment|unit|ste|suite)\.?\s*#?\s*)([a-z0-9-]+)\.?", re.I)


def unit_of(address: str) -> str:
    """The apartment or unit typed with the street ("Katy Freeway#12" -> "12")."""
    m = _UNIT.search((address or "").partition(",")[0])
    return m.group(1) if m else ""


def split_street(address: str) -> tuple[str, str, bool]:
    """(house number, street, had a city part) from what was typed. An
    apartment or unit number is left out (see unit_of): Google's street
    never has it, and it isn't part of the street's spelling."""
    a = (address or "").strip()
    first, _, rest = a.partition(",")
    first = _UNIT.sub(" ", first)
    m = re.match(r"\s*(\d+[a-zA-Z]?)\s+(.*)", first)
    num, street = (m.group(1), m.group(2)) if m else ("", first)
    # A ZIP or "TX" typed on the street line, after the street (never the
    # house number: 24816 is five digits too).
    street = re.sub(r"\b\d{5}(-\d{4})?\b", "", street)
    street = re.sub(r"\b(tx|texas)\b", "", street, flags=re.I).strip(" ,")
    return num, street.strip(), bool(rest.strip())


def fingerprint(address: str, zip_code: str) -> str:
    return f"{(address or '').strip().lower()}|{(zip_code or '').strip()[:5]}"


def _state(lead) -> dict:
    try:
        fd = json.loads(lead.form_data or "{}")
    except (TypeError, ValueError):
        return {}
    s = fd.get("address_check")
    return s if isinstance(s, dict) else {}


# Bump when the reading changes, so the unsure answers ("check", "not_found")
# are read again; sure ones aren't (2: apartment numbers, Freeway = Fwy).
VERSION = 2


def needs_check(lead) -> bool:
    # No house number = no house to check yet: Ask for Address handles those,
    # and Google's "closest house" for a bare street would be a guess.
    if not split_street(lead.address or "")[0]:
        return False
    st = _state(lead)
    if st.get("for") != fingerprint(lead.address, lead.zip_code):
        return True
    return st.get("status") in ("check", "not_found") and st.get("v", 1) < VERSION


def decide(address: str, zip_code: str, candidates: list[dict]) -> dict:
    """What to do with one typed address, given Google's candidates."""
    num, street, had_city = split_street(address)
    z = (zip_code or "").strip()[:5]
    if not candidates:
        return {"status": "not_found"}
    scored = []
    for c in candidates:
        ratio = difflib.SequenceMatcher(None, _norm(street), _norm(c["route"])).ratio()
        scored.append((c["street_number"] == num, ratio, c))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    same_num, ratio, best = scored[0]
    line = f'{best["street_number"]} {best["route"]}'
    unit = unit_of(address)
    if unit:
        line = f"{line} #{unit}"      # a fix never drops their apartment number
    if had_city and best.get("city"):
        line = f'{line}, {best["city"]}'
    suggestion = {"address": line, "zip_code": best.get("zip_code", ""), "city": best.get("city", ""),
                  "lat": best["lat"], "lng": best["lng"], "formatted": best.get("formatted_address", "")}
    if not (same_num and best.get("in_houston") and ratio >= SAME_STREET):
        return {"status": "check", "suggestion": suggestion}
    if _norm(street) == _norm(best["route"]) and (not z or z == best.get("zip_code")):
        return {"status": "ok", "suggestion": suggestion}
    return {"status": "fix", "suggestion": suggestion}


def _note(fd: dict, text: str) -> None:
    import clock
    line = f"{clock.now_ct().strftime('%m/%d %I:%M %p')} (system): {text}"
    fd["notes"] = ((fd.get("notes") or "").rstrip() + "\n\n" + line).strip()


def apply_fix(db, lead, suggestion: dict, *, actor: str, typed: str = "", typed_zip: str = "") -> bool:
    """Put Google's address on the lead and the GHL contact; keep what was typed."""
    typed = typed or lead.address or ""
    typed_zip = typed_zip if typed_zip else (lead.zip_code or "")
    try:
        fd = json.loads(lead.form_data or "{}")
    except (TypeError, ValueError):
        fd = {}
    lead.address = suggestion["address"]
    if suggestion.get("zip_code"):
        lead.zip_code = suggestion["zip_code"]
    lead.lat, lead.lng = float(suggestion["lat"]), float(suggestion["lng"])
    lead.geocoded_at = _now()
    was = f"{typed} {typed_zip}".strip()
    now = f"{lead.address} {lead.zip_code or ''}".strip()
    _note(fd, f'Address fixed: "{was}" is {now} (Google). Changed by {actor}.')
    fd["address_check"] = {"for": fingerprint(lead.address, lead.zip_code), "status": "fixed", "at": _now(),
                           "by": actor, "typed": typed, "typed_zip": typed_zip, "fixed_to": now}
    lead.form_data = json.dumps(fd)
    db.commit()
    if getattr(lead, "ghl_contact_id", ""):
        try:
            from services import ghl
            ghl.update_contact_core_fields(lead.ghl_contact_id, address=lead.address, zip_code=lead.zip_code or None,
                                           location_id=lead.ghl_location_id or None)
        except Exception:  # noqa: BLE001
            logger.exception("GHL address push failed for %s", lead.id)
    return True


def check(db, lead, *, candidates_fn=None) -> dict:
    """Check one lead's address (once per address). Returns its state."""
    from services import sales_flags
    if candidates_fn is None:
        from services.geocoder import street_candidates as candidates_fn
    address, zip_code = lead.address or "", lead.zip_code or ""
    if not address.strip():
        return {}
    try:
        cands = candidates_fn(address, zip_code)
        if cands is None:          # no Google answer (no key, quota): try again later
            return _state(lead)
        d = decide(address, zip_code, cands)
    except Exception:  # noqa: BLE001 - never break the page
        logger.exception("address check failed for %s", lead.id)
        return _state(lead)
    s = d.get("suggestion")
    if d["status"] == "fix" and sales_flags.is_on(db, sales_flags.ADDRESS_AUTOFIX):
        apply_fix(db, lead, s, actor=ACTOR)
        return _state(lead)
    try:
        fd = json.loads(lead.form_data or "{}")
    except (TypeError, ValueError):
        fd = {}
    prev_for = _state(lead).get("for")
    state = {"for": fingerprint(address, zip_code), "at": _now(), "v": VERSION,
             "status": {"fix": "suggest"}.get(d["status"], d["status"])}
    if s and state["status"] in ("suggest", "check"):
        state["suggestion"] = s
    fd["address_check"] = state
    lead.form_data = json.dumps(fd)
    # The house's map point follows the address: a sure match moves the pin,
    # and a changed address never keeps the old house's pin.
    # Only when there's no point yet: Google's point for a townhouse can be
    # the one across the drive (2026-12-18), and a point someone set stays.
    if d["status"] == "ok" and s and not (lead.lat and lead.lng):
        lead.lat, lead.lng, lead.geocoded_at = float(s["lat"]), float(s["lng"]), _now()
    elif prev_for and prev_for != state["for"]:
        lead.lat, lead.lng = 0.0, 0.0   # the old pin was the old address's house
    db.commit()
    return state


def use_suggestion(db, lead, actor: str) -> dict:
    s = _state(lead).get("suggestion")
    if not s:
        raise ValueError("No suggested address for this lead")
    apply_fix(db, lead, s, actor=actor)
    return _state(lead)


def keep_typed(db, lead, actor: str) -> dict:
    """The office says the typed address is right: stop asking."""
    try:
        fd = json.loads(lead.form_data or "{}")
    except (TypeError, ValueError):
        fd = {}
    fd["address_check"] = {"for": fingerprint(lead.address, lead.zip_code), "status": "kept",
                           "at": _now(), "by": actor}
    lead.form_data = json.dumps(fd)
    db.commit()
    return fd["address_check"]


def sweep(limit: int = 40) -> int:
    """Background pass: newest leads first, any whose address changed since
    its last check. Only leads still being worked or booked, so the old
    backlog doesn't run up Google calls."""
    from datetime import timedelta
    from sqlalchemy import or_
    from database import Lead, get_db
    db = get_db()
    done = 0
    try:
        since = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
        rows = (db.query(Lead)
                .filter(Lead.is_test.isnot(True), Lead.address.isnot(None), Lead.address != "",
                        or_(Lead.created_at >= since, Lead.updated_at >= since))
                .order_by(Lead.created_at.desc())
                .all())
        for lead in rows:
            if done >= limit:
                break
            if not needs_check(lead):
                continue
            check(db, lead)
            done += 1
    finally:
        db.close()
    return done
