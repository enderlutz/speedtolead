"""Closed Won card value for a job set up in GHL (Alan 2026-12-14, Teila):
no estimate or sale of its own = the money actually received, but only once the balance is paid, so a lone $250 deposit never shows."""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from database import CustomerPayment, Lead  # noqa: E402
from api import sales_board as sb  # noqa: E402


def _lead(db):
    lead = Lead(id=str(uuid.uuid4()), contact_name="Paid Test", status="new",
                sales_stage="won", sales_owner="ghl", created_at="2026-10-20T00:00:00+00:00")
    db.add(lead)
    db.commit()
    return lead


def _pay(db, lead, kind, cents, **kw):
    db.add(CustomerPayment(id=str(uuid.uuid4()), lead_id=lead.id, kind=kind, amount_cents=cents,
                           created_at="2026-10-21T00:00:00+00:00", **kw))
    db.commit()


def test_paid_in_full_shows_total_received(db):
    lead = _lead(db)
    _pay(db, lead, "deposit", 25000)
    _pay(db, lead, "balance", 34000)
    assert sb._signatures(db, [lead.id])[lead.id] == 590.0


def test_deposit_only_shows_nothing(db):
    lead = _lead(db)
    _pay(db, lead, "deposit", 25000)
    assert lead.id not in sb._signatures(db, [lead.id])


def test_refunds_and_disputes_left_out(db):
    lead = _lead(db)
    _pay(db, lead, "deposit", 25000)
    _pay(db, lead, "balance", 50000, refunded_cents=10000)
    _pay(db, lead, "extra", 9999, status="disputed")
    assert sb._signatures(db, [lead.id])[lead.id] == 650.0


def test_stored_won_value_beats_the_estimate_price(db):
    """Jobs moved in from GHL (Alan 2026-12-14): the card shows the agreed price
    stored on the lead, the same as GHL, not the estimate's Signature price."""
    lead = _lead(db)
    _pay(db, lead, "deposit", 25000)
    _pay(db, lead, "balance", 34000)
    lead.won_value = 900.0
    db.commit()
    assert sb._signatures(db, [lead.id])[lead.id] == 900.0


def test_no_stored_won_value_keeps_the_old_rules(db):
    lead = _lead(db)
    lead.won_value = None
    db.commit()
    assert lead.id not in sb._signatures(db, [lead.id])
