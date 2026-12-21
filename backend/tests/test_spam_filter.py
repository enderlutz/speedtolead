"""Spam contacts are deleted from GoHighLevel: new ones by themselves after two
reads agree, old ones only from the review list (services/spam_filter.py,
Alan 2026-12-21)."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import spam_filter as sf

PITCH = "Hey Sterling Fence Staining, Diana here from a lead company. I can get you 3+ exclusive daily leads. Interested?"


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


@pytest.fixture
def world(db, monkeypatch):
    from config import get_settings
    from services import ghl
    w = {"reads": [], "answers": [], "deleted": []}

    def ask(content):
        w["reads"].append(content)
        return w["answers"].pop(0) if w["answers"] else {"spam": False, "why": ""}

    monkeypatch.setattr(sf, "_ask", ask)
    monkeypatch.setattr(ghl, "delete_contact", lambda cid, loc=None: w["deleted"].append((cid, loc)) or True)
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    return w


def _contact(db, cid="C1", loc="LOC", phone="+18325550111", name="", lead=True, version="contact", **kw):
    from database import Contact, Lead
    db.add(Contact(id=str(uuid.uuid4()), ghl_contact_id=cid, ghl_location_id=loc, name=name, phone=phone,
                   phone_key=phone[-10:], tags_json=json.dumps(kw.get("tags", []))))
    row = None
    if lead:
        row = Lead(id=str(uuid.uuid4()), ghl_contact_id=cid, ghl_location_id=loc, contact_phone=phone,
                   phone_key=phone[-10:], pipeline_version=version, status="contact" if version == "contact" else "new",
                   kanban_column="contact" if version == "contact" else "new_lead", form_data="{}")
        db.add(row)
    db.commit()
    return row


def test_spam_needs_two_reads_to_agree(world):
    world["answers"] = [{"spam": True, "why": "lead seller"}, {"spam": False}]
    assert sf.twice(PITCH) == (False, "lead seller")
    world["answers"] = [{"spam": True, "why": "lead seller"}, {"spam": True}]
    assert sf.twice(PITCH) == (True, "lead seller")
    assert sf.twice("") == (False, "")


def test_a_new_spam_text_is_deleted_and_logged(db, world):
    from database import Contact, Lead
    lead = _contact(db)
    world["answers"] = [{"spam": True, "why": "lead seller"}, {"spam": True}]
    out = sf.check_new(db, "C1", "LOC", PITCH)
    assert out["deleted"] is True
    assert world["deleted"] == [("C1", "LOC")]
    db.expire_all()
    assert db.query(Contact).filter(Contact.ghl_contact_id == "C1").first() is None
    assert db.query(Lead).filter(Lead.id == lead.id).one().status == "archived"     # archived, never erased
    log = sf.deleted(db)
    assert log[0]["id"] == "C1" and log[0]["by"] == "automatic" and log[0]["why"] == "lead seller"


@pytest.mark.parametrize("setup,why", [
    (dict(version="v2"), "a lead"),
    (dict(tags=["paid_in_full"]), "has customer tags"),
])
def test_never_deletes_a_lead_or_a_customer(db, world, setup, why):
    _contact(db, **setup)
    world["answers"] = [{"spam": True, "why": "x"}, {"spam": True}]
    contact = {"tags": setup.get("tags", [])}
    assert sf.safe_to_delete(db, "C1", contact)[1] == why
    assert sf.check_new(db, "C1", "LOC", PITCH, contact=contact)["spam"] is False
    assert world["deleted"] == []


def test_never_deletes_someone_with_a_lead_s_phone_or_the_team_s(db, world):
    from database import User
    _contact(db, cid="REAL", phone="+18325550111", version="v2")
    _contact(db, cid="C2", phone="+18325550111")
    assert sf.safe_to_delete(db, "C2")[1] == "same phone as a lead"
    db.add(User(id=str(uuid.uuid4()), username="crewx", password_hash="x", phone="+18325550222", role="worker"))
    db.commit()
    _contact(db, cid="C3", phone="+18325550222")
    assert sf.safe_to_delete(db, "C3")[1] == "same phone as the team"


def test_the_switch_turns_automatic_deletion_off(db, world):
    from database import SystemConfig
    _contact(db)
    SystemConfig.set(db, "spam_delete_on", "false")
    world["answers"] = [{"spam": True, "why": "x"}, {"spam": True}]
    assert sf.check_new(db, "C1", "LOC", PITCH)["spam"] is False and world["deleted"] == []


def test_old_spam_waits_on_the_list_until_alan_presses_delete(db, world):
    from database import Message
    _contact(db, cid="OLD", name="Anchor Leads")
    db.add(Message(id=str(uuid.uuid4()), ghl_contact_id="OLD", direction="inbound", body=PITCH, created_at=_ago(days=30)))
    _contact(db, cid="REALQ")
    db.add(Message(id=str(uuid.uuid4()), ghl_contact_id="REALQ", direction="inbound",
                   body="Can I get a quote to stain my fence?", created_at=_ago(days=30)))
    db.commit()
    world["answers"] = [{"spam": True, "why": "lead seller"}, {"spam": True}, {"spam": False}]
    out = sf.scan("LOC")
    assert out["added"] == 1
    assert [r["id"] for r in sf.review(db)] == ["OLD"] and world["deleted"] == []
    res = sf.delete_many(["OLD"], by="Alan")
    assert res == [{"id": "OLD", "ok": True, "reason": ""}]
    assert world["deleted"] == [("OLD", "LOC")] and sf.review(db) == []


def test_keep_takes_it_off_and_it_is_never_suggested_again(db, world):
    sf.suggest(db, [{"id": "K1", "loc": "LOC", "why": "x"}])
    assert sf.keep(db, ["K1"]) == 1 and sf.review(db) == []
    assert sf.suggest(db, [{"id": "K1", "loc": "LOC", "why": "x"}]) == 0
    _contact(db, cid="K1")
    world["answers"] = [{"spam": True, "why": "x"}, {"spam": True}]
    assert sf.check_new(db, "K1", "LOC", PITCH)["spam"] is False


def test_a_sterling_spam_text_is_deleted_instead_of_becoming_a_lead(db, world, monkeypatch):
    from database import Lead, SystemConfig
    from services import ghl
    from services import inbound_lead as il
    SystemConfig.set(db, "inbound_new_leads_on", "true")
    _contact(db)
    contact = {"id": "C1", "phone": "+18325550111", "dateAdded": _ago(seconds=20), "tags": [], "customFields": []}
    monkeypatch.setattr(ghl, "get_contact", lambda *a, **k: dict(contact))
    monkeypatch.setattr(ghl, "get_conversations", lambda *a, **k: [{"id": "conv"}])
    monkeypatch.setattr(ghl, "get_conversation_messages", lambda *a, **k: [
        {"id": "m1", "messageType": "TYPE_SMS", "direction": "inbound", "body": PITCH, "dateAdded": _ago(seconds=20)}])
    monkeypatch.setattr(il, "_model", lambda content: {"who": "not_lead", "why": "lead seller"})
    il._judged.clear()
    world["answers"] = [{"spam": True, "why": "lead seller"}, {"spam": True}]
    out = il.handle("C1", "LOC")
    assert out["status"] == "spam deleted" and world["deleted"] == [("C1", "LOC")]
    db.expire_all()
    assert db.query(Lead).filter(Lead.ghl_contact_id == "C1").one().status == "archived"


def test_saved_words_never_keep_a_card_number():
    from services import spam_filter
    out = spam_filter._shown("The card number. 4111 1111 1111 1111. Security code? 123")
    assert "4111" not in out and "1111" not in out
