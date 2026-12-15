"""Sales board "Show more" (Alan 2026-12-15): a column stops at the newest 50
cards until it is opened; `full` sends every card for that stage only."""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database import Lead  # noqa: E402
from api import sales_board as sb  # noqa: E402


def _cols(full=""):
    out = sb.sales_board(owner="", brand="", full=full, user={})
    return {c["stage"]: c for c in out["columns"]}


def test_only_the_opened_stage_sends_every_card(db):
    for i in range(sb.CARD_LIMIT + 7):
        for stage in ("won", "closed"):
            db.add(Lead(id=str(uuid.uuid4()), contact_name="Board Test", status="new", sales_stage=stage,
                        sales_stage_at=f"2026-10-20T00:{i:02d}:00+00:00", created_at="2026-10-20T00:00:00+00:00"))
    db.commit()

    first = _cols()
    assert len(first["won"]["cards"]) == sb.CARD_LIMIT
    assert first["won"]["count"] >= sb.CARD_LIMIT + 7

    opened = _cols("won, nonsense")
    assert len(opened["won"]["cards"]) == opened["won"]["count"] == first["won"]["count"]
    assert [c["id"] for c in opened["won"]["cards"]][:sb.CARD_LIMIT] == [c["id"] for c in first["won"]["cards"]]
    assert len(opened["closed"]["cards"]) == sb.CARD_LIMIT
