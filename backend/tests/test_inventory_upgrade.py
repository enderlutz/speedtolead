"""Follow-up #14: three-color inventory upgrade (owner decision 2026-12-05)."""
import copy
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import followup_copy as fc  # noqa: E402
from services import inventory_upgrade as iu  # noqa: E402
from services import sequence_b_blueprint as bp  # noqa: E402

NOW = datetime(2027, 1, 22, 16, 0, tzinfo=timezone.utc)
COUNTED = "2027-01-20T15:00:00+00:00"
EXACT = ("Hey Michael! We currently have some extra solid stain in our inventory, so we're offering a "
         "complimentary upgrade from our Signature package to our longer-lasting Legacy package. For your "
         "fence, that would be a $600 savings!\n\nThe three colors we have available are Pine Bark, "
         "Chocolate Chip and October Brown. Do any of these colors catch your eye?")


def _ready_promo():
    p = copy.deepcopy(iu.INVENTORY_UPGRADE_2026_12)
    p["approved_at"], p["verify_inventory"] = "2027-01-01", True
    for i, cid in enumerate(iu.COLOR_ORDER):
        c = p["colors"][cid]
        c["committed_gal"] = 2
        c["photo"] = {"fence_photo_id": f"ph{i}", "url": f"https://cdn.example/{cid}.jpg", "version": "v1",
                      "bytes": 400_000, "color_verified": "Alan", "permission": "Alan", "approved": "Alan"}
    return p


def _stock(**gallons):
    p = iu.INVENTORY_UPGRADE_2026_12["colors"]
    return {p[cid]["stain_id"]: {"gallons": gallons.get(cid, 20), "finish_type": "solid", "active": True,
                                 "last_counted_at": COUNTED} for cid in iu.COLOR_ORDER}


def _check(promo=None, tiers=None, sqft=900, stock=None, **kw):
    return iu.check(promo or _ready_promo(), estimate={"id": "e1", "tiers": tiers or {"signature": 2250, "legacy": 2850}},
                    sqft=sqft, stock=stock or _stock(), now=NOW, **kw)


def test_savings_examples_from_the_brief():
    for sig, leg, want in ((2250, 2850, "600"), (1850, 2300, "450"), (3200, 4000, "800"),
                           (2450.10, 2863.56, "413.46"), (10000, 11250, "1,250")):
        r = _check(tiers={"signature": sig, "legacy": leg})
        assert r.ok, r.blocked
        assert r.values["upgrade_savings"] == want


def test_bad_prices_block():
    for tiers, why in (({"legacy": 2850}, "no Signature"), ({"signature": 2250}, "no Legacy"),
                       ({"signature": 2250, "legacy": 2250}, "not priced above"),
                       ({"signature": 2850, "legacy": 2250}, "not priced above")):
        r = _check(tiers=tiers)
        assert not r.ok and any(why in b for b in r.blocked) and not r.attachments
    r = iu.check(_ready_promo(), estimate={"tiers": {"signature": 2250, "legacy": 2850}, "closed_tier": "legacy"},
                 sqft=900, stock=_stock(), now=NOW)
    assert not r.ok and any("already closed" in b for b in r.blocked)
    r = iu.check(_ready_promo(), estimate={"tiers": {"signature": 2250, "legacy": 2850}, "correction_pending": True},
                 sqft=900, stock=_stock(), now=NOW)
    assert any("correction pending" in b for b in r.blocked)


def test_ready_sends_three_photos_in_text_order():
    r = _check()
    assert r.ok and r.attachments == [f"https://cdn.example/{c}.jpg" for c in ("pine_bark", "chocolate_chip", "october_brown")]
    assert r.record["attachment_order"] == ["pine_bark", "chocolate_chip", "october_brown"]
    assert r.record["savings_cents"] == 60000 and r.record["colors"]["pine_bark"]["photo_id"] == "ph0"


def test_one_short_color_blocks_the_whole_message():
    # 900 sqft -> 6.4 gal + 10% = 7.1; 8 on hand - 2 promised = 6 free
    r = _check(stock=_stock(october_brown=8))
    assert not r.ok and any(b.startswith("October Brown: not enough stain") for b in r.blocked)
    r = _check(stock=_stock(pine_bark=-9))
    assert not r.ok and any("Pine Bark: not enough" in b for b in r.blocked)


def test_promised_gallons_and_counts_must_be_known():
    p = _ready_promo()
    p["colors"]["chocolate_chip"]["committed_gal"] = None
    assert any("Chocolate Chip: gallons already promised" in b for b in _check(promo=p).blocked)
    st = _stock()
    for v in st.values():
        v["last_counted_at"] = ""
    assert any("shelf count not verified" in b for b in _check(stock=st).blocked)
    st = _stock()
    next(iter(st.values()))["finish_type"] = "semi_transparent"
    assert any("Pine Bark: inventory row is not the solid finish" in b for b in _check(stock=st).blocked)


def test_photo_rules_block():
    for field, why in (("color_verified", "not confirmed as this solid color"), ("permission", "homeowner OK"),
                       ("approved", "not approved by the owner")):
        p = _ready_promo()
        p["colors"]["october_brown"]["photo"][field] = ""
        assert any(why in b for b in _check(promo=p).blocked)
    p = _ready_promo()
    p["colors"]["pine_bark"]["photo"] = None
    assert any("Pine Bark: no approved photo" in b for b in _check(promo=p).blocked)
    p = _ready_promo()
    p["colors"]["pine_bark"]["photo"]["url"] = "http://x/p.jpg"
    assert any("https" in b for b in _check(promo=p).blocked)
    p = _ready_promo()
    p["colors"]["pine_bark"]["photo"]["bytes"] = 900_000
    assert any("not MMS size" in b for b in _check(promo=p).blocked)


def test_promotion_rules_block():
    p = _ready_promo()
    p["approved_at"] = ""
    assert any("not approved by the owner" in b for b in _check(promo=p).blocked)
    assert any("already offered" in b for b in _check(prior_offers=[{"at": "x"}]).blocked)
    assert any("no stacking" in b for b in _check(other_promotion_on_estimate=True).blocked)
    assert any("square footage" in b for b in _check(sqft=0).blocked)


def test_planned_definition_waits_only_on_alans_approval():
    """As shipped: owner said no shelf check; the 3 picked photos wait on his OK."""
    p = iu.INVENTORY_UPGRADE_2026_12
    assert p["verify_inventory"] is False
    r = iu.check(p, estimate={"tiers": {"signature": 2250, "legacy": 2850}}, sqft=900, stock={}, now=NOW)
    assert not r.ok and not r.attachments and r.values == {"upgrade_savings": "600"}
    assert not any("stain" in b or "shelf" in b for b in r.blocked)
    assert any("not approved by the owner" in b for b in r.blocked)
    ready = copy.deepcopy(p)
    ready["approved_at"] = "2026-12-05"
    for c in ready["colors"].values():
        c["photo"]["permission"] = c["photo"]["approved"] = "Alan 2026-12-05"
    r = iu.check(ready, estimate={"tiers": {"signature": 2250, "legacy": 2850}}, sqft=900, stock={}, now=NOW)
    assert r.ok, r.blocked
    assert [u.rsplit("/", 1)[1] for u in r.attachments] == [
        "sterling_color_pine_bark_2026-12-05.jpg", "sterling_color_chocolate_chip_2026-12-05.jpg",
        "sterling_color_october_brown_2026-12-05.jpg"]
    root = Path(__file__).resolve().parents[2] / "frontend/public/followups"
    for cid in iu.COLOR_ORDER:
        f = root / f"sterling_color_{cid}_2026-12-05.jpg"
        assert f.stat().st_size == p["colors"][cid]["photo"]["bytes"] <= iu.MAX_PHOTO_BYTES


def test_15_exact_words_day_60_and_waits_for_video_setup():
    from zoneinfo import ZoneInfo
    c = ZoneInfo("America/Chicago")
    s = bp.slot(15)
    assert s.status == "approved" and s.kind == "sms" and len(s.variants) == 1
    exact = ("Hey Michael! We'd still love the opportunity to earn your business. If it would be helpful, we'd be "
             "happy to jump on a quick video call with you, take a closer look at your fence and answer any "
             "questions you might have. Would you be interested?")
    t = bp.preview(15, bp.LeadFacts(name="MICHAEL smith", video_consult_ready=True), None)[0]
    assert t.rendered.text == exact and not t.blocked and t.send_kind == "sms"
    assert bp.preview(15, bp.LeadFacts(name=""), None)[0].rendered.text.startswith("Hey there! We'd still")
    assert bp.preview(15, bp.LeadFacts(name="Ana"), None)[0].blocked.startswith("video calls not set up")
    a = datetime(2026, 12, 7, 15, 30, tzinfo=c)                 # Mon Dec 7 -> Fri Feb 5
    assert bp.due_at(15, a).astimezone(c).strftime("%a %Y-%m-%d %H:%M") == "Fri 2027-02-05 10:00"
    a = datetime(2026, 12, 6, 9, 0, tzinfo=c)                   # Day 60 is a Thursday
    assert bp.due_at(15, a).astimezone(c).strftime("%H:%M") == "10:00"
    assert not bp.slot(16).executable and all(not v.approved for v in bp.slot(16).variants)


def test_14_exact_words_and_blocks():
    s = bp.slot(14)
    assert s.status == "approved" and s.kind == "mms" and len(s.variants) == 1     # no SMS-only or 2-color version
    f = bp.LeadFacts(name="MICHAEL smith", upgrade_savings="600", assets_ready={"inventory_colors": True})
    t = bp.preview(14, f, None)[0]
    assert t.rendered.text == EXACT and not t.blocked and t.send_kind == "mms"
    t = bp.preview(14, bp.LeadFacts(name="", upgrade_savings="600", assets_ready={"inventory_colors": True}), None)[0]
    assert t.rendered.text.startswith("Hey there! We currently")
    assert bp.preview(14, bp.LeadFacts(name="Ana", assets_ready={"inventory_colors": True}), None)[0].blocked == "missing_upgrade_savings"
    f = bp.LeadFacts(name="Ana", upgrade_savings="600", upgrade_blocked="Pine Bark: no approved photo",
                     assets_ready={"inventory_colors": True})
    assert bp.preview(14, f, None)[0].blocked == "Pine Bark: no approved photo"
    f = bp.LeadFacts(name="Ana", upgrade_savings="600")
    assert bp.preview(14, f, None)[0].blocked == "asset not ready: inventory_colors"
    assert "$600" not in s.variants[0].body                                          # never hardcoded


def test_14_day_50_at_10_and_sunday_noon():
    from zoneinfo import ZoneInfo
    c = ZoneInfo("America/Chicago")
    a = datetime(2026, 12, 7, 15, 30, tzinfo=c)                 # Mon Dec 7 -> Tue Jan 26
    assert bp.due_at(14, a).astimezone(c).strftime("%a %Y-%m-%d %H:%M") == "Tue 2027-01-26 10:00"
    a = datetime(2026, 12, 4, 9, 0, tzinfo=c)                   # Fri Dec 4 -> Sun Jan 23 ... 12:05
    d = bp.due_at(14, a).astimezone(c)
    assert d.strftime("%a %H:%M") in ("Sat 10:00", "Sun 12:05")
    a = datetime(2027, 1, 24, 18, 0, tzinfo=c)                  # crosses the March DST change
    assert bp.due_at(14, a).astimezone(c).strftime("%H:%M") in ("10:00", "12:05")


def test_seasonal_offer_lookup_ignores_the_inventory_upgrade():
    from services import promotions

    class Row:
        def __init__(self, pid, start):
            self.promo_id, self.version, self.status, self.approved_at = pid, 1, "active", "x"
            self.starts_at, self.ends_at, self.eligible_json = start, "2099-01-01T00:00:00+00:00", "[]"
            self.id, self.name, self.benefit, self.clauses_json = pid, pid, "", "{}"

    class Q:
        def __init__(self, rows):
            self.rows = rows

        def query(self, *_):
            return self

        def filter(self, *_):
            return self

        def all(self):
            return self.rows

    rows = [Row("christmas", "2026-11-27T06:00:00+00:00"), Row("inventory-upgrade-2026-12", "2026-12-05T06:00:00+00:00")]
    got = promotions.active(Q(rows), now=NOW)
    assert got["promo_id"] == "christmas"


def test_17_alan_whole_day_exact_words():
    from zoneinfo import ZoneInfo
    c = ZoneInfo("America/Chicago")
    s = bp.slot(17)
    assert s.status == "approved" and s.call_day and s.assignee == "alan"
    assert s.reminder is None and s.grace is None                       # no 2-hour timer
    t = bp.preview(17, bp.LeadFacts(name="Michael Smith", agent="Lilly"), None)
    assert [x.variant.key for x in t] == ["call", "vm", "backup"] and not any(x.blocked for x in t)
    assert t[0].rendered.text.startswith("Hey Michael! This is Alan, the owner of Sterling Fence Staining.")
    assert "Lilly" not in " ".join(x.rendered.text for x in t)
    assert t[1].rendered.text.endswith("Feel free to give me a call back. Hope you're doing great!")
    assert t[2].rendered.text == ("Hey Michael! Alan here, the owner of Sterling Fence Staining. I wanted to personally "
                                  "reach out and see if there's anything we could have done differently to earn your "
                                  "business. I'd love to hear your thoughts!")
    assert not any("[offer" in v.body for v in s.variants)               # no automatic offer
    a = datetime(2026, 12, 7, 15, 30, tzinfo=c)                          # Mon Dec 7 -> Sun Mar 7, opens 12:05
    assert bp.due_at(17, a).astimezone(c).strftime("%a %Y-%m-%d %H:%M") == "Sun 2027-03-07 12:05"
    a = datetime(2026, 12, 9, 15, 30, tzinfo=c)                          # Wed Dec 9 -> Tue Mar 9, 9 AM
    assert bp.due_at(17, a).astimezone(c).strftime("%a %H:%M") == "Tue 09:00"
