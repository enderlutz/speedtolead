"""Sequence B #18-27 (owner handoff 2026-12-05): exact words, days, holds.
Pure checks: nothing is sent, nothing reads production."""
from datetime import datetime

from services import contact_hours as hours
from services import sequence_b_blueprint as bp

MON = datetime.fromisoformat("2026-12-07T15:00:00+00:00")   # Mon Dec 7, 9 AM Houston
WED = datetime.fromisoformat("2026-12-09T15:00:00+00:00")


def _t(n, **kw):
    return bp.preview(n, bp.LeadFacts(name="Michael", **kw), None)


def _when(n, a=MON):
    return hours.describe(bp.due_at(n, a))


def test_exact_words():
    assert _t(18)[0].rendered.text == (
        "Good morning, Michael! We thought we'd do something a little different and brighten your morning. We'd "
        "love to send you a $5 Starbucks gift card so you can enjoy a coffee on us today! ☕ Would you like us "
        "to send it over?")
    assert _t(19, verified_family_name="Watson")[0].rendered.text == (
        "Hey Michael! Guess what? We're going to be staining the Watson family's fence in your neighborhood within "
        "the next couple of weeks! Since we'll already be nearby, would you like us to stop by and take a look at yours?")
    assert _t(20)[0].rendered.text == (
        "Hey Michael! We've got something special for you! We'd love to give you $200 toward complimentary driveway, "
        "window or gutter cleaning when you book your fence staining project.\n\nYou get to choose which service "
        "you'd like. Which one would be most helpful for your home?")
    assert _t(21)[0].rendered.text == ("Hey Michael! Before spending thousands replacing your fence, it might be "
                                       "worth seeing if we can still save it. Take a look at this!")
    assert _t(22)[0].rendered.text == ("Hey Michael! Just wanted to pop back up and let you know we're still here "
                                       "whenever you're ready to get your fence taken care of.")
    assert _t(24)[0].rendered.text == ("Hey Michael! After nine months of trying to get our foot in the door, we "
                                       "figured we'd try a different approach. \U0001F602")
    assert _t(25)[0].rendered.text == ("Hey Michael! Don't just take our word for it. See why homeowners around "
                                       "Houston continue to trust Sterling with their fences!")
    assert bp.variant(23, "backup").body.startswith("Hey [first_name]! Alan here, the owner of Sterling. If there's")
    assert bp.variant(26, "call").body.startswith("Hey [first_name]! It's Lilly with Sterling Fence Staining.")
    assert "What would it take for us to get your fence on our schedule?" in bp.variant(27, "call").body


def test_nothing_goes_out_yet():
    for n in range(18, 28):
        assert all(t.blocked for t in _t(n)), n


def test_named_neighbor_never_invented():
    assert _t(19, cleared_holds=frozenset({19}))[0].blocked == "missing_verified_family_name"
    ok = _t(19, verified_family_name="Watson", cleared_holds=frozenset({19}))[0]
    assert ok.blocked == "" and "[" not in ok.rendered.text


def test_holds_clear_only_their_own_step():
    assert _t(18, cleared_holds=frozenset({18}))[0].blocked == ""
    assert _t(20, cleared_holds=frozenset({18}))[0].blocked.startswith("$200 credit terms")


def test_pictures_wait():
    for n, key in ((21, "restore_vs_replace"), (22, "still_here_photo"), (24, "chocolate_boot"), (25, "social_proof")):
        assert _t(n)[0].blocked == f"asset not ready: {key}"
        assert _t(n, assets_ready={key: True})[0].blocked == ""


def test_calls_pending_and_owned():
    for n, who in ((23, "alan"), (26, "lilly"), (27, "lilly")):
        s = bp.slot(n)
        assert s.status == "pending" and s.call_day and s.assignee == who and not s.executable
        assert not s.reminder and not s.grace
        assert all(not v.approved for v in s.variants)
    assert [v.key for v in bp.slot(27).variants] == ["call", "backup"]       # no voicemail written
    assert bp.variant(27, "backup").asset == "anniversary_graphic"
    assert "Lilly" not in " ".join(v.body for v in bp.slot(23).variants)


def test_days_and_times():
    assert _when(18) == "Wed Mar 17, 10:00 AM"
    assert _when(19) == "Tue Apr 6, 10:00 AM"
    assert _when(23) == "Wed Aug 4, 8:00 AM"
    assert _when(23, datetime.fromisoformat("2026-12-10T15:00:00+00:00")) == "Sat Aug 7, 10:00 AM"
    assert _when(26, WED) == "Thu Nov 4, 8:00 AM"
    assert _when(27) == "Tue Dec 7, 8:00 AM"


def test_good_morning_never_after_noon():
    # Fri Dec 11 + 100 days = Sun Mar 21: Sunday opens 11 AM, still morning
    assert _when(18, datetime.fromisoformat("2026-12-11T16:00:00+00:00")) == "Sun Mar 21, 11:00 AM"
    # other 10 AM texts go at the Sunday opening too (Day 180 from Tue Dec 8 = Sun Jun 6)
    a = datetime.fromisoformat("2026-12-08T16:00:00+00:00")
    assert hours.describe(bp.due_at(21, a)) == "Sun Jun 6, 11:00 AM"


def test_no_offer_or_link_in_later_steps():
    for n in range(18, 28):
        for v in bp.slot(n).variants:
            assert not v.uses_offer and "http" not in v.body and "[estimate_link]" not in v.body


def test_proactive_call_target_weekdays_only():
    from datetime import date
    from services import call_counts as cc
    assert cc.PROACTIVE_TARGETS_ON is False
    mon, sat, sun = date(2026, 12, 7), date(2026, 12, 12), date(2026, 12, 13)
    assert cc.target_for("Olga", mon) == cc.target_for("Gioconda", mon) == 25
    assert sum(cc.target_for(p, mon) for p in ("Olga", "Gioconda")) == 50
    assert sum(cc.target_for(p, date(2026, 12, 7 + i)) for p in ("Olga", "Gioconda") for i in range(7)) == 250
    assert cc.target_for("Olga", sat) == cc.target_for("Gioconda", sun) == 0
    assert cc.target_for("Alan", mon) == 0
