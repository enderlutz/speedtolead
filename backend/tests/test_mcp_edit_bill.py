"""edit_bill: fix an open bill from the Claude app (Alan, 2026-11-28)."""
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from services import mcp_tools  # noqa: E402


def _bill(db):
    from database import Lead, PayLink
    lead = Lead(id=str(uuid.uuid4()), contact_name="Pat Doe", address="1 Main St", division="fence", status="closed")
    db.add(lead)
    db.add(PayLink(token="T1", lead_id=lead.id, kind="balance", status="open", amount_cents=171974, credit_cents=25000,
                   created_at="2026-11-29T03:31:23+00:00",
                   items=json.dumps([{"name": "Signature Finish- Fence Staining",
                                      "description": "Cleaning & staining of the fence · Pine Bark · Valspar · Solid",
                                      "amount_cents": 196974}])))
    db.commit()
    return lead.id


def test_preview_then_apply_changes_the_color_and_adds_a_picket(db):
    lid = _bill(db)
    args = dict(edit_lines=[{"line": 1, "description": "Cleaning & staining of the fence · Redwood + Cedar Naturaltone · Valspar · Solid"}],
                add_lines=[{"name": "Cedar picket on the gate door", "quantity": 1, "unit_price": 14}])
    preview = mcp_tools.edit_bill(db, lid, **args)
    assert preview["saved"] is False and preview["after"]["balance"] == 1733.74 and preview["before"]["balance"] == 1719.74
    from database import PayLink
    assert db.query(PayLink).filter_by(token="T1").first().amount_cents == 171974   # nothing saved yet

    done = mcp_tools.edit_bill(db, lid, apply=True, **args)
    assert done["saved"] is True
    link = db.query(PayLink).filter_by(token="T1").first()
    assert link.amount_cents == 173374
    lines = json.loads(link.items)
    assert "Redwood" in lines[0]["description"] and lines[1]["amount_cents"] == 1400


def test_bad_edits_are_refused(db):
    lid = _bill(db)
    with pytest.raises(mcp_tools.ToolError):
        mcp_tools.edit_bill(db, lid, edit_lines=[{"line": 3, "description": "x"}])
    with pytest.raises(mcp_tools.ToolError):   # the package name has to stay on the staining line
        mcp_tools.edit_bill(db, lid, edit_lines=[{"line": 1, "name": "Fence staining extra"}], apply=True)
