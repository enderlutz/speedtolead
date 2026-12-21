"""Start my day / End my day at the storage unit, for day-rate workers.

Alan, 2026-12-20, two new workers on the HOA job: "first they go to the
storage unit every day and then they drive to their job site and then they
leave the job site at the end of day and then they arrive back to the
storage unit", paid "$180 bucks 7am-5pm". So their day is four stamps:

  1. Start my day   (storage unit, this module)
  2. I'm here       (the job, first before photo: api/job_visits.py)
  3. I'm leaving    (the job, check-out: api/job_visits.py)
  4. End my day     (storage unit, this module)

Each storage tap keeps the time and, when the phone gives it, where the
phone was. The pay is the day rate, not the hours; the taps are there so
the office can see a late start or an early finish against day_hours.
A tap is never refused for a missing or rough location: a worker with no
signal still gets their day, and the office sees "no location".

The storage unit's spot is a setting (system_config "storage_unit_latlng",
else the STORAGE_UNIT_LATLNG server variable, as "29.9,-95.6"), never in
this public repo. Without it, the office still sees
each tap's point, just not "at the storage unit".

The table lives here and is built by create_all, the same way as
services/crew_location.py (imported through api/worker_shift.py).
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import Column, Float, Index, Text, UniqueConstraint, func

from database import Base, User
from services.crew_location import meters_between, valid_point

HOUSTON = ZoneInfo("America/Chicago")
# Close enough to call it "at the storage unit": the lot plus phone drift.
AT_STORAGE_M = 300.0
DEFAULT_HOURS = "07:00-17:00"


class CrewDay(Base):
    __tablename__ = "crew_days"
    __table_args__ = (
        UniqueConstraint("username", "work_date", name="uq_crew_days_user_day"),
        Index("idx_crew_days_day", "work_date"),
    )

    id = Column(Text, primary_key=True)
    username = Column(Text, nullable=False)
    name = Column(Text, default="")
    work_date = Column(Text, nullable=False)      # YYYY-MM-DD, Houston
    start_at = Column(Text, default="")           # UTC ISO
    start_lat = Column(Float, nullable=True)
    start_lng = Column(Float, nullable=True)
    start_accuracy_m = Column(Float, nullable=True)
    start_distance_m = Column(Float, nullable=True)   # from the storage unit; None = unknown
    end_at = Column(Text, default="")
    end_lat = Column(Float, nullable=True)
    end_lng = Column(Float, nullable=True)
    end_accuracy_m = Column(Float, nullable=True)
    end_distance_m = Column(Float, nullable=True)
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


def parse_day_hours(text: str) -> tuple[int, int] | None:
    """ "07:00-17:00" -> (420, 1020) minutes after midnight; None if it isn't that."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*", text or "")
    if not m:
        return None
    a = int(m.group(1)) * 60 + int(m.group(2))
    b = int(m.group(3)) * 60 + int(m.group(4))
    if not (0 <= a < b <= 24 * 60) or int(m.group(2)) > 59 or int(m.group(4)) > 59:
        return None
    return a, b


def day_rates(db) -> dict[str, float]:
    """username (lower) -> day rate, for every day-rate worker."""
    return {u.username.lower(): float(u.day_rate or 0)
            for u in db.query(User).filter(User.day_rate > 0).all()}


def user_of(db, username: str) -> User | None:
    return db.query(User).filter(func.lower(User.username) == (username or "").lower()).first()


def is_day_rate(u: User | None) -> bool:
    return u is not None and float(getattr(u, "day_rate", 0) or 0) > 0


def hours_of(u: User | None) -> str:
    h = (getattr(u, "day_hours", "") or "").strip() if u is not None else ""
    return h if parse_day_hours(h) else DEFAULT_HOURS


def storage_point(db=None) -> tuple[float, float] | None:
    raw = ""
    if db is not None:
        from database import SystemConfig
        raw = (SystemConfig.get(db, "storage_unit_latlng", "") or "").strip()
    raw = raw or (os.environ.get("STORAGE_UNIT_LATLNG") or "").strip()
    try:
        lat_s, lng_s = raw.split(",")
        lat, lng = float(lat_s), float(lng_s)
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lng <= 180) or (lat == 0 and lng == 0):
        return None
    return lat, lng


def houston_day(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).astimezone(HOUSTON).strftime("%Y-%m-%d")


def _point(db, lat, lng, accuracy) -> tuple[float | None, float | None, float | None, float | None]:
    """(lat, lng, accuracy, distance from storage). All None when the phone
    gave nothing usable: the tap still counts."""
    if lat is None or lng is None:
        return None, None, None, None
    try:
        la, ln, acc = valid_point(lat, lng, accuracy)
    except ValueError:
        return None, None, None, None
    home = storage_point(db)
    dist = round(meters_between(la, ln, home[0], home[1]), 1) if home else None
    return la, ln, round(acc, 1), dist


def start(db, username: str, name: str, lat=None, lng=None, accuracy=None,
          now: datetime | None = None) -> CrewDay:
    """Start my day. The first tap of the day stands; tapping again changes
    nothing. Nothing is committed here."""
    now = now or datetime.now(timezone.utc)
    day = houston_day(now)
    row = db.query(CrewDay).filter(func.lower(CrewDay.username) == username.lower(),
                                   CrewDay.work_date == day).first()
    if row is not None and row.start_at:
        return row
    iso = now.isoformat()
    if row is None:
        row = CrewDay(id=str(uuid.uuid4()), username=username, work_date=day, created_at=iso)
        db.add(row)
    row.name = name or username
    row.start_at = iso
    row.start_lat, row.start_lng, row.start_accuracy_m, row.start_distance_m = _point(db, lat, lng, accuracy)
    row.updated_at = iso
    return row


def end(db, username: str, lat=None, lng=None, accuracy=None, now: datetime | None = None) -> CrewDay:
    """End my day. Needs a start today. Tapping again moves the end to the
    later tap (they came back for something). Nothing is committed here."""
    now = now or datetime.now(timezone.utc)
    day = houston_day(now)
    row = db.query(CrewDay).filter(func.lower(CrewDay.username) == username.lower(),
                                   CrewDay.work_date == day).first()
    if row is None or not row.start_at:
        raise ValueError("Tap Start my day first, at the storage unit.")
    iso = now.isoformat()
    row.end_at = iso
    row.end_lat, row.end_lng, row.end_accuracy_m, row.end_distance_m = _point(db, lat, lng, accuracy)
    row.updated_at = iso
    return row


def where(distance_m: float | None, lat: float | None) -> str:
    """Plain words for the office."""
    if lat is None:
        return "no location"
    if distance_m is None:
        return "location saved"
    if distance_m <= AT_STORAGE_M:
        return "at the storage unit"
    miles = distance_m / 1609.34
    return f"{miles:.1f} mi from the storage unit" if miles >= 0.1 else f"{round(distance_m)} m from the storage unit"


def _local_minutes(iso: str) -> int | None:
    try:
        d = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    d = d.astimezone(HOUSTON)
    return d.hour * 60 + d.minute


def _clock(iso: str) -> str:
    m = _local_minutes(iso)
    if m is None:
        return ""
    h, mm = divmod(m, 60)
    return f"{(h % 12) or 12}:{mm:02d} {'AM' if h < 12 else 'PM'}"


def as_dict(row: CrewDay | None, hours: str = DEFAULT_HOURS, office: bool = False) -> dict | None:
    """One day for the screens. late_min / early_min are against the
    worker's day hours. Points only for the office."""
    if row is None:
        return None
    a, b = parse_day_hours(hours) or parse_day_hours(DEFAULT_HOURS)
    s_min = _local_minutes(row.start_at) if row.start_at else None
    e_min = _local_minutes(row.end_at) if row.end_at else None
    out = {
        "work_date": row.work_date,
        "username": row.username,
        "name": row.name or row.username,
        "day_hours": hours,
        "start_at": row.start_at or "",
        "start_time": _clock(row.start_at) if row.start_at else "",
        "end_at": row.end_at or "",
        "end_time": _clock(row.end_at) if row.end_at else "",
        "late_min": max(0, s_min - a) if s_min is not None else 0,
        "early_min": max(0, b - e_min) if e_min is not None else 0,
    }
    if office:
        out.update({
            "start_where": where(row.start_distance_m, row.start_lat) if row.start_at else "",
            "end_where": where(row.end_distance_m, row.end_lat) if row.end_at else "",
            "start_map": f"https://maps.google.com/?q={row.start_lat},{row.start_lng}" if row.start_lat is not None else "",
            "end_map": f"https://maps.google.com/?q={row.end_lat},{row.end_lng}" if row.end_lat is not None else "",
        })
    return out
