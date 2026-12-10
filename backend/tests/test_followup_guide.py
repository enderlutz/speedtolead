"""The VA guide on the Follow-up track (Alan 2026-12-10): 1-12 only, words
straight from the approved Sequence B, nothing held or proposed shown."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import followup_guide as g  # noqa: E402
from services import sequence_b_blueprint as bp  # noqa: E402


def test_one_to_twelve_only():
    assert all(g.guide(n) for n in range(1, 13))
    assert g.guide(13) is None and g.guide(27) is None


def test_every_guide_has_steps_and_words_without_raw_placeholders():
    for n in range(1, 13):
        x = g.guide(n)
        assert x["what"] and x["how"] and x["messages"], n
        for m in x["messages"]:
            assert "[first_name]" not in m["text"] and "[agent]" not in m["text"], n
            assert "[anniversary_" not in m["text"] and "[offer:" not in m["text"], n


def test_words_match_the_blueprint():
    slot1 = next(s for s in bp.SLOTS if s.number == 1)
    want = slot1.variants[0].body.replace("[first_name]", "[their name]")
    assert want in [m["text"] for m in g.guide(1)["messages"]]


def test_held_video_email_and_offer_call_are_not_shown():
    assert len(g.guide(11)["messages"]) == 1
    assert not any("special" in m["text"] for m in g.guide(12)["messages"])
