"""Sequence B owner blueprint (handoff 2026-12-05): approved copy, variant
choice, rendering, approved hours, call/email rules, promotions and the
anchor. Hypothetical customers only (Michael, John, James); nothing sends."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zoneinfo import ZoneInfo  # noqa: E402

from services import contact_hours as hours  # noqa: E402
from services import followup_copy as fc  # noqa: E402
from services import owner_letter  # noqa: E402
from services import promotions  # noqa: E402
from services import sequence_b_blueprint as bp  # noqa: E402
from services import touch_rules as tr  # noqa: E402

CT = ZoneInfo("America/Chicago")
OFFER = {"clauses": promotions.CHRISTMAS_2026["clauses"]}


def ct(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=CT)


def local(dt):
    return dt.astimezone(CT).strftime("%a %H:%M")


def facts(**kw):
    base = dict(name="Michael", city="Cypress", agent="Amy", walkthrough=True, color_explained="yes",
                assets_ready={"owner_portrait": True, "testimonial_graphic": True, "backyard_photo": True})
    base.update(kw)
    return bp.LeadFacts(**base)


def text(n, f, offer=OFFER):
    return [t.rendered.text for t in bp.preview(n, f, offer)]


# ── the blueprint itself ─────────────────────────────────────────────────

def test_blueprint_is_valid_and_27_slots():
    assert bp.validate() == []
    assert [s.number for s in bp.SLOTS] == list(range(1, 28))
    assert [s.number for s in bp.SLOTS if s.executable] == list(range(1, 10))
    assert bp.slot(10).status == "pending"
    assert all(bp.slot(n).status == "placeholder" and not bp.slot(n).variants for n in range(11, 28))


def test_pending_and_placeholders_never_send():
    for n in (10, 11, 27):
        assert all(t.blocked for t in bp.preview(n, facts(), OFFER)) or not bp.slot(n).variants


def test_offer_wording_rebuilds_the_approved_christmas_scripts_exactly():
    f = facts(name="Michael")
    call, vm, backup = text(7, f)
    assert call == ("Hey Michael! It's Amy with Sterling Fence Staining. I wanted to get a better idea of the timeframe "
                    "you had in mind for your fence project.\n\nWere you hoping to get it taken care of this month, or "
                    "were you thinking a little further down the road?\n\nThe reason I ask is that we're currently "
                    "including the second coat of stain at no additional cost for customers who book by December 25. "
                    "I just wanted to make sure you had the opportunity to take advantage of that!")
    assert vm == ("Hey Michael, it's Amy with Sterling Fence Staining! Just wanted to get a better idea of your plans "
                  "for your fence and remind you that our Christmas special includes a free second coat of stain when "
                  "you book by December 25. Hope you're having a great day!")
    assert backup == ("Hey Michael! Were you hoping to get your fence stained sometime this month or a little further "
                      "down the road? Just wanted to make sure you knew that we're including the second coat of stain "
                      "for free when you book by December 25!")
    assert text(9, f) == ["Hey Michael! We'd love to have you take advantage of our Christmas fence restoration special "
                          "this year. We're including a second coat of stain at no additional cost for homeowners who "
                          "book by December 25. Would you be interested?"]


def test_no_offer_uses_the_no_offer_wording_never_a_stale_offer():
    call, vm, backup = text(7, facts(), None)
    assert "December" not in call + vm + backup and "second coat" not in call + vm + backup
    assert backup.startswith("Hey Michael! Quick question - were you hoping")   # dash made plain for texts
    p9 = bp.preview(9, facts(), None)[0]
    assert p9.variant.key == "no_offer" and p9.blocked == "wording not approved yet"


# ── choosing the wording ─────────────────────────────────────────────────

def test_walkthrough_branches_for_1_and_2():
    assert bp.choose(1, facts(walkthrough=True), None)[0].key == "walkthrough"
    assert bp.choose(1, facts(walkthrough=False), None)[0].key == "no_walkthrough"
    assert [v.key for v in bp.choose(2, facts(walkthrough=False), None)] == [
        "no_walkthrough_call", "no_walkthrough_vm", "no_walkthrough_backup"]


def test_3_great_idea_branches():
    assert bp.choose(3, facts(color_explained="unknown"), None)[0].key == "color_education"
    assert bp.choose(3, facts(color_explained="no"), None)[0].key == "color_education"
    assert bp.choose(3, facts(color_explained="yes"), None)[0].key == "finish_fallback"   # no approved photos
    f = facts(color_explained="yes", project_match={"city": "Spring", "recent": True},
              assets_ready={"project_photos": True})
    assert bp.choose(3, f, None)[0].key == "matched_project"
    assert "recently completed in Spring" in text(3, f)[0]
    f2 = facts(color_explained="yes", project_match={"city": "", "recent": False},
               assets_ready={"project_photos": True})
    t = text(3, f2)[0]
    assert "we completed. Thought" in t and "[" not in t                      # truthful variant: no city, no "recently"


def test_4_email_or_text_and_5_fallback():
    assert bp.choose(4, facts(email_usable=True), None)[0].key == "email"
    assert bp.choose(4, facts(email_usable=False), None)[0].key == "text_backup"
    assert bp.choose(4, facts(email_failed=True), None)[0].key == "text_backup"
    no_portrait = bp.preview(4, facts(email_usable=False, assets_ready={}), None)[0]
    assert no_portrait.send_kind == "sms" and not no_portrait.blocked        # plain text when no portrait
    assert bp.choose(5, facts(assets_ready={}), None)[0].key == "review_text"
    review = text(5, facts(assets_ready={}))[0]
    assert "absolutely outstanding" in review


def test_6_waits_without_a_verified_video_link():
    assert bp.preview(6, facts(video_url=""), None)[0].blocked == "missing_video_url"
    ok = bp.preview(6, facts(video_url="https://sterlingfencetx.com/process"), None)[0]
    assert not ok.blocked and ok.rendered.text.endswith("https://sterlingfencetx.com/process")


def test_8_city_is_the_customers_and_dropped_when_unknown():
    assert "backyard in Cypress." in text(8, facts(city="Cypress"))[0]
    t = text(8, facts(city=""))[0]
    assert "for your backyard. It's amazing" in t and "[city]" not in t


# ── rendering ────────────────────────────────────────────────────────────

def test_first_name_title_case_and_fallback():
    assert fc.first_name("MICHAEL J SMITH") == "Michael"
    assert fc.first_name("mary-ann") == "Mary-Ann"
    assert fc.first_name("") == "" and fc.first_name("J.") == ""
    assert text(1, facts(name=""))[0].startswith("Hey there! It was great")


def test_missing_agent_blocks_call_scripts_never_invents():
    p = bp.preview(2, facts(agent=""), None)
    assert all(t.blocked == "missing_agent" for t in p[:2])
    assert not p[2].blocked                                                    # the backup text names nobody


def test_no_bracket_ever_reaches_a_customer():
    for n in range(1, 10):
        for f in (facts(), facts(name="", city="", walkthrough=False, color_explained="no", email_usable=False)):
            for t in bp.preview(n, f, OFFER) + bp.preview(n, f, None):
                if not t.blocked:
                    assert "[" not in t.rendered.text and "]" not in t.rendered.text, (n, t.variant.key)


def test_unknown_offer_clause_blocks():
    r = fc.render("Hi [offer:s7_vm]", {}, {})
    assert r.blocked == "missing_offer_clause"


def test_texts_are_one_bill_plain_ascii():
    for n in (1, 3, 9):
        for t in bp.preview(n, facts(color_explained="no"), OFFER):
            if t.send_kind == "sms":
                assert t.rendered.encoding == "GSM-7"
    assert fc.sms_segments("a" * 160) == (1, "GSM-7")
    assert fc.sms_segments("a" * 161) == (2, "GSM-7")
    assert fc.sms_segments("—" * 10)[1] == "UCS-2"


# ── approved hours and timing ────────────────────────────────────────────

def test_hours_windows():
    assert hours.is_open(ct(2026, 12, 7, 9, 0)) and not hours.is_open(ct(2026, 12, 7, 8, 59))   # Mon
    assert not hours.is_open(ct(2026, 12, 7, 19, 0))
    assert hours.is_open(ct(2026, 12, 5, 10, 0)) and not hours.is_open(ct(2026, 12, 5, 17, 0))  # Sat
    assert not hours.is_open(ct(2026, 12, 6, 11, 0))                                             # Sun routine
    assert hours.is_open(ct(2026, 12, 6, 11, 0), routine=False)                                  # Sun requested
    assert local(hours.next_open(ct(2026, 12, 6, 10, 0))) == "Sun 12:05"
    assert local(hours.next_open(ct(2026, 12, 7, 19, 30))) == "Tue 09:00"


def test_hours_follow_daylight_saving():
    # Clocks change Sun Mar 14, 2027: Monday 9:00 AM is 15:00 UTC before, 14:00 UTC after.
    assert hours.next_open(ct(2027, 3, 8, 7, 0)).hour == 15
    assert hours.next_open(ct(2027, 3, 15, 7, 0)).hour == 14


def test_deferred_calls_need_the_whole_grace():
    # #2 at 6:45 PM Monday: 30 min grace doesn't fit -> Tuesday 10:00
    assert local(hours.call_slot(ct(2026, 12, 7, 18, 45), timedelta(minutes=30))) == "Tue 10:00"
    assert local(hours.call_slot(ct(2026, 12, 7, 18, 0), timedelta(minutes=30))) == "Mon 18:00"
    # Friday night -> Saturday 11:00; Saturday night -> Sunday 1:05 PM
    assert local(hours.call_slot(ct(2026, 12, 4, 20, 0), timedelta(minutes=30))) == "Sat 11:00"
    assert local(hours.call_slot(ct(2026, 12, 5, 17, 30), timedelta(minutes=30))) == "Sun 13:05"
    # #7 with 2 h grace at 5:30 PM weekday -> next day 10:00
    assert local(hours.call_slot(ct(2026, 12, 8, 17, 30), timedelta(hours=2))) == "Wed 10:00"
    # early morning -> same morning's deferred start
    assert local(hours.call_slot(ct(2026, 12, 8, 6, 0), timedelta(minutes=30))) == "Tue 10:00"


def test_schedule_from_the_anchor():
    anchor = ct(2026, 12, 3, 16, 40)                     # Thu 4:40 PM
    walk_end = anchor + timedelta(minutes=15)
    d = {n: bp.due_at(n, anchor, walkthrough_end=walk_end) for n in range(1, 10)}
    assert local(d[1]) == "Thu 17:00"                     # walkthrough end + 5 min
    assert local(d[2]) == "Thu 17:55"                     # + 60 min, grace fits before 7 PM
    assert local(d[3]) == "Fri 16:40"
    assert local(d[4]) == "Sat 16:40"
    assert local(d[5]) == "Sun 12:05"                     # 7:40 PM Sat is closed -> next routine opening
    assert local(d[7]) == "Mon 16:40"                     # 2 h grace ends 6:40 PM, fits before 7 PM
    late = ct(2026, 12, 3, 17, 30)                        # sent 5:30 PM -> Mon 5:30 PM + 2 h > 7 PM
    assert local(bp.due_at(7, late)) == "Tue 10:00"
    assert local(d[9]) == "Sun 16:40"                     # Day 10 is Sunday; 4:40 PM is inside 12:05-5 PM


def test_5_follows_the_actual_4_and_requote_does_not_matter():
    anchor = ct(2026, 12, 1, 10, 0)
    actual4 = ct(2026, 12, 3, 13, 0)
    assert local(bp.due_at(5, anchor, actual={4: actual4})) == "Thu 16:00"


# ── manual calls and the #4 email ────────────────────────────────────────

DUE = ct(2026, 12, 8, 10, 0)


def call(now_min, attempts=(), **kw):
    args = dict(due=DUE, now=DUE + timedelta(minutes=now_min), reminder=timedelta(minutes=15),
                grace=timedelta(minutes=30), attempts=list(attempts), call_allowed=True, sms_allowed=True)
    args.update(kw)
    return tr.call_decision(**args)


def test_call_never_attempted_reminder_then_backup():
    assert call(5).action == "wait"
    assert call(15).action == "remind"
    assert call(20, reminded=True).action == "wait"
    d = call(30)
    assert d.action == "send_backup" and d.va_missed
    assert call(31, backup_sent=True).action == "done"


def test_call_outcomes():
    assert call(10, [{"outcome": "answered"}]).action == "done"
    assert call(40, [{"outcome": "voicemail"}]).action == "done"            # VM left: no automatic text
    assert call(3, [{"outcome": "no_answer_no_voicemail"}]).action == "send_backup"
    assert call(40, [{"outcome": "in_progress"}]).action == "wait"           # race: wait for the outcome
    assert call(40, [{"outcome": "unknown"}]).action == "reconcile"          # unknown is never a VM
    assert call(0, call_allowed=False).action == "send_backup"               # text-only customer, no penalty
    assert call(0, call_allowed=False, sms_allowed=False).action == "suppress"


def test_7_grace_is_two_hours():
    s7 = bp.slot(7)
    assert s7.reminder == timedelta(hours=1) and s7.grace == timedelta(hours=2)
    base = dict(due=DUE, reminder=s7.reminder, grace=s7.grace, attempts=[], call_allowed=True, sms_allowed=True)
    assert tr.call_decision(now=DUE + timedelta(minutes=60), **base).action == "remind"
    assert tr.call_decision(now=DUE + timedelta(minutes=119), reminded=True, **base).action == "wait"
    assert tr.call_decision(now=DUE + timedelta(minutes=120), **base).action == "send_backup"


def test_va_timeliness():
    g = timedelta(minutes=30)
    assert tr.attempt_timeliness(DUE, g, DUE) == "on_time"
    assert tr.attempt_timeliness(DUE, g, DUE + timedelta(minutes=3)) == "late"
    assert tr.attempt_timeliness(DUE, g, None) == "missed"


def test_email_rules():
    e = tr.email_decision
    assert e(email_usable=True, sms_allowed=True, state=None).action == "send_email"
    assert e(email_usable=False, sms_allowed=True, state=None).action == "send_text"
    assert e(email_usable=False, sms_allowed=False, state=None).action == "suppress"
    for st in ("accepted", "pending", "delivered", "opened"):
        assert e(email_usable=True, sms_allowed=True, state=st).action == "done"
    assert e(email_usable=True, sms_allowed=True, state="timeout").action == "reconcile"
    assert e(email_usable=True, sms_allowed=True, state="bounced").action == "send_text"
    assert e(email_usable=True, sms_allowed=True, state="bounced", text_sent=True).action == "done"
    assert e(email_usable=True, sms_allowed=False, state="failed").action == "done"
    assert e(email_usable=True, sms_allowed=True, state="complained").action == "suppress"


def test_owner_letter_html_and_text():
    body = text(4, facts(name="MICHAEL"))[0]
    assert body.startswith("Hey Michael,") and "[owner_portrait]" not in body
    blocked = owner_letter.build(body, "A personal note from Sterling", portrait_url="", postal_address="x")
    assert blocked.blocked
    ltr = owner_letter.build(body, "A personal note from Sterling",
                             portrait_url="https://sterlingfencetx.com/team/owner.jpg",
                             postal_address="123 Example St, Houston, TX")
    assert not ltr.blocked
    assert ltr.html.index("<img") < ltr.html.index(">Alan<br>Owner | Sterling Fence Staining")
    assert 'alt="Alan, owner of Sterling Fence Staining"' in ltr.html
    assert "href=" not in ltr.html                                          # no link, no button
    assert "123 Example St" in ltr.text and "UNSUBSCRIBE" in ltr.text


def test_email_send_keeps_ids_and_never_retries_a_timeout(monkeypatch):
    import httpx
    import services.ghl as ghl
    calls = {"n": 0}

    class R:
        status_code = 201
        text = ""

        def json(self):
            return {"messageId": "m1", "emailMessageId": "e1"}

    def ok(*a, **k):
        calls["n"] += 1
        return R()

    monkeypatch.setattr(ghl._client, "post", ok)
    out = ghl.send_email_tracked("c1", "s", "<p>x</p>", idempotency_key="k")
    assert out["outcome"] == "accepted" and out["message_id"] == "m1" and out["email_message_id"] == "e1"

    def slow(*a, **k):
        calls["n"] += 1
        raise httpx.ReadTimeout("slow")

    calls["n"] = 0
    monkeypatch.setattr(ghl._client, "post", slow)
    out = ghl.send_email_tracked("c1", "s", "<p>x</p>", idempotency_key="k")
    assert out["outcome"] == "unknown" and calls["n"] == 1


# ── promotions ───────────────────────────────────────────────────────────

def test_promotion_speaks_only_when_approved_and_in_dates(db):
    from database import SalesPromotion  # noqa: F401
    row = promotions.create_version(db, dict(promotions.CHRISTMAS_2026), actor="alan")
    db.commit()
    mid = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
    assert promotions.active(db, mid) is None                              # draft never speaks
    try:
        promotions.approve(db, row, actor="va", owner=False)
        raise AssertionError("a VA approved a promotion")
    except PermissionError:
        pass
    promotions.approve(db, row, actor="alan", owner=True)
    db.commit()
    snap = promotions.active(db, mid)
    assert snap and snap["clauses"]["s9_sms"].startswith("We'd love")
    # Dec 25 11 PM Houston still counts; Dec 26 12:30 AM Houston doesn't
    assert promotions.active(db, ct(2026, 12, 25, 23, 0)) is not None
    assert promotions.active(db, ct(2026, 12, 26, 0, 30)) is None
    # a new version is a new row; until it is approved the old one keeps speaking
    v2 = promotions.create_version(db, {**promotions.CHRISTMAS_2026, "name": "edited"}, actor="alan")
    db.commit()
    assert v2.version == 2 and promotions.active(db, mid)["version"] == 1


# ── the anchor (first successful send) ───────────────────────────────────

def test_requote_anchor_keeps_the_first_send(db):
    import uuid
    from database import Lead, Estimate
    from services.sales_stage import mark_estimate_sent
    lead = Lead(id=str(uuid.uuid4()), contact_name="Hypothetical", sales_owner="ghl")
    db.add(lead)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, sent_at="2026-08-01T15:00:00+00:00"))
    db.commit()
    mark_estimate_sent(db, lead, actor="sms_worker")
    assert lead.seq_b_anchor_at == "2026-08-01T15:00:00+00:00"
    mark_estimate_sent(db, lead, actor="sms_worker")
    assert lead.seq_b_anchor_at == "2026-08-01T15:00:00+00:00"


def test_scheduled_send_stamps_ghl_owned_leads(db, monkeypatch):
    import uuid
    from database import Lead
    from services import sms_worker
    lead = Lead(id=str(uuid.uuid4()), contact_name="Hypothetical", sales_owner="ghl")
    db.add(lead)
    db.commit()
    sms_worker._mark_estimate_sent(db, lead, "")
    assert lead.seq_b_anchor_at
    assert (lead.sales_stage or "") != "estimate_sent"                     # GHL-owned: stage untouched


def test_blueprint_endpoint_renders_without_sending(monkeypatch):
    from api import followups
    sent = []
    import services.ghl as ghl
    monkeypatch.setattr(ghl, "send_sms", lambda *a, **k: sent.append(a) or True)
    out = followups.sequence_b_blueprint(user={"sub": "alan", "role": "admin"})
    assert out["problems"] == [] and len(out["slots"]) == 27 and not sent
    s7 = next(s for s in out["slots"] if s["number"] == 7)
    assert "December 25" in s7["previews"]["michael"]["offer"][0]["text"]
    assert "December" not in json.dumps(s7["previews"]["michael"]["no_offer"])


def test_testimonial_graphic_is_the_picked_file_and_not_ready_until_verified():
    import hashlib
    from pathlib import Path as _P
    a = bp.ASSETS["testimonial_graphic"]
    f = _P(__file__).resolve().parents[2] / ("frontend/public" + a["path"])
    data = f.read_bytes()
    assert len(data) == a["bytes"] and len(data) < 600_000          # safe MMS size
    assert hashlib.sha256(data).hexdigest() == a["sha256"]           # exact approved version
    assert a["review_verified"] is False and a["permission"].startswith("OK to feature him")


def test_owner_portrait_is_the_approved_file_on_the_public_site(monkeypatch):
    from pathlib import Path as _P
    from types import SimpleNamespace
    import config
    f = _P(__file__).resolve().parents[2] / "frontend/public/team/sterling_owner_email_portrait.jpg"
    assert f.exists() and f.stat().st_size < 300_000
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(frontend_url="https://estimate.sterlingfencetx.com"))
    assert owner_letter.portrait_url() == "https://estimate.sterlingfencetx.com/team/sterling_owner_email_portrait.jpg"
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(frontend_url="http://localhost:5173"))
    assert owner_letter.portrait_url() == ""          # never an insecure image link
