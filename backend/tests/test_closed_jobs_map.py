"""Closed jobs map (Alan, 2026-12-13): two colors. Paid and not done yet, or
the job done (completed, its day passed, after photos in, or the whole job
paid with no day ahead)."""
import uuid

from database import Booking, CompanyCamPhoto, CustomerPayment, Lead


def _lead(db, name, **kw):
    lead = Lead(id=str(uuid.uuid4()), contact_name=name, address="1 Test St", lat=29.9, lng=-95.6,
                deposit_status="paid", **kw)
    db.add(lead)
    db.commit()
    return lead


def test_paid_jobs_are_done_or_not_done_yet(db, monkeypatch):
    from api import leads as api
    deposit_only = _lead(db, "Deposit Only")
    booked_ahead = _lead(db, "Booked Ahead")
    db.add(Booking(token=str(uuid.uuid4()), lead_id=booked_ahead.id, date="2099-01-05", tier="signature", total_cents=100000))
    photos = _lead(db, "After Photos")
    db.add(CompanyCamPhoto(id=str(uuid.uuid4()), lead_id=photos.id, section="stain_after"))
    paid_whole = _lead(db, "Paid Whole Job")
    db.add(CustomerPayment(id=str(uuid.uuid4()), lead_id=paid_whole.id, kind="final", amount_cents=180000))
    db.commit()
    jobs = {j["contact_name"]: j for j in api.closed_jobs_map(user={"sub": "t", "role": "admin"})["jobs"]}
    assert jobs["Deposit Only"]["group"] == "paid"
    assert jobs["Booked Ahead"]["group"] == "paid" and jobs["Booked Ahead"]["job_date"] == "2099-01-05"
    assert jobs["After Photos"]["group"] == "done"
    assert jobs["Paid Whole Job"]["group"] == "done"
