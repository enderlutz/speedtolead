"""Anybody who writes to A&T's about a fence is copied to Sterling and put on
New lead, never texted (services/at_fence_handoff.py, Alan 2026-12-21)."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from services import at_fence_handoff as h
from services import inbound_lead as il


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def _ms(**kw):
    return int((datetime.now(timezone.utc) - timedelta(**kw)).timestamp() * 1000)


INTRO = "Hey This is Amy with A&T's Pressure Washing. We just received your information! what were you looking to have done?"


@pytest.fixture
def world(db, monkeypatch):
    from config import get_settings
    from services import contact_mirror, fast_sync, ghl, name_from_email, notifications, on_call
    w = {"at": {"id": "AT1", "firstName": "Test", "lastName": "Person", "phone": "+18325550199",
                "dateAdded": _ago(minutes=5), "tags": [], "customFields": []},
         "sterling": {}, "msgs": [
             {"id": "m1", "messageType": "TYPE_SMS", "direction": "outbound", "body": INTRO, "dateAdded": _ago(minutes=4)},
             {"id": "m2", "messageType": "TYPE_SMS", "direction": "inbound", "body": "Wanted to get a quote on fence staining",
              "dateAdded": _ago(minutes=3)}],
         "convs": [{"contactId": "AT1", "lastMessageDate": _ms(minutes=3)}],
         "upserts": [], "cards": 0, "alerts": [], "texts": [], "tags": [], "alan": [], "asked": []}

    def get_contact(cid, loc=None, api_key=None):
        if loc == "ATLOC":
            return dict(w["at"]) if cid == "AT1" else None
        return {"id": cid, "locationId": loc, "firstName": "Test", "lastName": "Person", "phone": w["at"]["phone"],
                "dateAdded": _ago(seconds=5), "tags": [], "customFields": [], **w["sterling"]}

    def upsert(loc, name="", phone="", email="", address="", zip_code="", source=""):
        w["upserts"].append(dict(loc=loc, name=name, phone=phone, source=source))
        return "ST1"

    monkeypatch.setattr(ghl, "get_contact", get_contact)
    monkeypatch.setattr(ghl, "upsert_contact", upsert)
    monkeypatch.setattr(ghl, "recent_conversations", lambda loc, since: [c for c in w["convs"] if c["lastMessageDate"] > since])
    monkeypatch.setattr(ghl, "get_conversations", lambda *a, **k: [{"id": "conv"}])
    monkeypatch.setattr(ghl, "get_conversation_messages", lambda *a, **k: list(w["msgs"]))
    monkeypatch.setattr(ghl, "find_opportunity_for_contact", lambda *a, **k: None)
    monkeypatch.setattr(ghl, "create_opportunity", lambda **k: w.__setitem__("cards", w["cards"] + 1) or "opp1")
    monkeypatch.setattr(ghl, "update_contact_core_fields", lambda cid, **k: True)
    monkeypatch.setattr(ghl, "send_sms", lambda cid, body, **k: w["texts"].append((cid, body)) or True)
    monkeypatch.setattr(ghl, "add_contact_tag", lambda *a, **k: w["tags"].append(a) or True)
    monkeypatch.setattr(notifications, "send_sms", lambda cid, msg, *a, **k: w["alerts"].append((cid, msg)) or True)
    monkeypatch.setattr(notifications, "send_whatsapp", lambda cid, msg, *a, **k: w["alerts"].append((cid, msg)) or True)
    monkeypatch.setattr(on_call, "start_clock", lambda lid, *a, **k: "")
    monkeypatch.setattr(name_from_email, "check_lead_soon", lambda *a, **k: None)
    monkeypatch.setattr(fast_sync, "want", lambda *a, **k: None)
    monkeypatch.setattr(contact_mirror, "at_accounts", lambda: [("ATLOC", "A&T's")])
    monkeypatch.setattr(h, "_alan", lambda text: w["alan"].append(text))
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    monkeypatch.setattr(get_settings(), "owner_ghl_contact_id", "ALAN")
    monkeypatch.setattr(il, "_model", lambda content: w["asked"].append(content) or {"who": "lead", "why": "wants a fence stain quote"})
    h._fails.clear()
    return w


def _lead(db, cid="ST1"):
    from database import Lead
    db.expire_all()
    return db.query(Lead).filter(Lead.ghl_contact_id == cid).first()


@pytest.mark.parametrize("words,yes", [
    ("Wanted to get a quote on fence staining", True),
    ("can you clean my fence", True),
    ("Quiero pintar mi cerca", True),
    ("how much to stain my deck", True),
    ("I need the oil stains off my driveway", False),
    ("house wash and windows please", False),
    ("", False),
])
def test_what_counts_as_a_fence(words, yes):
    assert h.about_fence(words) is yes


def test_a_fence_ask_to_a_and_t_becomes_a_sterling_new_lead_with_no_text(db, world):
    assert h.sweep(db) == 1
    lead = _lead(db)
    assert lead is not None and lead.ghl_location_id == "LOC"
    assert (lead.pipeline_version or "") != "contact" and lead.sales_stage == "new_lead"
    assert world["upserts"] == [dict(loc="LOC", name="Test Person", phone="+18325550199", source="A&T's Pressure Washing")]
    assert world["cards"] == 1
    assert world["texts"] == [] and world["tags"] == []          # the customer gets nothing
    fd = json.loads(lead.form_data)
    assert "fence staining" in fd[il.KEY]["said"] and fd[il.KEY]["how"] == "at"
    assert "A&T: Hey This is Amy" in world["asked"][0]           # their words read with A&T's side for context
    assert any("asked A&T's Pressure Washing about their fence" in m for _, m in world["alerts"])


def test_each_a_and_t_contact_moves_once(db, world):
    assert h.sweep(db) == 1
    world["convs"][0]["lastMessageDate"] = _ms(seconds=1)       # they text A&T's again
    assert h.sweep(db) == 0
    assert len(world["upserts"]) == 1 and world["cards"] == 1


def test_not_about_a_fence_stays_with_a_and_t_but_is_read_again_later(db, world):
    world["msgs"][1]["body"] = "Need my driveway pressure washed"
    assert h.sweep(db) == 0
    assert world["upserts"] == [] and _lead(db) is None
    world["msgs"].append({"id": "m3", "messageType": "TYPE_SMS", "direction": "inbound",
                          "body": "also my fence", "dateAdded": _ago(seconds=2)})
    world["convs"][0]["lastMessageDate"] = _ms(seconds=2)
    assert h.sweep(db) == 1


def test_only_their_words_count_not_a_and_t_s(db, world):
    world["msgs"][0]["body"] = "We also stain fences!"
    world["msgs"][1]["body"] = "Just the house please"
    assert h.sweep(db) == 0 and world["upserts"] == []


def test_somebody_already_a_sterling_lead_is_not_moved_and_alan_is_told(db, world):
    import uuid
    from database import Lead
    db.add(Lead(id=str(uuid.uuid4()), ghl_contact_id="OLD", ghl_location_id="LOC", contact_name="Test Person",
                contact_phone="+18325550199", phone_key="8325550199", pipeline_version="v2", form_data="{}"))
    db.commit()
    assert h.sweep(db) == 0
    assert world["upserts"] == [] and world["cards"] == 0
    assert len(world["alan"]) == 1 and "already a Sterling lead" in world["alan"][0]


def test_opted_out_on_a_and_t_is_not_moved(db, world):
    world["at"]["dnd"] = True
    assert h.sweep(db) == 0 and world["upserts"] == []


def test_the_switch_turns_it_off(db, world):
    from database import SystemConfig
    SystemConfig.set(db, "at_fence_handoff_on", "false")
    assert h.sweep(db) == 0 and world["upserts"] == []


def test_a_failure_is_tried_again_then_given_up(db, world, monkeypatch):
    from services import ghl
    monkeypatch.setattr(ghl, "upsert_contact", lambda *a, **k: None)
    for _ in range(h.MAX_FAILS):
        assert h.sweep(db) == 0
    assert any("failed 3 times" in t for t in world["alan"])
    assert h._done(db)["AT1"]["status"] == "gave up"


def test_the_contact_already_copied_by_hand_is_reused(db, world):
    """A person copied the contact to Sterling first; the phone
    match (GHL upsert) finds it and the same contact goes on New lead."""
    import uuid
    from database import Lead
    db.add(Lead(id=str(uuid.uuid4()), ghl_contact_id="ST1", ghl_location_id="LOC", contact_phone="+18325550199",
                phone_key="8325550199", status="contact", kanban_column="contact", pipeline_version="contact",
                form_data="{}"))
    db.commit()
    assert h.sweep(db) == 1
    from database import Lead as L
    db.expire_all()
    assert db.query(L).filter(L.phone_key == "8325550199").count() == 1
    assert (_lead(db).pipeline_version or "") != "contact"


# ── the estimate text says who we are (Alan, 2026-12-21) ─────────────────

def _plain_lead(db, **kw):
    import uuid
    from database import Lead
    row = Lead(**{**dict(id=str(uuid.uuid4()), ghl_contact_id="X" + uuid.uuid4().hex[:6], ghl_location_id="LOC",
                         pipeline_version="v2", form_data="{}"), **kw})
    db.add(row)
    db.commit()
    return row


def test_a_moved_lead_s_estimate_text_says_we_are_a_and_t_s_sister_company(db, world):
    h.sweep(db)
    text = h.estimate_text(db, _lead(db), "https://x.test/p/abc")
    assert text == ("Here it is!\nSterling Fence Staining - Your Estimate\n\n"
                    "We're the sister company of A&T's Pressure Washing, and we handle all of their fence staining."
                    "\n\nhttps://x.test/p/abc")
    assert len(text) <= 320 and text.isascii()


def test_a_contact_copied_by_hand_from_a_and_t_s_gets_it_too(db):
    import uuid
    from database import Contact
    lead = _plain_lead(db)
    db.add(Contact(id=str(uuid.uuid4()), ghl_contact_id=lead.ghl_contact_id, ghl_location_id="LOC",
                   name="Test Person", source="A&T's Pressure Washing"))
    db.commit()
    assert "sister company of A&T's" in h.estimate_text(db, lead, "u")


def test_everybody_else_s_estimate_text_is_unchanged(db):
    lead = _plain_lead(db, form_data=json.dumps({"came_in": {"how": "text"}}))
    assert h.estimate_text(db, lead, "u") == "Here it is!\nSterling Fence Staining - Your Estimate\n\nu"
    brick = _plain_lead(db, form_data=json.dumps({"came_in": {"how": "at"}}))
    assert h.estimate_text(db, brick, "u", "Sterling Brick Staining") == "Here it is!\nSterling Brick Staining - Your Estimate\n\nu"
