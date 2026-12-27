"""Fleet numbers for the page (2026-12-26). Read-only: the one place trip totals
are worked out, so every tab shows the same figure.

- A trip belongs to the Houston day it started on.
- Totals use finished company trips only (fleet_ingest.business_trips_query).
  Test trucks and drives still going are listed apart, never mixed in.
- MPG is total miles / total gallons over trips that have both. Daily MPGs are
  never averaged.
- Idle % is idle time / trip time. Bouncie's trip time runs from engine on to
  engine off and includes idling (true of all 188 trips checked on 2026-12-26),
  so moving time = trip time - idle time.
- A number nobody reported is None, not 0, and each total says how many trips it
  covers.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timedelta, timezone

from services import fleet_ingest as fi
from services import fleet_issues as issues
from services.fleet_models import (
    FleetDeviceAssignment, FleetDriver, FleetIssue, FleetPosition, FleetTrip, FleetTripPlace, FleetVehicle,
)

MAX_DAYS = 366
MOVED_MI = 0.1               # shorter than this, the engine ran but the truck didn't go anywhere
SMALL_SAMPLE_MI = 100        # event rates under this many miles jump around
GAP_S = 180                  # this long without a point = a hole in the route, not a straight line
STOP_S = 180
MAX_ROUTE_POINTS = 1500
ROUTE_LIMIT = 60             # most trips drawn on the overview map at once


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def houston_day(iso: str) -> str:
    return _dt(iso).astimezone(fi.HOUSTON).date().isoformat()


def day_range(start_day: str, end_day: str) -> tuple[str, str, list[str]]:
    """Both days included, Houston time. -> (utc start, utc end, [days])"""
    try:
        a, b = date.fromisoformat(start_day), date.fromisoformat(end_day)
    except ValueError:
        raise ValueError("Pick a start and an end date")
    if b < a:
        raise ValueError("The end date is before the start date")
    if (b - a).days >= MAX_DAYS:
        raise ValueError("Pick a year or less")
    days = [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]
    return fi.houston_day_bounds(days[0])[1], fi.houston_day_bounds(days[-1])[2], days


def _company_trips(db, start: str, end: str, vehicle_id: str = "") -> list[FleetTrip]:
    q = fi.business_trips_query(db).filter(FleetTrip.start_at >= start, FleetTrip.start_at < end)
    if vehicle_id:
        q = q.filter(FleetTrip.vehicle_id == vehicle_id)
    return q.order_by(FleetTrip.start_at).all()


# ── totals ────────────────────────────────────────────────────────────

def _sum(rows, col):
    vals = [getattr(t, col) for t in rows if getattr(t, col) is not None]
    return sum(vals) if vals else None


def _r(x, n=1):
    return None if x is None else round(x, n)


def metrics(trips: list[FleetTrip], days: int = 1, gas_price: float | None = None) -> dict:
    done = [t for t in trips if t.status == "ended"]
    miles = _sum(done, "distance_mi")
    timed = [t for t in done if t.duration_s and t.idle_s is not None]
    trip_s, idle_s = _sum(timed, "duration_s"), _sum(timed, "idle_s")
    burned = [t for t in done if (t.fuel_gal or 0) > 0]
    gallons = _sum(burned, "fuel_gal")
    both = [t for t in burned if (t.distance_mi or 0) > 0]
    both_mi, both_gal = _sum(both, "distance_mi"), _sum(both, "fuel_gal")
    events = [t for t in done if t.hard_braking is not None and t.hard_accel is not None]
    ev_mi = _sum(events, "distance_mi") or 0
    brakes, accels = _sum(events, "hard_braking"), _sum(events, "hard_accel")
    active_days = len({houston_day(t.start_at) for t in done if (t.distance_mi or 0) >= MOVED_MI})
    n = len(done)
    return {
        "trips": n, "active_trips": len(trips) - n,
        "no_move_trips": len([t for t in done if t.distance_mi is not None and t.distance_mi < MOVED_MI]),
        "miles": _r(miles), "trip_s": _r(trip_s, 0), "idle_s": _r(idle_s, 0),
        "moving_s": _r(trip_s - idle_s, 0) if trip_s is not None else None,
        "idle_pct": _r(100 * idle_s / trip_s) if trip_s else None,
        "avg_trip_mi": _r(miles / n) if miles is not None and n else None,
        "avg_trip_s": _r(trip_s / len(timed), 0) if timed else None,
        "miles_per_calendar_day": _r(miles / days) if miles is not None and days else None,
        "miles_per_active_day": _r(miles / active_days) if miles is not None and active_days else None,
        "active_days": active_days, "calendar_days": days,
        "gallons": _r(gallons, 2), "mpg": _r(both_mi / both_gal) if both_gal else None,
        "fuel_cost_est": _r(gallons * gas_price, 2) if gallons is not None and gas_price else None,
        "hard_brakes": brakes, "hard_accels": accels, "max_mph": _r(max((t.max_mph for t in done if t.max_mph is not None),
                                                                        default=None), 0),
        "events_per_100mi": _r(100 * (brakes + accels) / ev_mi) if events and ev_mi else None,
        "events_small_sample": ev_mi < SMALL_SAMPLE_MI,
        "coverage": {"trips": n, "distance": len([t for t in done if t.distance_mi is not None]), "time": len(timed),
                     "fuel": len(burned), "mpg": len(both), "events": len(events)},
    }


def report(db, start_day: str, end_day: str, vehicle_id: str = "") -> dict:
    start, end, days = day_range(start_day, end_day)
    today = datetime.now(fi.HOUSTON).date().isoformat()
    elapsed = len([d for d in days if d <= today]) or 1        # days still to come aren't quiet days
    price = issues.setting(db, "fleet_gas_price")
    trips = _company_trips(db, start, end, vehicle_id)
    trucks = [v for v in _vehicles(db) if v.mode == "business" and v.reporting_from and (not vehicle_id or v.id == vehicle_id)]
    by_day: dict[tuple[str, str], list[FleetTrip]] = {}
    for t in trips:
        by_day.setdefault((houston_day(t.start_at), t.vehicle_id), []).append(t)
    series = []
    for d in days:
        if d > today:
            break
        row = {"day": d, "trucks": {}}
        for v in trucks:
            m = metrics(by_day.get((d, v.id), []))
            counting = d >= houston_day(v.reporting_from)
            row["trucks"][v.id] = {k: m[k] for k in ("trips", "miles", "idle_s", "moving_s", "gallons")} if counting else None
        series.append(row)
    return {
        "from": days[0], "to": days[-1], "gas_price": price, "total": metrics(trips, elapsed, price), "days": series,
        "trucks": [{"id": v.id, "label": v.label, "counting_from": v.reporting_from,
                    "partial": houston_day(v.reporting_from) > days[0],
                    **metrics([t for t in trips if t.vehicle_id == v.id], elapsed, price)} for v in trucks],
        "not_counted": [{"id": v.id, "label": v.label, "why": "test" if v.mode == "test" else "counting is off"}
                        for v in _vehicles(db) if not (v.mode == "business" and v.reporting_from)],
    }


# ── trips ─────────────────────────────────────────────────────────────

def _places(db, trips: list[FleetTrip]) -> dict[str, tuple[str, str]]:
    """Trip id -> (start address, end address). A trip starts where the one before it
    ended, but only if the two spots really match."""
    if not trips:
        return {}
    first = min(t.start_at for t in trips)
    around = (db.query(FleetTrip).filter(FleetTrip.vehicle_id.in_({t.vehicle_id for t in trips}),
                                         FleetTrip.start_at >= (_dt(first) - timedelta(days=7)).isoformat(),
                                         FleetTrip.start_at <= max(t.start_at for t in trips))
              .order_by(FleetTrip.vehicle_id, FleetTrip.start_at).all())
    address = {p.trip_id: p.end_address for p in db.query(FleetTripPlace).join(
        FleetTrip, FleetTrip.id == FleetTripPlace.trip_id).filter(
        FleetTrip.start_at >= (_dt(first) - timedelta(days=7)).isoformat()).all()}
    before = {b.id: a for a, b in zip(around, around[1:]) if a.vehicle_id == b.vehicle_id}
    out = {}
    for t in trips:
        start_addr, prev = "", before.get(t.id)
        if prev is not None and address.get(prev.id):
            a, b = _ends(prev)[1], _ends(t)[0]
            if a and b and abs(a[0] - b[0]) < 0.0015 and abs(a[1] - b[1]) < 0.0015:
                start_addr = address[prev.id]
        out[t.id] = (start_addr, address.get(t.id, ""))
    return out


def _ends(t: FleetTrip):
    line = fi.decode_polyline(t.gps_polyline or "")
    return (line[0], line[-1]) if line else (None, None)


def trip_dict(t: FleetTrip, label: str = "", places: tuple[str, str] = ("", "")) -> dict:
    burned, miles = t.fuel_gal or 0, t.distance_mi or 0
    a, b = _ends(t)
    return {
        "id": t.id, "vehicle_id": t.vehicle_id, "vehicle_label": label, "is_test": bool(t.is_test),
        "day": houston_day(t.start_at) if t.start_at else "", "start_at": t.start_at, "end_at": t.end_at or "",
        # active: still going · provisional: ended, waiting for Bouncie's final numbers · final
        "status": "active" if t.status != "ended" else ("final" if t.reconciled_at else "provisional"),
        "distance_mi": t.distance_mi, "duration_s": t.duration_s, "idle_s": t.idle_s, "max_mph": t.max_mph,
        "avg_mph": t.avg_mph, "fuel_gal": t.fuel_gal, "mpg": _r(miles / burned) if burned > 0 and miles > 0 else None,
        "hard_braking": t.hard_braking, "hard_accel": t.hard_accel, "end_odometer": t.end_odometer,
        "moved": None if t.distance_mi is None else t.distance_mi >= MOVED_MI,
        "start_address": places[0], "end_address": places[1], "start_point": a, "end_point": b,
    }


def trips_page(db, start_day: str, end_day: str, vehicle_id: str = "", offset: int = 0, limit: int = 50,
               newest_first: bool = True, routes: bool = False, include_test: bool = False) -> dict:
    start, end, _ = day_range(start_day, end_day)
    q = (db.query(FleetTrip) if include_test else fi.business_trips_query(db)).filter(
        FleetTrip.start_at >= start, FleetTrip.start_at < end)
    if vehicle_id:
        q = q.filter(FleetTrip.vehicle_id == vehicle_id)
    total = q.count()
    order = FleetTrip.start_at.desc() if newest_first else FleetTrip.start_at.asc()
    rows = q.order_by(order).offset(max(0, offset)).limit(max(1, min(limit, 200))).all()
    labels = {v.id: v.label for v in db.query(FleetVehicle).all()}
    places = _places(db, rows)
    out = [trip_dict(t, labels.get(t.vehicle_id, ""), places[t.id]) for t in rows]
    if routes:
        for t, d in list(zip(rows, out))[:ROUTE_LIMIT]:
            d["path"] = quick_path(db, t)
    return {"total": total, "offset": offset, "trips": out}


def quick_path(db, t: FleetTrip) -> list[list[float]]:
    """The trip's line for the overview map: Bouncie's own line, or the live points while it's still driving."""
    line = fi.decode_polyline(t.gps_polyline or "")
    if line:
        return line
    pts = (db.query(FleetPosition.lat, FleetPosition.lng).filter(FleetPosition.transaction_id == t.transaction_id)
           .order_by(FleetPosition.at).all())
    step = max(1, len(pts) // 300)
    return [[p[0], p[1]] for p in pts[::step]] + ([[pts[-1][0], pts[-1][1]]] if pts else [])


def route(points: list[tuple[str, float, float, float | None]]) -> dict:
    """Timed points -> pieces of route (cut wherever the signal went quiet), stops, and
    how much was left out. Never draws a line across a gap."""
    legs, gaps, stops = [], 0, []
    cur: list = []
    still = None                       # index where the truck last came to a standstill
    for i, p in enumerate(points):
        if cur and (_dt(p[0]) - _dt(points[i - 1][0])).total_seconds() > GAP_S:
            legs.append(cur)
            cur, gaps = [], gaps + 1
        cur.append(p)
        slow = p[3] is not None and p[3] < 1
        if slow and still is None:
            still = i
        if still is not None and (i == len(points) - 1 or (p[3] is not None and p[3] >= 1)):
            secs = (_dt(p[0]) - _dt(points[still][0])).total_seconds()
            if secs >= STOP_S:
                stops.append({"at": points[still][0], "seconds": round(secs), "lat": points[still][1], "lng": points[still][2]})
            still = None
    if cur:
        legs.append(cur)
    step = max(1, -(-len(points) // MAX_ROUTE_POINTS))
    thin = [leg[::step] + ([leg[-1]] if (len(leg) - 1) % step else []) for leg in legs]
    return {"legs": [[[p[0], p[1], p[2], p[3]] for p in leg] for leg in thin], "gaps": gaps, "stops": stops,
            "points": len(points), "thinned": step > 1}


def trip_detail(db, trip_id: str) -> dict:
    t = db.query(FleetTrip).filter(FleetTrip.id == trip_id).first()
    if t is None:
        raise LookupError("No such trip")
    v = db.query(FleetVehicle).filter(FleetVehicle.id == t.vehicle_id).first()
    pts = [(p.at, p.lat, p.lng, p.speed_mph) for p in db.query(FleetPosition).filter(
        FleetPosition.transaction_id == t.transaction_id).order_by(FleetPosition.at).all()]
    out = trip_dict(t, v.label if v else "", _places(db, [t])[t.id])
    if pts:
        return {**out, "source": "live points", **route(pts)}
    line = fi.decode_polyline(t.gps_polyline or "")
    return {**out, "source": "Bouncie's trip line" if line else "none", "gaps": 0, "stops": [], "points": len(line),
            "thinned": False, "legs": [[["", a, b, None] for a, b in line]] if line else []}


CSV_COLUMNS = ["truck", "day", "start (Houston)", "end (Houston)", "status", "miles", "trip minutes", "idle minutes", "gallons",
               "mpg", "top mph", "hard brakes", "hard accelerations", "start address", "end address"]


def trips_csv(db, start_day: str, end_day: str, vehicle_id: str = "") -> str:
    def clock(iso):
        return _dt(iso).astimezone(fi.HOUSTON).strftime("%Y-%m-%d %H:%M") if iso else ""

    def safe(x):         # a cell starting with = + - @ would run as a formula in Excel
        return "'" + x if isinstance(x, str) and x[:1] in "=+-@" else x

    start, end, _ = day_range(start_day, end_day)
    trips = _company_trips(db, start, end, vehicle_id)
    labels = {v.id: v.label for v in db.query(FleetVehicle).all()}
    places = _places(db, trips)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for t in trips:
        d = trip_dict(t, labels.get(t.vehicle_id, ""), places[t.id])
        w.writerow([safe(x) if x is not None else "" for x in (
            d["vehicle_label"], d["day"], clock(t.start_at), clock(t.end_at), d["status"], _r(t.distance_mi, 2),
            _r(t.duration_s / 60) if t.duration_s is not None else None, _r(t.idle_s / 60) if t.idle_s is not None else None,
            _r(t.fuel_gal, 2), d["mpg"], _r(t.max_mph, 0), t.hard_braking, t.hard_accel, d["start_address"], d["end_address"])])
    return buf.getvalue()


# ── trucks right now ──────────────────────────────────────────────────

def _vehicles(db) -> list[FleetVehicle]:
    rows = db.query(FleetVehicle).filter(FleetVehicle.status == "active").all()
    return sorted(rows, key=lambda v: (v.mode == "test", (v.label or "").lower()))


def vehicle_state(db, v: FleetVehicle, now: datetime | None = None) -> dict:
    """moving | idling | parked | stale (was driving, then went quiet) | unknown.
    Only what the last reading proves. "Moving" needs a reading from the last 10 minutes."""
    now = now or datetime.now(timezone.utc)
    seen = _dt(v.last_seen_at) if v.last_seen_at else None
    age = (now - seen).total_seconds() if seen else None
    last = (db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id).order_by(FleetTrip.start_at.desc()).first())
    state, since, speed = "unknown", "", None
    if last is not None and last.status == "ended":
        state, since = "parked", last.end_at or ""
    elif last is not None and seen is not None and now - seen <= fi.FRESH_POSITION:
        state, since = "moving", last.start_at
        speed = v.last_speed_mph if now - seen <= fi.FRESH_SPEED else None
        rolling = (db.query(FleetPosition.at).filter(FleetPosition.transaction_id == last.transaction_id, FleetPosition.speed_mph >= 1)
                   .order_by(FleetPosition.at.desc()).first())
        stopped_at = rolling[0] if rolling else last.start_at
        if (v.last_speed_mph or 0) < 1 and v.last_speed_mph is not None and seen - _dt(stopped_at) >= fi.IDLE_AFTER:
            state, since, speed = "idling", stopped_at, None
    elif last is not None:
        state, since = "stale", v.last_seen_at or last.start_at
    return {"state": state, "since": since, "age_s": age, "speed_mph": speed}


def driver(db, vehicle_id: str) -> FleetDriver | None:
    return db.query(FleetDriver).filter(FleetDriver.vehicle_id == vehicle_id, FleetDriver.end_at.is_(None)).first()


# Bouncie's tripStart lists what the truck's computer can answer (reportedPids).
def capabilities(v: FleetVehicle, live) -> list[dict]:
    pids = set(json.loads(live.reported_json or "[]"))
    return [
        {"name": "Location", "ok": bool(v.last_seen_at), "at": v.last_seen_at or ""},
        {"name": "Fuel level", "ok": live.fuel_pct is not None, "at": live.fuel_at or ""},
        {"name": "Odometer", "ok": v.odometer_mi is not None, "at": v.odometer_at or ""},
        {"name": "Engine light", "ok": bool(live.engine_at) or "milStatus" in pids, "at": live.engine_at or ""},
        {"name": "Battery rating", "ok": bool(live.battery_at), "at": live.battery_at or ""},
    ]


def vehicle_card(db, v: FleetVehicle) -> dict:
    live, d = issues.live(db, v.id), driver(db, v.id)
    a = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.vehicle_id == v.id, FleetDeviceAssignment.end_at.is_(None))
         .first())
    _, start, end = fi.houston_day_bounds()
    today = db.query(FleetTrip).filter(FleetTrip.vehicle_id == v.id, FleetTrip.start_at >= start, FleetTrip.start_at < end).all()
    m = metrics(today)
    open_n = db.query(FleetIssue).filter(FleetIssue.vehicle_id == v.id, FleetIssue.active_key.isnot(None),
                                         FleetIssue.severity != "info").count()
    codes = [i.code for i in issues._engine_open(db, v) if i.code]
    return {
        "id": v.id, "label": v.label, "vin_tail": (v.vin or "")[-5:], "make": v.make, "model": v.model, "year": v.year,
        "mode": v.mode, "is_test": v.mode == "test", "counting": v.mode == "business" and bool(v.reporting_from),
        "counting_from": v.reporting_from or "", "enabled": bool(v.enabled), "imei_tail": a.imei[-4:] if a else "",
        "lat": v.last_lat, "lng": v.last_lng, "address": v.last_address or "", "last_seen_at": v.last_seen_at or "",
        **vehicle_state(db, v),
        "fuel_pct": live.fuel_pct, "fuel_at": live.fuel_at or "", "battery": (v.battery_status or "") if live.battery_at else "",
        "battery_at": live.battery_at or "", "engine_on": v.mil_on if live.engine_at else None, "engine_at": live.engine_at or "",
        "engine_codes": sorted(codes), "odometer_mi": v.odometer_mi, "odometer_at": v.odometer_at or "",
        "today": {"trips": m["trips"] + m["active_trips"], "miles": m["miles"] if today else 0}, "open_issues": open_n,
        "driver": d.name if d else "", "driver_since": d.start_at if d else "",
        "availability": live.availability or "", "availability_note": live.availability_note or "",
        "availability_by": live.availability_by or "", "availability_at": live.availability_at or "",
        "capabilities": capabilities(v, live),
    }


def overview(db) -> dict:
    cards = [vehicle_card(db, v) for v in _vehicles(db)]
    company = [c for c in cards if not c["is_test"]]
    db.commit()                      # issues.live may have added a blank row
    return {
        "day": fi.houston_day_bounds()[0], "vehicles": cards,
        "now": {"company": len(company), "test": len(cards) - len(company),
                "moving": len([c for c in company if c["state"] == "moving"]),
                "idling": len([c for c in company if c["state"] == "idling"]),
                "parked": len([c for c in company if c["state"] == "parked"]),
                "no_signal": len([c for c in company if c["state"] in ("stale", "unknown")]),
                "ready": len([c for c in company if c["availability"] == "ready"]),
                "hold": len([c for c in company if c["availability"] == "hold"]),
                "undecided": len([c for c in company if not c["availability"]])},
        "sync": fi.sync_status(db), "cooldown_s": fi.cooldown_left(db),
    }


def devices(db) -> list[dict]:
    """Every tracker we know of: what Bouncie lists, plus any set up here that it doesn't."""
    out, known = [], set()
    now = datetime.now(timezone.utc).isoformat()
    listed = fi.inventory(db)
    for d in listed + [{"imei": a.imei, "vin": a.verified_vin, "shared": False, "never_listed": True}
                       for a in db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.end_at.is_(None)).all()]:
        if d["imei"] in known:
            continue
        known.add(d["imei"])
        a = fi.assignment_at(db, d["imei"], now)
        v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
        shared = d.get("shared", True)
        state = "not_set_up" if v is None else ("vin_changed" if d.get("vin") and d["vin"] != v.vin else "matches")
        trips = db.query(FleetTrip).filter(FleetTrip.imei == d["imei"]).order_by(FleetTrip.start_at).all()
        past = (db.query(FleetDeviceAssignment).filter(FleetDeviceAssignment.imei == d["imei"])
                .order_by(FleetDeviceAssignment.start_at).all())
        labels = {x.id: x.label for x in db.query(FleetVehicle).all()}
        out.append({
            "imei": d["imei"] if v is None or state == "vin_changed" else "", "imei_tail": d["imei"][-4:],
            "vin": d.get("vin", "") if v is None or state == "vin_changed" else "", "vin_tail": (d.get("vin") or "")[-5:],
            "nickname": d.get("nickname", ""), "make": d.get("make", ""), "model": d.get("model", ""), "year": d.get("year"),
            "last_updated": d.get("last_updated", ""), "shared": shared, "state": state,
            "vehicle_id": v.id if v else None, "vehicle_label": v.label if v else "", "vehicle_mode": v.mode if v else "",
            "vehicle_vin_tail": v.vin[-5:] if v else "", "counting_from": (v.reporting_from or "") if v else "",
            "trips": len(trips), "first_trip_at": trips[0].start_at if trips else "", "last_trip_at": trips[-1].start_at if trips else "",
            "live_trips": len([t for t in trips if t.source != "rest"]),
            "capabilities": capabilities(v, issues.live(db, v.id)) if v else [],
            "history": [{"label": labels.get(x.vehicle_id, "a deleted truck"), "start_at": x.start_at, "end_at": x.end_at or "",
                         "by": x.confirmed_by} for x in past],
        })
    db.commit()
    return sorted(out, key=lambda d: (d["vehicle_label"] == "", d["vehicle_label"]))
