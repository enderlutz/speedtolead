"""Follow-up rep calls, the three columns and old quotes (2026-12-28).
Made-up customers only; every GHL call is stubbed and nothing may send."""
import json
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from clock import CENTRAL
from database import (CallAttempt, CallIntent, CallRecording, CallTranscript, ContactRestriction, Estimate, FollowUpEvent,
                      FollowUpRun, Lead, ReactivationBatch, SalePayment, SalesTaskEvent, SystemConfig, TaskFollowUp, User,
                      VaCall)
from services import followup_engine as fe, reactivation, sales_callbacks as cb, sales_desk as desk, sales_tasks, va_calls
from services import sequence_b_blueprint as bp
from services.sequence_seed import seed_sterling_sequences
from test_be1_tasks import _as
from test_be1_tasks import _client as _app


def _client(headers):
    from api import sales_board3, sales_desk
    c = _app(sales_board3.router, sales_desk.router)
    c.headers.update(headers)
    return c


def ct(day, h=10, m=0):
    return datetime(2026, 12, day, h, m, tzinfo=CENTRAL).astimezone(timezone.utc)


NOW = ct(8, 14)                                       # a Tuesday


class T:
    now = NOW


@pytest.fixture(autouse=True)
def world(db, monkeypatch):
    from services import fast_sync, ghl
    T.now = NOW
    for mod in (cb, desk, va_calls, reactivation):
        monkeypatch.setattr(mod, "now_utc", lambda: T.now)
    monkeypatch.setattr(sales_tasks, "_now_iso", lambda: T.now.isoformat())
    monkeypatch.setattr(fast_sync, "want", lambda *a, **k: None)
    sent = []
    for name in ("send_sms", "send_email", "send_via_provider", "send_whatsapp"):
        monkeypatch.setattr(ghl, name, lambda *a, **k: sent.append(a) or True)
    for u, role in (("alanbonner", "admin"), ("olga", "va"), ("Geoconda", "va"), ("lily2", "va")):
        db.add(User(id=u, username=u, display_name=u.title(), role=role, password_hash="x", ghl_user_id="g-" + u))
    for k in ("sales_desk_on", "sales_board3_on", "va_calls_on"):
        SystemConfig.set(db, k, "true")
    SystemConfig.set(db, "followup_callers", "Geoconda, lily2")
    SystemConfig.set(db, va_calls.FROM_KEY, ct(1).isoformat())
    seed_sterling_sequences(db)
    db.commit()
    yield
    assert sent == [], "this feature must never message a customer"


def lead(db, name="Pat Example", **kw):
    kw.setdefault("sales_stage", "estimate_sent")
    at = ct(1).isoformat()
    row = Lead(id=str(uuid.uuid4()), contact_name=name, contact_phone="+17135550100", contact_email="p@example.com",
               ghl_contact_id=str(uuid.uuid4()), pipeline_version="v2", status="new", sales_owner="dashboard",
               created_at=at, updated_at=at, first_call_at=at, **kw)
    db.add(row)
    db.commit()
    return row


def enroll(db, l, anchor=None):
    return fe.enroll(db, l, "B", classification=2, anchor_at=(anchor or ct(1)).isoformat(), mode="live")


def touch(db, run, slot, at=None, outcome="sent", typ="step_sent", **p):
    db.add(FollowUpEvent(id=str(uuid.uuid4()), run_id=run.id, event_type=typ, outcome=outcome, created_at=(at or T.now).isoformat(),
                         payload=json.dumps({"step_position": slot - 1, "body": f"words {slot}", "method": "mycrmsim", **p})))
    db.commit()


def dial(db, l, at=None, status="completed", by="Geoconda", said=None, vm=False, secs=90):
    i = str(uuid.uuid4())
    db.add(CallAttempt(id=i, lead_id=l.id, at=(at or T.now).isoformat(), direction="outbound", status=status, seconds=secs,
                       ghl_user_id="g-" + by))
    if said is not None or vm:
        r = str(uuid.uuid4())
        db.add(CallRecording(id=r, ghl_call_id=i, lead_id=l.id, duration_seconds=secs, call_direction="outbound",
                             is_voicemail=vm, status="analyzed", recorded_by="g-" + by, created_at=(at or T.now).isoformat()))
        db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=r, lead_id=l.id, full_text=said or ""))
        db.commit()
        return r
    db.commit()


def heard(db, l, rec, **kw):
    db.add(CallIntent(id=str(uuid.uuid4()), recording_id=rec, lead_id=l.id, call_at=T.now.isoformat(), **kw))
    db.commit()


def go(db, minutes=0):
    T.now += timedelta(minutes=minutes)
    out = va_calls.sync(db, T.now)
    db.expire_all()
    return out


def q(db, me="Geoconda"):
    return va_calls.queue(db, me, T.now)


def one(db, l, slot):
    return db.query(VaCall).filter(VaCall.lead_id == l.id, VaCall.slot == slot).first()


# ── which follow-ups make a call ─────────────────────────────────────────

def test_still_27_steps_and_nothing_past_12_is_a_call():
    assert [s.number for s in bp.SLOTS] == list(range(1, 28))
    assert set(va_calls.SAY) == set(range(2, 13)) and va_calls.MUST == (2, 6, 9, 11, 12)


@pytest.mark.parametrize("slot", [6, 9, 11])
def test_a_sent_follow_up_makes_exactly_one_must_call(db, slot):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, slot, outcome="sending")
    touch(db, run, slot, outcome="failed", typ="step_failed")
    touch(db, run, slot, outcome="blocked_unapproved", typ="step_blocked")
    assert go(db)["made"] == 0
    touch(db, run, slot)
    touch(db, run, slot)                                              # the same event again
    assert go(db)["made"] == 1 and go(db)["made"] == 0
    row = q(db)["rows"][0]
    assert (row["slot"], row["must"], row["tier"], row["last"]["body"]) == (slot, True, 2, f"words {slot}")
    assert db.query(VaCall).count() == 1


def test_say_lines_are_alans_words():
    assert va_calls.SAY[6].format(name="Pat", rep="Lily") == \
        "Hey Pat, this is Lily with Sterling. Did you get the video we sent over showing our fence staining process?"
    assert va_calls.SAY[9].format(name="Pat", rep="x") == "Hey Pat, did you get the message we sent about our stain samples?"


def test_number_one_past_twelve_shadow_and_old_ones_make_none(db):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, 1)
    touch(db, run, 13)
    SystemConfig.set(db, va_calls.FROM_KEY, NOW.isoformat())
    touch(db, run, 6, at=NOW - timedelta(minutes=1))                  # before the switch went on
    assert go(db)["made"] == 0
    run.mode = "shadow"
    touch(db, run, 9, at=NOW + timedelta(minutes=1))
    assert go(db, 5)["made"] == 0


def test_a_delivery_failure_cancels(db):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, 6)
    go(db)
    touch(db, run, 6, typ="delivery_failed", outcome="")
    go(db, 1)
    assert one(db, l, 6).status == "canceled" and q(db)["rows"] == []


def test_number_two_keeps_its_backup_text_unless_they_were_reached(db):
    l = lead(db)
    run = enroll(db, l)
    t = sales_tasks.create_task(db, l.id, "followup_touch", due_at=NOW.isoformat(), run_id=run.id, step_index=1)
    touch(db, run, 2, typ="call_task_created", outcome="task_created", due_at=NOW.isoformat(), task_id=t.id)
    go(db)
    c = one(db, l, 2)
    assert c.mandatory and c.expires_at == va_calls._iso(bp.backup_text_at(2, NOW))
    dial(db, l, status="no-answer")
    go(db, 11)
    assert (one(db, l, 2).status, one(db, l, 2).outcome) == ("done", "no_answer")
    assert db.get(TaskFollowUp, t.id).status == "pending"             # so the text still goes, as today


def test_number_two_reached_closes_the_engines_task(db):
    l = lead(db)
    run = enroll(db, l)
    t = sales_tasks.create_task(db, l.id, "followup_touch", due_at=NOW.isoformat(), run_id=run.id, step_index=1)
    touch(db, run, 2, typ="call_task_created", outcome="task_created", due_at=NOW.isoformat(), task_id=t.id)
    dial(db, l, said="Hi, yes I got it")
    go(db, 1)
    assert db.get(TaskFollowUp, t.id).outcome == "called"


# ── order, and no extra calling ──────────────────────────────────────────

def test_order(db):
    def at(slot, when, anchor=None):
        l = lead(db, f"Slot {slot} {when:%d}")
        touch(db, enroll(db, l, anchor), slot, at=when)
        return l.contact_name
    names = [at(6, NOW - timedelta(hours=30)), at(9, NOW - timedelta(hours=3)), at(6, NOW - timedelta(hours=1)),
             at(10, NOW - timedelta(hours=1)), at(5, NOW - timedelta(hours=2)), at(3, NOW - timedelta(minutes=5)),
             at(4, NOW - timedelta(minutes=1), NOW - timedelta(days=45))]
    go(db)
    got = q(db)["rows"]
    assert [r["name"] for r in got] == names
    assert [r["tier"] for r in got] == [1, 2, 2, 3, 3, 4, 4] and got[0]["late"]


def test_one_call_covers_everything_sent_before_it_and_never_repeats(db):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, 6, at=NOW - timedelta(hours=26))
    touch(db, run, 7, at=NOW - timedelta(hours=2))
    go(db)
    assert [(r["slot"], len(q(db)["rows"])) for r in q(db)["rows"]] == [(6, 1)]    # one row, the must-call
    dial(db, l, vm=True)
    go(db, 11)
    assert (one(db, l, 6).status, one(db, l, 6).outcome, one(db, l, 7).status) == ("done", "voicemail", "superseded")
    for _ in range(5):
        go(db, 60 * 24)
    assert db.query(VaCall).filter(VaCall.status.in_(va_calls.LIVE)).count() == 0  # nothing new without a new follow-up


def test_a_newer_follow_up_replaces_an_ignored_one_no_burst(db):
    l = lead(db)
    run = enroll(db, l)
    for i, slot in enumerate((3, 4, 5)):
        touch(db, run, slot, at=NOW - timedelta(days=3 - i))
    go(db)
    assert [one(db, l, s).status for s in (3, 4, 5)] == ["superseded", "superseded", "open"]
    touch(db, run, 6)
    go(db, 1)
    assert one(db, l, 5).status == "superseded" and one(db, l, 6).status == "open"
    go(db, 60 * 24 * 5)
    assert one(db, l, 6).status == "missed"


def test_good_to_call_waits_a_day_when_already_called_today(db):
    l = lead(db)
    run = enroll(db, l)
    dial(db, l, at=NOW - timedelta(hours=3), vm=True)
    touch(db, run, 5, at=NOW - timedelta(hours=1))
    go(db)
    assert q(db)["rows"] == [] and q(db)["held"][0]["note"] == "Already called today"
    T.now = ct(9, 10)
    assert len(q(db)["rows"]) == 1


# ── how a call ends ──────────────────────────────────────────────────────

def test_the_button_is_not_a_call(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    cid = one(db, l, 6).id
    va_calls.start_call(db, cid, "Geoconda", T.now)
    assert q(db)["rows"] == [] and len(q(db)["checking"]) == 1        # off to the next customer
    go(db, 16)
    assert one(db, l, 6).status == "open" and "no call has shown up" in q(db)["rows"][0]["note"]
    dial(db, l, status="failed")
    go(db, 12)
    assert one(db, l, 6).status == "open"


def test_checking_then_unknown_then_a_person_says(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    dial(db, l)                                                       # completed, no recording
    go(db, 1)
    assert one(db, l, 6).status == "checking"
    go(db, 40)
    assert one(db, l, 6).status == "review" and q(db)["checking"][0]["status"] == "review"
    va_calls.settle(db, one(db, l, 6).id, "voicemail", "Geoconda", T.now)
    with pytest.raises(cb.Conflict):
        va_calls.settle(db, one(db, l, 6).id, "answered", "Geoconda", T.now)


def test_late_recording_and_a_second_try_win(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    dial(db, l, status="no-answer")
    go(db, 2)
    assert one(db, l, 6).status == "checking"
    dial(db, l, said="Oh hi, yes")
    go(db, 1)
    assert (one(db, l, 6).status, one(db, l, 6).outcome) == ("done", "answered")


def test_note_attempt_updates_in_place(db):
    l = lead(db)
    m = {"id": "x1", "dateAdded": NOW.isoformat(), "direction": "outbound", "userId": "g-olga", "meta": {"call": {"status": "ringing"}}}
    va_calls.note_attempt(db, l.id, m)
    m["meta"] = {"call": {"status": "completed", "duration": 40}}
    va_calls.note_attempt(db, l.id, m)
    va_calls.note_attempt(db, l.id, m)
    a = db.query(CallAttempt).one()
    assert (a.status, a.seconds) == ("completed", 40)


# ── to a specialist ──────────────────────────────────────────────────────

def test_ai_hands_over_once_and_the_specialist_talking_ends_it(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    rec = dial(db, l, said="I'll have one of our fence staining specialists give you a call back.")
    go(db, 1)
    assert one(db, l, 6).ai_state == "waiting" and db.query(TaskFollowUp).count() == 0
    heard(db, l, rec, temperature="warm", blocker="price")
    assert go(db, 1)["handed_over"] == 1
    t = db.query(TaskFollowUp).one()
    assert (t.kind, t.assigned_to) == ("closer_handback", "") and go(db, 1)["handed_over"] == 0
    d = json.loads(db.query(SalesTaskEvent).one().detail_json)
    assert d["source"] == "ai" and d["call_id"]
    va_calls.tell(db, one(db, l, 6).id, "call_back", "", "Geoconda")  # the rep says it too: still one
    assert db.query(TaskFollowUp).count() == 1
    T.now += timedelta(minutes=5)
    dial(db, l, by="Geoconda", said="hello again")
    assert va_calls.close_handled(db, T.now) == 0                     # a rep isn't a specialist
    dial(db, l, by="olga", vm=True)
    assert va_calls.close_handled(db, T.now) == 0
    dial(db, l, by="olga", said="hi this is Amy")
    assert va_calls.close_handled(db, T.now) == 1


def test_transfer_that_worked_makes_no_call_back_and_nothing_heard_makes_none(db):
    a, b = lead(db, "A"), lead(db, "B")
    for l, words in ((a, "Let me get one of our specialists on the line."), (b, "Yes I got the video, thanks. Bye")):
        touch(db, enroll(db, l), 6)
        go(db)
        rec = dial(db, l, said=words)
        go(db, 1)
        heard(db, l, rec, temperature="warm", blocker="none")
    va_calls.tell(db, one(db, a, 6).id, "transferred", "", "Geoconda")
    assert go(db, 1)["handed_over"] == 0


def test_missing_ai_is_said_out_loud(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    dial(db, l, said="Hello")
    go(db, 1)
    go(db, 121)
    assert one(db, l, 6).ai_state == "none"


# ── a promised call-back, stop, paid ─────────────────────────────────────

def test_promise_keeps_the_follow_ups_and_only_keeps_the_rep_off_near_it(db):
    l = lead(db)
    run = enroll(db, l)
    cb.create(db, l, cb.plan(date="2026-12-11", time="14:00", now=NOW), reason="Color", owner="olga", actor="olga", confirmed=True)
    touch(db, run, 6)
    go(db)
    assert len(q(db)["rows"]) == 1 and db.get(FollowUpRun, run.id).status == "active"
    T.now = ct(10, 15)
    assert q(db)["rows"] == [] and q(db)["held"][0]["note"] == "A specialist is calling them"
    with pytest.raises(cb.Conflict):
        va_calls.start_call(db, one(db, l, 6).id, "Geoconda", T.now)


@pytest.mark.parametrize("how", ["dnc", "won", "closed", "no_calls", "deferred", "paid", "stopped"])
def test_between_the_list_and_the_call(db, how):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, 6)
    go(db)
    cid = one(db, l, 6).id
    if how == "dnc":
        l.do_not_contact = True
    elif how in ("won", "closed"):
        l.sales_stage = how
    elif how == "no_calls":
        db.add(ContactRestriction(id="r", lead_id=l.id, kind="channel_block", channels="call", status="active", starts_at="", until=""))
    elif how == "deferred":
        fe.defer(db, l, ct(20).isoformat(), "after the holidays")
    elif how == "paid":
        l.deposit_status = "paid"
    else:
        fe.stop_runs(db, l, "closed")
    db.commit()
    with pytest.raises(cb.Conflict):
        va_calls.start_call(db, cid, "Geoconda", T.now)
    assert q(db)["rows"] == []
    assert not one(db, l, 6).dialed_at


def test_closed_hours(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    T.now = ct(8, 21)
    assert not q(db)["open_now"]
    with pytest.raises(cb.Conflict, match="closed"):
        va_calls.start_call(db, one(db, l, 6).id, "Geoconda", T.now)


def test_two_reps_one_customer(db):
    import database
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    cid, got, gate = one(db, l, 6).id, [], threading.Barrier(2)

    def tap(me):
        s = database._SessionLocal()
        try:
            gate.wait()
            va_calls.start_call(s, cid, me, T.now)
            got.append(me)
        except Exception:  # noqa: BLE001
            pass
        finally:
            s.close()
    ts = [threading.Thread(target=tap, args=(u,)) for u in ("Geoconda", "lily2")]
    [t.start() for t in ts], [t.join() for t in ts]
    assert len(got) == 1


def test_hold_keeps_mine_only_and_let_go_frees_it(db):
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    url = f"/api/sales-board3/calls/{one(db, l, 6).id}"
    a, b = _client(_as("Geoconda", "va")), _client(_as("lily2", "va"))
    assert b.post(url + "/hold").status_code == 200 and desk.holder(db, l.id) != "lily2"       # nothing to keep: takes nothing
    assert a.post(url + "/start").status_code == 200
    b.post(url + "/hold"), b.post(url + "/let-go")
    db.expire_all()
    assert desk.holder(db, l.id) == "Geoconda"
    T.now += timedelta(minutes=8)
    assert a.post(url + "/hold").status_code == 200
    T.now += timedelta(minutes=8)                                     # 16 minutes in, still on the phone
    db.expire_all()
    assert desk.holder(db, l.id) == "Geoconda"
    a.post(url + "/let-go")
    db.expire_all()
    assert not desk.holder(db, l.id)
    assert a.post("/api/sales-board3/calls/nope/hold").status_code == 404


# ── three columns, three kinds of people ─────────────────────────────────

def test_nobody_is_a_caller_until_named(db):
    SystemConfig.set(db, "followup_callers", "")
    db.commit()
    lilly, amy = _client(_as("Geoconda", "va")), _client(_as("olga", "va"))
    assert lilly.get("/api/sales-board3/status").json() == {"on": False}
    assert lilly.get("/api/sales-desk/status").json()["on"] is False        # nor the older queue
    for path in ("/api/sales-board3", "/api/sales-board3/numbers?start=2026-12-01&end=2026-12-08", "/api/sales-desk"):
        assert lilly.get(path).status_code == 403, path
    assert lilly.post("/api/sales-board3/calls/x/start").status_code == 403
    assert amy.get("/api/sales-board3/status").json()["specialist"] is True and amy.get("/api/sales-board3").status_code == 200


def test_columns_and_who_sees_them(db):
    fresh = Lead(id="new", contact_name="New Lead", contact_phone="+17135550111", ghl_contact_id="c9", pipeline_version="v2",
                 status="new", sales_stage="new_lead", created_at=(NOW - timedelta(minutes=9)).isoformat(),
                 updated_at=NOW.isoformat())
    db.add(fresh)
    l = lead(db)
    touch(db, enroll(db, l), 6)
    go(db)
    va_calls.hand_over(db, l, reason="Asked about price", actor="Geoconda", source="rep", key="k1")
    db.commit()
    for who, role in (("alanbonner", "admin"), ("olga", "va")):
        b = _client(_as(who, role)).get("/api/sales-board3").json()
        assert [r["lead_id"] for r in b["new_leads"]] == ["new"] and [r["type"] for r in b["callbacks"]] == ["urgent"]
    rep = _client(_as("Geoconda", "va"))
    b = rep.get("/api/sales-board3").json()
    assert set(b) == {"calls", "specialist"} and "New Lead" not in json.dumps(b)
    assert rep.post("/api/sales-desk/leads/new/claim").status_code == 403
    assert rep.get("/api/sales-desk").status_code == 403
    assert rep.post("/api/reactivation/preview", json={}).status_code == 403
    assert _client(_as("olga", "va")).post("/api/reactivation/preview", json={}).status_code == 403
    assert _client(_as("jose", "worker")).get("/api/sales-board3").status_code == 403
    SystemConfig.set(db, "sales_board3_on", "false")
    assert rep.get("/api/sales-board3").status_code == 404


def test_older_follow_up_calls_sit_first_in_the_middle_until_the_third_column_is_on(db):
    SystemConfig.set(db, "va_calls_on", "false")
    l, urgent = lead(db, "Two Hours"), lead(db, "Has A Question")
    run = enroll(db, l)
    at = (T.now - timedelta(minutes=10)).isoformat()
    task = sales_tasks.create_task(db, l.id, "followup_touch", assigned_to="Geoconda", due_at=at, note="", created_by="system")
    task.run_id = run.id
    va_calls.hand_over(db, urgent, reason="dogs", actor="x", source="rep", key="k")
    db.commit()
    amy = _client(_as("olga", "va"))
    backs = amy.get("/api/sales-board3").json()["callbacks"]
    assert [(r["name"], r["type"]) for r in backs] == [("Two Hours", "sequence"), ("Has A Question", "urgent")]
    assert backs[0]["owner"] == "" and backs[0]["late"] is False          # Lilly's name isn't on it
    assert amy.post(f"/api/sales-desk/leads/{l.id}/claim").status_code == 200
    SystemConfig.set(db, "va_calls_on", "true")
    db.commit()
    assert [r["type"] for r in amy.get("/api/sales-board3").json()["callbacks"]] == ["urgent"]


def test_same_customer_can_be_in_two_columns(db):
    l = lead(db)
    cb.create(db, l, cb.plan(date="2026-12-08", time="14:05", now=NOW - timedelta(hours=1)), reason="Price", owner="olga",
              actor="olga", confirmed=True)
    va_calls.hand_over(db, l, reason="Asked about price", actor="x", source="rep", key="k2")
    db.commit()
    got = desk.build(db, {"role": "admin", "sub": ""}, T.now, split=True)["rows"]
    assert sorted(r["type"] for r in got) == ["callback", "urgent"] and len({r["lead_id"] for r in got}) == 1


def test_numbers_count_a_call_and_a_payment_once(db):
    l = lead(db)
    run = enroll(db, l)
    touch(db, run, 6, at=NOW - timedelta(hours=2))
    touch(db, run, 7, at=NOW - timedelta(hours=1))
    go(db)
    dial(db, l, said="Hi")
    go(db, 1)
    for i, k in enumerate(("deposit", "balance")):
        db.add(SalePayment(id=str(i), payment_key=f"k{i}", lead_id=l.id, kind=k, amount_cents=25000, status="verified",
                           settled_at=(T.now + timedelta(hours=1)).isoformat()))
    db.commit()
    n = _client(_as("alanbonner", "admin")).get("/api/sales-board3/numbers?start=2026-12-08&end=2026-12-08").json()
    assert (n["must"]["called"], n["calls"]["made"], n["calls"]["answered"]) == (1, 1, 1)
    assert n["bought_after"]["customers"] == 1
    v = _client(_as("Geoconda", "va")).get("/api/sales-board3/numbers?start=2026-12-08&end=2026-12-08").json()
    assert "collected" not in v["bought_after"]


# ── old quotes ───────────────────────────────────────────────────────────

def quote(db, l, s, days=60, **kw):
    e = Estimate(id=str(uuid.uuid4()), lead_id=l.id, status="sent", sent_at=(NOW - timedelta(days=days)).isoformat(),
                 created_at=(NOW - timedelta(days=days)).isoformat(),
                 tiers=json.dumps({"essential": s - 200, "signature": s, "legacy": s + 600}), **kw)
    db.add(e)
    db.commit()
    return e


def look(db, **kw):
    return reactivation.preview(db, **{"size": 50, "per_day": 10, "actor": "alanbonner", "now": T.now, **kw})


def test_a_thousand_is_in_999_99_is_out_and_the_highest_package_never_counts(db):
    a, b = lead(db, "In"), lead(db, "Out")
    quote(db, a, 1000)
    quote(db, b, 999.99)                                              # Legacy is $1,599.99: doesn't matter
    p = look(db)
    assert [i["name"] for i in p["items"]] == ["In"] and p["counts"]["below"] == 1
    assert db.query(FollowUpRun).count() == 0 and db.get(Lead, b.id).status == "new"


def test_who_is_left_out_and_why(db):
    def mk(name, price=1500, days=60, est=None, **kw):
        l = lead(db, name, **kw)
        quote(db, l, price, days, **(est or {}))
        return l
    mk("stop", do_not_contact=True), mk("won", sales_stage="won"), mk("closed", sales_stage="closed")
    mk("paid", deposit_status="paid"), mk("fresh", days=2), mk("old", days=300), mk("noprice", price=0)
    mk("fix", est={"correction_pending": True}), mk("copy", duplicate_of="x")
    ran = mk("ran")
    enroll(db, ran)
    fe.stop_runs(db, ran, "closed")
    mk("good")
    p = look(db)
    assert [i["name"] for i in p["items"]] == ["good"]
    assert sum(p["counts"]["excluded"].values()) == 7 and sum(p["counts"]["review"].values()) == 3


def test_approve_needs_the_switch_the_count_and_happens_once(db):
    ls = [lead(db, f"L{i}") for i in range(3)]
    for l in ls:
        quote(db, l, 1500)
    p = look(db, per_day=2)
    ok = lambda n: reactivation.approve(db, p["batch_id"], count=n, actor="alanbonner", now=T.now)  # noqa: E731
    with pytest.raises(cb.Conflict, match="switched on"):
        ok(3)
    SystemConfig.set(db, "historical_recovery_on", "true")
    with pytest.raises(ValueError):
        ok(2)
    ls[0].do_not_contact = True                                       # changed since the list was made
    db.commit()
    assert ok(3)["started"] == 2 and ok(3)["started"] == 2
    runs = db.query(FollowUpRun).all()
    assert len(runs) == 2 and all(r.current_step == 0 and r.cohort == "recovery-1" for r in runs)
    first = min(r.next_due_at for r in runs)
    assert first > ct(9, 9).isoformat()                               # tomorrow at the earliest
    assert look(db)["counts"]["eligible"] == 0


def test_two_admins_approve_at_once(db):
    import database
    for i in range(3):
        quote(db, lead(db, f"L{i}"), 1500)
    p = look(db)
    SystemConfig.set(db, "historical_recovery_on", "true")
    gate, got = threading.Barrier(2), []

    def tap():
        s = database._SessionLocal()
        try:
            gate.wait()
            got.append(reactivation.approve(s, p["batch_id"], count=3, actor="a", now=T.now))
        except Exception as e:  # noqa: BLE001
            got.append(e)
        finally:
            s.close()
    ts = [threading.Thread(target=tap) for _ in range(2)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert db.query(FollowUpRun).count() == 3 and db.query(ReactivationBatch).one().status == "done"


def test_an_old_quote_never_hears_one_month_ago(db):
    l = lead(db)
    quote(db, l, 1500, days=100)
    run = enroll(db, l, ct(1))
    from database import FollowUpStep
    st = db.query(FollowUpStep).filter(FollowUpStep.sequence_id == run.sequence_id, FollowUpStep.position == 11).one()
    say = lambda: fe._blueprint_render(db, l, st, fe._blueprint_ref(st), "call_task", anchor=NOW - timedelta(days=30),  # noqa: E731
                                       agent="Lilly", run_id=run.id)[1][1]
    import services.followup_engine as eng
    eng_now, eng._now_dt = eng._now_dt, lambda: NOW
    try:
        assert "one-month anniversary" in say()
        run.cohort = "recovery-1"
        db.commit()
        assert "month" not in say().lower()
    finally:
        eng._now_dt = eng_now
