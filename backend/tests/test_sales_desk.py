"""The VA work queue, call outcomes, call-backs and scoreboard (2026-12-26).
Made-up customers only; every GHL call is stubbed."""
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import database
from clock import CENTRAL
from database import (CallDisposition, CallRecording, CallTranscript, Estimate, EstimatePresentation, FollowUpRun, Lead,
                      Message, OnCallShift, SalesCallOutcome, SalesReplyHold, SalesTaskEvent, SalesWorkClaim, SystemConfig,
                      TaskFollowUp, User)
from services import sales_callbacks as cb
from services import sales_desk as desk
from services import sales_outcomes as so
from services import sales_tasks
from test_be1_tasks import _as, _client


def ct(day, h, m=0):
    """A Houston time in December 2026, in UTC."""
    return datetime(2026, 12, day, h, m, tzinfo=CENTRAL).astimezone(timezone.utc)


NOW = ct(8, 14)                                       # Tuesday 2:00 PM
ADMIN, OLGA = {"role": "admin", "sub": "alanbonner"}, {"role": "va", "sub": "olga"}


class T:
    now = NOW


@pytest.fixture(autouse=True)
def world(db, monkeypatch):
    from services import after_pay_hooks, ghl
    T.now = NOW
    monkeypatch.setattr(sales_tasks, "_now_iso", lambda: (T.now - timedelta(days=1)).isoformat())
    for mod in (cb, desk, so):
        monkeypatch.setattr(mod, "now_utc", lambda: T.now)
    monkeypatch.setattr(ghl, "set_dnd", lambda *a, **k: True)
    monkeypatch.setattr(ghl, "cancel_scheduled_message", lambda *a, **k: True)
    sent = []
    for name in ("send_sms", "send_email", "send_via_provider", "send_whatsapp"):
        monkeypatch.setattr(ghl, name, lambda *a, **k: sent.append(a) or True)
    alerts = []
    monkeypatch.setattr(after_pay_hooks, "alert_alan", alerts.append)
    for u, role in (("alanbonner", "admin"), ("olga", "va"), ("Geoconda", "va"), ("jose", "worker")):
        db.add(User(id=u, username=u, display_name=u.title(), role=role, password_hash="x"))
    SystemConfig.set(db, "sales_desk_on", "true")
    db.commit()
    yield {"sent": sent, "alerts": alerts}
    assert sent == [], "this feature must never message a customer"


def lead(db, name="Pat Example", *, created=None, **kw):
    kw.setdefault("sales_owner", "dashboard")
    kw.setdefault("sales_stage", "new_lead")
    at = (created or NOW - timedelta(minutes=2)).isoformat()
    row = Lead(id=str(uuid.uuid4()), contact_name=name, contact_phone="+17135550100", contact_email="pat@example.com",
               ghl_contact_id=str(uuid.uuid4()), pipeline_version="v2", status="new", created_at=at, updated_at=at, **kw)
    db.add(row)
    db.commit()
    return row


def msg(db, l, body, at, way="inbound", typ="TYPE_SMS"):
    db.add(Message(id=str(uuid.uuid4()), lead_id=l.id, ghl_contact_id=l.ghl_contact_id, ghl_message_id=str(uuid.uuid4()),
                   direction=way, body=body, message_type=typ, created_at=at.isoformat()))
    db.commit()


def call(db, l, at, secs=120, way="outbound", vm=False, said=""):
    r = CallRecording(id=str(uuid.uuid4()), lead_id=l.id, duration_seconds=secs, call_direction=way, is_voicemail=vm,
                      created_at=at.isoformat())
    db.add(r)
    if said:
        db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=r.id, full_text=said))
    db.commit()


def quote(db, l, at, e=900, s=1200, g=1800):
    row = Estimate(id=str(uuid.uuid4()), lead_id=l.id, status="sent", sent_at=at.isoformat(), created_at=at.isoformat(),
                   tiers=json.dumps({"essential": e, "signature": s, "legacy": g}))
    l.sales_stage = "estimate_sent"
    db.add(row)
    db.commit()
    return row


def promise(db, l, *, date="2026-12-08", time="14:00", end="", owner="olga", now=NOW - timedelta(days=1)):
    return cb.create(db, l, cb.plan(date=date, time=time, time_end=end, now=now), reason="Talk about color",
                     owner=owner, actor="olga", confirmed=True)


def rows(db, user=ADMIN, now=None):
    return desk.build(db, user, now or T.now)["rows"]


def kinds(db, **kw):
    return [r["type"] for r in rows(db, **kw)]


def save(db, l, outcome, **kw):
    return so.save(db, l, actor=kw.pop("actor", "olga"), outcome=outcome, client_key=kw.pop("key", str(uuid.uuid4())), **kw)


# ── what shows up ────────────────────────────────────────────────────────

def test_new_lead_and_missed_call_show_once_each(db):
    a = lead(db, "New Person")
    b = lead(db, "Caller", created=NOW - timedelta(days=20), sales_stage="info_needed")
    msg(db, b, "", NOW - timedelta(minutes=4), typ="TYPE_CALL")
    msg(db, a, "", NOW - timedelta(minutes=1), typ="TYPE_CALL")       # both reasons, one row
    got = rows(db)
    assert sorted(r["lead_id"] for r in got) == sorted([a.id, b.id])
    mine = next(r for r in got if r["lead_id"] == a.id)
    assert {mine["type"], *[k for k, v in desk.LABEL.items() if v in mine["also"]]} == {"new_lead", "missed_call"}
    call(db, b, NOW - timedelta(minutes=1), secs=20)
    assert b.id not in [r["lead_id"] for r in rows(db) if r["type"] == "missed_call"]


def test_automatic_messages_do_not_count_as_an_answer(db):
    from database import FollowUpEvent
    l = lead(db, sales_stage="estimate_sent", created=NOW - timedelta(days=3))
    msg(db, l, "Do you do gates too?", NOW - timedelta(hours=2))
    msg(db, l, "Just checking in on your estimate", NOW - timedelta(hours=1), way="outbound")
    mid = db.query(Message).filter(Message.direction == "outbound").one().ghl_message_id
    assert kinds(db) == []                                           # a person wrote it
    db.add(FollowUpEvent(id="e", run_id="r", event_type="step_sent", outcome="sent", created_at=(NOW - timedelta(hours=1)).isoformat(),
                         payload=json.dumps({"ghl_message_id": mid})))
    db.commit()
    assert kinds(db) == ["reply"]                                    # the engine wrote it


def test_thanks_needs_no_answer(db):
    l = lead(db, sales_stage="estimate_sent", created=NOW - timedelta(days=3))
    msg(db, l, "Ok thank you!", NOW - timedelta(hours=1))
    assert kinds(db) == []
    msg(db, l, "ok, what about the gate", NOW - timedelta(minutes=50))
    assert kinds(db) == ["reply"]


def test_old_customer_who_writes_again_is_not_missed(db):
    l = lead(db, sales_stage="estimate_sent", created=NOW - timedelta(days=90))
    msg(db, l, "Are you still able to do this?", NOW - timedelta(minutes=5))
    assert kinds(db) == ["reply"]


def test_paid_closed_and_stopped_disappear(db):
    from database import PayLink
    keep, paid, closed, stop = (lead(db, n) for n in ("Keep", "Paid", "Closed", "Stop"))
    db.add(PayLink(token="t", lead_id=paid.id, kind="deposit", amount_cents=25000, status="paid", paid_at=NOW.isoformat()))
    closed.sales_stage, stop.do_not_contact = "closed", True
    db.commit()
    assert [r["lead_id"] for r in rows(db)] == [keep.id]
    for l in (paid, closed, stop):
        assert desk.why_not(db, l)


def test_a_due_promise_outranks_everything_and_old_work_is_not_starved(db):
    old = lead(db, "Waiting", sales_stage="info_needed", created=NOW - timedelta(days=9))
    old.sales_stage_at = (NOW - timedelta(days=8)).isoformat()
    fresh = lead(db, "Fresh")
    late = lead(db, "Late promise", sales_stage="estimate_sent")
    promise(db, late, date="2026-12-08", time="09:00")
    due = lead(db, "Due promise", sales_stage="estimate_sent")
    promise(db, due)
    young = lead(db, "Young routine", sales_stage="estimate_sent", created=NOW - timedelta(days=2))
    quote(db, young, ct(8, 11))
    assert [r["name"] for r in rows(db)] == ["Due promise", "Late promise", "Fresh", "Waiting", "Young routine"]


def test_staffed_minutes_not_clock_minutes(db):
    l = lead(db, created=ct(7, 23))                                  # 11 PM Monday
    l.oncall_at = ct(7, 23).isoformat()
    db.commit()
    assert rows(db, now=ct(8, 8, 4))[0]["late"] is False              # opens 8:00: 4 minutes in
    assert rows(db, now=ct(8, 8, 6))[0]["late"] is True


# ── call-backs ───────────────────────────────────────────────────────────

def test_callback_today_shows_with_no_sequence_calls_and_survives_midnight(db):
    l = lead(db, sales_stage="estimate_sent")
    promise(db, l)
    assert [(r["type"], r["state"]) for r in rows(db)] == [("callback", "due")]
    for later in (ct(8, 23, 59), ct(9, 0, 1), ct(9, 9), ct(20, 9)):
        r = rows(db, now=later)[0]
        assert (r["type"], r["state"]) == ("callback", "overdue")
    assert db.query(TaskFollowUp).one().status == "pending"


def test_upcoming_is_separate(db):
    l = lead(db, sales_stage="estimate_sent")
    promise(db, l, date="2026-12-10")
    q = desk.build(db, ADMIN, NOW)
    assert q["rows"] == [] and [u["lead_id"] for u in q["upcoming"]] == [l.id]


def test_houston_clock_across_daylight_saving_and_day_only():
    jan = datetime(2027, 3, 12, 18, tzinfo=timezone.utc)
    assert cb.plan(date="2027-03-13", time="15:00", now=jan)["due_at"] == "2027-03-13T21:00:00+00:00"   # CST
    assert cb.plan(date="2027-03-15", time="15:00", now=jan)["due_at"] == "2027-03-15T20:00:00+00:00"   # CDT
    day = cb.plan(date="2027-03-15", now=jan)
    assert day["all_day"] and day["due_at"] == "2027-03-15T13:00:00+00:00"
    assert cb.when_words(day["due_at"], day["due_end"], True) == "Mon Mar 15, any time"


@pytest.mark.parametrize("kw", [{"date": ""}, {"date": "2026-12-07", "time": "10:00"}, {"date": "next week"},
                                {"date": "2026-12-09", "time": "03:00"}, {"date": "2026-12-09", "time": "15:00", "time_end": "14:00"}])
def test_no_made_up_or_impossible_times(kw):
    with pytest.raises(ValueError):
        cb.plan(**kw, now=NOW)


def test_needs_confirmation_and_the_same_promise_twice_is_one(db):
    l = lead(db)
    p = cb.plan(date="2026-12-09", time="10:00", now=NOW)
    with pytest.raises(ValueError):
        cb.create(db, l, p, reason="x", owner="olga", actor="olga", confirmed=False)
    a = cb.create(db, l, p, reason="Color", owner="olga", actor="olga", confirmed=True)
    assert cb.create(db, l, p, reason="Color", owner="olga", actor="olga", confirmed=True).id == a.id
    with pytest.raises(cb.Conflict):
        cb.create(db, l, cb.plan(date="2026-12-10", time="10:00", now=NOW), reason="Color", owner="olga", actor="olga",
                  confirmed=True)
    assert db.query(TaskFollowUp).count() == 1


def test_no_answer_keeps_the_promise_and_a_move_keeps_history(db):
    l = lead(db, sales_stage="estimate_sent")
    t = promise(db, l)
    save(db, l, "no_answer", next_action="retry", now=NOW + timedelta(minutes=2))
    db.refresh(t)
    assert t.status == "pending"
    q = desk.build(db, ADMIN, NOW + timedelta(minutes=20))
    assert q["rows"] == [] and q["later"][0]["lead_id"] == l.id      # on screen, not gone
    assert rows(db, now=ct(9, 11))[0]["attempted"] is True
    cb.reschedule(db, t, cb.plan(date="2026-12-10", time="10:00", now=NOW), reason="They asked", actor="olga")
    ev = [h["event"] for h in cb.history(db, [t.id])[t.id]]
    assert sorted(ev) == ["attempted", "created", "rescheduled"]
    moved = db.query(SalesTaskEvent).filter(SalesTaskEvent.event == "rescheduled").one()
    assert json.loads(moved.detail_json)["from"]["due_at"] == NOW.isoformat()
    with pytest.raises(ValueError):
        cb.cancel(db, t, reason="", actor="olga")


def test_talking_completes_it_and_a_new_day_makes_a_new_one(db):
    l = lead(db, sales_stage="estimate_sent")
    t = promise(db, l)
    save(db, l, "callback_requested", next_action="callback",
         callback={"date": "2026-12-11", "time": "17:30", "confirmed": True, "owner": "Geoconda"})
    db.refresh(t)
    new = cb.pending(db, l.id)
    assert t.status == "done" and new.id != t.id and new.assigned_to == "Geoconda"


@pytest.mark.parametrize("tries,now,word", [([0], 5, "on_time"), ([30], 40, "late"), ([], 40, "missed"), ([], 5, "waiting"),
                                            ([-60], 40, "missed")])
def test_judging_a_promise(tries, now, word):
    at = [NOW + timedelta(minutes=m) for m in tries]
    assert cb.judge(NOW.isoformat(), "", at, NOW + timedelta(minutes=now)) == word


def test_missed_promise_alerts_alan_once_and_only_with_its_switch(db, world):
    l = lead(db, sales_stage="estimate_sent")
    promise(db, l)
    late = NOW + timedelta(minutes=15)
    assert desk.tick(late)["alerts"] == 0
    SystemConfig.set(db, "sales_desk_alerts_on", "true")
    assert desk.tick(late)["alerts"] == 1 and desk.tick(late + timedelta(minutes=1))["alerts"] == 0
    assert len(world["alerts"]) == 1 and "2:00 PM" in world["alerts"][0]


def test_very_old_callbacks_are_listed_apart_never_dropped(db):
    a = lead(db, "Old", sales_stage="estimate_sent", callback_at=(NOW - timedelta(days=20)).isoformat(), callback_owner="alanbonner")
    b = lead(db, "New way", sales_stage="estimate_sent")
    promise(db, b, date="2026-11-10", now=NOW - timedelta(days=40))
    q = desk.build(db, ADMIN, NOW)
    assert [o["lead_id"] for o in q["old"]] == [a.id]
    assert [r["lead_id"] for r in q["rows"]] == [b.id]               # one saved here stays on the list however late


def test_older_callbacks_show_and_clear(db):
    l = lead(db, sales_stage="estimate_sent", callback_at=ct(5, 10).isoformat(), callback_owner="alanbonner")
    r = rows(db)[0]
    assert (r["type"], r["state"], r["source"]) == ("callback", "overdue", "heard_on_call")
    save(db, l, "callback_requested", next_action="callback", callback={"date": "2026-12-11", "confirmed": True})
    assert rows(db) == []


# ── two people at once ───────────────────────────────────────────────────

def test_only_one_of_two_gets_the_customer(db):
    l = lead(db)
    lid, got = l.id, []
    gate = threading.Barrier(2)

    def go(who):
        s = database._SessionLocal()
        try:
            gate.wait()
            got.append(desk.claim(s, lid, who, NOW)[0])
        except Exception:  # noqa: BLE001 - SQLite may answer "locked"; that person didn't get it
            got.append(False)
        finally:
            s.close()
    db.close()
    ts = [threading.Thread(target=go, args=(w,)) for w in ("olga", "Geoconda")]
    [t.start() for t in ts], [t.join() for t in ts]
    assert sorted(got) == [False, True]
    who = db.query(SalesWorkClaim).one().username
    other = "olga" if who == "Geoconda" else "Geoconda"
    assert desk.claim(db, lid, other, NOW + timedelta(minutes=5)) == (False, who)
    assert desk.claim(db, lid, who, NOW + timedelta(minutes=5)) == (True, who)
    assert desk.claim(db, lid, other, NOW + timedelta(minutes=16)) == (True, other)       # the lease ran out


def test_a_double_tap_is_one_outcome(db):
    l = lead(db)
    a = save(db, l, "no_answer", next_action="retry", key="same-key-1")
    b = save(db, l, "no_answer", next_action="retry", key="same-key-1")
    assert a["id"] == b["id"]
    assert db.query(SalesCallOutcome).count() == db.query(CallDisposition).count() == 1


# ── outcomes ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("outcome,kw", [
    ("no_answer", {}), ("presented_unsold", {"next_action": "retry"}), ("callback_requested", {"next_action": "callback"}),
    ("missing_information", {"next_action": "waiting_customer"}), ("declined", {}), ("declined", {"reason": "price"}),
    ("no_answer", {"next_action": "retry", "objection": "ghosted"}), ("made_up", {})])
def test_every_outcome_needs_what_comes_next(db, outcome, kw):
    l = lead(db)
    quote(db, l, NOW - timedelta(hours=1))
    with pytest.raises(ValueError):
        save(db, l, outcome, **kw)
    assert db.query(SalesCallOutcome).count() == 0


def test_paid_needs_a_payment_on_record(db):
    from database import PayLink
    l = lead(db)
    with pytest.raises(so.NotPaid):
        save(db, l, "verified_paid")
    db.add(PayLink(token="t", lead_id=l.id, kind="deposit", amount_cents=25000, status="paid", paid_at=NOW.isoformat()))
    db.commit()
    assert save(db, l, "verified_paid")["outcome"] == "verified_paid"


def test_card_numbers_are_never_saved(db):
    l = lead(db)
    save(db, l, "no_answer", next_action="retry", note="card 4242 4242 4242 4242 exp 1/29")
    assert "4242" not in db.query(SalesCallOutcome).one().note and "4242" not in db.query(CallDisposition).one().notes


def test_decline_and_opt_out(db):
    a, b = lead(db, "No"), lead(db, "Stop")
    promise(db, b, date="2026-12-12")
    db.add(FollowUpRun(id="r", lead_id=b.id, sequence_id="s", family="B", status="active", mode="live"))
    db.commit()
    save(db, a, "declined", reason="hired_competitor")
    save(db, b, "opt_out", note="take me off")
    db.expire_all()
    assert a.sales_stage == "closed" and not a.do_not_contact
    assert b.do_not_contact and db.query(FollowUpRun).one().status == "stopped" and cb.pending(db, b.id) is None
    assert rows(db) == []


def test_an_objection_leaves_them_open(db):
    l = lead(db)
    quote(db, l, NOW - timedelta(hours=2))
    save(db, l, "presented_unsold", objection="spouse", next_action="followups", steps={"packages": "done"})
    db.refresh(l)
    assert l.sales_stage == "estimate_sent"
    assert db.query(CallDisposition).one().outcome == "objection_spouse"


def test_missing_information_waits_a_day(db):
    l = lead(db)
    save(db, l, "missing_information", missing=["height"], next_action="waiting_customer")
    db.refresh(l)
    assert l.sales_stage == "info_needed" and rows(db) == []
    r = rows(db, now=ct(9, 15))
    assert r[0]["type"] == "missing_info" and "height" in r[0]["reason"]


# ── presentations ────────────────────────────────────────────────────────

def test_sent_is_not_presented_and_three_tries_at_different_times(db):
    l = lead(db, created=ct(7, 9))
    call(db, l, ct(7, 9, 5), secs=900)                               # a long call before the quote proves nothing
    quote(db, l, ct(7, 10))
    assert kinds(db, now=ct(7, 11, 30)) == ["presentation"]
    call(db, l, ct(7, 11, 40), secs=15, vm=True)
    assert kinds(db, now=ct(7, 13)) == []                            # same part of the day
    assert "try 2 of 3" in rows(db, now=ct(7, 16, 5))[0]["next"]
    call(db, l, ct(7, 16, 10), secs=15, vm=True)
    assert "try 3 of 3" in rows(db, now=ct(8, 10, 5))[0]["next"]
    call(db, l, ct(8, 10, 10), secs=15, vm=True)
    assert kinds(db, now=ct(9, 12)) == []
    assert db.query(EstimatePresentation).count() == 0


def test_presented_needs_the_packages_and_keeps_the_version(db):
    l = lead(db)
    q = quote(db, l, NOW - timedelta(hours=2))
    with pytest.raises(ValueError):
        save(db, l, "presented_unsold", next_action="followups", steps={"scope": "done"})
    db.rollback()
    assert db.query(SalesCallOutcome).count() == 0
    save(db, l, "presented_unsold", next_action="followups", steps={"packages": "done", "deposit": "they asked to wait"})
    p = db.query(EstimatePresentation).one()
    assert (p.status, p.actor, p.quote_version, p.estimate_id) == ("presented", "olga", q.sent_at, q.id)


def test_a_new_quote_does_not_restart_the_follow_ups(db):
    l = lead(db)
    quote(db, l, NOW - timedelta(days=2))
    db.add(FollowUpRun(id="r", lead_id=l.id, sequence_id="s", family="B", status="active", mode="live", current_step=5))
    db.commit()
    save(db, l, "presented_unsold", next_action="followups", steps={"packages": "done"})
    quote(db, l, NOW - timedelta(hours=1), e=950)
    runs = db.query(FollowUpRun).all()
    assert len(runs) == 1 and runs[0].current_step == 5
    assert "presentation" not in kinds(db)


# ── sequence calls ───────────────────────────────────────────────────────

def test_follow_up_call_shows_until_called_then_closes(db):
    l = lead(db, sales_stage="estimate_sent", created=NOW - timedelta(days=3))
    db.add(FollowUpRun(id="r", lead_id=l.id, sequence_id="s", family="B", status="active", mode="live"))
    db.add(TaskFollowUp(id="t", lead_id=l.id, kind="followup_touch", run_id="r", step_index=1, status="pending",
                        due_at=(NOW - timedelta(minutes=20)).isoformat(), created_at=(NOW - timedelta(minutes=20)).isoformat()))
    db.commit()
    assert kinds(db) == ["sequence"]
    save(db, l, "no_answer", next_action="followups", now=NOW)
    desk.tick(NOW + timedelta(minutes=1))
    db.expire_all()
    assert db.query(TaskFollowUp).one().status == "pending"          # nothing proves a call: the backup text may still go
    call(db, l, NOW, secs=12, vm=True)
    assert desk.tick(NOW + timedelta(minutes=2))["closed"] == 1


# ── who may do what (over HTTP) ──────────────────────────────────────────

def http():
    from api import sales_desk
    return _client(sales_desk.router)


def test_blocked_people_and_the_switch(db):
    l = lead(db)
    c = http()
    assert c.get("/api/sales-desk").status_code in (401, 403)
    assert c.get("/api/sales-desk", headers=_as("jose", "worker")).status_code == 403
    assert c.get("/api/sales-desk", headers=_as("olga")).status_code == 200
    SystemConfig.set(db, "sales_desk_on", "false")
    for path in ("", "/scoreboard?start=2026-12-01&end=2026-12-08"):
        assert c.get("/api/sales-desk" + path, headers=_as("alanbonner", "admin")).status_code == 404
    assert c.post(f"/api/sales-desk/leads/{l.id}/claim", headers=_as("olga")).status_code == 404
    assert c.get("/api/sales-desk/status", headers=_as("olga")).json() == {"on": False}


def test_a_va_cannot_touch_somebody_elses_work_until_it_is_late(db):
    l = lead(db, sales_stage="estimate_sent")
    t = promise(db, l, owner="Geoconda")
    c, me = http(), _as("olga")
    assert c.get("/api/sales-desk", headers=me).json()["rows"] == []
    assert c.post(f"/api/sales-desk/leads/{l.id}/claim", headers=me).status_code == 403
    assert c.get(f"/api/sales-desk/callbacks/{t.id}/history", headers=me).status_code == 403
    T.now = NOW + timedelta(minutes=40)
    assert len(c.get("/api/sales-desk", headers=me).json()["rows"]) == 1
    assert c.post(f"/api/sales-desk/leads/{l.id}/claim", headers=me).status_code == 200
    r = c.post(f"/api/sales-desk/leads/{l.id}/claim", headers=_as("Geoconda"))
    assert r.status_code == 409 and ("Olga" in r.text or "Amy" in r.text)


def test_an_owner_off_shift_opens_it_to_the_team(db):
    l = lead(db, sales_stage="estimate_sent")
    promise(db, l, owner="Geoconda")
    db.add(OnCallShift(id="s", date="2026-12-08", username="olga", start_min=600, end_min=1080))
    db.commit()
    r = rows(db, user=OLGA)
    assert len(r) == 1 and r[0]["owner_away"]


def test_paid_since_the_list_loaded(db):
    from database import PayLink
    l = lead(db)
    db.add(PayLink(token="t", lead_id=l.id, kind="deposit", amount_cents=25000, status="paid", paid_at=NOW.isoformat()))
    db.commit()
    c = http()
    r = c.post(f"/api/sales-desk/leads/{l.id}/claim", headers=_as("alanbonner", "admin"))
    assert r.status_code == 409 and "paid" in r.text
    r = c.post(f"/api/sales-desk/leads/{l.id}/outcome", headers=_as("alanbonner", "admin"),
               json={"outcome": "verified_paid", "client_key": "abcdefgh1"})
    assert r.status_code == 200


def test_outcome_retry_over_http(db):
    l = lead(db)
    c, body = http(), {"outcome": "no_answer", "next_action": "retry", "client_key": "abcdefgh2"}
    a = c.post(f"/api/sales-desk/leads/{l.id}/outcome", headers=_as("olga"), json=body)
    b = c.post(f"/api/sales-desk/leads/{l.id}/outcome", headers=_as("olga"), json=body)    # it already left her list
    assert a.status_code == b.status_code == 200 and a.json()["id"] == b.json()["id"]


def test_reply_resolutions(db):
    SystemConfig.set(db, "reply_hold_on", "true")
    from services import sales_holds
    l = lead(db, sales_stage="estimate_sent", created=NOW - timedelta(days=5))
    msg(db, l, "Not right now, maybe after the 10th?", NOW - timedelta(minutes=5))
    sales_holds.open_hold(db, l, channel="sms", message_ref="x", at=(NOW - timedelta(minutes=5)).isoformat())
    c, me = http(), _as("olga")
    url = f"/api/sales-desk/leads/{l.id}/reply"
    assert c.get("/api/sales-desk", headers=me).json()["rows"][0]["held"] is True
    assert c.post(url, headers=me, json={"resolution": "defer", "until": "2026-12-11"}).status_code == 400
    assert c.post(url, headers=me, json={"resolution": "waiting_on_us", "note": "send color photos"}).status_code == 200
    assert "color photos" in c.get("/api/sales-desk", headers=me).json()["rows"][0]["next"]
    r = c.post(url, headers=me, json={"resolution": "defer", "until": "2026-12-11", "confirmed": True})
    assert r.status_code == 200 and cb.pending(db, l.id) is not None
    db.expire_all()
    assert db.query(SalesReplyHold).one().status == "resolved"


# ── the numbers ──────────────────────────────────────────────────────────

def test_scoreboard_counts_promises_and_hides_money_from_vas(db):
    for name, tries in (("Kept", [0]), ("Late", [60]), ("Missed", [])):
        l = lead(db, name, sales_stage="estimate_sent")
        promise(db, l)
        for m in tries:
            call(db, l, NOW + timedelta(minutes=m))
    moved = lead(db, "Moved", sales_stage="estimate_sent")
    t = promise(db, moved, time="16:00")
    cb.reschedule(db, t, cb.plan(date="2026-12-20", time="10:00", now=NOW), reason="asked", actor="olga")
    T.now = NOW + timedelta(hours=4)
    c = http()
    url = "/api/sales-desk/scoreboard?start=2026-12-08&end=2026-12-08"
    s = c.get(url, headers=_as("alanbonner", "admin")).json()
    assert (s["callbacks"]["on_time"], s["callbacks"]["late"], s["callbacks"]["missed"]) == (1, 1, 1)
    assert s["callbacks"]["on_time_rate"]["of"] == 3 and s["money"]["collected"] == 0
    assert s["presented"] == {"n": 0, "of": 0, "pct": None, "target": 60}
    assert "money" not in c.get(url, headers=_as("olga")).json()
    assert c.get("/api/sales-desk/scoreboard?start=2026-12-09&end=2026-12-08", headers=_as("olga")).status_code == 400


def test_contact_limits_loaded_together_say_the_same_as_one_by_one(db):
    """The list loads everybody's limits at once (2026-12-28: one customer at
    a time took hundreds of queries). The answers must not change."""
    import itertools
    from sqlalchemy import event
    import database
    from database import Contact, ContactRestriction
    from services import contact_restrictions as cr
    kinds = [None, ("channel_only", "sms", "active", ""), ("channel_block", "call", "active", ""), ("channel_block", "all", "active", ""),
             ("no_contact_until", "all", "active", "2099-01-01"), ("no_contact_until", "all", "needs_review", ""),
             ("no_contact_until", "all", "cancelled", "2099-01-01")]
    leads = []
    for i, (kind, dnd) in enumerate(itertools.product(kinds, (None, "dnd", "dnd_sms"))):
        l = Lead(id=f"m{i}", contact_name="M", contact_phone="+17135550100" if i % 2 else "", ghl_contact_id=f"mc{i}",
                 status="new", created_at="2026-12-01", updated_at="2026-12-01")
        db.add(l)
        leads.append(l)
        if dnd or i % 3 == 0:
            db.add(Contact(id=f"mc{i}", ghl_contact_id=f"mc{i}", phone="+17135550101", **({dnd: True} if dnd else {})))
        if kind:
            db.add(ContactRestriction(id=f"mr{i}", lead_id=l.id, kind=kind[0], channels=kind[1], status=kind[2], until=kind[3],
                                      starts_at="2026-01-01", created_at="2026-01-01"))
    db.commit()
    one_by_one = [cr.channel_status(db, l) for l in leads]
    n = []
    count = lambda *a: n.append(1)  # noqa: E731
    event.listen(database._engine, "before_cursor_execute", count)
    try:
        many = cr.load_many(db, leads)
    finally:
        event.remove(database._engine, "before_cursor_execute", count)
    assert len(n) == 2
    assert [cr.channel_status(db, l, preloaded=many[l.id]) for l in leads] == one_by_one
