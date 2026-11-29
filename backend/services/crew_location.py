"""Where a worker's phone was when they checked in or out of a job.

Alan, 2026-11-28: "turn on our workers' location". This is step 1 of the
crew location plan (docs/ideas/crew-location-app.md). We keep one point at
their first before photo of the day ("arrive") and one when they check out
("leave"). Points come only from live taps, never from a time they typed in
later, and only while they're working. distance_m is how far the phone was
from the customer's house, when the house has a map pin. Office-only:
workers never see each other's points.

The table lives here, not in database.py, and is built by create_all
because this module is imported before the app starts (through
api/job_visits.py).
"""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timezone

from sqlalchemy import Column, Float, Index, Text

from database import Base, Lead

KINDS = ("arrive", "leave")
# A phone fix worse than this tells us nothing about which house they were at.
MAX_ACCURACY_M = 2000.0
# Close enough to call it "at the job": a big lot plus phone GPS drift.
AT_JOB_M = 250.0


class CrewLocation(Base):
    __tablename__ = "crew_locations"
    __table_args__ = (Index("idx_crew_locations_lead_day", "lead_id", "work_date"),)

    id = Column(Text, primary_key=True)
    lead_id = Column(Text, nullable=False)
    username = Column(Text, nullable=False)
    work_date = Column(Text, nullable=False)      # YYYY-MM-DD, Houston
    kind = Column(Text, default="")               # arrive | leave
    lat = Column(Float, default=0.0)
    lng = Column(Float, default=0.0)
    accuracy_m = Column(Float, default=0.0)
    distance_m = Column(Float, nullable=True)     # from the customer's house; None = no pin
    at = Column(Text, default="")                 # when the phone took it, UTC ISO
    created_at = Column(Text, default="")


def meters_between(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def valid_point(lat, lng, accuracy) -> tuple[float, float, float]:
    try:
        la, ln, acc = float(lat), float(lng), float(accuracy or 0)
    except (TypeError, ValueError):
        raise ValueError("Location must be numbers")
    if not (-90 <= la <= 90 and -180 <= ln <= 180) or (la == 0 and ln == 0):
        raise ValueError("That isn't a real location")
    if acc < 0 or acc > MAX_ACCURACY_M:
        raise ValueError("The phone's location was too rough to use")
    return la, ln, acc


def record(db, lead_id: str, username: str, day: str, kind: str, lat, lng, accuracy) -> CrewLocation:
    """Save one point. A day keeps the FIRST arrive and the LAST leave per
    worker per job, so extra before photos don't move the arrival.
    Nothing is committed here."""
    if kind not in KINDS:
        raise ValueError("kind must be arrive or leave")
    la, ln, acc = valid_point(lat, lng, accuracy)
    lead = db.query(Lead).filter(Lead.id == lead_id).first()
    dist = None
    if lead is not None and (lead.lat or 0) and (lead.lng or 0):
        dist = round(meters_between(la, ln, float(lead.lat), float(lead.lng)), 1)
    now = datetime.now(timezone.utc).isoformat()
    row = (db.query(CrewLocation)
           .filter(CrewLocation.lead_id == lead_id, CrewLocation.username == username,
                   CrewLocation.work_date == day, CrewLocation.kind == kind).first())
    if row is not None and kind == "arrive":
        return row
    if row is None:
        row = CrewLocation(id=str(uuid.uuid4()), lead_id=lead_id, username=username, work_date=day,
                           kind=kind, created_at=now)
        db.add(row)
    row.lat, row.lng, row.accuracy_m, row.distance_m, row.at = la, ln, round(acc, 1), dist, now
    return row


def label(distance_m: float | None) -> str:
    """Plain words for the office: "at the job" or "0.8 mi away"."""
    if distance_m is None:
        return "location saved (house has no map pin)"
    if distance_m <= AT_JOB_M:
        return "at the job"
    miles = distance_m / 1609.34
    return f"{miles:.1f} mi away" if miles >= 0.1 else f"{round(distance_m)} m away"


def for_lead(db, lead_id: str) -> dict[tuple[str, str], dict]:
    """(username lower, day) -> {"arrive": {...}, "leave": {...}} for one job."""
    out: dict[tuple[str, str], dict] = {}
    for r in db.query(CrewLocation).filter(CrewLocation.lead_id == lead_id).all():
        out.setdefault((r.username.lower(), r.work_date), {})[r.kind] = {
            "distance_m": r.distance_m, "accuracy_m": r.accuracy_m, "at": r.at, "label": label(r.distance_m),
        }
    return out
