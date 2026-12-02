"""The calendar invite says what the call settled, and nothing made up
(Alan, 2026-10-30)."""
import json
import uuid

from database import Booking, CallRecording, CallTranscript, Estimate, Lead, Message, PayLink
from services import invite_from_call as icf

CALL = ("Right now we actually have next Saturday available. Can we possibly do it on the fourteenth. "
        "That would be Saturday the fourteenth. Chris, our cleaner, will stop by that day between about nine to 10AM. "
        "Are you usually home in the mornings on a Saturday? I will be because I'm unpacking. "
        "We'll bring the samples that day, the signature and the legacy. We charge $12 for pine and then $14 for cedar. "
        "Then Sunday, we can get it stained. ") * 3


def _setup(db):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Robin Test", contact_phone="+17135550123", ghl_contact_id="g-" + uuid.uuid4().hex[:8],
                status="new", form_data=json.dumps({"fence_sides": ["Inside Back"]}), address="1 Oak St")
    db.add(lead)
    rec = CallRecording(id=str(uuid.uuid4()), lead_id=lead.id, created_at="2026-10-30T19:39:00Z")
    db.add(rec)
    db.add(CallTranscript(id=str(uuid.uuid4()), recording_id=rec.id, lead_id=lead.id, full_text=CALL, created_at="2026-10-30T20:00:00Z"))
    db.add(Message(id=str(uuid.uuid4()), lead_id=lead.id, ghl_contact_id=lead.ghl_contact_id, direction="inbound",
                   body="All that are within my property side", message_type="TYPE_SMS", created_at="2026-10-30T03:41:00Z"))
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, service_type="fence_staining", status="sent",
                    tiers=json.dumps({"essential": 1617.0, "signature": 1848.0, "legacy": 2329.25}), created_at="2026-10-30T19:40:00Z"))
    db.commit()
    return lead


GOOD = {
    "visits": [{"date": "2026-11-14", "what": "Chris cleans the fence and shows you the stain samples", "window": "9 to 10 AM",
                "quote": "Chris, our cleaner, will stop by that day"},
               {"date": "2026-11-15", "what": "We stain the fence", "window": "", "quote": "Then Sunday, we can get it stained"}],
    "home": {"value": "yes", "text": "You'll be home Saturday morning to pick the color", "quote": "I will be because I'm unpacking"},
    "package": {"choices": ["signature", "legacy"], "text": "Signature or Legacy, you pick from the samples", "quote": "the signature and the legacy"},
    "color": {"text": "A muted medium walnut", "quote": "a muted medium walnut I like"},       # not in the call → dropped
    "talked_about": [{"text": "Boards replaced: $12 pine, $14 cedar", "quote": "We charge $12 for pine and then $14 for cedar"},
                     {"text": "Free gutter cleaning", "quote": "we clean your gutters for free"}],  # made up → dropped
}


def test_only_lines_backed_by_the_call_are_kept(db):
    lead = _setup(db)
    calls, texts = icf.sources(db, lead.id)
    f = icf.verify(GOOD, calls, texts)
    assert [v["date"] for v in f["visits"]] == ["2026-11-14", "2026-11-15"]
    assert f["home"]["value"] == "yes" and f["package"]["choices"] == ["signature", "legacy"]
    assert "color" not in f
    assert [t["text"] for t in f["talked_about"]] == ["Boards replaced: $12 pine, $14 cedar"]


def test_the_customer_invite_reads_the_call(db, monkeypatch):
    from api import booking as bk
    lead = _setup(db)
    b = Booking(token=uuid.uuid4().hex[:22], lead_id=lead.id, date="2026-11-14", tier="signature", color="tbd",
                notes="choosing between signature and legacy", total_cents=184800, price_cents=184800, status="held",
                created_at="2026-10-30T19:56:00Z")
    db.add(b)
    paid = PayLink(token=uuid.uuid4().hex[:20], lead_id=lead.id, kind="deposit", amount_cents=25000, status="paid",
                   paid_at="2026-10-30T19:57:00Z", created_at="2026-10-30T19:56:00Z")
    db.add(paid)
    db.commit()
    monkeypatch.setattr(icf, "_ask", lambda day, calls, texts: GOOD)
    icf.build(db, lead, b.date)
    _, text = bk._customer_text(db, lead, b, paid)
    assert "a day or two before" not in text and "No need to be home" not in text
    assert "Saturday, November 14, 9 to 10 AM: Chris cleans the fence and shows you the stain samples" in text
    assert "Sunday, November 15: We stain the fence" in text
    assert "You'll be home Saturday morning to pick the color" in text
    assert "Price: Signature Finish $1,848 or Legacy Finish $2,329.25" in text or "Price: Signature $1,848 or Legacy $2,329.25" in text
    assert "WHAT WE TALKED ABOUT" in text and "$12 pine, $14 cedar" in text and "gutter" not in text


def test_nothing_said_keeps_the_usual_invite(db, monkeypatch):
    from api import booking as bk
    lead = _setup(db)
    b = Booking(token=uuid.uuid4().hex[:22], lead_id=lead.id, date="2026-11-14", tier="signature", color="Pecan",
                total_cents=184800, price_cents=184800, status="held", created_at="2026-10-30T19:56:00Z")
    paid = PayLink(token=uuid.uuid4().hex[:20], lead_id=lead.id, kind="deposit", amount_cents=25000, status="paid",
                   paid_at="2026-10-30T19:57:00Z", created_at="2026-10-30T19:56:00Z")
    db.add_all([b, paid])
    db.commit()
    monkeypatch.setattr(icf, "_ask", lambda day, calls, texts: {})
    icf.build(db, lead, b.date)
    _, text = bk._customer_text(db, lead, b, paid)
    assert "a day or two before" in text and "Signature Finish package in Pecan" in text


def test_a_held_day_deleted_from_google_calendar_is_not_going_ahead(db, monkeypatch):
    """Alan, 2026-10-30: deleting the calendar event = Not going ahead."""
    from api import booking as bk
    from services import google_calendar as gcal
    alerts = []
    monkeypatch.setattr(bk.hooks, "alert_alan", lambda m: alerts.append(m))
    unpaid, paid_lead, kept = _setup(db), _setup(db), _setup(db)
    rows = {}
    for lead, eid in ((unpaid, "ev-unpaid"), (paid_lead, "ev-paid"), (kept, "ev-kept")):
        b = Booking(token=uuid.uuid4().hex[:22], lead_id=lead.id, date="2099-11-14", tier="signature", total_cents=184800,
                    price_cents=184800, status="held", google_event_id=eid, created_at="2026-10-30T19:56:00Z")
        db.add(b)
        rows[eid] = b
    dep = PayLink(token=uuid.uuid4().hex[:20], lead_id=unpaid.id, kind="deposit", amount_cents=25000, status="open", created_at="2026-10-30T19:56:00Z")
    db.add(dep)
    db.add(PayLink(token=uuid.uuid4().hex[:20], lead_id=paid_lead.id, kind="deposit", amount_cents=25000, status="paid",
                   paid_at="2026-10-30T19:57:00Z", created_at="2026-10-30T19:56:00Z"))
    db.commit()
    monkeypatch.setattr(gcal, "event_status", lambda db, eid: {"ev-unpaid": "cancelled", "ev-paid": "gone", "ev-kept": "confirmed"}[eid])
    out = bk.sweep_deleted_events(db)
    db.refresh(dep)
    assert rows["ev-unpaid"].status == "cancelled" and dep.status == "void"
    assert rows["ev-paid"].status == "held" and rows["ev-paid"].google_event_id == "" and len(alerts) == 1
    assert rows["ev-kept"].status == "held"
    assert out["checked"] == 3
    # The paid one is told once, not every ten minutes.
    bk.sweep_deleted_events(db)
    assert len(alerts) == 1


def _held(db, lead, eid, day="2099-11-14", synced=None):
    b = Booking(token=uuid.uuid4().hex[:22], lead_id=lead.id, date=day, tier="signature", total_cents=184800,
                price_cents=184800, status="held", google_event_id=eid, google_synced_date=synced,
                created_at="2026-10-30T19:56:00Z")
    db.add(b)
    db.commit()
    return b


def test_a_booking_moved_in_google_calendar_moves_the_booking(db, monkeypatch):
    """Alan, 2026-12-02: change the Google event, the booking follows."""
    from api import booking as bk
    from services import google_calendar as gcal
    alerts, synced = [], []
    monkeypatch.setattr(bk.hooks, "alert_alan", lambda m: alerts.append(m))
    monkeypatch.setattr(bk, "log_event", lambda *a, **k: None)
    monkeypatch.setattr(icf, "_ask", lambda day, calls, texts: {})
    monkeypatch.setattr(bk, "sync_calendar", lambda db, lead, b: synced.append(b.date) or "")
    lead = _setup(db)
    b = _held(db, lead, "ev-move", synced="2099-11-14")
    monkeypatch.setattr(gcal, "event_status", lambda db, eid: "confirmed")
    monkeypatch.setattr(gcal, "event_info", lambda db, eid: {"date": "2099-11-20", "start": "09:00", "end": "17:00"})
    out = bk.sweep_deleted_events(db)
    db.refresh(b)
    assert b.date == "2099-11-20" and b.google_synced_date == "2099-11-20" and b.status == "held"
    assert out["moved"] == ["Robin Test"] and synced == ["2099-11-20"]
    assert len(alerts) == 1 and "Nothing was sent to them" in alerts[0]
    # Same day next sweep: nothing more happens.
    bk.sweep_deleted_events(db)
    assert len(alerts) == 1


def test_a_dashboard_change_that_missed_google_is_pushed_not_undone(db, monkeypatch):
    from api import booking as bk
    from services import google_calendar as gcal
    alerts, synced = [], []
    monkeypatch.setattr(bk.hooks, "alert_alan", lambda m: alerts.append(m))
    monkeypatch.setattr(bk, "sync_calendar", lambda db, lead, b: synced.append(b.date) or "")
    lead = _setup(db)
    # Moved to the 20th in the dashboard; Google still shows the 14th we last wrote.
    b = _held(db, lead, "ev-lag", day="2099-11-20", synced="2099-11-14")
    monkeypatch.setattr(gcal, "event_status", lambda db, eid: "confirmed")
    monkeypatch.setattr(gcal, "event_info", lambda db, eid: {"date": "2099-11-14", "start": "07:30", "end": "15:00"})
    bk.sweep_deleted_events(db)
    db.refresh(b)
    assert b.date == "2099-11-20" and synced == ["2099-11-20"] and alerts == []


def test_a_new_time_on_the_same_day_is_left_alone(db, monkeypatch):
    from api import booking as bk
    from services import google_calendar as gcal
    alerts = []
    monkeypatch.setattr(bk.hooks, "alert_alan", lambda m: alerts.append(m))
    lead = _setup(db)
    b = _held(db, lead, "ev-time", synced="2099-11-14")
    monkeypatch.setattr(gcal, "event_status", lambda db, eid: "confirmed")
    monkeypatch.setattr(gcal, "event_info", lambda db, eid: {"date": "2099-11-14", "start": "10:00", "end": "16:00"})
    bk.sweep_deleted_events(db)
    db.refresh(b)
    assert b.date == "2099-11-14" and alerts == []


def test_event_times_read_in_houston_time():
    from services import google_calendar as gcal
    got = gcal.parse_event_times({"start": {"dateTime": "2026-12-18T01:00:00Z"}, "end": {"dateTime": "2026-12-18T03:00:00Z"}})
    assert got == {"date": "2026-12-17", "start": "19:00", "end": "21:00"}
    assert gcal.parse_event_times({"start": {"date": "2026-12-17"}}) == {"date": "2026-12-17", "start": "", "end": ""}


def test_a_resync_keeps_the_time_set_in_google(monkeypatch):
    from services import google_calendar as gcal
    sent = {}

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"id": "ev1", "htmlLink": "x"}

    def patch(url, headers=None, params=None, json=None):
        sent.update(json)
        return R()
    monkeypatch.setattr(gcal, "_get_access_token", lambda db: "t")
    monkeypatch.setattr(gcal, "_calendar_id", lambda db: "primary")
    monkeypatch.setattr(gcal, "event_info", lambda db, eid, tz="America/Chicago": {"date": "2026-12-17", "start": "10:00", "end": "16:00"})
    monkeypatch.setattr(gcal._client, "patch", patch)
    gcal.upsert_internal_event(None, "ev1", summary="s", description="d", location="l", job_date="2026-12-18", keep_time=True)
    assert sent["start"]["dateTime"] == "2026-12-18T10:00:00" and sent["end"]["dateTime"] == "2026-12-18T16:00:00"
