"""The 8 PM estimate digest counts the same people as the Dashboard list."""
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services import estimate_digest as dg  # noqa: E402


def _lead(db, name, **kw):
    from database import Lead
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, created_at="2026-01-01T00:00:00Z",
                pipeline_version=kw.get("pipeline_version", "v2"), status="new")
    db.add(lead)
    return lead.id


def test_counts_split_by_last_form_fill_and_skip_the_outreach_batch(db):
    from database import Contact
    now = datetime(2026, 10, 11, 20, 0, tzinfo=timezone.utc)
    for name, added, src, pv in [
        ("today", now - timedelta(hours=3), "Facebook", "v2"),
        ("this week", now - timedelta(days=5), "Facebook", "v2"),
        ("old", now - timedelta(days=60), "Facebook", "v2"),
        ("fence company", datetime(2026, 6, 12, 10, 30, tzinfo=timezone.utc), "", "v2"),
        # A number that called and never became a lead doesn't count (2026-12-21).
        ("silent caller", now - timedelta(hours=2), "", "contact"),
    ]:
        db.add(Contact(id=str(uuid.uuid4()), ghl_contact_id=str(uuid.uuid4()), name=name,
                       date_added=added.isoformat().replace("+00:00", "Z"), source=src,
                       tags_json='["ad"]' if src else "[]", lead_id=_lead(db, name, pipeline_version=pv)))
    db.commit()
    c = dg.counts(now)
    assert c == {"total": 3, "two_weeks": 2, "day": 1}
    msg = dg.daily_message(c)
    assert "Last 24 hours: 1" in msg and "Last 2 weeks: 2" in msg and "All time: 3" in msg
    assert "need an estimate" in dg.weekly_message(c)
