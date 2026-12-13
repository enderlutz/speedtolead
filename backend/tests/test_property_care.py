"""Property Care, Part A (brief 2026-12-12): A&T prices, the 30% line, and the
cleaner's inspection reaching Alan once. Nothing here texts a customer."""
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import property_care as api_pc
from api.auth import get_current_user
from database import CompanyCamJob, CompanyCamPhoto, Lead, SystemConfig
from property_care_models import PropertyInspection
from services import property_care as pc

G = pc.DEFAULT_GUIDE


def price(service, **metrics):
    r = pc.price_service(service, metrics, G)
    assert r["priced"], r["problems"]
    return r["pref_cents"], r["reg_cents"]


# The brief's own examples (section 6), to the cent.
@pytest.mark.parametrize("service,metrics,pref,reg,max_cost", [
    ("house_wash", {"sqft": 2000, "stories": 1}, 40000, 48000, 28000),
    ("house_wash", {"sqft": 2500, "stories": 2}, 55000, 66000, 38500),
    ("driveway", {"sqft": 600}, 25000, 30000, 17500),
    ("driveway", {"sqft": 1200}, 36000, 43200, 25200),
    ("extra_walkway", {"sqft": 250}, 7500, 9000, 5250),
    ("windows", {"panes_1": 20, "panes_2": 10}, 32000, 38400, 22400),
    ("windows", {"panes_1": 8, "panes_2": 4}, 20000, 24000, 14000),
    ("gutters", {"lf_1": 100, "lf_2": 80}, 31000, 37200, 21700),
    ("roof", {"sqft": 2500}, 100000, 120000, 70000),
    ("patio", {"sqft": 400}, 14000, 16800, 9800),
    ("pool_deck", {"sqft": 800}, 32000, 38400, 22400),
])
def test_brief_examples(service, metrics, pref, reg, max_cost):
    assert price(service, **metrics) == (pref, reg)
    assert pc.max_cost_cents(pref) == max_cost


def test_two_story_rate_is_not_rounded():
    # 2,001 sq ft x $0.264 = $528.264 -> $528.26 regular (never x $0.26).
    assert price("house_wash", sqft=2001, stories=2)[1] == 52826


def test_minimum_applies_once_across_floors():
    # 5 + 5 panes = $110 at the floor rates; one $200 minimum, not two.
    assert price("windows", panes_1=5, panes_2=5)[0] == 20000


@pytest.mark.parametrize("service,metrics", [
    ("driveway", {}), ("driveway", {"sqft": 0}), ("driveway", {"sqft": -5}),
    ("driveway", {"sqft": "nan"}), ("driveway", {"sqft": "abc"}),
    ("house_wash", {"sqft": 2000}), ("house_wash", {"sqft": 2000, "stories": 3}),
    ("windows", {"panes_1": 2.5}), ("gutters", {"lf_1": 0, "lf_2": 0}),
])
def test_missing_or_bad_sizes_are_never_priced(service, metrics):
    assert not pc.price_service(service, metrics, G)["priced"]


def test_thirty_percent_line():
    ok = pc.price_line("driveway", {"metrics": {"sqft": 600}, "cost_cents": 17500}, G)
    assert ok["ready"] and ok["margin_pct"] == 30.0
    bad = pc.price_line("driveway", {"metrics": {"sqft": 600}, "cost_cents": 17501}, G)
    assert not bad["ready"] and bad["min_safe_cents"] == 25002


def test_cost_is_required_and_zero_needs_a_note():
    assert "Type your cost" in pc.price_line("patio", {"metrics": {"sqft": 400}}, G)["problems"]
    assert not pc.price_line("patio", {"metrics": {"sqft": 400}, "cost_cents": 0}, G)["ready"]
    assert pc.price_line("patio", {"metrics": {"sqft": 400}, "cost_cents": 0, "cost_note": "crew already there"}, G)["ready"]


def test_override_needs_a_reason_and_still_keeps_30():
    line = {"metrics": {"sqft": 600}, "cost_cents": 17500, "override_cents": 22000}
    assert not pc.price_line("driveway", line, G)["ready"]
    line["override_reason"] = "neighbor deal"
    r = pc.price_line("driveway", line, G)
    assert r["final_cents"] == 22000 and not r["ready"]       # $175 cost on $220 is under 30%


def test_regular_price_shown_only_when_real():
    line = {"metrics": {"sqft": 600}, "cost_cents": 10000}
    assert not pc.price_line("driveway", line, G)["show_regular"]
    real = {**G, "regular_is_real": True}
    r = pc.price_line("driveway", line, real)
    assert r["show_regular"] and r["savings_cents"] == 5000     # $50 off, never "20% off"


def test_small_items_need_another_service():
    assert pc.price_line("extra_walkway", {"metrics": {"sqft": 250}, "cost_cents": 1000}, G)["needs_bundle"]
    assert not pc.price_line("driveway", {"metrics": {"sqft": 600}, "cost_cents": 1000}, G)["needs_bundle"]


def test_guide_edits_are_checked_and_versioned(db):
    g = pc.save_guide(db, {"services": {"patio": {"rates": {"sqft": {"pref": "0.38"}}}}}, "Alan")
    assert g["services"]["patio"]["rates"]["sqft"]["pref"] == "0.38" and g["version"] == 2
    assert pc.load_guide(db)["services"]["driveway"]["rates"]["sqft"]["pref"] == "0.30"
    with pytest.raises(ValueError):
        pc.save_guide(db, {"services": {"patio": {"rates": {"sqft": {"pref": "-1"}}}}}, "Alan")
    assert pc.guide_history(db)[0]["by"] == "Alan"


# ── The flow ──────────────────────────────────────────────────────────────

CHRIS = {"sub": "ChrisMoran", "name": "Chris", "role": "worker", "perms": ["company_cam"]}
ALAN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


@pytest.fixture
def flow(db, monkeypatch):
    lead_id = str(uuid.uuid4())
    db.add(Lead(id=lead_id, contact_name="Maria Lopez", address="123 Oak St, Cypress, TX"))
    db.add(CompanyCamJob(id=str(uuid.uuid4()), lead_id=lead_id,
                         crew_json='[{"username": "ChrisMoran", "date": "", "task": "cleaning"}]'))
    db.commit()
    sent = []
    import services.after_pay_hooks as hooks
    monkeypatch.setattr(hooks, "alert_alan", lambda text: sent.append(text))
    import api.permissions as perms
    real = perms.require_perm

    def fake(key):
        def check(user):
            if user.get("role") == "admin" or key in (user.get("perms") or []):
                return user
            from fastapi import HTTPException
            raise HTTPException(403, "no")
        return check
    monkeypatch.setattr(perms, "require_perm", fake)
    app = FastAPI()
    app.include_router(api_pc.router, prefix="/api")
    who = {"u": CHRIS}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    yield {"c": TestClient(app), "lead": lead_id, "sent": sent, "who": who, "db": db}
    perms.require_perm = real


def _photo(db, lead_id, service):
    db.add(CompanyCamPhoto(id=uuid.uuid4().hex, lead_id=lead_id, section=f"pc_{service}", seq=1))
    db.commit()


def test_cleaner_sees_nothing_until_switched_on(flow):
    c, lead = flow["c"], flow["lead"]
    assert c.get(f"/api/company-cam/{lead}/inspection").json()["visible"] is False
    assert c.put(f"/api/company-cam/{lead}/inspection", json={"services": ["driveway"]}).status_code == 403
    flow["who"]["u"] = ALAN
    assert c.get(f"/api/company-cam/{lead}/inspection").json()["visible"] is True


def test_submit_needs_a_photo_per_box_then_texts_alan_once(flow):
    c, lead, db = flow["c"], flow["lead"], flow["db"]
    SystemConfig.set(db, pc.CREW_SWITCH, "on")
    assert c.post(f"/api/company-cam/{lead}/inspection/submit").status_code == 400
    c.put(f"/api/company-cam/{lead}/inspection", json={"services": ["driveway", "windows", "bogus"]})
    _photo(db, lead, "driveway")
    r = c.post(f"/api/company-cam/{lead}/inspection/submit")
    assert r.status_code == 400 and "Exterior Window Cleaning" in r.json()["detail"]
    _photo(db, lead, "windows")
    assert c.post(f"/api/company-cam/{lead}/inspection/submit").status_code == 200
    assert c.post(f"/api/company-cam/{lead}/inspection/submit").status_code == 200   # a retry
    assert len(flow["sent"]) == 1
    text = flow["sent"][0]
    assert text.startswith("New property inspection - Maria Lopez, 123 Oak St. 2 services to price.")
    assert "/property-care/" in text


def test_nothing_to_offer_counts_but_sends_nothing(flow):
    c, lead, db = flow["c"], flow["lead"], flow["db"]
    SystemConfig.set(db, pc.CREW_SWITCH, "on")
    c.put(f"/api/company-cam/{lead}/inspection", json={"services": ["roof"]})
    st = c.put(f"/api/company-cam/{lead}/inspection", json={"no_extra": True}).json()
    assert st["picked"] == [] and st["no_extra"]
    assert c.post(f"/api/company-cam/{lead}/inspection/submit").status_code == 200
    assert flow["sent"] == []
    flow["who"]["u"] = ALAN
    items = c.get("/api/property-care").json()["items"]
    assert items[0]["lane"] == "no_opportunities"


def test_crew_cannot_open_the_pricing(flow):
    c = flow["c"]
    assert c.get("/api/property-care").status_code == 403
    assert c.get("/api/property-care/price-guide").status_code == 403


def test_alan_prices_it_and_edits_the_text(flow):
    c, lead, db = flow["c"], flow["lead"], flow["db"]
    flow["who"]["u"] = ALAN
    c.put(f"/api/company-cam/{lead}/inspection", json={"services": ["driveway", "patio"]})
    _photo(db, lead, "driveway")
    _photo(db, lead, "patio")
    c.post(f"/api/company-cam/{lead}/inspection/submit")
    iid = db.query(PropertyInspection).first().id
    d = c.get(f"/api/property-care/{iid}").json()
    assert d["lane"] == "needs_pricing" and d["message"].startswith("Hey Maria!") and d["can_send"] is False
    d = c.patch(f"/api/property-care/{iid}", json={"lines": {
        "driveway": {"metrics": {"sqft": 1200}, "cost_cents": 20000},
        "patio": {"metrics": {"sqft": 400}, "cost_cents": 9000}}}).json()
    assert d["lane"] == "ready_to_send" and d["total_cents"] == 36000 + 14000
    assert c.patch(f"/api/property-care/{iid}", json={"lines": {"patio": {"excluded": True}}}).status_code == 400
    d = c.patch(f"/api/property-care/{iid}", json={"lines": {"patio": {"excluded": True, "exclude_reason": "pavers"}},
                                                   "message": "Hi Maria, a few extras: [link]"}).json()
    assert d["total_cents"] == 36000 and d["message"] == "Hi Maria, a few extras: [link]"
    assert c.patch(f"/api/property-care/{iid}", json={"message": "  "}).status_code == 400
    assert c.patch(f"/api/property-care/{iid}", json={"lines": {"roof": {"cost_cents": 1}}}).status_code == 400
    d = c.patch(f"/api/property-care/{iid}", json={"close_reason": "Customer moving"}).json()
    assert d["lane"] == "closed"


def test_inspection_photo_sections_are_valid():
    from services.company_cam import valid_section
    assert valid_section("pc_driveway") and not valid_section("pc_nonsense")


def test_cleaner_uploads_real_photos_and_it_reaches_the_board(flow, monkeypatch):
    """Alan 2026-12-13: Chris ticks a box on the job page, uploads through the
    same photo endpoint the page uses, and it lands on the Property care
    board: In progress while he works, Needs pricing once he submits."""
    from api import company_cam as api_cc
    import services.supabase_storage as st
    monkeypatch.setattr(st, "upload_image", lambda bucket, path, data, mime: f"https://x/{path}")
    c, lead, db = flow["c"], flow["lead"], flow["db"]
    c.app.include_router(api_cc.router, prefix="/api")
    SystemConfig.set(db, pc.CREW_SWITCH, "on")
    assert c.get(f"/api/company-cam/{lead}/inspection").json()["visible"] is True
    c.put(f"/api/company-cam/{lead}/inspection", json={"services": ["driveway"]})
    r = c.post(f"/api/company-cam/{lead}/photos", data={"section": "pc_driveway"},
               files={"file": ("d.jpg", b"\xff\xd8fake", "image/jpeg")})
    assert r.status_code == 200, r.text
    assert c.get(f"/api/company-cam/{lead}").json()["photos"]["pc_driveway"]
    st_ = c.get(f"/api/company-cam/{lead}/inspection").json()
    assert st_["photo_counts"] == {"driveway": 1}
    flow["who"]["u"] = ALAN
    item = c.get("/api/property-care").json()["items"][0]
    assert item["lane"] == "in_progress" and item["photo_counts"] == {"driveway": 1}
    flow["who"]["u"] = CHRIS
    assert c.post(f"/api/company-cam/{lead}/inspection/submit").status_code == 200
    flow["who"]["u"] = ALAN
    item = c.get("/api/property-care").json()["items"][0]
    assert item["lane"] == "needs_pricing" and item["name"] == "Maria Lopez"
    assert len(flow["sent"]) == 1 and "1 service to price" in flow["sent"][0]
