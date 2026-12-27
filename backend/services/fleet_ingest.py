"""Fleet event pipeline: save, check identity, process, reconcile.

Plan: docs/fleet-bouncie.md. Event shapes come from Bouncie's spec
(docs.bouncie.dev/openapi.json, read 2026-11-29). Every event has eventType,
imei and vin. The trip events also carry transactionId:
  connect / disconnect   {timestamp, timeZone, latitude, longitude}
  battery                {timestamp, value: normal|low|critical}
  mil                    {timestamp, value: "ON", codes}
  vinChange              {timestamp, timeZone, oldVin, newVin}
  tripStart  start       {timestamp, timeZone, odometer}
  tripData   data[]      {timestamp, speed (mph), gps{lat, lon, heading}, fuelLevelInput}
  tripMetrics metrics    {timestamp, tripTime s, tripDistance mi, totalIdlingTime s,
                          maxSpeed mph, averageDriveSpeed mph, hardBrakingCounts,
                          hardAccelerationCounts}
  tripEnd    end         {timestamp, timeZone, odometer, fuelConsumed gal}
  applicationGeozone / userGeozone  geozone{id, name, event ENTER|EXIT, timestamp, location}
The spec doesn't give a timestamp FORMAT. parse_ts accepts ISO strings and
epoch seconds or milliseconds. Check it against the first live events.

The rules this file enforces:
1. A webhook is saved before we answer it. Processing happens afterwards.
2. An identical payload is stored once (Bouncie sends the same trip data on two
   streams). Positions are unique per (trip, time, lat, lng).
3. The device's IMEI plus the time picks the assignment, and so the vehicle.
   No assignment, a VIN that doesn't match the assigned vehicle, or a disabled
   vehicle means the event is QUARANTINED. It is never guessed onto a truck.
4. is_test is copied from the vehicle onto every row. Only classify_vehicle
   (an admin saying "this is a company truck" or "this is a test") rewrites it.
5. An older point never overwrites a newer last position.
6. Problems go through services/fleet_issues.py: one issue per real problem.

Seen live (2026-12-26): timestamps are ISO with Z. The field is "timezone", not
"timeZone", and there's no heading. Fuel comes in tripData as fuelLevelInput
about every 9th point. tripStart lists reportedPids: what this truck's computer
can answer. Polylines are precision 5 (they match the raw points).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from database import SystemConfig
from services import bouncie_client as bc
from services import fleet_issues as issues
from services.fleet_models import (
    FleetAudit, FleetDeviceAssignment, FleetDriver, FleetEvent, FleetIssue, FleetPosition, FleetTrip, FleetTripPlace, FleetVehicle,
)

logger = logging.getLogger(__name__)

HOUSTON = ZoneInfo("America/Chicago")
MAX_BODY_BYTES = 2_000_000          # trip data buffered through a dead zone can arrive in one big batch
EVENT_TYPES = {"connect", "disconnect", "battery", "mil", "vinChange", "tripStart", "tripData",
               "tripMetrics", "tripEnd", "applicationGeozone", "userGeozone"}
MAX_ATTEMPTS = 5
FRESH_POSITION = timedelta(minutes=10)
FRESH_SPEED = timedelta(minutes=2)
FIRST_ASSIGNMENT_START = "2000-01-01T00:00:00+00:00"
CFG_INVENTORY = "fleet_inventory_json"
CFG_SYNC = "fleet_sync_status"       # {inventory_at, trips_at, started_at, finished_at, error, result}
SYNC_COOLDOWN = timedelta(seconds=60)
IDLE_AFTER = timedelta(minutes=3)    # engine on, not moving this long = idling

# One worker at a time in this process. Two webhooks landing together used to
# be able to pick up the same waiting event.
_process_lock = threading.Lock()
_sync_lock = threading.Lock()
VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")

# Feature flags (SystemConfig "1"/"0"). Turning one off is how we roll back.
FLAGS = {
    "fleet_ingest": "1",            # process saved webhook events
    "fleet_ui": "1",                # Fleet page (admin only either way)
    "fleet_job_matching": "0",      # phase 4: not built yet
    "fleet_payroll_review": "0",    # phase 5: not built yet
}


def flag(db, name: str) -> bool:
    return SystemConfig.get(db, name, FLAGS.get(name, "0")) == "1"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_ts(v) -> str:
    """Bouncie timestamp -> UTC ISO string, or "" if it can't be read."""
    if v is None or v == "":
        return ""
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"\d{9,13}(\.\d+)?", v)):
            n = float(v)
            if n > 1e12:
                n /= 1000.0
            return _iso(datetime.fromtimestamp(n, tz=timezone.utc))
        s = str(v).strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return _iso(dt)
    except (ValueError, OverflowError, OSError):
        return ""


def _dt(iso: str) -> datetime | None:
    return datetime.fromisoformat(iso) if iso else None


def audit(db, who: str, action: str, detail: str = "") -> None:
    db.add(FleetAudit(id=str(uuid.uuid4()), at=_iso(_now()), who=who or "", action=action, detail=detail[:2000]))


# ── webhook check + save ──────────────────────────────────────────────

def check_webhook_auth(authorization: str | None, x_bouncie: str | None) -> tuple[bool, str]:
    key = bc.config()["webhook_key"]
    if not key:
        return False, "webhook key not set on the server"
    a, b = (authorization or "").strip(), (x_bouncie or "").strip()
    if a and b and not hmac.compare_digest(a, b):
        return False, "Authorization and X-Bouncie-Authorization disagree"
    got = a or b
    if not got:
        return False, "no Authorization header"
    if not hmac.compare_digest(got.encode(), key.encode()):
        return False, "wrong webhook key"
    return True, ""


_TS_PATH = {
    "connect": ("connect", "timestamp"), "disconnect": ("disconnect", "timestamp"),
    "battery": ("battery", "timestamp"), "mil": ("mil", "timestamp"),
    "vinChange": ("vinChange", "timestamp"), "tripStart": ("start", "timestamp"),
    "tripMetrics": ("metrics", "timestamp"), "tripEnd": ("end", "timestamp"),
    "applicationGeozone": ("geozone", "timestamp"), "userGeozone": ("geozone", "timestamp"),
}


def observed_at(p: dict) -> str:
    et = p.get("eventType")
    if et == "tripData":
        stamps = [parse_ts(x.get("timestamp")) for x in (p.get("data") or []) if isinstance(x, dict)]
        stamps = [s for s in stamps if s]
        return min(stamps) if stamps else ""
    path = _TS_PATH.get(et)
    if not path:
        return ""
    obj = p.get(path[0]) or {}
    return parse_ts(obj.get(path[1])) if isinstance(obj, dict) else ""


def validate_payload(p) -> str:
    """Empty string = OK, otherwise why it's rejected."""
    if not isinstance(p, dict):
        return "payload is not a JSON object"
    if p.get("eventType") not in EVENT_TYPES:
        return f"unknown eventType {str(p.get('eventType'))[:40]!r}"
    if not isinstance(p.get("imei"), str) or not p["imei"].strip():
        return "missing imei"
    if p["eventType"] == "tripData" and not isinstance(p.get("data"), list):
        return "tripData without a data list"
    if p["eventType"].startswith("trip") and not p.get("transactionId"):
        return "trip event without transactionId"
    return ""


def dedup_key(p: dict) -> str:
    """The same payload delivered twice gets the same key. transactionId alone is
    not enough, because one trip sends many tripData batches."""
    return hashlib.sha256(json.dumps(p, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def store_event(db, p: dict, source: str = "webhook") -> tuple[FleetEvent | None, bool]:
    """Save one event. Returns (event, duplicate). Commits."""
    key = dedup_key(p)
    if db.query(FleetEvent.id).filter(FleetEvent.dedup_key == key).first():
        return None, True
    ev = FleetEvent(
        id=str(uuid.uuid4()), dedup_key=key, source=source, event_type=p.get("eventType", ""),
        imei=str(p.get("imei") or "").strip(), vin=str(p.get("vin") or "").strip().upper(),
        transaction_id=str(p.get("transactionId") or ""), observed_at=observed_at(p) or _iso(_now()),
        received_at=_iso(_now()), payload_json=json.dumps(p, separators=(",", ":")), status="pending",
    )
    db.add(ev)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None, True
    return ev, False


# ── identity ──────────────────────────────────────────────────────────

def assignment_at(db, imei: str, at_iso: str) -> FleetDeviceAssignment | None:
    rows = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.imei == imei)
            .order_by(FleetDeviceAssignment.start_at.desc()).all())
    at = _dt(at_iso) or _now()
    for a in rows:
        if _dt(a.start_at) <= at and (a.end_at is None or at < _dt(a.end_at)):
            return a
    return None


def resolve(db, imei: str, vin: str, at_iso: str):
    """-> (vehicle, assignment, quarantine_reason). The reason is "" when it's clean."""
    a = assignment_at(db, imei, at_iso)
    if a is None:
        return None, None, "unknown_device"
    v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first()
    if v is None:
        return None, a, "assignment_without_vehicle"
    if vin and v.vin and vin.upper() != v.vin.upper():
        return v, a, "vin_mismatch"
    if not v.enabled:
        return v, a, "vehicle_disabled"
    return v, a, ""


# ── processing ────────────────────────────────────────────────────────

def _trip(db, ev: FleetEvent, v: FleetVehicle, a: FleetDeviceAssignment) -> FleetTrip:
    t = db.query(FleetTrip).filter(FleetTrip.transaction_id == ev.transaction_id).first()
    now = _iso(_now())
    if t is None:
        t = FleetTrip(id=str(uuid.uuid4()), transaction_id=ev.transaction_id, imei=ev.imei, vin=ev.vin,
                      vehicle_id=v.id, assignment_id=a.id, is_test=(v.mode == "test"), status="open",
                      source="webhook", created_at=now)
        db.add(t)
        db.flush()
    elif t.source == "rest":
        t.source = "both"
    t.updated_at = now
    return t


def _num(x):
    try:
        return float(x) if x is not None and x != "" else None
    except (TypeError, ValueError):
        return None


def _keep(new, old):
    """The new number, or the old one when Bouncie left it out."""
    n = _num(new)
    return old if n is None else n


def _tracker_not_set_up(db, imei: str, at: str) -> None:
    issues.observe(db, "device_setup", f"Tracker …{imei[-4:]} isn't set up",
                   "Bouncie is sending data for it, but nobody has said which truck it's in. Its data is on hold.",
                   imei=imei, at=at, obs=at[:10])


def _tracker_moved(db, imei: str, vin: str, v: FleetVehicle | None, at: str) -> None:
    issues.observe(db, "vin_change", f"Tracker …{imei[-4:]} is reporting a different truck",
                   f"It now shows VIN …{(vin or 'unknown')[-5:]}"
                   + (f", but it's set up in {v.label} (…{v.vin[-5:]})." if v else ".")
                   + " New data is on hold and nothing was moved.", imei=imei, at=at, obs=at[:10])


def _set_odometer(v: FleetVehicle, miles, at: str) -> None:
    m = _num(miles)
    if m is None or m <= 0:
        return
    if v.odometer_mi is not None and m < v.odometer_mi - 0.5:
        return  # never goes backwards; a manual reading or a bad value wins
    if v.odometer_at and at and at < v.odometer_at:
        return
    v.odometer_mi, v.odometer_source, v.odometer_at = round(m, 1), "bouncie", at


def _set_position(v: FleetVehicle, at: str, lat, lng, heading=None, speed=None, address: str | None = None) -> None:
    la, ln = _num(lat), _num(lng)
    if la is None or ln is None or (la == 0 and ln == 0):
        return
    if v.last_seen_at and at <= v.last_seen_at:
        return
    v.last_lat, v.last_lng, v.last_seen_at = la, ln, at
    v.last_heading = _num(heading)
    v.last_speed_mph = _num(speed)
    # A new spot without an address must not keep the old spot's address.
    v.last_address = address or ""


def process_event(db, ev: FleetEvent) -> None:
    p = json.loads(ev.payload_json or "{}")
    et = ev.event_type
    v, a, reason = resolve(db, ev.imei, ev.vin, ev.observed_at)

    if et == "vinChange":
        d = p.get("vinChange") or {}
        new_vin = str(d.get("newVin") or "").upper()
        if v is None or new_vin != v.vin:
            _tracker_moved(db, ev.imei, new_vin, v, ev.observed_at)

    if reason:
        ev.status, ev.reason = "quarantined", reason
        ev.vehicle_id = v.id if v else None
        ev.assignment_id = a.id if a else None
        if reason == "unknown_device":
            _tracker_not_set_up(db, ev.imei, ev.observed_at)
        elif reason == "vin_mismatch":
            _tracker_moved(db, ev.imei, ev.vin, v, ev.observed_at)
        ev.processed_at = _iso(_now())
        return

    ev.vehicle_id, ev.assignment_id, ev.is_test = v.id, a.id, (v.mode == "test")
    at = ev.observed_at

    if et in ("connect", "disconnect"):
        d = p.get(et) or {}
        _set_position(v, at, d.get("latitude"), d.get("longitude"))
        if et == "connect":
            issues.power_back(db, v, at, ev.imei)
        elif not v.last_seen_at or at >= v.last_seen_at:
            # One unplug can arrive twice (live, and again after it's plugged back in).
            issues.observe(db, "unplugged", "Tracker lost power", "It was unplugged, or the truck's battery was cut off.",
                           v, ev.imei, at=at, obs=at[:13])
    elif et == "battery":
        issues.battery(db, v, str((p.get("battery") or {}).get("value") or ""), at, ev.imei)
    elif et == "mil":
        d = p.get("mil") or {}
        if str(d.get("value") or "").upper() == "ON":
            issues.engine_on(db, v, d.get("codes"), at, ev.imei)
        elif str(d.get("value") or "").upper() == "OFF":     # not in Bouncie's docs, but plain enough
            issues.engine_off(db, v, at)
    elif et == "tripStart":
        t = _trip(db, ev, v, a)
        d = p.get("start") or {}
        t.start_at = parse_ts(d.get("timestamp")) or t.start_at
        t.time_zone = d.get("timeZone") or d.get("timezone") or t.time_zone
        t.start_odometer = _num(d.get("odometer")) if t.start_odometer is None else t.start_odometer
        _set_odometer(v, d.get("odometer"), at)
        v.is_running = True if not v.last_seen_at or at >= v.last_seen_at else v.is_running
        if isinstance(d.get("reportedPids"), list):
            issues.live(db, v.id).reported_json = json.dumps(sorted(str(x) for x in d["reportedPids"])[:60])
        issues.power_back(db, v, at, ev.imei)
    elif et == "tripData":
        t = _trip(db, ev, v, a)
        have = {(r.at, r.lat, r.lng) for r in db.query(FleetPosition.at, FleetPosition.lat, FleetPosition.lng)
                .filter(FleetPosition.transaction_id == ev.transaction_id).all()}
        for pt in p.get("data") or []:
            if not isinstance(pt, dict):
                continue
            ts = parse_ts(pt.get("timestamp"))
            if pt.get("fuelLevelInput") is not None:
                issues.fuel(db, v, pt["fuelLevelInput"], ts, ev.imei)
            g = pt.get("gps") or {}
            la, ln = _num(g.get("lat")), _num(g.get("lon"))
            if not ts or la is None or ln is None or (la == 0 and ln == 0):
                continue
            if (ts, la, ln) in have:
                continue
            have.add((ts, la, ln))
            db.add(FleetPosition(id=str(uuid.uuid4()), transaction_id=ev.transaction_id, imei=ev.imei,
                                 vehicle_id=v.id, is_test=(v.mode == "test"), at=ts, lat=la, lng=ln,
                                 speed_mph=_num(pt.get("speed")), heading=_num(g.get("heading"))))
            _set_position(v, ts, la, ln, g.get("heading"), pt.get("speed"))
            if not t.start_at:          # tripStart not here yet; tripStart overwrites it when it lands
                t.start_at = ts
    elif et == "tripMetrics":
        t = _trip(db, ev, v, a)
        m = p.get("metrics") or {}
        if not (t.reconciled_at and t.status == "ended"):     # Bouncie's finished trip already has the last word
            for col, key in (("duration_s", "tripTime"), ("distance_mi", "tripDistance"), ("idle_s", "totalIdlingTime"),
                             ("max_mph", "maxSpeed"), ("avg_mph", "averageDriveSpeed")):
                setattr(t, col, _keep(m.get(key), getattr(t, col)))
            for col, key in (("hard_braking", "hardBrakingCounts"), ("hard_accel", "hardAccelerationCounts")):
                n = _num(m.get(key))
                setattr(t, col, int(n) if n is not None else getattr(t, col))
    elif et == "tripEnd":
        t = _trip(db, ev, v, a)
        d = p.get("end") or {}
        if not t.reconciled_at:
            t.end_at = parse_ts(d.get("timestamp")) or t.end_at
            t.time_zone = t.time_zone or d.get("timeZone") or d.get("timezone") or ""
            t.end_odometer = _keep(d.get("odometer"), t.end_odometer)
            t.fuel_gal = _keep(d.get("fuelConsumed"), t.fuel_gal)
        t.status = "ended"
        _set_odometer(v, d.get("odometer"), at)
        if not v.last_seen_at or at >= v.last_seen_at:
            v.is_running = False
            v.last_speed_mph = 0.0
    # Geo-zone events are saved and marked done. Phase 4 (job matching) reads them.

    v.updated_at = _iso(_now())
    ev.status, ev.reason, ev.processed_at = "processed", "", _iso(_now())


def process_pending(db, limit: int = 500) -> dict:
    if not flag(db, "fleet_ingest"):
        return {"paused": True}
    with _process_lock:
        return _process_pending(db, limit)


def _process_pending(db, limit: int) -> dict:
    rows = (db.query(FleetEvent).filter(FleetEvent.status.in_(("pending", "error")),
                                        FleetEvent.attempts < MAX_ATTEMPTS)
            .order_by(FleetEvent.observed_at.asc()).limit(limit).all())
    done = quarantined = failed = 0
    for ev_id in [r.id for r in rows]:
        ev = db.query(FleetEvent).filter(FleetEvent.id == ev_id).first()
        if ev is None:
            continue
        try:
            ev.attempts = (ev.attempts or 0) + 1
            process_event(db, ev)
            db.commit()
            if ev.status == "quarantined":
                quarantined += 1
            else:
                done += 1
        except Exception as e:  # one bad event must not stop the rest
            db.rollback()
            ev = db.query(FleetEvent).filter(FleetEvent.id == ev_id).first()
            if ev is not None:
                ev.attempts = (ev.attempts or 0) + 1       # the rollback undid the count above
                ev.status, ev.reason = "error", f"{type(e).__name__}: {e}"[:300]
                db.commit()
            failed += 1
            logger.exception("Fleet event failed")
    return {"processed": done, "quarantined": quarantined, "failed": failed}


def requeue_quarantined(db, imei: str | None = None) -> int:
    q = db.query(FleetEvent).filter(FleetEvent.status == "quarantined")
    if imei:
        q = q.filter(FleetEvent.imei == imei)
    n = 0
    for ev in q.all():
        ev.status, ev.attempts = "pending", 0
        n += 1
    db.commit()
    return n


# ── admin actions ─────────────────────────────────────────────────────

def _clean_vin(vin: str) -> str:
    v = (vin or "").strip().upper()
    if not VIN_RE.match(v):
        raise ValueError("That isn't a valid 17-character VIN")
    return v


def inventory(db) -> list[dict]:
    try:
        return json.loads(SystemConfig.get(db, CFG_INVENTORY, "[]") or "[]")
    except ValueError:
        return []


def inventory_vin(db, imei: str) -> str:
    for d in inventory(db):
        if d.get("imei") == imei:
            return (d.get("vin") or "").upper()
    return ""


def setup_device(db, who: str, imei: str, vin: str, label: str, mode: str,
                 start_at: str = "", make: str = "", model: str = "", year=None) -> FleetVehicle:
    """First-time setup of a device that has no assignment yet. The inventory
    has to show this IMEI reporting this VIN."""
    if mode not in ("test", "business"):
        raise ValueError("mode must be test or business")
    vin = _clean_vin(vin)
    if inventory_vin(db, imei) != vin:
        raise ValueError("Bouncie doesn't show this device reporting that VIN. Refresh the vehicle list first.")
    if db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.imei == imei).first():
        raise ValueError("This device is already set up. Use 'Confirm move' to move it to another truck.")
    v = db.query(FleetVehicle).filter(FleetVehicle.vin == vin).first()
    now = _iso(_now())
    if v is None:
        v = FleetVehicle(id=str(uuid.uuid4()), vin=vin, label=label.strip() or "Truck", mode=mode, enabled=True,
                         make=make, model=model, year=year, created_at=now, updated_at=now)
        db.add(v)
        db.flush()
    start = parse_ts(start_at) if start_at else FIRST_ASSIGNMENT_START
    db.add(FleetDeviceAssignment(id=str(uuid.uuid4()), imei=imei, vehicle_id=v.id, start_at=start,
                                 verified_vin=vin, confirmed_by=who, confirmed_at=now, note="first setup"))
    issues.clear(db, "device_setup", imei=imei, how="system", detail=f"Set up in {v.label}.")
    audit(db, who, "setup_device", f"imei=…{imei[-4:]} vin={vin} label={v.label} mode={mode} start={start}")
    db.commit()
    requeue_quarantined(db, imei)
    process_pending(db)
    return v


def confirm_transfer(db, who: str, imei: str, new_vin: str, effective_at: str, label: str,
                     make: str = "", model: str = "", year=None) -> FleetVehicle:
    """The device was moved to another truck. Close the old assignment at the
    real move time and open one on the new vehicle (business, with reporting
    still OFF). Old trips stay on the old vehicle."""
    new_vin = _clean_vin(new_vin)
    eff = parse_ts(effective_at)
    if not eff:
        raise ValueError("Give the time the device was actually moved")
    if _dt(eff) > _now() + timedelta(minutes=5):
        raise ValueError("The move time can't be in the future")
    cur = assignment_at(db, imei, _iso(_now()))
    if cur is None:
        raise ValueError("This device has no current assignment. Use first setup instead.")
    if _dt(eff) <= _dt(cur.start_at):
        raise ValueError("The move time has to be after the current assignment started")
    old = db.query(FleetVehicle).filter(FleetVehicle.id == cur.vehicle_id).first()
    if old and old.vin == new_vin:
        raise ValueError("That's the VIN of the truck the device is already in")
    if inventory_vin(db, imei) != new_vin:
        raise ValueError("Bouncie doesn't show this device reporting that VIN yet. "
                         "Drive the truck a few minutes, refresh the vehicle list, then confirm.")
    later = (db.query(FleetEvent).filter(FleetEvent.imei == imei, FleetEvent.status == "processed",
                                         FleetEvent.observed_at >= eff, FleetEvent.vehicle_id == cur.vehicle_id).count())
    if later:
        raise ValueError(f"{later} event(s) after that time already belong to {old.label if old else 'the old truck'}. "
                         "Pick the real move time (check the last trip of the old truck).")
    now = _iso(_now())
    cur.end_at = eff
    v = db.query(FleetVehicle).filter(FleetVehicle.vin == new_vin).first()
    if v is None:
        v = FleetVehicle(id=str(uuid.uuid4()), vin=new_vin, label=label.strip() or "Company truck", mode="business",
                         enabled=True, make=make, model=model, year=year, created_at=now, updated_at=now)
        db.add(v)
        db.flush()
    db.add(FleetDeviceAssignment(id=str(uuid.uuid4()), imei=imei, vehicle_id=v.id, start_at=eff,
                                 verified_vin=new_vin, confirmed_by=who, confirmed_at=now, note="moved"))
    for kind in ("vin_change", "device_setup"):
        issues.clear(db, kind, imei=imei, how="system", detail=f"Move to {v.label} confirmed.")
    audit(db, who, "confirm_transfer",
          f"imei=…{imei[-4:]} from={old.vin if old else '?'} to={new_vin} effective={eff}")
    db.commit()
    requeue_quarantined(db, imei)
    process_pending(db)
    return v


def approve_reporting(db, who: str, vehicle_id: str, from_iso: str) -> FleetVehicle:
    v = db.query(FleetVehicle).filter(FleetVehicle.id == vehicle_id).first()
    if v is None:
        raise ValueError("No such vehicle")
    if v.mode != "business":
        raise ValueError("Test vehicles never report to the business")
    start = parse_ts(from_iso)
    if not start:
        raise ValueError("Give the date and time business reporting starts")
    first = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.vehicle_id == v.id)
             .order_by(FleetDeviceAssignment.start_at.asc()).first())
    if first is not None and start < first.start_at:
        raise ValueError("Reporting can't start before the device was in this truck")
    v.reporting_from, v.reporting_approved_by, v.updated_at = start, who, _iso(_now())
    audit(db, who, "approve_reporting", f"vehicle={v.label} vin={v.vin} from={start}")
    db.commit()
    return v


def stop_reporting(db, who: str, vehicle_id: str) -> FleetVehicle:
    v = db.query(FleetVehicle).filter(FleetVehicle.id == vehicle_id).first()
    if v is None:
        raise ValueError("No such vehicle")
    v.reporting_from = ""
    audit(db, who, "stop_reporting", f"vehicle={v.label}")
    db.commit()
    return v


def classify_vehicle(db, who: str, vehicle_id: str, mode: str, from_iso: str = "") -> dict:
    """An admin says what a truck is: a company truck (its trips count) or a
    test. This is the one place saved trips change sides, for a truck that was
    set up as the wrong kind. For a company truck, counting starts at from_iso, or
    at its first trip when that's blank. Trips from before that stay test."""
    if mode not in ("business", "test"):
        raise ValueError("Pick company truck or test")
    v = db.query(FleetVehicle).filter(FleetVehicle.id == vehicle_id).first()
    if v is None:
        raise LookupError("No such truck")
    start = ""
    if mode == "business":
        start = parse_ts(from_iso) if from_iso else ""
        if from_iso and not start:
            raise ValueError("That start time can't be read")
        if start and _dt(start) > _now():
            raise ValueError("The start time can't be in the future")
        if not start:
            first = (db.query(FleetTrip.start_at).filter(FleetTrip.vehicle_id == v.id, FleetTrip.start_at != "")
                     .order_by(FleetTrip.start_at).first())
            start = first[0] if first else _iso(_now())
    was = f"{v.mode}, counting from {v.reporting_from or 'never'}"
    counts = {}
    for name, model, at in (("trips", FleetTrip, FleetTrip.start_at), ("points", FleetPosition, FleetPosition.at),
                            ("events", FleetEvent, FleetEvent.observed_at)):
        q = db.query(model).filter(model.vehicle_id == v.id)
        if mode == "business":
            q = q.filter(at >= start)
        counts[name] = q.update({model.is_test: mode == "test"}, synchronize_session=False)
    db.query(FleetIssue).filter(FleetIssue.vehicle_id == v.id).update({FleetIssue.is_test: mode == "test"},
                                                                     synchronize_session=False)
    v.mode, v.reporting_from = mode, start
    v.reporting_approved_by, v.updated_at = (who if start else ""), _iso(_now())
    audit(db, who, "classify_vehicle", f"{v.label} …{v.vin[-5:]}: {was} -> {mode}, counting from {start or 'never'} "
                                       f"({counts['trips']} trips, {counts['points']} points)")
    db.commit()
    return {"trips": counts["trips"], "from": start}


def set_driver(db, who: str, vehicle_id: str, name: str) -> None:
    """Who normally drives it, from now on. The old name keeps its dates."""
    if db.query(FleetVehicle.id).filter(FleetVehicle.id == vehicle_id).first() is None:
        raise LookupError("No such truck")
    name, now = (name or "").strip()[:80], _iso(_now())
    cur = db.query(FleetDriver).filter(FleetDriver.vehicle_id == vehicle_id, FleetDriver.end_at.is_(None)).first()
    if cur is not None and cur.name == name:
        return
    if cur is not None:
        cur.end_at = now
    if name:
        db.add(FleetDriver(id=str(uuid.uuid4()), vehicle_id=vehicle_id, name=name, start_at=now, end_at=None, set_by=who))
    audit(db, who, "set_driver", f"{vehicle_id[:8]}: {cur.name if cur else 'nobody'} -> {name or 'nobody'}")
    db.commit()


def set_availability(db, who: str, vehicle_id: str, state: str, note: str = "") -> None:
    """Ready to send out, or on hold. Always a person's call, never worked out from data."""
    if state not in ("", "ready", "hold"):
        raise ValueError("Pick ready or hold")
    if db.query(FleetVehicle.id).filter(FleetVehicle.id == vehicle_id).first() is None:
        raise LookupError("No such truck")
    row = issues.live(db, vehicle_id)
    row.availability, row.availability_note = state, (note or "").strip()[:300]
    row.availability_by, row.availability_at = (who, _iso(_now())) if state else ("", "")
    audit(db, who, "set_availability", f"{vehicle_id[:8]}: {state or 'undecided'} {row.availability_note}")
    db.commit()


def business_trips_query(db):
    """The ONLY way business reports should read trips: not test, the vehicle is
    in business mode, and the trip is on or after the approved start."""
    q = (db.query(FleetTrip).join(FleetVehicle, FleetVehicle.id == FleetTrip.vehicle_id)
         .filter(FleetTrip.is_test.is_(False), FleetVehicle.mode == "business", FleetVehicle.reporting_from != "",
                 FleetTrip.start_at >= FleetVehicle.reporting_from))
    return q


# ── REST sync ─────────────────────────────────────────────────────────

def sync_inventory(db) -> list[dict]:
    raw = bc.list_vehicles(db)
    now = _iso(_now())
    keep = []
    for r in raw:
        model, stats = r.get("model") or {}, r.get("stats") or {}
        imei, vin = str(r.get("imei") or ""), str(r.get("vin") or "").upper()
        at = parse_ts(stats.get("lastUpdated"))
        if not imei:
            continue
        keep.append({"imei": imei, "vin": vin, "nickname": " ".join(str(r.get("nickName") or "").split()),
                     "make": model.get("make") or "", "model": model.get("name") or "", "year": model.get("year"),
                     "engine": r.get("standardEngine") or "", "last_updated": at, "shared": True, "seen_at": now})
        issues.clear(db, "not_shared", imei=imei, detail="Bouncie is sharing it again.")
        a = assignment_at(db, imei, now)
        v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
        if v is None:
            _tracker_not_set_up(db, imei, now)
            continue
        if vin and v.vin and vin != v.vin:
            _tracker_moved(db, imei, vin, v, now)
            continue
        issues.clear(db, "vin_change", imei=imei, detail=f"It's reporting {v.label} again.")
        _read_stats(db, v, imei, stats, at)
        v.make = v.make or model.get("make") or ""
        v.model = v.model or model.get("name") or ""
        v.year = v.year or model.get("year")
        v.nickname = keep[-1]["nickname"] or v.nickname
    # A tracker that drops off Bouncie's list stays on ours, marked. Truck 002
    # went unnoticed for days because nothing said it was missing.
    listed = {d["imei"] for d in keep}
    for d in inventory(db):
        if d.get("imei") and d["imei"] not in listed:
            keep.append({**d, "shared": False})
            a = assignment_at(db, d["imei"], now)
            v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
            if v is not None:
                issues.observe(db, "not_shared", f"Bouncie stopped sharing {v.label}",
                               f"Tracker …{d['imei'][-4:]} isn't in the list Bouncie sends us, so nothing new can arrive.",
                               imei=d["imei"], at=now, obs=now[:10])
    SystemConfig.set(db, CFG_INVENTORY, json.dumps(keep))
    _sync_status(db, inventory_at=now)
    db.commit()
    return [d for d in keep if d["shared"]]


def _read_stats(db, v: FleetVehicle, imei: str, stats: dict, at: str) -> None:
    """Bouncie's current reading of one truck. A part it leaves out is left alone."""
    loc = stats.get("location") or {}
    if at:
        _set_position(v, at, loc.get("lat"), loc.get("lon"), loc.get("heading"), stats.get("speed"), loc.get("address"))
        la, ln = _num(loc.get("lat")), _num(loc.get("lon"))
        if (loc.get("address") and la is not None and ln is not None and v.last_lat is not None
                and abs(la - v.last_lat) < 0.0015 and abs(ln - v.last_lng) < 0.0015):
            v.last_address = loc["address"]          # same spot (within about 150 m): the address fits
            _name_trip_end(db, v, loc["address"], at)
        if not v.last_seen_at or at >= v.last_seen_at:
            v.is_running = stats.get("isRunning")
        issues.fuel(db, v, stats.get("fuelLevel"), at, imei)
    _set_odometer(v, stats.get("odometer"), at or _iso(_now()))
    mil = stats.get("mil") or {}
    mil_at = parse_ts(mil.get("lastUpdated")) or at
    if mil_at and mil.get("milOn") is False:
        issues.engine_off(db, v, mil_at)
    elif mil_at and mil.get("milOn") is True:
        # The list is often empty while the light is on. That isn't "no codes".
        issues.engine_on(db, v, mil.get("qualifiedDtcList"), mil_at, imei)
    batt = mil.get("battery") or stats.get("battery") or {}
    if batt.get("status"):
        issues.battery(db, v, batt["status"], parse_ts(batt.get("lastUpdated")) or at, imei)


def _name_trip_end(db, v: FleetVehicle, address: str, at: str) -> None:
    """Save the address on the trip that just ended there, if the truck hasn't moved since."""
    t = (db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id).order_by(FleetTrip.start_at.desc()).first())
    if t is None or t.status != "ended" or not t.end_at or abs((_dt(at) - _dt(t.end_at)).total_seconds()) > 300:
        return
    if db.query(FleetTripPlace).filter(FleetTripPlace.trip_id == t.id).first() is None:
        db.add(FleetTripPlace(trip_id=t.id, end_address=address[:300], at=at))
        db.flush()


def _save_trip(db, t: dict, imei: str, v: FleetVehicle, a: FleetDeviceAssignment) -> bool:
    """One finished trip from Bouncie. Returns True when it's new. Bouncie's numbers
    win, but a number it leaves out never wipes one we have."""
    txn, now = str(t.get("transactionId") or ""), _iso(_now())
    start, end = parse_ts(t.get("startTime")), parse_ts(t.get("endTime"))
    trip = db.query(FleetTrip).filter(FleetTrip.transaction_id == txn).first()
    created = trip is None
    if created:
        trip = FleetTrip(id=str(uuid.uuid4()), transaction_id=txn, imei=imei, vin=v.vin, vehicle_id=v.id, assignment_id=a.id,
                         is_test=(v.mode == "test"),
                         source="rest", status="open", start_at=start, created_at=now)
        try:
            with db.begin_nested():
                db.add(trip)
        except IntegrityError:       # the webhook saved it first
            trip, created = db.query(FleetTrip).filter(FleetTrip.transaction_id == txn).one(), False
    if not created and trip.source == "webhook":
        trip.source = "both"
    trip.start_at, trip.end_at = start or trip.start_at, end or trip.end_at
    trip.status = "ended" if end else trip.status
    trip.time_zone = t.get("timeZone") or trip.time_zone
    for col, key in (("distance_mi", "distance"), ("idle_s", "totalIdleDuration"), ("max_mph", "maxSpeed"),
                     ("avg_mph", "averageSpeed"), ("fuel_gal", "fuelConsumed"), ("start_odometer", "startOdometer"),
                     ("end_odometer", "endOdometer")):
        setattr(trip, col, _keep(t.get(key), getattr(trip, col)))
    for col, key in (("hard_braking", "hardBrakingCount"), ("hard_accel", "hardAccelerationCount")):
        n = _num(t.get(key))
        setattr(trip, col, int(n) if n is not None else getattr(trip, col))
    if start and end:
        trip.duration_s = (_dt(end) - _dt(start)).total_seconds()
    trip.gps_polyline = t.get("gps") or trip.gps_polyline
    trip.reconciled_at = trip.updated_at = now
    return created


def reconcile_trips(db, days: int = 3) -> dict:
    """Match finished trips against GET /v1/trips. REST is the final word on a
    trip's numbers. Also notices when a truck's live updates stopped arriving."""
    now = _now()
    since = now - timedelta(days=days)
    row = bc.integration(db)
    seen = created = unmatched = 0
    for imei in sorted({a.imei for a in db.query(FleetDeviceAssignment).all()}):
        silent: dict[str, str] = {}      # vehicle id -> end of its newest trip that no webhook ever mentioned
        for t in bc.list_trips(db, imei, since, now):
            seen += 1
            start, end, txn = parse_ts(t.get("startTime")), parse_ts(t.get("endTime")), str(t.get("transactionId") or "")
            a = assignment_at(db, imei, start) if start else None
            v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
            if v is None or not txn:
                unmatched += 1
                continue
            created += _save_trip(db, t, imei, v, a)
            # Trips from before the last sign-in may never have been offered to us live.
            if end and start > (row.connected_at or "") and now - _dt(end) > timedelta(hours=1):
                heard = db.query(FleetEvent.id).filter(FleetEvent.imei == imei, FleetEvent.transaction_id == txn).first()
                if heard is None:
                    silent[v.id] = max(silent.get(v.id, ""), end)
                else:
                    issues.clear(db, "webhook", v, imei, at=end, detail="Live updates are arriving again.")
        for vid, end in silent.items():
            v = db.query(FleetVehicle).filter(FleetVehicle.id == vid).first()
            later = (db.query(FleetEvent.id).filter(FleetEvent.imei == imei, FleetEvent.event_type == "tripEnd",
                                                    FleetEvent.observed_at > end).first())
            if later is None:
                issues.observe(db, "webhook", "Live updates aren't arriving",
                               "Bouncie has finished trips that we only got from the 30-minute catch-up.", v, imei, at=end)
        db.commit()
    row.last_sync_at = _iso(now)
    _sync_status(db, trips_at=_iso(now))
    db.commit()
    return {"seen": seen, "created": created, "unmatched": unmatched}


def sync_status(db) -> dict:
    try:
        return json.loads(SystemConfig.get(db, CFG_SYNC, "{}") or "{}")
    except ValueError:
        return {}


def _sync_status(db, **changes) -> None:
    SystemConfig.set(db, CFG_SYNC, json.dumps({**sync_status(db), **changes}))


def cooldown_left(db) -> int:
    """Seconds until Sync now may be pressed again."""
    started = sync_status(db).get("started_at")
    return max(0, round((SYNC_COOLDOWN - (_now() - _dt(started))).total_seconds())) if started else 0


def sync_all(db, days: int = 3, wait: float = 60) -> dict:
    """Trucks first, then trips. One sync at a time. It only reads from Bouncie and
    never changes a truck's name, kind or tracker."""
    row = bc.integration(db)
    if row.status != "connected":
        return {"skipped": "not connected"}
    if not _sync_lock.acquire(timeout=max(wait, 0.01)):
        return {"busy": True}
    try:
        _sync_status(db, started_at=_iso(_now()), finished_at="", error="")
        db.commit()
        inv = sync_inventory(db)
        out = {"devices": len(inv), **reconcile_trips(db, days=days)}
        issues.clear(db, "sync", how="system", detail="The sync worked again.")
        row.last_error = ""
        _sync_status(db, finished_at=_iso(_now()), result=out)
        db.commit()
        return out
    except Exception as e:
        db.rollback()
        said = str(e)[:200] or type(e).__name__
        row = bc.integration(db)
        row.last_error, row.last_error_at = f"{type(e).__name__}: {e}"[:300], _iso(_now())
        issues.observe(db, "sync", "Bouncie sync failed", said, obs=_iso(_now())[:10],
                       severity="urgent" if isinstance(e, bc.NotConnected) else "attention")
        _sync_status(db, finished_at=_iso(_now()), error=said)
        db.commit()
        if not isinstance(e, bc.NotConnected):
            logger.exception("Fleet sync failed")
        return {"error": said}
    finally:
        _sync_lock.release()


# ── shared helpers for the page (services/fleet_stats.py) ─────────────

def houston_day_bounds(day: str | None = None) -> tuple[str, str, str]:
    d = datetime.fromisoformat(day).date() if day else _now().astimezone(HOUSTON).date()
    start = datetime(d.year, d.month, d.day, tzinfo=HOUSTON)
    return d.isoformat(), _iso(start), _iso(start + timedelta(days=1))


def decode_polyline(s: str, precision: int = 5) -> list[list[float]]:
    """Google encoded polyline -> [[lat, lng], ...]. Bouncie says 'polyline' but
    not which precision. It's 5: checked against raw points on 2026-12-26."""
    pts, i, lat, lng, factor = [], 0, 0, 0, 10 ** precision
    try:
        while i < len(s):
            for which in (0, 1):
                shift = result = 0
                while True:
                    b = ord(s[i]) - 63
                    i += 1
                    result |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                delta = ~(result >> 1) if result & 1 else result >> 1
                if which == 0:
                    lat += delta
                else:
                    lng += delta
            pts.append([lat / factor, lng / factor])
    except IndexError:
        return pts
    return pts


def health(db) -> dict:
    row = bc.integration(db)
    counts = {s: db.query(FleetEvent).filter(FleetEvent.status == s).count()
              for s in ("pending", "processed", "quarantined", "error")}
    return {
        "status": row.status, "account": row.account_label, "connected_at": row.connected_at,
        "connected_by": row.connected_by, "last_webhook_at": row.last_webhook_at, "last_sync_at": row.last_sync_at,
        "last_refresh_at": row.last_refresh_at, "last_error": row.last_error, "last_error_at": row.last_error_at,
        "missing_config": bc.missing_config(), "events": counts,
        "sync": sync_status(db), "cooldown_s": cooldown_left(db),
        "flags": {k: flag(db, k) for k in FLAGS},
    }
