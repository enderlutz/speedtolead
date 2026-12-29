"""Closed lost on its own (Alan, 2026-12-13): a final no from calls, texts or
emails, a STOP, a number that can't take texts, or a marked duplicate moves
the customer to Closed lost and stops the follow-ups. Never a paid customer,
never a maybe, and "Put back" undoes it."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import clock
from database import FollowUpRun, Lead, SalesAuditLog, SystemConfig
from services import auto_lost, sales_flags

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def on(db, monkeypatch):
    monkeypatch.setattr(clock, "now_utc", lambda: NOW)
    SystemConfig.set(db, sales_flags.AUTO_CLOSED_LOST, "true")
    db.commit()
    texts = []
    monkeypatch.setattr("services.after_pay_hooks.alert_alan", lambda m: texts.append(m))
    return texts


def _lead(db, name="Pat Lost", stage="estimate_sent", **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, address="1 Test St", sales_owner="dashboard",
                sales_stage=stage, sales_stage_at=(NOW - timedelta(days=3)).isoformat(), **kw)
    db.add(lead)
    db.add(FollowUpRun(id=str(uuid.uuid4()), lead_id=lead.id, sequence_id="seq-b", family="B", status="active",
                       current_step=4, next_due_at=(NOW + timedelta(days=2)).isoformat(),
                       anchor_at=(NOW - timedelta(days=3)).isoformat(), test_mode=False))
    db.commit()
    return lead


def _tag(cat="went_elsewhere", conf="high", ago=timedelta(hours=1), quote="We booked someone else."):
    return {"category": cat, "confidence": conf, "said_at": NOW - ago, "quote": quote}


FINAL = lambda db, lead: {"final": True, "reason": "hired_competitor", "quote": "We booked someone else.", "why": "x"}  # noqa: E731
MAYBE = lambda db, lead: {"final": False, "reason": "none", "quote": "", "why": "it depends"}  # noqa: E731


def _run(db, lead):
    return db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id).one()


def test_a_final_no_moves_them_to_closed_lost_and_stops_follow_ups(db, on):
    lead = _lead(db)
    assert auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    db.refresh(lead)
    assert lead.sales_stage == "closed" and lead.closed_reason == "hired_competitor"
    assert _run(db, lead).status == "stopped"
    assert len(on) == 1 and "Closed lost: Pat Lost" in on[0] and "We booked someone else." in on[0]
    assert db.query(SalesAuditLog).filter(SalesAuditLog.event == "auto_lost").count() == 1


def test_a_maybe_stays_on_follow_ups(db, on):
    lead = _lead(db)
    assert not auto_lost.from_objections(db, lead, [_tag("diy", quote="I may do it myself, it depends")], check=MAYBE)
    db.refresh(lead)
    assert lead.sales_stage == "estimate_sent" and _run(db, lead).status == "active" and on == []


@pytest.mark.parametrize("tag", [
    _tag("price", quote="too expensive"),                 # price never closes
    _tag(conf="low"),                                      # the reader wasn't sure
    _tag(ago=timedelta(days=10)),                          # old news
])
def test_never_closes_on_price_a_low_read_or_old_words(db, on, tag):
    lead = _lead(db)
    called = []
    assert not auto_lost.from_objections(db, lead, [tag], check=lambda d, l: called.append(1) or FINAL(d, l))
    assert called == [] and db.get(Lead, lead.id).sales_stage == "estimate_sent"


def test_a_paid_customer_is_never_touched(db, on, monkeypatch):
    lead = _lead(db)
    monkeypatch.setattr("services.sale_lifecycle.has_recorded_money", lambda db, lead, now_iso="": True)
    assert not auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"


def test_off_switch_means_nothing_moves(db, on):
    SystemConfig.set(db, sales_flags.AUTO_CLOSED_LOST, "false")
    db.commit()
    lead = _lead(db)
    assert not auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    assert not auto_lost.on_stop_keyword(db, lead, "STOP")
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"


def test_a_stop_text_closes_them_as_opted_out(db, on):
    from services import followup_engine as fe
    lead = _lead(db)
    out = fe.on_inbound_message(db, lead, "STOP")
    db.refresh(lead)
    assert out["action"] == "opted_out" and lead.sales_stage == "closed" and lead.closed_reason == "opted_out"
    assert lead.do_not_contact and _run(db, lead).status == "stopped"


def test_put_back_restores_the_stage_with_follow_ups_paused(db, on):
    lead = _lead(db)
    due = _run(db, lead).next_due_at
    auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    from api import sales_board as sb
    sb.put_back_closed_lost(lead.id, user={"sub": "alanbonner", "role": "admin"})
    db.expire_all()
    lead = db.get(Lead, lead.id)
    runs = db.query(FollowUpRun).filter(FollowUpRun.lead_id == lead.id).all()
    assert lead.sales_stage == "estimate_sent" and lead.closed_reason == ""
    # Alan 2026-12-14: a stray tap never starts texting again; a person resumes
    assert len(runs) == 1 and runs[0].status == "paused" and runs[0].next_due_at == due   # no second run


def test_put_back_never_for_a_stop_text_or_a_bad_number(db, on):
    from fastapi import HTTPException
    from api import sales_board as sb
    from services import followup_engine as fe
    lead = _lead(db)
    fe.on_inbound_message(db, lead, "STOP")
    info = sb.auto_lost_info(lead.id, user={"sub": "t", "role": "admin"})["auto_lost"]
    assert info["reason"] == "opted_out" and info["can_put_back"] is False
    with pytest.raises(HTTPException):
        sb.put_back_closed_lost(lead.id, user={"sub": "alanbonner", "role": "admin"})
    assert db.get(Lead, lead.id).sales_stage == "closed"
    other = _lead(db, "Other")
    assert auto_lost.on_send_failure(db, other, "Invalid phone number: not a mobile number")
    assert not auto_lost.put_back(db, other, actor="alanbonner")


def test_the_lead_page_gets_the_reason_and_their_words(db, on):
    from api import sales_board as sb
    lead = _lead(db)
    assert sb.auto_lost_info(lead.id, user={"sub": "t", "role": "admin"})["auto_lost"] is None
    auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    info = sb.auto_lost_info(lead.id, user={"sub": "t", "role": "admin"})["auto_lost"]
    assert info["words"] == "hired someone else" and info["can_put_back"] and info["from_stage"] == "estimate_sent"


def test_put_back_is_only_for_automatic_closes(db, on):
    from fastapi import HTTPException
    from api import sales_board as sb
    from services import sales_stage as ss
    lead = _lead(db)
    ss.transition(db, lead, "closed", actor="alanbonner", reason="diy")
    with pytest.raises(HTTPException):
        sb.put_back_closed_lost(lead.id, user={"sub": "alanbonner", "role": "admin"})


def test_a_number_that_cant_take_texts_closes_but_a_hiccup_doesnt(db, on):
    lead = _lead(db)
    assert not auto_lost.on_send_failure(db, lead, "carrier timeout, try again")
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"
    assert auto_lost.on_send_failure(db, lead, "Invalid phone number: not a mobile number")
    assert db.get(Lead, lead.id).closed_reason == "invalid_contact"


def test_a_marked_duplicate_leaves_the_board(db, on):
    from api import identity
    keep, copy = _lead(db, "Keep"), _lead(db, "Copy")
    identity.mark_same_person(identity.SamePersonBody(canonical_id=keep.id, duplicate_id=copy.id),
                            user={"sub": "alanbonner", "role": "admin"})
    db.expire_all()
    assert db.get(Lead, copy.id).closed_reason == "duplicate" and db.get(Lead, keep.id).sales_stage == "estimate_sent"
    assert on == []                                   # no text for a duplicate


def test_the_board_card_says_why_and_offers_put_back(db, on):
    from api import sales_board as sb
    lead = _lead(db)
    auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    col = next(c for c in sb.sales_board(owner="", brand="", user={"sub": "t", "role": "admin"})["columns"]
               if c["stage"] == "closed")
    [card] = col["cards"]
    assert card["auto_lost"] and card["lost_words"] == "hired someone else"


def test_the_objection_reader_hands_fresh_lost_words_over(db, on, monkeypatch):
    from database import Message
    from services import objections
    lead = _lead(db)
    m = Message(id=str(uuid.uuid4()), lead_id=lead.id, direction="inbound", body="We went with another company, thanks",
                created_at=(NOW - timedelta(minutes=5)).isoformat())
    db.add(m)
    db.commit()
    monkeypatch.setattr(auto_lost, "final_check", FINAL)
    out = objections.scan_lead(db, lead.id, classify=lambda conv: [
        {"category": "went_elsewhere", "source": "text", "source_id": m.id, "quote": "We went with another company",
         "confidence": "high"}])
    assert out["closed_lost"] and db.get(Lead, lead.id).sales_stage == "closed"


# ── Closed lost pills (Alan 2026-12-14) ──────────────────────────────────────

def _imported(db, lead, reason, badges, quote="We hired someone cheaper.", channel="SMS"):
    """A reviewed loss from the approved cleanup batch: same shape the batch writes."""
    from services import sales_stage as ss
    frm = lead.sales_stage
    ss.transition(db, lead, "closed", actor="alanbonner", reason=reason, commit=False)
    ss.audit(db, lead.id, actor="claude_for_alan", event="lost_import", from_value=frm, to_value="closed",
             reason=json.dumps({"reason": reason, "badges": badges, "quote": quote, "said_at": "2026-11-02T15:04:00+00:00",
                                "channel": channel, "source": "msg-1", "batch": "CL-TEST"}))
    db.commit()


def _closed_card(db, lead):
    from api import sales_board as sb
    col = next(c for c in sb.sales_board(owner="", brand="", user={"sub": "t", "role": "admin"})["columns"]
               if c["stage"] == "closed")
    return next(c for c in col["cards"] if c["id"] == lead.id)


def test_cheaper_contractor_shows_hired_and_price_pills(db, on):
    lead = _lead(db)
    _imported(db, lead, "hired_competitor", ["hired_competitor", "price"])
    assert _closed_card(db, lead)["lost_badges"] == ["Hired someone else", "Price"]
    info = auto_lost.put_back_info(db, lead)
    assert info["badges"] == ["Hired someone else", "Price"] and info["quote"] == "We hired someone cheaper."
    assert info["channel"] == "SMS" and info["moved_by"] == "claude_for_alan" and info["kind"] == "reviewed"
    assert info["from_stage"] == "estimate_sent" and info["can_put_back"]


def test_existing_automatic_close_keeps_its_one_reason_pill(db, on):
    lead = _lead(db)
    auto_lost.from_objections(db, lead, [_tag()], check=FINAL)
    card = _closed_card(db, lead)
    assert card["lost_badges"] == ["Hired someone else"] and card["lost_words"] == "hired someone else"


def test_no_saved_reason_means_no_pill(db, on):
    lead = _lead(db)                                   # an old close with no reason saved (legacy data)
    lead.sales_stage, lead.closed_reason = "closed", ""
    db.commit()
    assert _closed_card(db, lead)["lost_badges"] == []
    assert auto_lost.put_back_info(db, lead) is None


def test_price_only_customer_is_never_closed_by_the_board(db, on):
    lead = _lead(db)
    assert not auto_lost.from_objections(db, lead, [_tag("price", quote="That's too expensive.")], check=MAYBE)
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent"


def test_reviewed_opt_out_close_is_never_put_back_and_keeps_dnc(db, on):
    lead = _lead(db, do_not_contact=True)
    _imported(db, lead, "opted_out", ["opted_out"], quote="STOP")
    assert not auto_lost.put_back(db, lead, actor="alanbonner")
    assert db.get(Lead, lead.id).do_not_contact is True and db.get(Lead, lead.id).sales_stage == "closed"


def test_put_back_of_a_reviewed_close_restores_stage_with_follow_ups_paused(db, on):
    lead = _lead(db)
    auto_lost.from_objections(db, lead, [_tag()], check=FINAL)    # stops the run, saves it for put back
    db.expire_all()
    lead = db.get(Lead, lead.id)
    assert auto_lost.put_back(db, lead, actor="alanbonner")
    assert db.get(Lead, lead.id).sales_stage == "estimate_sent" and _run(db, lead).status == "paused"
