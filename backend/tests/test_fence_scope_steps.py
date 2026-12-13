"""A scope can be sent without enhancing the photo (Alan, 2026-12-13)."""
from types import SimpleNamespace

from api.fence_scope import _unfinished_steps


def _lead(**kw):
    base = dict(fence_scope_enhanced=False, fence_scope_use_ai=False, fence_scope_segments_json="[]")
    base.update(kw)
    return SimpleNamespace(**base)


def test_a_marked_scope_sends_without_enhancing():
    assert _unfinished_steps(_lead(fence_scope_segments_json='[{"points": [1, 2, 3, 4]}]')) == []


def test_an_unmarked_scope_still_cannot_send():
    assert _unfinished_steps(_lead()) == ["Step 2: no fence has been marked on the photo yet."]
