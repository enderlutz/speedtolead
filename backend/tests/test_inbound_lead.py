"""People who text or call become New Leads, already filled in
(services/inbound_lead.py, Alan 2026-12-15)."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import inbound_lead as il


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


TEXT = "I would like to get an estimate on refinishing my fence.\n100 Test Ct\nRichmond Tx 77407"
ANSWER = {"who": "lead", "why": "wants fence refinished", "address": "100 Test Ct", "city": "Richmond", "zip": "77407"}


@pytest.fixture
def world(db, monkeypatch):
    from config import get_settings
    from database import SystemConfig
    from services import fast_sync, ghl, name_from_email, notifications, on_call
    db.add(SystemConfig(key="inbound_new_leads_on", value="true", updated_at=""))
    db.commit()
    w = {"contact": {"id": "C1", "phone": "+18325550101", "dateAdded": _ago(seconds=20), "tags": [],
                     "createdBy": {"source": "CONVERSATIONS"}, "customFields": []},
         "msgs": [{"id": "m1", "messageType": "TYPE_SMS", "direction": "inbound", "body": TEXT, "dateAdded": _ago(seconds=20)}],
         "answer": dict(ANSWER), "asked": [], "cards": 0, "alerts": [], "pushed": [], "texts": [], "tags": [], "wanted": [],
         "clock": []}
    monkeypatch.setattr(ghl, "get_contact", lambda cid, loc=None, api_key=None: dict(w["contact"]))
    monkeypatch.setattr(ghl, "get_conversations", lambda *a, **k: [{"id": "conv"}])
    monkeypatch.setattr(ghl, "get_conversation_messages", lambda *a, **k: list(w["msgs"]))
    monkeypatch.setattr(ghl, "find_opportunity_for_contact", lambda *a, **k: None)
    monkeypatch.setattr(ghl, "create_opportunity", lambda **k: w.__setitem__("cards", w["cards"] + 1) or "opp1")
    monkeypatch.setattr(ghl, "update_contact_core_fields", lambda cid, **k: w["pushed"].append(k) or True)
    monkeypatch.setattr(ghl, "send_sms", lambda cid, body, **k: w["texts"].append((cid, body)) or True)
    monkeypatch.setattr(ghl, "add_contact_tag", lambda *a, **k: w["tags"].append(a) or True)
    monkeypatch.setattr(notifications, "send_sms", lambda cid, msg, *a, **k: w["alerts"].append((cid, msg)) or True)
    monkeypatch.setattr(notifications, "send_whatsapp", lambda cid, msg, *a, **k: w["alerts"].append((cid, msg)) or True)
    monkeypatch.setattr(on_call, "start_clock", lambda lid, *a, **k: w["clock"].append(lid) or "")
    monkeypatch.setattr(name_from_email, "check_lead_soon", lambda *a, **k: None)
    monkeypatch.setattr(fast_sync, "want", lambda lid, *a, **k: w["wanted"].append(lid))
    monkeypatch.setattr(get_settings(), "ghl_location_id", "LOC")
    monkeypatch.setattr(get_settings(), "owner_ghl_contact_id", "ALAN")
    monkeypatch.setattr(il, "_model", lambda content: w["asked"].append(content) or dict(w["answer"]))
    il._judged.clear()
    return w


def _lead(db):
    from database import Lead
    db.expire_all()
    return db.query(Lead).filter(Lead.ghl_contact_id == "C1").one()


def _shadow(db, **kw):
    from database import Lead
    row = Lead(**{**dict(id=str(uuid.uuid4()), ghl_contact_id="C1", ghl_location_id="LOC", contact_phone="+18325550101",
                         status="contact", kanban_column="contact", pipeline_version="contact", form_data="{}",
                         created_at=_ago(minutes=1)), **kw})
    db.add(row)
    db.commit()
    return row


def _recording(db, lead, text, *, direction="inbound", vm=False, at=None):
    from database import CallRecording, CallTranscript
    rid = str(uuid.uuid4())
    db.add(CallRecording(id=rid, lead_id=lead.id, duration_seconds=40, is_voicemail=vm, call_direction=direction,
                         status="transcribed", created_at=at or _ago(minutes=2)))
    db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=rid, lead_id=lead.id, full_text=text, created_at=_ago(minutes=1)))
    db.commit()
    return rid


def test_a_text_becomes_a_filled_in_new_lead(db, world):
    from database import Estimate
    out = il.handle("C1", "LOC")
    assert out["status"] == "ok" and out["card"] == "opp1"
    lead = _lead(db)
    assert lead.pipeline_version == "v2" and lead.sales_stage == "new_lead" and lead.sales_opp_id == "opp1"
    assert lead.address == "100 Test Ct, Richmond TX" and lead.zip_code == "77407"
    est = db.query(Estimate).filter(Estimate.lead_id == lead.id).one()
    assert est.status == "pending" and "came_in" not in est.inputs
    assert json.loads(lead.form_data)["came_in"]["how"] == "text"
    assert world["pushed"][0]["address"] == "100 Test Ct, Richmond TX"
    to, msg = world["alerts"][0]
    assert to == "ALAN" and "texted us" in msg and "Still need: name, sides, height, age, stained before" in msg
    assert "+18325550101" in msg                       # no name yet: the number, not a blank
    assert world["clock"] == [lead.id]
    assert world["texts"] == [] and world["tags"] == []      # nothing to the customer, no tags


def test_the_waiting_contact_row_is_reused_not_doubled(db, world):
    row_id = _shadow(db).id
    il.handle("C1", "LOC")
    assert _lead(db).id == row_id
    assert il.handle("C1", "LOC")["reason"] == "already a lead"
    assert world["cards"] == 1 and len(world["asked"]) == 1


@pytest.mark.parametrize("who", ["not_lead", "known", "unclear"])
def test_spam_and_people_we_know_stay_out(db, world, who):
    from database import Lead
    world["answer"] = {"who": who, "why": "selling leads"}
    assert il.handle("C1", "LOC")["who"] == who
    assert db.query(Lead).count() == 0 and world["cards"] == 0 and world["alerts"] == []
    assert il.handle("C1", "LOC")["reason"] == "already read"      # the same text is read once


def test_unclear_is_read_again_when_they_say_more(db, world):
    world["msgs"][0]["body"] = "Hi"
    world["answer"] = {"who": "unclear"}
    il.handle("C1", "LOC")
    world["msgs"].append({"id": "m2", "messageType": "TYPE_SMS", "direction": "inbound", "body": TEXT, "dateAdded": _ago(seconds=1)})
    world["answer"] = dict(ANSWER)
    assert il.handle("C1", "LOC")["status"] == "ok"


def test_switch_off_does_nothing(db, world):
    from database import SystemConfig
    SystemConfig.set(db, "inbound_new_leads_on", "false")
    db.commit()
    assert il.handle("C1", "LOC")["reason"] == "switch off"
    assert world["asked"] == []


def test_crew_and_second_numbers_are_never_leads(db, world):
    from database import Employee, Lead
    db.add(Employee(id="E1", first_name="Test", last_name="Crew", phone="(832) 555-0101"))
    db.commit()
    assert il.handle("C1", "LOC")["reason"] == "on the team"
    db.query(Employee).delete()
    db.add(Lead(id="L9", ghl_contact_id="OTHER", contact_phone="+18325550101", phone_key="8325550101",
                pipeline_version="v2", created_at=_ago(days=40)))
    db.commit()
    assert il.handle("C1", "LOC")["reason"] == "already a customer under another contact"
    assert world["asked"] == []


def test_form_leads_opt_outs_and_other_accounts_are_left_alone(db, world):
    world["contact"]["lastAttributionSource"] = {"formId": "1"}
    assert "form lead" in il.handle("C1", "LOC")["reason"]
    world["contact"].pop("lastAttributionSource")
    world["contact"]["dnd"] = True
    assert il.handle("C1", "LOC")["reason"] == "opted out"
    assert il.handle("C1", "WOODLANDS")["reason"] == "not the Sterling location"


def test_old_texts_do_not_make_leads(db, world):
    world["msgs"][0]["dateAdded"] = _ago(days=3)
    assert il.handle("C1", "LOC")["status"] == "waiting"


def test_a_made_up_address_is_dropped():
    f = il.clean({"who": "lead", "address": "999 Nowhere Ln", "zip": "77001", "email": "a@b.com", "fence_age": "ancient",
                  "fence_sides": ["Inside Front", "Roof"]}, "I need my fence stained")
    assert f["address"] == f["zip"] == f["email"] == f["fence_age"] == ""
    assert f["fence_sides"] == ["Inside Front"]


def test_ghl_fields_already_there_are_kept(db, world):
    world["contact"].update(address1="5 Right St", postalCode="77433", firstName="Pat", lastName="Doe")
    world["answer"].update(first="Other", last="Name")
    il.handle("C1", "LOC")
    lead = _lead(db)
    assert lead.contact_name == "Pat Doe" and lead.address == "5 Right St" and lead.zip_code == "77433"
    assert world["pushed"] == []


def test_unknown_caller_gets_fetched_then_the_voicemail_makes_the_lead(db, world):
    world["msgs"] = [{"id": "c1", "messageType": "TYPE_CALL", "direction": "inbound", "dateAdded": _ago(seconds=40),
                      "meta": {"call": {"status": "voicemail", "duration": 30}}}]
    assert il.handle("C1", "LOC")["status"] == "waiting"
    row = _lead(db)
    assert row.pipeline_version == "contact" and world["wanted"] == [row.id]
    world["answer"] = {**ANSWER, "first": "Pat", "last": "Doe", "fence_age": "6-15 years", "previously_stained": "No",
                       "fence_height": "7ft", "fence_sides": il.SIDES[:4], "sides_words": "just the inside"}
    rid = _recording(db, row, "Hi this is Pat Doe at one hundred Test Court", vm=True)
    out = il.from_call(rid)
    assert out["status"] == "ok" and out["missing"] == []
    lead = _lead(db)
    fd = json.loads(lead.form_data)
    assert lead.contact_name == "Pat Doe" and lead.address.startswith("100 Test Ct")
    assert fd["fence_age"] == "6-15 years" and fd["fence_sides"] == il.SIDES[:4] and fd["came_in"]["how"] == "voicemail"


def test_our_own_voicemail_and_old_calls_are_ignored(db, world):
    row = _shadow(db)
    assert il.from_call(_recording(db, row, "Hi it's Alan", direction="outbound", vm=True))["reason"] == "our own voicemail"
    assert il.from_call(_recording(db, row, "fence please", at=_ago(days=2)))["reason"] == "an old call"


def test_the_call_fills_only_the_blanks_and_reprices(db, world):
    from database import Estimate
    il.handle("C1", "LOC")
    lead = _lead(db)
    fd = json.loads(lead.form_data)
    fd["fence_height"] = "8ft"                       # staff picked this
    lead.form_data = json.dumps(fd)
    db.commit()
    alerts = len(world["alerts"])
    world["answer"] = {"who": "lead", "first": "Pat", "last": "Doe", "address": "7 Wrong St", "fence_height": "6ft standard",
                       "fence_age": "6-15 years", "previously_stained": "No"}
    out = il.from_call(_recording(db, lead, "it's about ten or eleven years old", direction="outbound"))
    assert set(out["filled"]) == {"name", "fence_age", "previously_stained"}
    lead = _lead(db)
    fd = json.loads(lead.form_data)
    assert fd["fence_height"] == "8ft" and fd["fence_age"] == "6-15 years" and lead.address == "100 Test Ct, Richmond TX"
    inputs = json.loads(db.query(Estimate).filter(Estimate.lead_id == lead.id).one().inputs)
    assert inputs["fence_age"] == "6-15 years" and "came_in" not in inputs
    assert world["cards"] == 1 and len(world["alerts"]) == alerts   # no second alert


@pytest.mark.parametrize("touch", ["saved", "sent"])
def test_nothing_changes_once_a_person_priced_it(db, world, touch):
    from database import Estimate
    il.handle("C1", "LOC")
    lead = _lead(db)
    est = db.query(Estimate).filter(Estimate.lead_id == lead.id).one()
    if touch == "saved":
        est.inputs = json.dumps({**json.loads(est.inputs), "_saved_at": _ago(minutes=1)})
    else:
        est.status = "sent"
    db.commit()
    world["asked"].clear()
    assert il.from_call(_recording(db, lead, "ten years old"))["reason"] == "already a lead"
    assert world["asked"] == []


def test_a_later_text_fills_the_sides(db, world):
    from database import Message
    il.handle("C1", "LOC")
    lead = _lead(db)
    db.add(Message(id="x", lead_id=lead.id, ghl_contact_id="C1", direction="inbound", body="just the inside",
                   message_type="TYPE_SMS", created_at=(datetime.now(timezone.utc)).isoformat()))
    db.commit()
    world["answer"] = {"who": "unclear", "sides_words": "just the inside", "fence_sides": il.SIDES[:4]}
    assert "fence_sides" in il.texts_in(lead.id)["filled"]
    assert il.texts_in(lead.id)["reason"] == "nothing new"           # read once


def test_customer_voicemails_are_pulled(db, world, monkeypatch):
    from database import CallRecording
    from services import call_poller
    row = _shadow(db)
    call = lambda i, status, way, at: {"id": i, "messageType": "TYPE_CALL", "direction": way, "dateAdded": at,
                                       "meta": {"call": {"status": status, "duration": 30}}}
    world["msgs"] = [call("a", "voicemail", "inbound", _ago(minutes=3)), call("b", "voicemail", "inbound", _ago(days=90)),
                     call("c", "no-answer", "inbound", _ago(minutes=4))]
    monkeypatch.setattr(call_poller, "_fetch_recording_audio", lambda *a: b"wav")
    ran = []
    monkeypatch.setattr(call_poller, "process_recording_pipeline", lambda rid: ran.append(rid))
    call_poller._ingest_calls_for_lead(db, row)
    rec = db.query(CallRecording).one()
    assert rec.ghl_call_id == "a" and rec.is_voicemail and ran == [rec.id]


def test_a_customer_voicemail_is_not_coached_or_counted_as_ours(db, world, monkeypatch):
    from api.contacts import _call_tally
    from database import CallAnalysis, CallRecording
    from services import call_analyzer, call_poller, call_transcriber
    row = _shadow(db)
    db.add(CallRecording(id="r1", lead_id=row.id, ghl_call_id="a", recording_data=b"x", has_recording_data=True,
                         duration_seconds=30, is_voicemail=True, call_direction="inbound", status="pending", created_at=_ago(minutes=1)))
    db.commit()
    monkeypatch.setattr(call_transcriber, "transcribe_recording", lambda a: {
        "full_text": "Hi I need my fence stained", "segments": [], "confidence": 0.9})
    monkeypatch.setattr(call_analyzer, "analyze_call", lambda *a, **k: pytest.fail("a voicemail is not a sales call"))
    call_poller.process_recording_pipeline("r1")
    db.expire_all()
    assert db.query(CallRecording).get("r1").is_voicemail is True
    assert db.query(CallAnalysis).count() == 0
    assert _lead(db).pipeline_version == "v2"
    assert _call_tally(db, row.id)["voicemail_count"] == 0


def test_only_people_who_are_not_leads_are_read(db, world, monkeypatch):
    from services import fast_sync
    seen = []
    monkeypatch.setattr(il, "soon", lambda cid, loc="": seen.append(cid) or True)
    assert fast_sync.not_a_lead_yet(db, "C1")
    row = _shadow(db)
    assert fast_sync.not_a_lead_yet(db, "C1")
    row.pipeline_version = "v2"
    db.commit()
    assert not fast_sync.not_a_lead_yet(db, "C1")
    assert seen == ["C1", "C1"]


def test_a_broken_answer_is_asked_once_more(monkeypatch):
    import sys
    import types
    from services import inbound_lead as il
    asked = []

    class Messages:
        def create(self, model, **kw):
            asked.append(model)
            body = '{"who":"lead","note":"cut off}' if len(asked) == 1 else '{"who":"lead"}'
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=body)])

    err = type("E", (Exception,), {})
    fake = types.SimpleNamespace(Anthropic=lambda **k: types.SimpleNamespace(messages=Messages()),
                                 NotFoundError=err, BadRequestError=err, PermissionDeniedError=err)
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    assert il._model("hi") == {"who": "lead"}
    assert asked == [il.MODEL, il.FALLBACK_MODEL]


# ── off New lead again when they turn out to be spam ─────────────────────

def _say(db, lead, body, mid="x"):
    from database import Message
    db.add(Message(id=mid, lead_id=lead.id, ghl_contact_id="C1", direction="inbound", body=body,
                   message_type="TYPE_SMS", created_at=datetime.now(timezone.utc).isoformat()))
    db.commit()


@pytest.fixture
def card(world, monkeypatch):
    from services import ghl
    moves = []
    monkeypatch.setattr(ghl, "update_opportunity", lambda opp, **k: moves.append((opp, k.get("status"))) or True)
    return moves


SPAM = {"who": "not_lead", "why": "selling leads"}


@pytest.mark.parametrize("by", ["text", "call"])
def test_spam_comes_off_new_lead(db, world, card, by):
    from database import Estimate
    il.handle("C1", "LOC")
    lead = _lead(db)
    assert lead.sales_stage == "new_lead"
    world["answer"], world["texts"][:] = dict(SPAM), []
    if by == "text":
        _say(db, lead, "we sell exclusive fence leads")
        out = il.texts_in(lead.id)
    else:
        out = il.from_call(_recording(db, lead, "we sell exclusive fence leads"))
    assert out["status"] == "not a lead"
    lead = _lead(db)
    assert (lead.pipeline_version, lead.status, lead.sales_stage, lead.oncall_at) == ("contact", "contact", "", "")
    assert db.query(Estimate).filter(Estimate.lead_id == lead.id).count() == 0
    assert card == [("opp1", "lost")]
    assert [c for c, _ in world["texts"]] == ["ALAN"]                # never the customer
    assert "no need to call" in world["texts"][0][1]


def test_one_doubtful_read_never_takes_anybody_off(db, world, card, monkeypatch):
    il.handle("C1", "LOC")
    lead = _lead(db)
    _say(db, lead, "hmm")
    replies = [dict(SPAM), {"who": "unclear"}]
    monkeypatch.setattr(il, "_model", lambda content: replies.pop(0))
    il.texts_in(lead.id)
    assert _lead(db).sales_stage == "new_lead" and card == [] and replies == []


def test_spam_never_takes_off_somebody_a_person_priced(db, world, card):
    from database import Estimate
    il.handle("C1", "LOC")
    lead = _lead(db)
    db.query(Estimate).filter(Estimate.lead_id == lead.id).one().status = "sent"
    db.commit()
    world["answer"] = dict(SPAM)
    _say(db, lead, "spam")
    il.texts_in(lead.id)
    assert il.take_off(lead.id, "x")["status"] == "ignored"
    assert _lead(db).pipeline_version == "v2" and card == []


def test_a_real_fence_request_later_puts_them_back(db, world, card):
    il.handle("C1", "LOC")
    il.take_off(_lead(db).id, "wrong number")
    il._judged.clear()
    world["answer"] = dict(ANSWER)
    assert il.handle("C1", "LOC")["status"] == "ok"
    assert "we took them off because: wrong number" in world["asked"][-1]
    assert _lead(db).sales_stage == "new_lead" and card[-1] == ("opp1", "open")


def test_the_button_takes_any_new_lead_off_the_board(db, world, card):
    from api import on_call
    il.handle("C1", "LOC")
    alerts = len(world["alerts"])
    assert on_call.not_a_lead(_lead(db).id, user={"name": "Alan"}) == {"ok": True}
    lead = _lead(db)
    assert (lead.status, lead.sales_stage) == ("archived", "") and card == [("opp1", "lost")]
    assert len(world["alerts"]) == alerts
