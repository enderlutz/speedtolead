"""Mistyped addresses (Alan, 2026-12-18): A customer's lead said "24816 bramblewod
lane" with ZIP 77429; the house is 24816 Bramblewood Ln, Waller 77484, and the
lead page's map went to a country road. Google's read of every new or changed
address now either fixes a clear typo (switch on), suggests it (switch off),
or asks the office to check. A different house number is never fixed."""
import json
import uuid

import pytest
from fastapi import HTTPException

from api.leads import AddressCheckAction, address_check_action, get_lead
from database import Lead, SystemConfig
from services import address_check, sales_flags

USER = {"sub": "alanbonner", "name": "Alan"}


def _cand(num="24816", route="Bramblewood Ln", zip_code="77484", city="Waller",
          lat=29.9871204, lng=-95.902375, in_houston=True):
    return {"street_number": num, "route": route, "route_long": route, "city": city, "zip_code": zip_code,
            "lat": lat, "lng": lng, "formatted_address": f"{num} {route}, {city}, TX {zip_code}, USA",
            "location_type": "ROOFTOP", "partial_match": True, "in_houston": in_houston}


TYPO = [_cand()]


def _lead(db, address="24816 bramblewod lane", zip_code="77429", **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Test Person", contact_phone="+15550000000",
                address=address, zip_code=zip_code, ghl_contact_id=kw.pop("ghl_contact_id", "c-test"),
                form_data=json.dumps(kw.pop("form_data", {})), lat=kw.pop("lat", 0.0), lng=kw.pop("lng", 0.0),
                **kw)
    db.add(lead)
    db.commit()
    return lead


def _fd(lead):
    return json.loads(lead.form_data or "{}")


@pytest.fixture
def ghl_pushes(monkeypatch):
    pushes = []
    monkeypatch.setattr("services.ghl.update_contact_core_fields",
                        lambda cid, **kw: pushes.append((cid, kw)) or True)
    return pushes


# ── decide ─────────────────────────────────────────────────────────────────

def test_a_misspelled_street_is_a_typo_to_fix():
    d = address_check.decide("24816 bramblewod lane", "77429", TYPO)
    assert d["status"] == "fix"
    assert d["suggestion"]["address"] == "24816 Bramblewood Ln"
    assert d["suggestion"]["zip_code"] == "77484"


def test_same_house_is_ok():
    assert address_check.decide("24816 Bramblewood Lane", "77484", TYPO)["status"] == "ok"
    assert address_check.decide("24816 bramblewood ln", "", TYPO)["status"] == "ok"


def test_right_street_wrong_zip_is_a_fix():
    assert address_check.decide("24816 Bramblewood Ln", "77429", TYPO)["status"] == "fix"


def test_other_house_number_is_never_fixed():
    d = address_check.decide("24861 bramblewod lane", "77429", TYPO)
    assert d["status"] == "check"


def test_far_off_street_is_asked_not_fixed():
    assert address_check.decide("24816 Cypress Rosehill Rd", "77429", TYPO)["status"] == "check"


def test_outside_houston_is_asked():
    far = [_cand(in_houston=False)]
    assert address_check.decide("24816 bramblewod lane", "77429", far)["status"] == "check"


def test_nothing_found():
    assert address_check.decide("24816 bramblewod lane", "77429", [])["status"] == "not_found"


def test_city_kept_when_they_typed_one():
    d = address_check.decide("24816 bramblewod lane, Cypress TX", "77429", TYPO)
    assert d["suggestion"]["address"] == "24816 Bramblewood Ln, Waller"


def test_no_house_number_is_not_checked(db):
    assert not address_check.needs_check(_lead(db, address="Bramblewood Lane", ghl_contact_id="c-a"))
    assert not address_check.needs_check(_lead(db, address="", ghl_contact_id="c-b"))


# ── check ──────────────────────────────────────────────────────────────────

def test_switch_off_only_suggests(db, ghl_pushes):
    lead = _lead(db)
    st = address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)
    assert st["status"] == "suggest"
    assert lead.address == "24816 bramblewod lane" and lead.zip_code == "77429"
    assert ghl_pushes == []
    assert not address_check.needs_check(lead)   # asked once per address


def test_switch_on_fixes_lead_and_ghl(db, ghl_pushes):
    SystemConfig.set(db, sales_flags.ADDRESS_AUTOFIX, "true")
    db.commit()
    lead = _lead(db)
    st = address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)
    assert st["status"] == "fixed"
    assert (lead.address, lead.zip_code) == ("24816 Bramblewood Ln", "77484")
    assert (round(lead.lat, 4), round(lead.lng, 4)) == (29.9871, -95.9024)
    assert st["typed"] == "24816 bramblewod lane" and st["typed_zip"] == "77429"
    assert "Address fixed" in _fd(lead)["notes"]
    assert ghl_pushes == [("c-test", {"address": "24816 Bramblewood Ln", "zip_code": "77484", "location_id": None})]
    assert not address_check.needs_check(lead)


def test_switch_on_never_fixes_a_check(db, ghl_pushes):
    SystemConfig.set(db, sales_flags.ADDRESS_AUTOFIX, "true")
    db.commit()
    lead = _lead(db, address="24861 bramblewod lane")
    assert address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)["status"] == "check"
    assert lead.address == "24861 bramblewod lane" and ghl_pushes == []


def test_no_google_answer_changes_nothing(db):
    lead = _lead(db)
    assert address_check.check(db, lead, candidates_fn=lambda a, z: None) == {}
    assert address_check.needs_check(lead)        # tried again later


def test_ok_saves_the_map_point(db):
    lead = _lead(db, address="24816 Bramblewood Ln", zip_code="77484")
    assert address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)["status"] == "ok"
    assert round(lead.lat, 4) == 29.9871


def test_changed_address_drops_the_old_pin(db):
    lead = _lead(db, address="24816 Bramblewood Ln", zip_code="77484")
    address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)
    lead.address = "999 Nowhere Rd"
    db.commit()
    assert address_check.needs_check(lead)
    assert address_check.check(db, lead, candidates_fn=lambda a, z: [])["status"] == "not_found"
    assert (lead.lat, lead.lng) == (0.0, 0.0)


# ── the lead page ──────────────────────────────────────────────────────────

def test_use_it_button(db, ghl_pushes):
    lead = _lead(db)
    address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)
    out = address_check_action(lead.id, AddressCheckAction(action="use"), USER)
    assert (out["address"], out["zip_code"]) == ("24816 Bramblewood Ln", "77484")
    assert round(out["lat"], 4) == 29.9871
    fd = out["form_data"] if isinstance(out["form_data"], dict) else json.loads(out["form_data"])
    assert fd["address_check"]["by"] == "Alan"
    assert len(ghl_pushes) == 1


def test_its_right_button_stops_asking(db, ghl_pushes):
    lead = _lead(db)
    address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)
    address_check_action(lead.id, AddressCheckAction(action="keep"), USER)
    db.expire_all()
    lead = db.get(Lead, lead.id)
    assert lead.address == "24816 bramblewod lane"
    assert _fd(lead)["address_check"]["status"] == "kept"
    assert not address_check.needs_check(lead)
    assert ghl_pushes == []


def test_use_it_without_a_suggestion_is_refused(db):
    lead = _lead(db)
    with pytest.raises(HTTPException) as e:
        address_check_action(lead.id, AddressCheckAction(action="use"), USER)
    assert e.value.status_code == 400


def test_opening_the_lead_checks_it(db, monkeypatch):
    monkeypatch.setattr("services.geocoder.street_candidates", lambda a, z="", **k: TYPO)
    lead = _lead(db)
    out = get_lead(lead.id)
    fd = out["form_data"] if isinstance(out["form_data"], dict) else json.loads(out["form_data"])
    assert fd["address_check"]["status"] == "suggest"


def test_apartment_number_is_kept_and_freeway_matches():
    katy = [_cand(num="8810", route="Katy Fwy", zip_code="77024", city="Houston", lat=29.78, lng=-95.46)]
    assert address_check.split_street("8810 Katy Freeway#12") == ("8810", "Katy Freeway", False)
    assert address_check.decide("8810 Katy Freeway#12", "77024", katy)["status"] == "ok"
    d = address_check.decide("8810 Katy Frewy Apt 12", "77024", katy)
    assert d["status"] == "fix" and d["suggestion"]["address"] == "8810 Katy Fwy #12"


def test_ok_never_moves_a_point_already_saved(db):
    lead = _lead(db, address="24816 Bramblewood Ln", zip_code="77484", lat=29.5, lng=-95.5)
    assert address_check.check(db, lead, candidates_fn=lambda a, z: TYPO)["status"] == "ok"
    assert (lead.lat, lead.lng) == (29.5, -95.5)


def test_unsure_answers_are_read_again_after_an_update(db):
    lead = _lead(db, address="8810 Katy Freeway#12", zip_code="77024",
                 form_data={"address_check": {"for": "8810 katy freeway#12|77024", "status": "check"}})
    assert address_check.needs_check(lead)
    katy = [_cand(num="8810", route="Katy Fwy", zip_code="77024", city="Houston")]
    assert address_check.check(db, lead, candidates_fn=lambda a, z: katy)["status"] == "ok"
    assert not address_check.needs_check(lead)
