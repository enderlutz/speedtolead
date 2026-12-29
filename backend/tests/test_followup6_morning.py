"""#6 (process video) goes at a set morning time so its call can be made the
same afternoon (owner 2026-12-28), and never on top of or before #5."""
from datetime import datetime, timedelta, timezone

from services import sequence_b_blueprint as bp
from services.contact_hours import CENTRAL


def _h(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=CENTRAL).astimezone(timezone.utc)


def _local(dt):
    return dt.astimezone(CENTRAL).strftime("%a %m/%d %H:%M")


def test_afternoon_estimate_gets_day_3_at_10am():
    # Mon 1/11/2027 2 PM -> Thu 10 AM (it used to be Thu 2 PM, 72 hours later)
    assert _local(bp.due_at(6, _h(2027, 1, 11, 14))) == "Thu 01/14 10:00"


def test_evening_estimate_still_mornings_with_a_gap_after_5():
    a = _h(2027, 1, 11, 18)                                     # Mon 6 PM
    assert _local(bp.due_at(5, a)) == "Thu 01/14 08:00"          # #4 Wed 6 PM + 3 h -> next opening
    assert _local(bp.due_at(6, a)) == "Thu 01/14 10:00"          # 2 hours after #5, still morning


def test_friday_evening_estimate_never_lands_before_5():
    a = _h(2027, 1, 15, 18)                                     # Fri 6 PM
    assert _local(bp.due_at(5, a)) == "Mon 01/18 11:00"          # #4 pushed to Mon 8 AM, #5 3 h later
    assert _local(bp.due_at(6, a)) == "Tue 01/19 10:00"          # Mon 10 AM would beat #5: next day


def test_sunday_is_11am():
    assert _local(bp.due_at(6, _h(2027, 1, 14, 14))) == "Sun 01/17 11:00"   # Thu 2 PM -> Sun opens 11


def test_a_late_real_5_pushes_6_a_day():
    a = _h(2027, 1, 11, 14)
    late5 = _h(2027, 1, 14, 9, 30)                               # #5 really went out Thu 9:30 AM
    assert _local(bp.due_at(6, a, actual={5: late5})) == "Fri 01/15 10:00"
    early5 = _h(2027, 1, 13, 17)
    assert _local(bp.due_at(6, a, actual={5: early5})) == "Thu 01/14 10:00"


def test_every_anchor_in_a_week_keeps_6_in_the_morning_and_after_5():
    start = _h(2027, 1, 10, 0)
    for half_hours in range(7 * 48):
        a = start + timedelta(minutes=30 * half_hours)
        d5, d6 = bp.due_at(5, a), bp.due_at(6, a)
        assert d6 >= d5 + timedelta(hours=2), (_local(a), _local(d5), _local(d6))
        assert d6.astimezone(CENTRAL).hour in (10, 11) and d6.astimezone(CENTRAL).minute == 0, _local(a)
