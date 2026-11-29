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
4. is_test is copied from the vehicle onto every row and never rewritten.
5. An older point never overwrites a newer last position.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError

from database import SystemConfig
from services import bouncie_client as bc
from services.fleet_models import (
    FleetAlert, FleetAudit, FleetDeviceAssignment, FleetEvent, FleetPosition, FleetTrip, FleetVehicle,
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


# ── alerts ────────────────────────────────────────────────────────────

def raise_alert(db, kind: str, key: str, message: str, vehicle: FleetVehicle | None = None,
                imei: str = "", at: str = "") -> FleetAlert:
    at = at or _iso(_now())
    row = db.query(FleetAlert).filter(FleetAlert.dedup_key == key).first()
    if row is not None:
        row.count = (row.count or 1) + 1
        row.last_at = max(row.last_at or "", at)
        if row.resolved_at:              # it came back
            row.resolved_at = ""
            row.acknowledged_at = row.acknowledged_by = ""
        return row
    row = FleetAlert(id=str(uuid.uuid4()), dedup_key=key, kind=kind, vehicle_id=vehicle.id if vehicle else None,
                     imei=imei, is_test=bool(vehicle.mode == "test") if vehicle else True, message=message,
                     first_at=at, last_at=at, count=1)
    db.add(row)
    db.flush()
    return row


def _hour_bucket(iso: str) -> str:
    return (iso or "")[:13]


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
    t.updated_at = now
    return t


def _num(x):
    try:
        return float(x) if x is not None and x != "" else None
    except (TypeError, ValueError):
        return None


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
    if address is not None:
        v.last_address = address


def process_event(db, ev: FleetEvent) -> None:
    p = json.loads(ev.payload_json or "{}")
    et = ev.event_type
    v, a, reason = resolve(db, ev.imei, ev.vin, ev.observed_at)

    if et == "vinChange":
        d = p.get("vinChange") or {}
        new_vin = str(d.get("newVin") or "").upper()
        raise_alert(db, "vin_change", f"vin_change|{ev.imei}|{new_vin}",
                    f"Device {ev.imei[-4:]} now reports VIN {new_vin} (was {d.get('oldVin') or 'unknown'}). "
                    "If the device was moved, confirm the move on the Fleet page before business reporting starts.",
                    vehicle=v, imei=ev.imei, at=ev.observed_at)

    if reason:
        ev.status, ev.reason = "quarantined", reason
        ev.vehicle_id = v.id if v else None
        ev.assignment_id = a.id if a else None
        if reason in ("unknown_device", "vin_mismatch"):
            raise_alert(db, "unknown_device", f"quarantine|{ev.imei}|{ev.vin}",
                        f"Events from device {ev.imei[-4:]} with VIN {ev.vin or 'unknown'} are on hold: "
                        + ("this device isn't set up yet." if reason == "unknown_device"
                           else "that VIN doesn't match the truck this device is assigned to."),
                        vehicle=v, imei=ev.imei, at=ev.observed_at)
        ev.processed_at = _iso(_now())
        return

    ev.vehicle_id, ev.assignment_id, ev.is_test = v.id, a.id, (v.mode == "test")
    at = ev.observed_at

    if et in ("connect", "disconnect"):
        d = p.get(et) or {}
        _set_position(v, at, d.get("latitude"), d.get("longitude"))
        if et == "disconnect":
            # One unplug can arrive twice (live and again after reconnect): same hour, same alert.
            raise_alert(db, "disconnect", f"disconnect|{ev.imei}|{_hour_bucket(at)}",
                        f"{v.label or 'Truck'}: tracker lost power (unplugged or tampered with).",
                        vehicle=v, imei=ev.imei, at=at)
    elif et == "battery":
        val = str((p.get("battery") or {}).get("value") or "")
        v.battery_status = val
        if val in ("low", "critical"):
            raise_alert(db, "battery", f"battery|{v.id}|{val}|{at[:10]}",
                        f"{v.label or 'Truck'}: battery reported {val}.", vehicle=v, imei=ev.imei, at=at)
    elif et == "mil":
        d = p.get("mil") or {}
        v.mil_on = str(d.get("value") or "").upper() == "ON"
        codes = d.get("codes")
        if codes:
            v.dtc_json = json.dumps(codes if isinstance(codes, list) else [codes])
        raise_alert(db, "mil", f"mil|{v.id}|{at[:10]}",
                    f"{v.label or 'Truck'}: check engine light on{(' (' + str(codes) + ')') if codes else ''}. "
                    "This is what the truck reported, not a diagnosis.", vehicle=v, imei=ev.imei, at=at)
    elif et == "tripStart":
        t = _trip(db, ev, v, a)
        d = p.get("start") or {}
        t.start_at = parse_ts(d.get("timestamp")) or t.start_at
        t.time_zone = d.get("timeZone") or t.time_zone
        t.start_odometer = _num(d.get("odometer")) if t.start_odometer is None else t.start_odometer
        _set_odometer(v, d.get("odometer"), at)
        v.is_running = True if not v.last_seen_at or at >= v.last_seen_at else v.is_running
    elif et == "tripData":
        t = _trip(db, ev, v, a)
        have = {(r.at, r.lat, r.lng) for r in db.query(FleetPosition.at, FleetPosition.lat, FleetPosition.lng)
                .filter(FleetPosition.transaction_id == ev.transaction_id).all()}
        for pt in p.get("data") or []:
            if not isinstance(pt, dict):
                continue
            ts = parse_ts(pt.get("timestamp"))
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
        t.duration_s, t.distance_mi = _num(m.get("tripTime")), _num(m.get("tripDistance"))
        t.idle_s, t.max_mph, t.avg_mph = _num(m.get("totalIdlingTime")), _num(m.get("maxSpeed")), _num(m.get("averageDriveSpeed"))
        hb, ha = _num(m.get("hardBrakingCounts")), _num(m.get("hardAccelerationCounts"))
        t.hard_braking = int(hb) if hb is not None else None
        t.hard_accel = int(ha) if ha is not None else None
    elif et == "tripEnd":
        t = _trip(db, ev, v, a)
        d = p.get("end") or {}
        t.end_at = parse_ts(d.get("timestamp")) or t.end_at
        t.time_zone = t.time_zone or d.get("timeZone") or ""
        t.end_odometer = _num(d.get("odometer"))
        t.fuel_gal = _num(d.get("fuelConsumed"))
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
    rows = (db.query(FleetEvent).filter(FleetEvent.status.in_(("pending", "error")),
                                        FleetEvent.attempts < MAX_ATTEMPTS)
            .order_by(FleetEvent.observed_at.asc()).limit(limit).all())
    done = quarantined = failed = 0
    for ev in rows:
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
            ev = db.query(FleetEvent).filter(FleetEvent.id == ev.id).first()
            if ev is not None:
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
    for al in db.query(FleetAlert).filter(FleetAlert.imei == imei, FleetAlert.kind == "unknown_device",
                                          FleetAlert.resolved_at == "").all():
        al.resolved_at = now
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
    for al in db.query(FleetAlert).filter(FleetAlert.imei == imei, FleetAlert.kind.in_(("vin_change", "unknown_device")),
                                          FleetAlert.resolved_at == "").all():
        al.resolved_at = now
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
    keep = []
    for r in raw:
        model = r.get("model") or {}
        stats = r.get("stats") or {}
        keep.append({"imei": str(r.get("imei") or ""), "vin": str(r.get("vin") or "").upper(),
                     "nickname": r.get("nickName") or "", "make": model.get("make") or "",
                     "model": model.get("name") or "", "year": model.get("year"),
                     "last_updated": parse_ts(stats.get("lastUpdated"))})
        imei, vin = keep[-1]["imei"], keep[-1]["vin"]
        a = assignment_at(db, imei, _iso(_now()))
        v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
        if v is None:
            raise_alert(db, "unknown_device", f"quarantine|{imei}|{vin}",
                        f"Bouncie shows device {imei[-4:]} in VIN {vin or 'unknown'}, which isn't set up here yet.",
                        imei=imei)
            continue
        if vin and v.vin and vin != v.vin:
            raise_alert(db, "vin_change", f"vin_change|{imei}|{vin}",
                        f"Device {imei[-4:]} now reports VIN {vin}, not {v.label}'s {v.vin}. "
                        "Confirm the move on the Fleet page.", vehicle=v, imei=imei)
            continue
        at = parse_ts(stats.get("lastUpdated"))
        loc = stats.get("location") or {}
        if at:
            _set_position(v, at, loc.get("lat"), loc.get("lon"), loc.get("heading"), stats.get("speed"),
                          loc.get("address") or "")
            if not v.last_seen_at or at >= v.last_seen_at:
                v.is_running = stats.get("isRunning")
        _set_odometer(v, stats.get("odometer"), at or _iso(_now()))
        if stats.get("fuelLevel") is not None:
            v.fuel_level_pct = _num(stats.get("fuelLevel"))
        mil = stats.get("mil") or {}
        if "milOn" in mil:
            v.mil_on = bool(mil.get("milOn"))
            if mil.get("qualifiedDtcList") is not None:
                v.dtc_json = json.dumps(mil.get("qualifiedDtcList"))
        batt = mil.get("battery") or stats.get("battery") or {}
        if batt.get("status"):
            v.battery_status = batt["status"]
        v.make = v.make or model.get("make") or ""
        v.model = v.model or model.get("name") or ""
        v.year = v.year or model.get("year")
        v.nickname = r.get("nickName") or v.nickname
    SystemConfig.set(db, CFG_INVENTORY, json.dumps(keep))
    db.commit()
    return keep


def reconcile_trips(db, days: int = 3) -> dict:
    """Match finished trips against GET /v1/trips. REST is the final word on a
    trip's numbers. Also notices if webhooks stopped arriving."""
    now = _now()
    since = now - timedelta(days=days)
    row = bc.integration(db)
    seen = created = unmatched = 0
    newest_end = ""
    imeis = {a.imei for a in db.query(FleetDeviceAssignment).all()}
    for imei in sorted(imeis):
        for t in bc.list_trips(db, imei, since, now):
            seen += 1
            start = parse_ts(t.get("startTime"))
            a = assignment_at(db, imei, start)
            v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
            if v is None:
                unmatched += 1
                continue
            txn = str(t.get("transactionId") or "")
            if not txn:
                continue
            trip = db.query(FleetTrip).filter(FleetTrip.transaction_id == txn).first()
            if trip is None:
                trip = FleetTrip(id=str(uuid.uuid4()), transaction_id=txn, imei=imei, vin=v.vin, vehicle_id=v.id,
                                 assignment_id=a.id, is_test=(v.mode == "test"), source="rest",
                                 created_at=_iso(now))
                db.add(trip)
                created += 1
            elif trip.source == "webhook":
                trip.source = "both"
            end = parse_ts(t.get("endTime"))
            trip.start_at, trip.end_at = start or trip.start_at, end or trip.end_at
            trip.status = "ended" if end else trip.status
            trip.time_zone = t.get("timeZone") or trip.time_zone
            trip.distance_mi = _num(t.get("distance"))
            trip.idle_s = _num(t.get("totalIdleDuration"))
            trip.max_mph, trip.avg_mph = _num(t.get("maxSpeed")), _num(t.get("averageSpeed"))
            trip.fuel_gal = _num(t.get("fuelConsumed"))
            trip.start_odometer, trip.end_odometer = _num(t.get("startOdometer")), _num(t.get("endOdometer"))
            if start and end:
                trip.duration_s = (_dt(end) - _dt(start)).total_seconds()
            hb, ha = _num(t.get("hardBrakingCount")), _num(t.get("hardAccelerationCount"))
            trip.hard_braking = int(hb) if hb is not None else trip.hard_braking
            trip.hard_accel = int(ha) if ha is not None else trip.hard_accel
            trip.gps_polyline = t.get("gps") or trip.gps_polyline
            trip.reconciled_at = trip.updated_at = _iso(now)
            if end and end > newest_end:
                newest_end = end
    # Bouncie has a trip that ended over an hour after our last webhook: the
    # webhook may have been switched off on their side.
    if newest_end and (not row.last_webhook_at or _dt(newest_end) - _dt(row.last_webhook_at) > timedelta(hours=1)):
        raise_alert(db, "webhook_stale", f"webhook_stale|{newest_end[:10]}",
                    "Bouncie has trips we never got by webhook. Check the webhook is still active in the "
                    "Bouncie developer portal (it switches off after repeated failures).")
    row.last_sync_at = _iso(now)
    db.commit()
    return {"seen": seen, "created": created, "unmatched": unmatched}


def sync_all(db, days: int = 3) -> dict:
    row = bc.integration(db)
    if row.status != "connected":
        return {"skipped": "not connected"}
    try:
        inv = sync_inventory(db)
        trips = reconcile_trips(db, days=days)
        row.last_error = ""
        db.commit()
        return {"devices": len(inv), **trips}
    except bc.NotConnected as e:
        return {"error": str(e)}
    except Exception as e:
        db.rollback()
        row = bc.integration(db)
        row.last_error, row.last_error_at = f"{type(e).__name__}: {e}"[:300], _iso(_now())
        raise_alert(db, "sync_error", f"sync_error|{_iso(_now())[:10]}", f"Fleet sync failed: {str(e)[:200]}")
        db.commit()
        logger.exception("Fleet sync failed")
        return {"error": str(e)[:200]}


# ── read models for the page ──────────────────────────────────────────

def houston_day_bounds(day: str | None = None) -> tuple[str, str, str]:
    d = datetime.fromisoformat(day).date() if day else _now().astimezone(HOUSTON).date()
    start = datetime(d.year, d.month, d.day, tzinfo=HOUSTON)
    return d.isoformat(), _iso(start), _iso(start + timedelta(days=1))


def vehicle_state(db, v: FleetVehicle, now: datetime | None = None) -> dict:
    now = now or _now()
    last = (db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id)
            .order_by(FleetTrip.start_at.desc()).first())
    seen = _dt(v.last_seen_at)
    age_s = (now - seen).total_seconds() if seen else None
    fresh = seen is not None and now - seen <= FRESH_POSITION
    if last is not None and last.status == "ended" and (not seen or (last.end_at and last.end_at >= v.last_seen_at)):
        state, since = "parked", last.end_at
    elif last is not None and last.status == "open" and fresh:
        state, since = "moving", last.start_at
    elif last is not None and last.status == "ended":
        state, since = "parked", last.end_at
    else:
        state, since = "unknown", ""
    speed = v.last_speed_mph if (seen and now - seen <= FRESH_SPEED and state == "moving") else None
    return {"state": state, "since": since or "", "age_s": age_s, "speed_mph": speed}


def overview(db, show_test: bool = True) -> dict:
    day, start, end = houston_day_bounds()
    vehicles = []
    for v in db.query(FleetVehicle).filter(FleetVehicle.status == "active").order_by(FleetVehicle.created_at).all():
        if v.mode == "test" and not show_test:
            continue
        trips = (db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id, FleetTrip.start_at >= start,
                                            FleetTrip.start_at < end).all())
        a = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.vehicle_id == v.id,
                                                    FleetDeviceAssignment.end_at.is_(None)).first())
        vehicles.append({
            **vehicle_dict(v), **vehicle_state(db, v),
            "imei_tail": a.imei[-4:] if a else "",
            "today": {"trips": len(trips), "miles": round(sum(t.distance_mi or 0 for t in trips), 1)},
            "open_alerts": db.query(FleetAlert).filter(FleetAlert.vehicle_id == v.id, FleetAlert.resolved_at == "").count(),
        })
    return {"day": day, "vehicles": vehicles}


def vehicle_dict(v: FleetVehicle) -> dict:
    return {
        "id": v.id, "label": v.label, "vin": v.vin, "make": v.make, "model": v.model, "year": v.year,
        "nickname": v.nickname, "mode": v.mode, "is_test": v.mode == "test", "enabled": bool(v.enabled),
        "reporting_from": v.reporting_from or "", "reporting_on": bool(v.reporting_from) and v.mode == "business",
        "last_lat": v.last_lat, "last_lng": v.last_lng, "last_address": v.last_address or "",
        "last_seen_at": v.last_seen_at or "", "odometer_mi": v.odometer_mi, "odometer_source": v.odometer_source or "",
        "fuel_level_pct": v.fuel_level_pct, "battery_status": v.battery_status or "", "mil_on": v.mil_on,
    }


def decode_polyline(s: str, precision: int = 5) -> list[list[float]]:
    """Google encoded polyline -> [[lat, lng], ...]. Bouncie says 'polyline' but
    not which precision. 5 is the standard; check it on a live trip."""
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


def vehicle_detail(db, vehicle_id: str, day: str | None = None) -> dict:
    v = db.query(FleetVehicle).filter(FleetVehicle.id == vehicle_id).first()
    if v is None:
        raise ValueError("No such vehicle")
    day, start, end = houston_day_bounds(day)
    trips = (db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id, FleetTrip.start_at >= start,
                                        FleetTrip.start_at < end).order_by(FleetTrip.start_at).all())
    out_trips = []
    for t in trips:
        pos = (db.query(FleetPosition).filter(FleetPosition.transaction_id == t.transaction_id)
               .order_by(FleetPosition.at).all())
        path = [[p.lat, p.lng] for p in pos] if pos else decode_polyline(t.gps_polyline or "")
        out_trips.append({
            "id": t.id, "start_at": t.start_at, "end_at": t.end_at, "status": t.status, "is_test": bool(t.is_test),
            "distance_mi": t.distance_mi, "duration_s": t.duration_s, "idle_s": t.idle_s, "max_mph": t.max_mph,
            "avg_mph": t.avg_mph, "source": t.source, "reconciled": bool(t.reconciled_at),
            "path": path, "path_source": "webhook points" if pos else ("Bouncie trip line" if path else "none"),
        })
    assigns = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.vehicle_id == v.id)
               .order_by(FleetDeviceAssignment.start_at).all())
    alerts = (db.query(FleetAlert).filter(FleetAlert.vehicle_id == v.id).order_by(FleetAlert.last_at.desc()).limit(30).all())
    return {
        "vehicle": {**vehicle_dict(v), **vehicle_state(db, v)}, "day": day, "trips": out_trips,
        "assignments": [{"imei_tail": a.imei[-4:], "start_at": a.start_at, "end_at": a.end_at or "",
                         "verified_vin": a.verified_vin, "confirmed_by": a.confirmed_by, "note": a.note} for a in assigns],
        "alerts": [alert_dict(a) for a in alerts],
    }


def alert_dict(a: FleetAlert) -> dict:
    return {"id": a.id, "kind": a.kind, "message": a.message, "first_at": a.first_at, "last_at": a.last_at,
            "count": a.count, "is_test": bool(a.is_test), "acknowledged_at": a.acknowledged_at or "",
            "acknowledged_by": a.acknowledged_by or "", "resolved_at": a.resolved_at or "", "imei_tail": (a.imei or "")[-4:]}


def health(db) -> dict:
    row = bc.integration(db)
    counts = {s: db.query(FleetEvent).filter(FleetEvent.status == s).count()
              for s in ("pending", "processed", "quarantined", "error")}
    return {
        "status": row.status, "account": row.account_label, "connected_at": row.connected_at,
        "connected_by": row.connected_by, "last_webhook_at": row.last_webhook_at, "last_sync_at": row.last_sync_at,
        "last_refresh_at": row.last_refresh_at, "last_error": row.last_error, "last_error_at": row.last_error_at,
        "missing_config": bc.missing_config(), "events": counts,
        "flags": {k: flag(db, k) for k in FLAGS},
    }
