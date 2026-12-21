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
                assets_ready={"owner_portrait": True, "testimonial_graphic": True, "fence_inspector_photo": True})
    base.update(kw)
    return bp.LeadFacts(**base)


def text(n, f, offer=OFFER):
    return [t.rendered.text for t in bp.preview(n, f, offer)]


# ── the blueprint itself ─────────────────────────────────────────────────

def test_blueprint_is_valid_and_27_slots():
    assert bp.validate() == []
    assert [s.number for s in bp.SLOTS] == list(range(1, 28))
    # #16, #23, #26, #27 pending (2026-12-05); no calendar-only labels left
    assert [s.number for s in bp.SLOTS if s.executable] == [n for n in range(1, 28) if n not in (16, 23, 26, 27)]
    assert bp.slot(10).status == "approved"
    assert not [s for s in bp.SLOTS if s.status == "placeholder"]


def test_pending_and_placeholders_never_send():
    for n in (20, 27):                                              # #10, #11 approved 2026-12-05
        assert all(t.blocked for t in bp.preview(n, facts(), OFFER)) or not bp.slot(n).variants
    # #12 (2026-12-10): call, voicemail and text all approved by Alan.
    assert [bool(t.blocked) for t in bp.preview(12, facts(days_since_estimate=30), OFFER)] == [False, False, False]


SEVEN = ("Hey Michael, it's Alan with Sterling! \U0001F44B\n\n"
         "Did you know you can get your second coat FREE and pay in 4 interest-free payments with Klarna?\n\n"
         "Just choose your package and select Klarna at checkout.\n\n"
         "Book by December 25 to claim your FREE second coat \U0001F447\n\n"
         "https://estimate.sterlingfencetx.com/p/Tok12345abcd")


def seven_facts(**kw):
    base = dict(promotion_deadline="December 25", estimate_url="https://estimate.sterlingfencetx.com/p/Tok12345abcd",
                assets_ready={"klarna_07_image": True})
    base.update(kw)
    return facts(**base)


def test_seven_is_alans_klarna_picture_text_word_for_word():
    """Alan 2026-12-14: #7 is one automated picture text, his exact words."""
    t = bp.preview(7, seven_facts(), None)
    assert len(t) == 1 and not t[0].blocked and t[0].send_kind == "mms"
    assert t[0].rendered.text == SEVEN
    assert t[0].variant.asset == "klarna_07_image"
    assert "second coat" not in text(9, facts())[0] and "Christmas" not in text(9, facts())[0]  # #9 never speaks an offer


def test_seven_without_a_first_name_says_hey_there():
    t = bp.preview(7, seven_facts(name=""), None)[0]
    assert not t.blocked and t.rendered.text.startswith("Hey there, it's Alan with Sterling! \U0001F44B")
    junk = bp.preview(7, seven_facts(name="?? 123"), None)[0]
    assert junk.rendered.text.startswith("Hey there, it's Alan")
    for bad in ("undefined", "null", "None", "[", "{{"):
        assert bad not in t.rendered.text


def test_seven_skips_without_a_live_promotion_or_a_sendable_estimate():
    no_promo = bp.preview(7, seven_facts(promotion_deadline="", promotion_blocked="the estimate countdown has "
                                                                                    "no free second coat today"), None)[0]
    assert no_promo.blocked.startswith("no free second coat promotion to quote")
    for why in ("no estimate sent", "the estimate is the old PDF page (no packages to pick, no Klarna checkout)", "already booked (held day or job on the calendar)"):
        t = bp.preview(7, seven_facts(estimate_url="", estimate_blocked=why), None)[0]
        assert t.blocked == f"estimate link not sendable: {why}"
    http = bp.preview(7, seven_facts(estimate_url="http://localhost:5173/p/x"), None)[0]
    assert http.blocked == "unverified_estimate_url"                         # never a non-https link
    no_pic = bp.preview(7, seven_facts(assets_ready={}), None)[0]
    assert no_pic.blocked == "asset not ready: klarna_07_image"               # no text-only version


def test_no_offer_uses_the_no_offer_wording_never_a_stale_offer():
    p9 = bp.preview(9, facts(), None)[0]
    assert not p9.blocked                                    # #9 goes out with no offer running (Alan 2026-12-10)
    assert "December" not in p9.rendered.text


# ── choosing the wording ─────────────────────────────────────────────────

def test_walkthrough_branches_for_1_and_2():
    assert bp.choose(1, facts(walkthrough=True), None)[0].key == "walkthrough"
    assert bp.choose(1, facts(walkthrough=False), None)[0].key == "no_walkthrough"
    assert [v.key for v in bp.choose(2, facts(walkthrough=False), None)] == [
        "no_walkthrough_call", "no_walkthrough_vm", "no_walkthrough_backup"]



def test_1_no_walkthrough_thank_you_is_alans_wording():
    # Alan 2026-12-11: the thank-you when we didn't get to talk.
    v = bp.choose(1, facts(walkthrough=False), None)[0]
    assert v.body == ("Hey [first_name]! Just wanted to thank you for taking the time to reach out to us and for "
                      "considering Sterling for your fence staining project. We really appreciate it!")
    assert bp.choose(1, facts(walkthrough=True), None)[0].body.startswith(
        "Hey [first_name]! It was great speaking with you. Just wanted")

def test_2_never_asks_for_their_email():
    # Alan 2026-12-12: the "could I get your email" versions are gone.
    for walkthrough in (True, False):
        p = "walkthrough" if walkthrough else "no_walkthrough"
        for usable in (True, False):
            said = bp.preview(2, facts(walkthrough=walkthrough, email_usable=usable), None)
            assert [t.variant.key for t in said] == [f"{p}_call", f"{p}_vm", f"{p}_backup"]
            assert all("email" not in t.rendered.text and not t.blocked for t in said)
    assert not [v for v in bp.SLOTS[1].variants if v.key.endswith("_email")]


def _m(**kw):
    base = {"version": "B", "city": "League City", "relative_day": "last Tuesday",
            "photos": ["https://cdn.example.com/after.jpg"], "job_age": None, "older_part": False}
    base.update(kw)
    return base


def test_3_great_idea_versions():
    # Owner 2026-12-13 final: version A says the job's age, version B no age, no color samples text.
    pics = {"project_photos": True}
    a = facts(project_match=_m(version="A", job_age=8), assets_ready=pics)
    assert bp.choose(3, a, None)[0].key == "age_match"
    assert text(3, a)[0] == ("Hey Michael! I have a great idea for your fence. Here's an 8-year-old fence we finished "
                             "last Tuesday in League City. Thought something like this might look great in your "
                             "backyard!")
    assert "Here's a 5-year-old fence" in text(3, facts(project_match=_m(version="A", job_age=5), assets_ready=pics))[0]
    assert "Here's an 11-year-old fence" in text(3, facts(project_match=_m(version="A", job_age=11),
                                                          assets_ready=pics))[0]
    rough = facts(project_match=_m(version="A", job_age=7, job_age_rough=True), assets_ready=pics)
    assert "Here's a roughly 7-year-old fence we finished" in text(3, rough)[0]
    new = facts(project_match=_m(version="A", job_age=0), assets_ready=pics)
    assert bp.choose(3, new, None)[0].key == "age_match_new"
    assert text(3, new)[0] == ("Hey Michael! I have a great idea for your fence. Here's a fence we finished last "
                               "Tuesday in League City, when it was only a few months old. Thought something like "
                               "this might look great in your backyard!")
    b = facts(project_match=_m(relative_day="on November 19", city="Katy"), assets_ready=pics)
    assert bp.choose(3, b, None)[0].key == "project"
    t = text(3, b)[0]
    assert t == ("Hey Michael! I have a great idea for your fence. We finished this one on November 19 in Katy. "
                 "Thought something like this might look great in your backyard!")
    # B never says an age, even when the job's age is known (owner: option B).
    known = facts(project_match=_m(job_age=8), assets_ready=pics)
    assert bp.choose(3, known, None)[0].key == "project" and "year" not in text(3, known)[0]
    for x in (a, b, new, rough, known):
        assert "color samples" not in text(3, x)[0] and len(text(3, x)[0]) <= 320
    # No checked job: the short text-only ask, no picture claimed.
    for f in (facts(), facts(project_match=_m(city="")), facts(project_match=_m(relative_day="")),
              facts(project_match=_m(photos=[]))):
        assert bp.choose(3, f, None)[0].key == "text_only"
    assert text(3, facts())[0] == ("Hey Michael! I have a great idea for your fence. Want me to send you a few "
                                   "pictures of fences we've finished recently, so you can see how yours could look?")
    # No approved photo hosted at all: the picture version waits instead of going without its picture.
    assert bp.preview(3, facts(project_match=_m(), assets_ready={"project_photos": False}), None)[0].blocked


def test_3_unfilled_placeholders_block_never_send():
    from services.followup_copy import render
    body = bp.variant(3, "project").body
    assert render(body, {"first_name": "Ann", "verified_project_city": "Katy"}).blocked == "missing_relative_finish_day"
    assert render(body, {"first_name": "Ann", "relative_finish_day": "yesterday"}).blocked == "missing_verified_project_city"
    # The age is required only where the words say it: B never waits on it.
    assert not render(body, {"first_name": "Ann", "verified_project_city": "Katy",
                             "relative_finish_day": "yesterday"}).blocked
    assert render(bp.variant(3, "age_match").body, {"first_name": "Ann", "verified_project_city": "Katy",
                                                    "relative_finish_day": "yesterday"}).blocked \
        == "missing_project_age_fence"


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


def test_8_is_the_fence_inspector_with_no_text_only_version():
    assert text(8, facts())[0] == ("Hey Michael! Apparently there's a new fence inspector in town. "
                                   "He takes his job pretty seriously \U0001F602")
    assert [v.key for v in bp.slot(8).variants] == ["inspector"]          # no photo = #8 skipped
    no_photo = facts(); no_photo.assets_ready = {**no_photo.assets_ready, "fence_inspector_photo": False}
    assert bp.preview(8, no_photo, None)[0].blocked == "asset not ready: fence_inspector_photo"
    for word in ("estimate", "price", "$", "book", "http"):
        assert word not in bp.variant(8, "inspector").body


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
    # Owner 2026-12-09: Mon-Fri 8:00 AM - 7:30 PM, Sat 10 - 6, Sun 11 - 5.
    assert hours.is_open(ct(2026, 12, 7, 8, 0)) and not hours.is_open(ct(2026, 12, 7, 7, 59))   # Mon
    assert hours.is_open(ct(2026, 12, 7, 19, 29)) and not hours.is_open(ct(2026, 12, 7, 19, 30))
    assert hours.is_open(ct(2026, 12, 5, 10, 0)) and not hours.is_open(ct(2026, 12, 5, 9, 59))  # Sat
    assert hours.is_open(ct(2026, 12, 5, 17, 59)) and not hours.is_open(ct(2026, 12, 5, 18, 0))
    assert hours.is_open(ct(2026, 12, 6, 11, 0)) and not hours.is_open(ct(2026, 12, 6, 10, 59))  # Sun
    assert not hours.is_open(ct(2026, 12, 6, 17, 0))
    assert local(hours.next_open(ct(2026, 12, 6, 10, 0))) == "Sun 11:00"
    assert local(hours.next_open(ct(2026, 12, 7, 19, 30))) == "Tue 08:00"


def test_hours_follow_daylight_saving():
    # Clocks change Sun Mar 14, 2027: Monday 8:00 AM is 14:00 UTC before, 13:00 UTC after.
    assert hours.next_open(ct(2027, 3, 8, 7, 0)).hour == 14
    assert hours.next_open(ct(2027, 3, 15, 7, 0)).hour == 13


def test_timed_call_runs_on_a_paused_clock():
    """Owner 2026-12-09: estimate -> 1 open hour -> call window -> 2 open
    hours -> backup text. The clock stops at closing, resumes at opening."""
    H1, H2 = timedelta(hours=1), timedelta(hours=2)
    W = lambda *a: tuple(local(x) for x in hours.call_window(ct(*a), H1, H2))  # noqa: E731
    assert W(2026, 12, 7, 14, 0) == ("Mon 15:00", "Mon 17:00")       # a normal afternoon
    assert W(2026, 12, 7, 18, 30) == ("Tue 08:00", "Tue 10:00")      # the hour is up at closing -> next morning
    assert W(2026, 12, 7, 18, 0) == ("Mon 19:00", "Tue 09:30")       # 30 min tonight, 1.5 h tomorrow
    assert W(2026, 12, 7, 16, 30) == ("Mon 17:30", "Mon 19:30")      # the text may go at closing itself
    assert W(2026, 12, 7, 21, 0) == ("Tue 09:00", "Tue 11:00")       # sent after hours: clock starts at 8
    assert W(2026, 12, 8, 6, 0) == ("Tue 09:00", "Tue 11:00")        # sent before opening
    assert W(2026, 12, 11, 19, 0) == ("Sat 10:30", "Sat 12:30")      # Fri night -> Saturday (opens 10)
    assert W(2026, 12, 12, 17, 30) == ("Sun 11:30", "Sun 13:30")     # Sat evening -> Sunday (opens 11)
    assert W(2026, 12, 13, 16, 30) == ("Mon 08:30", "Mon 10:30")     # Sun evening -> Monday
    assert local(bp.due_at(2, ct(2026, 12, 7, 18, 30))) == "Tue 08:00"
    assert local(bp.backup_text_at(2, bp.due_at(2, ct(2026, 12, 7, 18, 30)))) == "Tue 10:00"
    assert bp.backup_text_at(7, ct(2026, 12, 7, 9, 0)) is None       # whole-day calls have their own rule
    # the countdown counts open time only: 7:00 PM Mon -> 9:30 AM Tue is 2 hours, not 14.5
    assert hours.open_left(ct(2026, 12, 7, 19, 0), ct(2026, 12, 8, 9, 30)) == timedelta(hours=2)
    assert hours.open_left(ct(2026, 12, 8, 10, 0), ct(2026, 12, 8, 9, 30)) == timedelta(0)


def test_schedule_from_the_anchor():
    anchor = ct(2026, 12, 3, 16, 40)                     # Thu 4:40 PM
    walk_end = anchor + timedelta(minutes=15)
    d = {n: bp.due_at(n, anchor, walkthrough_end=walk_end) for n in range(1, 10)}
    assert local(d[1]) == "Thu 17:00"                     # walkthrough end + 5 min
    assert local(d[2]) == "Thu 17:55"                     # + 60 open minutes
    assert local(d[3]) == "Fri 16:40"
    assert local(d[4]) == "Sat 16:40"
    assert local(d[5]) == "Sun 11:00"                     # 7:40 PM Sat is closed -> Sunday opening
    assert local(d[7]) == "Mon 16:40"                     # #7: 96 h after the estimate (Alan 2026-12-14)
    late = ct(2026, 12, 3, 19, 0)                         # 7 PM Thu estimate -> #7 Mon 7 PM, inside hours
    assert local(bp.due_at(7, late)) == "Mon 19:00"
    assert local(bp.due_at(7, ct(2026, 12, 3, 19, 45))) == "Tue 08:00"   # after closing -> next opening
    assert local(d[9]) == "Sun 11:00"                     # Day 10 is Sunday: 10 AM target -> 11 AM opening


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


def test_12_is_a_full_day_call_and_7_is_no_call_at_all():
    s = bp.slot(12)
    assert s.call_day and s.reminder is None and s.grace is None
    s7 = bp.slot(7)                                                    # Alan 2026-12-14: no call, no reminder,
    assert s7.kind == "mms" and not s7.call_day and s7.reminder is None and s7.grace is None   # no backup text
    assert {v.channel for v in s7.variants} == {"mms"}
    assert bp.backup_text_at(7, ct(2026, 12, 7, 9, 0)) is None and bp.call_reminder_at(7, ct(2026, 12, 7, 9, 0)) is None
    s2 = bp.slot(2)                                                    # #2: 1 h wait, 2 h to call
    assert not s2.call_day and s2.offset == timedelta(hours=1) and s2.grace == timedelta(hours=2)
    # Mon 3:30 PM estimate -> #7 Fri 3:30 PM, #12 Wed Jan 6 8:00
    a = ct(2026, 12, 7, 15, 30)
    assert local(bp.due_at(7, a)) == "Fri 15:30" and local(bp.due_at(12, a)) == "Wed 08:00"
    assert local(bp.due_at(12, ct(2026, 12, 10, 18, 30))) == "Sat 10:00"            # Day 30 = Sat Jan 9
    assert local(bp.due_at(12, ct(2027, 2, 12, 10, 0))) == "Sun 11:00"              # Sun Mar 14, DST day


def _times(y, mo, d):
    return hours.day_call_times(datetime(y, mo, d, 12, tzinfo=ZoneInfo("America/Chicago")))


def test_day_call_times_by_day():
    fmt = lambda t: {k: local(v) for k, v in t.items()}  # noqa: E731
    assert fmt(_times(2026, 12, 11)) == {"open": "Fri 08:00", "reminder": "Fri 16:00", "cutoff": "Fri 19:15", "report": "Fri 19:30"}
    assert fmt(_times(2026, 12, 12)) == {"open": "Sat 10:00", "reminder": "Sat 15:00", "cutoff": "Sat 17:45", "report": "Sat 18:00"}
    assert fmt(_times(2026, 12, 13)) == {"open": "Sun 11:00", "reminder": "Sun 15:00", "cutoff": "Sun 16:45", "report": "Sun 17:00"}
    assert _times(2027, 3, 14)["open"].hour == 16                    # 11:00 CDT after the clock change


def test_full_day_call_outcomes():
    t = _times(2026, 12, 11)
    at = lambda h, m=0: ct(2026, 12, 11, h, m)  # noqa: E731
    base = dict(times=t, call_allowed=True, sms_allowed=True)
    D = tr.day_call_decision
    assert D(now=at(7, 59), attempts=[], **base).reason == "before_open"
    assert D(now=at(13), attempts=[], **base).action == "wait"                     # no 2-hour timer
    assert D(now=at(16), attempts=[], **base).action == "remind"
    assert D(now=at(16, 30), attempts=[], reminded=True, **base).action == "wait"
    miss = D(now=at(19, 15), attempts=[], **base)
    assert miss.action == "send_backup" and miss.va_missed
    assert D(now=at(10), attempts=[{"outcome": "answered"}], **base).action == "done"
    assert D(now=at(10), attempts=[{"outcome": "voicemail"}], **base).action == "done"
    nv = D(now=at(10), attempts=[{"outcome": "no_answer_no_voicemail"}], **base)
    assert nv.action == "send_backup" and nv.reason == "no_voicemail" and not nv.va_missed   # right away
    assert D(now=at(19, 20), attempts=[{"outcome": "in_progress"}], **base).action == "wait"  # past cutoff
    assert D(now=at(19, 20), attempts=[{"outcome": "unknown"}], **base).action == "reconcile"
    assert D(now=at(19, 20), attempts=[], backup_sent=True, **base).action == "done"
    txt = D(now=at(9), attempts=[], times=t, call_allowed=False, sms_allowed=True)
    assert txt.action == "send_backup" and not txt.va_missed                       # text-only customer
    assert D(now=at(9), attempts=[], times=t, call_allowed=False, sms_allowed=False).action == "suppress"


def _s12(offer=None, **kw):
    f = bp.LeadFacts(**{"name": "Michael", "agent": "Lilly", "days_since_estimate": 30, **kw})
    return bp.preview(12, f, offer)


S12_OPENING_EXACT = (
    "Hey Michael! It's Lilly with Sterling Fence Staining. How have you been?\n\n(Pause and listen.)\n\n"
    "Well, believe it or not, today marks our one-month anniversary since we sent you your estimate, so happy "
    "anniversary to us! Haha.\n\nBut in all seriousness, we just wanted to thank you for your time and for "
    "considering us to take care of your fence.\n\nI was just curious, did you end up getting your fence taken "
    "care of, or is that something you've decided to hold off on for now?")


def test_12_anniversary_check_in_no_offer():
    """Owner 2026-12-10: thank-you first, any answer is fine, no closing question."""
    for off in (None, {"clauses": promotions.CHRISTMAS_2026["clauses"]},
                {"clauses": promotions.NEW_YEARS_2026["clauses"]}):     # neither has #12 wording
        ts = _s12(off)
        assert [t.variant.key for t in ts] == ["call", "voicemail", "backup"]
        call = ts[0].rendered.text
        assert call.startswith(S12_OPENING_EXACT) and not ts[0].blocked
        for bit in ("NOT DONE YET", "STILL CONSIDERING", "WAITING / PUTTING IT OFF",
                    "HIRED SOMEONE ELSE / ALREADY DONE", "NOT INTERESTED / PLANS CHANGED", "INTERESTED"):
            assert bit in call
        assert "current special" not in call and "second coat" not in call.lower()
    low = call.lower()
    for banned in ("holding you back", "earn your business", "while we have this available",
                   "would you be interested in getting something scheduled", "christmas", "december"):
        assert banned not in low
    assert "Would it be helpful if I went over a few available dates with you?" in call
    assert "[" not in call and "]" not in call


def test_12_offer_is_only_a_call_talking_point():
    ny = {"clauses": promotions.NEW_YEAR_2027_EXAMPLE["clauses"]}
    call, vm, bk = _s12(ny)
    assert call.variant.key == "call_offer" and not call.blocked
    assert call.rendered.text.startswith(S12_OPENING_EXACT)
    assert ("INTERESTED: answer their question first. Then: \"Oh, and before I forget, I did want to make sure "
            "you were aware of our current special. We're currently running our New Year's fence restoration "
            "special, where we're including a second coat of stain at no additional cost for homeowners who book "
            "by January 31. I figured that might be helpful for you to know while you're weighing your "
            "options.\"") in call.rendered.text
    # voicemail and text are the same with or without an offer, and never carry it
    _, vm0, bk0 = _s12(None)
    assert vm.rendered.text == vm0.rendered.text and bk.rendered.text == bk0.rendered.text
    for t in (vm, bk):
        assert "special" not in t.rendered.text and "second coat" not in t.rendered.text
    assert bp.OFFER_CLAUSE_KEYS == ("vm_initial", "s12_call")
    # an offer missing its #12 sentence = the no-offer call, never a raw token
    assert _s12({"clauses": {"vm_initial": "x"}})[0].variant.key == "call"
    assert _s12({"clauses": {"s12_call": ""}})[0].variant.key == "call"


def test_12_voicemail_and_text_wording_and_hold():
    _, vm, bk = _s12()
    assert vm.rendered.text == ("Hey Michael! It's Lilly with Sterling Fence Staining. Believe it or not, it's "
                                "already been about a month since we sent you your estimate. Happy one-month "
                                "anniversary to us! Haha. Just wanted to check in and see how things were going "
                                "on your end. Either way, we really appreciate your time and hope you're doing well!")
    assert bk.rendered.text == ("Hey Michael! Happy one-month estimate anniversary! \U0001F602 It's Lilly with "
                                "Sterling Fence Staining. Just curious where things ended up with your fence project. Whether "
                                "you've gotten it done, put it on hold, or are still considering it, it's totally "
                                "fine either way!")
    assert (bk.rendered.encoding, bk.rendered.segments) == ("UCS-2", 4)      # the emoji makes it unicode: 4 parts
    assert vm.blocked == bk.blocked == ""                                    # Alan OK'd both 2026-12-10
    assert "STOP" not in bk.rendered.text


def test_12_anniversary_claim_only_on_the_real_30th_day():
    late = _s12(days_since_estimate=31)
    assert "today marks" not in late[0].rendered.text
    assert ("Well, believe it or not, it's already been about a month since we sent you your estimate.\n\n"
            "We just wanted to thank you") in late[0].rendered.text
    assert late[2].rendered.text.startswith("Hey Michael! It's been about a month since we sent your estimate! "
                                            "It's Lilly with Sterling Fence Staining.")
    unknown = _s12(days_since_estimate=None)
    assert "month" not in unknown[0].rendered.text.split("I was just curious")[0]
    assert "How have you been?\n\n(Pause and listen.)\n\nWe just wanted to thank you" in unknown[0].rendered.text
    assert "month" not in unknown[1].rendered.text and "month" not in unknown[2].rendered.text
    assert unknown[2].rendered.text.startswith("Hey Michael! It's Lilly with Sterling Fence Staining.")


def test_12_missing_name_and_no_unresolved_tokens():
    call, vm, bk = _s12(name="")
    assert call.rendered.text.startswith("Hey there! It's Lilly") and bk.rendered.text.startswith("Hey there!")
    for t in (call, vm, bk):
        assert "[" not in t.rendered.text
    # no caller on the task: never sent with a blank name
    assert _s12(agent="")[0].blocked == "missing_agent"


def test_12_screen_shows_six_cards_shared_vm_and_text_under_both():
    vs = bp.example_versions(12, promotions.NEW_YEAR_2027_EXAMPLE["clauses"])
    assert [(v["group"], v["channel"]) for v in vs] == [
        ("An offer is running", "call_script"), ("An offer is running", "voicemail"),
        ("An offer is running", "backup_sms"), ("No offer running", "call_script"),
        ("No offer running", "voicemail"), ("No offer running", "backup_sms")]
    assert vs[1]["text"] == vs[4]["text"] and vs[2]["text"] == vs[5]["text"]
    assert vs[0]["text"].startswith(S12_OPENING_EXACT.replace("Michael", "Michael"))
    assert bp.slot(12).purpose == "One-Month Anniversary Check-In"
    assert bp.slot(12).call_day and bp.slot(12).offset == timedelta(days=30)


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
    assert snap and snap["clauses"]["vm_initial"].startswith("We also have a Christmas special")
    # Christmas runs through Dec 25 for estimates sent before Dec 21 (Alan 2026-12-21):
    # Dec 25 11 PM Houston counts, Dec 26 12:30 AM doesn't
    assert promotions.active(db, ct(2026, 12, 25, 23, 0)) is not None
    assert promotions.active(db, ct(2026, 12, 26, 0, 30)) is None
    # a new version is a new row; until it is approved the old one keeps speaking
    v2 = promotions.create_version(db, {**promotions.CHRISTMAS_2026, "name": "edited"}, actor="alan")
    db.commit()
    assert v2.version == 2 and promotions.active(db, mid)["version"] == 1


# ── the anchor (latest successful send, Alan 2026-12-12) ────────────────

def test_requote_anchor_follows_the_latest_send(db, monkeypatch):
    import uuid
    from database import Lead, Estimate
    from services import sales_stage
    lead = Lead(id=str(uuid.uuid4()), contact_name="Hypothetical", sales_owner="ghl")
    db.add(lead)
    db.add(Estimate(id=str(uuid.uuid4()), lead_id=lead.id, sent_at="2026-08-01T15:00:00+00:00"))
    db.commit()
    monkeypatch.setattr(sales_stage, "_now", lambda: "2026-12-09T20:58:44+00:00")
    sales_stage.mark_estimate_sent(db, lead, actor="sms_worker")
    assert lead.seq_b_anchor_at == "2026-12-09T20:58:44+00:00"     # not the old 8/1 estimate
    monkeypatch.setattr(sales_stage, "_now", lambda: "2026-12-11T21:39:25+00:00")
    sales_stage.mark_estimate_sent(db, lead, actor="sms_worker")
    assert lead.seq_b_anchor_at == "2026-12-11T21:39:25+00:00"     # Shylah Craig: Olga's re-send restarts the count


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
    vs = {v["key"]: v for v in s7["versions"]}
    assert set(vs) == {v.key for v in bp.slot(7).variants}            # every version shown, not one customer's
    assert set(vs) == {"klarna"} and vs["klarna"]["channel"] == "mms"
    assert vs["klarna"]["text"].startswith("Hey Michael, it's Alan with Sterling!")
    assert "Klarna at checkout" in vs["klarna"]["text"] and "[" not in vs["klarna"]["text"]
    assert vs["klarna"]["media"][0]["url"] == "/followups/sterling-klarna-07.jpg"
    assert s7["kind"] == "mms" and s7["purpose"] == "Klarna \u2014 Pay in 4 + FREE Second Coat"
    assert not any("watch" in v["text"] for v in s7["versions"])
    s9 = next(s for s in out["slots"] if s["number"] == 9)
    v9 = {v["key"]: v for v in s9["versions"]}
    assert set(v9) == {"samples", "text_only"} and v9["samples"]["text"] == NINE      # preview = what goes out
    assert v9["samples"]["media"][0]["url"] == "/followups/sterling_stain_samples_2026-12-10.jpg"
    assert not v9["samples"]["offer_bits"] and s9["kind"] == "mms"
    s14 = next(s for s in out["slots"] if s["number"] == 14)
    assert [m["type"] for m in s14["versions"][0]["media"]] == ["image"] * 3
    s22 = next(s for s in out["slots"] if s["number"] == 22)
    assert s22["versions"][0]["media"][0]["type"] == "missing"
    assert all("[" not in v["text"] for s in out["slots"] for v in s["versions"] if not v["unrendered"])


def test_testimonial_graphic_is_the_picked_verified_file():
    import hashlib
    from pathlib import Path as _P
    a = bp.ASSETS["testimonial_graphic"]
    f = _P(__file__).resolve().parents[2] / ("frontend/public" + a["path"])
    data = f.read_bytes()
    assert len(data) == a["bytes"] and len(data) < 600_000          # safe MMS size
    assert hashlib.sha256(data).hexdigest() == a["sha256"]           # exact approved version
    assert a["review_verified"] and a["permission"].startswith("OK to feature him")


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


def test_9_is_10am_on_day_10_whatever_time_the_estimate_went_out():
    assert local(bp.due_at(9, ct(2026, 12, 7, 10, 0))) == "Thu 10:00"       # Mon 10 AM -> Thu Dec 17
    assert local(bp.due_at(9, ct(2026, 12, 8, 23, 30))) == "Fri 10:00"      # late Tue night -> Fri Dec 18
    assert local(bp.due_at(9, ct(2026, 12, 10, 18, 30))) == "Sun 11:00"     # Day 10 is a Sunday
    d = bp.due_at(9, ct(2027, 3, 4, 16, 0))                                   # Day 10 = Sun Mar 14 (DST starts)
    assert local(d) == "Sun 11:00" and d.hour == 16                          # 11:00 CDT = 16:00 UTC
    assert bp.slot(8).at_local is None and local(bp.due_at(8, ct(2026, 12, 7, 10, 0))) == "Sat 10:00"


NINE = ("Hey Michael! Choosing a stain color from a small phone screen can be tricky, especially since lighting "
        "and screen settings can change how colors appear. To save you some time and guesswork, we can bring "
        "complimentary wood stain samples to your fence cleaning appointment, so you can compare colors in your "
        "own backyard before making your final selection!")


def test_9_saving_you_time_and_guesswork():
    """Alan 2026-12-10: #9 is the stain-samples picture text, year-round, no offer."""
    s9 = bp.slot(9)
    assert s9.purpose == "Saving You Time & Guesswork" and s9.kind == "mms" and s9.status == "approved"
    assert s9.offset == 10 * bp.D and s9.at_local == (10, 0)                 # Day 10, 10 AM (Sunday 11) kept
    samples, text_only = s9.variants
    assert samples.asset == "stain_samples_photo" and samples.channel == "mms"
    assert text_only.channel == "sms" and not text_only.asset and text_only.body == samples.body
    for v in s9.variants:
        assert v.approved and not v.uses_offer and "[offer:" not in v.body
        assert fc.render(v.body, {"first_name": "Michael"}, {}).text == NINE
    # no offer, no ask, no urgency; plain characters only
    low = NINE.lower()
    for word in ("christmas", "new year", "second coat", "discount", "$", "book", "today", "?", "http", "estimate"):
        assert word not in low, word
    assert all(ord(c) < 128 for c in NINE)
    # the same with any offer, no offer or an offer with no sentences
    cl = promotions.CHRISTMAS_2026["clauses"]
    ready = bp.LeadFacts(name="Michael", assets_ready={"stain_samples_photo": True})
    for offer in (None, {"clauses": {}}, {"clauses": cl}):
        p = bp.preview(9, ready, offer)[0]
        assert p.variant.key == "samples" and p.send_kind == "mms" and not p.blocked and p.rendered.text == NINE
    # photo not on the site = the same words as a plain text, never nothing
    p = bp.preview(9, bp.LeadFacts(name="Michael"), None)[0]
    assert p.variant.key == "text_only" and p.send_kind == "sms" and not p.blocked and p.rendered.text == NINE
    # the preview shows the real photo
    assert bp.example_versions(9)[0]["media"] == [{"type": "image", "url": "/followups/sterling_stain_samples_2026-12-10.jpg",
                                                  "label": "Alan with the stain samples"}]


def test_9_photo_file_matches_the_blueprint():
    import hashlib, pathlib
    a = bp.ASSETS["stain_samples_photo"]
    f = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "public" / a["path"].lstrip("/")
    data = f.read_bytes()
    assert len(data) == a["bytes"] and len(data) < 600_000                     # small enough for a picture text
    assert hashlib.sha256(data).hexdigest() == a["sha256"]
    from PIL import Image
    with Image.open(f) as im:
        assert im.size == (1000, 995)                                          # 1458x1450 shrunk, not cropped


# ── #10: This Old House article (owner decision 2026-12-05) ──────────────

TOH = "https://www.thisoldhouse.com/decking/exterior-wood-staining-made-simple"


def test_10_exact_text_and_url():
    a = bp.ASSETS["article_protect_investment"]
    assert a["url"] == TOH and a["publication"] == "This Old House"
    s = bp.slot(10)
    assert s.status == "approved" and [v.key for v in s.variants] == ["article"]
    r = fc.render(s.variants[0].body, {"first_name": "Michael", "verified_article_url": TOH})
    assert r.text == ("Hey Michael! Here's a good article from This Old House about protecting outdoor wood from the "
                      "elements. Especially useful with the weather we get here in Houston!\n\n" + TOH)
    # pure value: no ask, no offer, no fear words, no estimate, plain characters, one text
    low = r.text.lower()
    assert "?" not in r.text and all(w not in low for w in ("estimate", "free", "book", "repair", "replace", "expensive"))
    assert all(ord(c) < 128 for c in r.text) and len(r.text) <= 320
    assert fc.render(s.variants[0].body, {"verified_article_url": TOH}).text.startswith("Hey there! Here's a good")
    assert fc.render(s.variants[0].body, {"first_name": "Michael"}).blocked == "missing_verified_article_url"
    assert fc.render(s.variants[0].body, {"first_name": "M", "verified_article_url": "http://x"}).blocked \
        == "unverified_verified_article_url"


def test_10_is_10am_on_day_14_and_11_never_runs():
    assert local(bp.due_at(10, ct(2026, 12, 7, 10, 0))) == "Mon 10:00"       # Mon Dec 7 -> Mon Dec 21
    assert local(bp.due_at(10, ct(2026, 12, 6, 18, 0))) == "Sun 11:00"       # Day 14 is a Sunday
    assert local(bp.due_at(9, ct(2026, 12, 7, 10, 0))) == "Thu 10:00"        # #9 unchanged
    assert not bp.slot(16).executable and bp.slot(16).status == "pending"


def _fake(status=200, body="<title>Exterior Wood Staining Made Simple - This Old House</title>", final=TOH):
    import httpx

    def handler(req):
        if str(req.url) != final:
            return httpx.Response(301, headers={"location": final})
        return httpx.Response(status, text=body)
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_10_article_check_outcomes():
    from services import article_check as ac
    title = "Exterior Wood Staining Made Simple"
    assert ac.check(TOH, title, client=_fake()).status == "ok"
    assert ac.check(TOH, title, client=_fake(404)).status == "broken"
    assert ac.check(TOH, title, client=_fake(final="https://www.thisoldhouse.com/")).status == "broken"
    assert ac.check(TOH, title, client=_fake(body="<title>Ten Best Grills</title>")).status == "changed"
    assert ac.check(TOH, title, client=_fake(403)).status == "uncertain"       # blocked robot is not "gone"
    assert ac.check(TOH, title, client=_fake(503)).status == "uncertain"
    assert ac.check("http://x.com", title).status == "broken"


# ── #11: owner email, video later (owner 2026-12-05) ─────────────────────

def test_11_simple_email_exact_and_day_21_at_10am():
    s = bp.slot(11)
    assert s.kind == "email" and [v.key for v in s.variants] == ["personal_email", "video_email"]
    t = bp.preview(11, bp.LeadFacts(name="Michael Jones"), {"clauses": promotions.CHRISTMAS_2026["clauses"]})[0]
    assert t.variant.subject == "Just wanted to say thank you" and t.blocked == ""
    assert t.rendered.text == (
        "Hey Michael,\n\nI just wanted to personally thank you for taking the time to consider Sterling. I know your "
        "time is valuable, and I genuinely appreciate the opportunity to connect with you.\n\n"
        "Hope you and your family are doing well!\n\nAlan\nOwner | Sterling Fence Staining")
    assert "Christmas" not in t.rendered.text                                  # never an offer
    low = t.rendered.text.lower()
    for banned in ("earn your business", "holding you back", "estimate", "book", "reply", "video", "?"):
        assert banned not in low, banned                                       # thanks, nothing else
    assert bp.preview(11, bp.LeadFacts(), None)[0].rendered.text.startswith("Hey there,")
    assert local(bp.due_at(11, ct(2026, 12, 7, 15, 30))) == "Mon 10:00"       # Dec 7 -> Mon Dec 28
    assert local(bp.due_at(11, ct(2026, 12, 13, 18, 0))) == "Sun 11:00"       # Day 21 is a Sunday


def test_11_no_email_is_skipped_never_texted_and_video_stays_off():
    t = bp.preview(11, bp.LeadFacts(name="Ana", email_usable=False), None)
    assert len(t) == 1 and t[0].send_kind == "email" and "skipped" in t[0].blocked
    assert bp.ASSETS["owner_video"]["version"] == "sterling-owner-message-v3"
    assert bp.variant(11, "video_email").approved is True                     # wording approved 2026-12-10
    assert "What's holding you back" in bp.ASSETS["owner_video"]["needs"]     # the video itself waits on Alan
    assert [x.variant.key for x in bp.preview(11, bp.LeadFacts(name="Ana"), None)] == ["personal_email"]


def test_11_letter_has_footer_and_no_portrait():
    body = bp.preview(11, bp.LeadFacts(name="Ana"), None)[0].rendered.text
    letter = owner_letter.build(body, "Anything we can do to help?", portrait_url="",
                                postal_address="123 Example St, Houston, TX", with_portrait=False)
    assert not letter.blocked and "<img" not in letter.html
    assert "123 Example St" in letter.text and "UNSUBSCRIBE" in letter.text
    assert owner_letter.build(body, "x", portrait_url="", postal_address="", with_portrait=False).blocked \
        == "business_postal_address not set"
    assert owner_letter.build(body, "x", portrait_url="", postal_address="1 St").blocked == "owner_portrait_url not set"


# ── #13: funny line + real same-job transformation (owner 2026-12-05) ─────

def test_13_exact_words_day_40_and_waits_without_the_picture():
    ready = bp.LeadFacts(name="Michael", assets_ready={"transformation_day40": True})
    t = bp.preview(13, ready, {"clauses": promotions.CHRISTMAS_2026["clauses"]})[0]
    assert t.send_kind == "mms" and t.blocked == ""
    assert t.rendered.text == ("Hey Michael! Your fence called and asked when it's getting its makeover. \U0001F602 "
                               "Thought you'd get a kick out of this transformation.")
    assert "?" not in t.rendered.text.split("makeover.")[1] and "Christmas" not in t.rendered.text
    assert bp.preview(13, bp.LeadFacts(assets_ready={"transformation_day40": True}), None)[0] \
        .rendered.text.startswith("Hey there! Your fence called")
    missing = bp.preview(13, bp.LeadFacts(name="Michael"), None)[0]
    assert missing.variant.key == "text_only" and missing.blocked == "wording not approved yet"
    assert bp.ASSETS["transformation_day40"]["file"] == "not picked yet"
    assert local(bp.due_at(13, ct(2026, 12, 7, 15, 30))) == "Sat 10:00"      # Day 40 = Sat Jan 16
    assert local(bp.due_at(13, ct(2027, 2, 2, 9, 0))) == "Sun 11:00"         # Sun Mar 14, clock change


def test_endpoint_overview_and_engine_match(db):
    """The compact overview lists all 27; the engine check says whether the
    engine's saved Sequence B is this blueprint (one source)."""
    from api import followups
    from services.sequence_seed import seed_sterling_sequences
    out = followups.sequence_b_blueprint(user={"sub": "alan", "role": "admin"})
    assert out["version"] == bp.BLUEPRINT_VERSION and out["fingerprint"] == bp.fingerprint()
    ov = out["overview"]
    assert [o["number"] for o in ov] == list(range(1, 28))
    by = {o["number"]: o for o in ov}
    assert by[7]["channel"] == "Picture text" and by[7]["day"] == "Day 4 +96h"
    assert by[7]["purpose"] == "Klarna \u2014 Pay in 4 + FREE Second Coat"
    assert by[9]["day"] == "Day 10, 10 AM" and by[10]["channel"] == "Text"
    assert by[17]["channel"] == "Call (Alan)" and by[26]["channel"] == "Call (Lilly)"
    assert out["engine"]["saved"] is False
    assert any("V3" in b for b in out["blockers"] if b.startswith("#11"))
    assert not any("target Dec 12" in b for b in out["blockers"])
    seed_sterling_sequences(db)
    eng = followups.sequence_b_blueprint(user={"sub": "alan", "role": "admin"})["engine"]
    assert eng["saved"] and eng["matches"] and eng["steps"] == 27 and eng["enabled"] == 0


def test_8_photo_file_matches_the_blueprint():
    import hashlib, pathlib
    a = bp.ASSETS["fence_inspector_photo"]
    f = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "public" / a["path"].lstrip("/")
    data = f.read_bytes()
    assert len(data) == a["bytes"] and len(data) < 600_000                     # small enough for a picture text
    assert hashlib.sha256(data).hexdigest() == a["sha256"]


def test_9_switches_from_christmas_to_new_years_on_dec_21(db):
    for promo in (promotions.CHRISTMAS_2026, promotions.NEW_YEARS_2026):
        row = promotions.create_version(db, dict(promo), actor="alan")
        promotions.approve(db, row, actor="alan", owner=True)
    db.commit()
    assert promotions.active(db, ct(2026, 12, 20, 10, 0))["promo_id"] == "christmas-2026"
    assert promotions.active(db, ct(2026, 12, 21, 10, 0))["promo_id"] == "new-years-2026"
    assert promotions.active(db, ct(2026, 12, 31, 23, 0))["promo_id"] == "new-years-2026"
    assert promotions.active(db, ct(2027, 1, 1, 10, 0)) is None


def test_second_coat_deadline_and_older_wording():
    from services import second_coat as sc
    assert sc.deal(ct(2026, 12, 20, 23, 0)) is sc.CHRISTMAS
    assert sc.deal(ct(2026, 12, 21, 0, 30)) is sc.NEW_YEARS
    assert sc.deal(ct(2027, 1, 1, 0, 30)) is None
    vm = "Right now we're including a second coat of stain for free if you book by Christmas, Friday, December 25."
    assert sc.localize(vm, ct(2026, 12, 20, 12, 0)) == vm
    assert sc.localize(vm, ct(2026, 12, 21, 12, 0)) == (
        "Right now we're including a second coat of stain for free if you book by New Year's, Thursday, December 31.")
    assert sc.localize("second coat free through Christmas", ct(2026, 12, 23, 9, 0)) == (
        "second coat free through New Year's")
    from services import followup_engine as fe
    assert "Friday, December 25" in fe.current_offer(ct(2026, 12, 15, 9, 0))
    assert "Thursday, December 31" in fe.current_offer(ct(2026, 12, 21, 9, 0))
    assert fe.current_offer(ct(2027, 1, 1, 9, 0)) == ""


def test_older_estimates_keep_christmas_new_ones_get_new_years():
    # Alan 2026-12-21: "the new estimates from right now and on will get the new
    # offer ... everybody else needs to stay on the Christmas special."
    from services import second_coat as sc
    from services import followup_engine as fe
    old, new = ct(2026, 12, 18, 15, 0), ct(2026, 12, 21, 9, 0)
    assert sc.deal(ct(2026, 12, 23, 9, 0), old) is sc.CHRISTMAS
    assert sc.deal(ct(2026, 12, 25, 22, 0), old.isoformat()) is sc.CHRISTMAS        # ISO string too
    assert sc.deal(ct(2026, 12, 26, 9, 0), old) is None                            # Christmas is over for them
    assert sc.deal(ct(2026, 12, 23, 9, 0), new) is sc.NEW_YEARS
    assert sc.deal(ct(2026, 12, 23, 9, 0)) is sc.NEW_YEARS                         # not sent yet = a new estimate
    assert sc.deal(ct(2026, 12, 23, 9, 0), "") is sc.NEW_YEARS
    assert sc.deadline_words(ct(2026, 12, 23, 9, 0), old) == "December 25"
    assert sc.deadline_words(ct(2026, 12, 23, 9, 0), new) == "December 31"
    vm = "free if you book by Christmas, Friday, December 25."
    assert sc.localize(vm, ct(2026, 12, 23, 9, 0), old) == vm
    assert "Thursday, December 31" in sc.localize(vm, ct(2026, 12, 23, 9, 0), new)
    assert "Friday, December 25" in fe.current_offer(ct(2026, 12, 23, 9, 0), old)
    assert "Thursday, December 31" in fe.current_offer(ct(2026, 12, 23, 9, 0), new)
    assert fe.current_offer(ct(2026, 12, 27, 9, 0), old) == ""
    assert "December 21" in sc.stella_note(ct(2026, 12, 23, 9, 0))
    assert sc.stella_note(ct(2026, 12, 20, 9, 0)) == "" and sc.stella_note(ct(2026, 12, 26, 9, 0)) == ""


def test_follow_ups_say_mr_or_mrs_and_the_last_name_when_we_know():
    # Alan 2026-12-10: the call told us how they sound -> "Hey Mr. Cullen!";
    # nothing on file -> the first name, as before.
    said = text(1, facts(name="Patrick Cullen", greeting_name="Mr. Cullen"))
    assert said[0].startswith("Hey Mr. Cullen! It was great speaking with you. Just wanted")
    assert text(1, facts(name="Patrick Cullen"))[0].startswith("Hey Patrick! It was great")
    vm = [t.rendered.text for t in bp.preview(2, facts(name="Sylvia Arnold", greeting_name="Mrs. Arnold"), None)]
    assert all("Mrs. Arnold" in t and "Sylvia" not in t for t in vm)


def test_greeting_name_comes_only_from_a_saved_label():
    import json as _json
    from types import SimpleNamespace
    from services.sequence_b_live import _greeting_name
    lead = lambda name, fd: SimpleNamespace(contact_name=name, form_data=_json.dumps(fd))  # noqa: E731
    assert _greeting_name(lead("Patrick Cullen", {"salutation": "Mr.", "salutation_from": "call"})) == "Mr. Cullen"
    assert _greeting_name(lead("Sylvia Landa Arnold", {"salutation": "Mrs."})) == "Mrs. Arnold"
    assert _greeting_name(lead("Patrick Cullen", {})) == ""                       # never guessed
    assert _greeting_name(lead("Patrick Cullen", {"salutation": "none"})) == ""   # a person said no label
    assert _greeting_name(lead("Patrick", {"salutation": "Mr."})) == ""           # no last name


# ── #7: the free second coat deadline and the step rebuild (2026-12-14) ──

def _approve(db, *promos):
    for d in promos:
        row = promotions.create_version(db, dict(d), actor="alan")
        promotions.approve(db, row, actor="alan", owner=True)
    db.commit()


def test_seven_deadline_matches_the_estimate_countdown_and_the_promotion_manager(db):
    from services import sequence_b_live as live
    _approve(db, promotions.CHRISTMAS_2026, promotions.NEW_YEARS_2026)
    assert live.promotion_deadline(db, ct(2026, 12, 14, 9)) == ("December 25", "")
    assert live.promotion_deadline(db, ct(2026, 12, 20, 23, 59)) == ("December 25", "")
    assert live.promotion_deadline(db, ct(2026, 12, 21, 0, 1)) == ("December 31", "")
    assert live.promotion_deadline(db, ct(2026, 12, 31, 23, 0)) == ("December 31", "")
    words, why = live.promotion_deadline(db, ct(2027, 1, 1, 9))
    assert words == "" and "no free second coat" in why                   # never an expired promotion


def test_seven_deadline_follows_the_day_their_estimate_went_out(db):
    from services import sequence_b_live as live
    _approve(db, promotions.CHRISTMAS_2026, promotions.NEW_YEARS_2026)
    old, new = ct(2026, 12, 18, 15, 0), ct(2026, 12, 21, 9, 0)
    assert live.promotion_deadline(db, ct(2026, 12, 23, 9), sent=old) == ("December 25", "")
    assert live.promotion_deadline(db, ct(2026, 12, 23, 9), sent=new) == ("December 31", "")
    assert live.promotion_deadline(db, ct(2026, 12, 23, 9)) == ("December 31", "")
    words, why = live.promotion_deadline(db, ct(2026, 12, 26, 9), sent=old)
    assert words == "" and "no free second coat" in why                   # never past Dec 25 for them
    assert live.promotion_deadline(db, ct(2026, 12, 26, 9), sent=new) == ("December 31", "")


def test_older_estimate_keeps_christmas_only_while_its_promotion_is_approved(db):
    from services import sequence_b_live as live
    _approve(db, promotions.NEW_YEARS_2026)                               # Christmas never approved
    words, why = live.promotion_deadline(db, ct(2026, 12, 23, 9), sent=ct(2026, 12, 18, 15, 0))
    assert words == "" and "Promotion Manager" in why


def test_seven_deadline_needs_an_approved_promotion(db):
    from services import sequence_b_live as live
    words, why = live.promotion_deadline(db, ct(2026, 12, 14, 9))
    assert words == "" and "Promotion Manager" in why                     # countdown alone is not enough
    row = promotions.create_version(db, dict(promotions.CHRISTMAS_2026), actor="alan")   # saved, not approved
    db.commit()
    assert live.promotion_deadline(db, ct(2026, 12, 14, 9))[0] == ""


def test_seven_never_invents_the_january_extension(db):
    """A January promotion in the Promotion Manager alone does not move the
    date: the estimate countdown must say January 31 too (PR #2)."""
    from services import sequence_b_live as live
    january = {**promotions.NEW_YEARS_2026, "promo_id": "second-coat-january-2027",
               "name": "January second coat special",
               "starts_at": promotions._houston_midnight(2026, 12, 30),
               "ends_at": promotions._houston_midnight(2027, 2, 1)}
    _approve(db, promotions.CHRISTMAS_2026, promotions.NEW_YEARS_2026, january)
    words, why = live.promotion_deadline(db, ct(2026, 12, 30, 9))
    assert words == "" and "estimate countdown says" in why                # they disagree -> skip, flag
    words, why = live.promotion_deadline(db, ct(2027, 1, 5, 9))
    assert words == ""


def test_rebuild_turns_7_into_the_picture_text_in_place(db):
    from database import FollowUpStep
    from services import sequence_seed as ss
    out = ss.seed_sterling_sequences(db)
    steps = {s.position: s for s in db.query(FollowUpStep).filter(FollowUpStep.sequence_id == out["B"]["id"])}
    old = json.loads(steps[6].variants)
    old["_blueprint"]["version"] = "sterling-b-2026-12-13.v20"
    steps[6].variants, steps[6].kind = json.dumps(old), "call_task"
    steps[6].enabled, steps[6].approved_at = True, "2026-12-10T23:41:27+00:00"
    steps[0].variants = json.dumps({"_blueprint": {**old["_blueprint"], "slot": 1}})
    db.commit()
    plan = ss.rebuild_sequence_b_steps(db)                           # dry run: nothing changes
    assert [p["slot"] for p in plan] == [1, 7] and plan[1]["kind"] == ["call_task", "mms"]
    db.refresh(steps[6])
    assert steps[6].kind == "call_task"
    ss.rebuild_sequence_b_steps(db, dry_run=False)
    db.refresh(steps[6])
    assert steps[6].kind == "mms" and steps[6].position == 6
    assert steps[6].enabled and steps[6].approved_at == "2026-12-10T23:41:27+00:00"   # switches kept
    assert json.loads(steps[6].variants)["_blueprint"] == {"version": bp.BLUEPRINT_VERSION,
                                                           "fingerprint": bp.fingerprint(), "slot": 7}
    assert ss.rebuild_sequence_b_steps(db) == []                     # nothing left to change
