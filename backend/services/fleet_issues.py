"""Fleet issues: one card per real problem (2026-12-26, docs/fleet-bouncie.md).

Before this, the alert key had the date in it, so one engine code opened a new
alert every day (27 open alerts for one check-engine light by Dec 26).

Rules:
- One active issue per truck + kind + code. The database enforces it.
- Every separate report counts once. A redelivered or replayed report doesn't.
- Silence is never "fixed". An issue closes when the truck says so, when a code
  drops out of DROP_AFTER newer engine reports, or when a person closes it.
- "Serviced" is a person's word. The issue stays on the page until the truck
  agrees, and goes back to open if the truck still reports it.
- If it comes back after closing, that's a new issue linked to the old one.
- Nothing here texts or emails anyone.
"""
from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from database import SystemConfig
from services.fleet_models import FleetEvent, FleetIssue, FleetIssueEvent, FleetVehicle, FleetVehicleLive

DROP_AFTER = 5
FUEL_FRESH = timedelta(hours=24)
FUEL_HYSTERESIS = 5.0
SETTINGS = {"fleet_low_fuel_warn": "25", "fleet_low_fuel_critical": "10", "fleet_silent_days": "4",
            "fleet_gas_price": ""}
CFG_BACKFILLED = "fleet_issues_backfilled"
ORDER = {"urgent": 0, "attention": 1, "info": 2}

# The standard (SAE) meaning of codes we've actually seen. Anything else shows
# the name Bouncie sends, or just the code. Never a diagnosis.
CODE_MEANING = {
    "P0420": "Catalytic converter efficiency below threshold, bank 1",
    "P0430": "Catalytic converter efficiency below threshold, bank 2",
}

NEXT_STEP = {
    "engine": "Have a mechanic read the code and look at the truck. Follow the owner's manual before sending it out. "
              "If the light is flashing or the truck runs rough, don't drive it.",
    "battery": "Test the battery before the next job, and keep a jump pack in the truck.",
    "low_fuel": "Fill up before the next job.",
    "unplugged": "Check the tracker is still plugged in under the dash.",
    "silent": "If the truck has been driven, check the tracker is plugged in.",
    "not_shared": "Open Devices and reconnect Bouncie with every truck ticked.",
    "device_setup": "Open Devices and say which truck this tracker is in.",
    "vin_change": "Open Devices and confirm the move, or plug the tracker back in.",
    "webhook": "Trips still arrive every 30 minutes, but the live map won't move. Check that the webhook is on in "
               "Bouncie's developer portal.",
    "sync": "It retries on its own every 30 minutes. If it keeps failing, reconnect Bouncie under Devices.",
}
# Kinds the truck or Bouncie clears by itself. People can mark these serviced,
# but closing them by hand would only hide them until the next report.
SELF_CLEARING = {"engine", "battery", "low_fuel"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def setting(db, name: str) -> float | None:
    raw = SystemConfig.get(db, name, SETTINGS[name])
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(SETTINGS[name]) if SETTINGS[name] else None


def live(db, vehicle_id: str) -> FleetVehicleLive:
    row = db.query(FleetVehicleLive).filter(FleetVehicleLive.vehicle_id == vehicle_id).first()
    if row is None:
        row = FleetVehicleLive(vehicle_id=vehicle_id, fuel_at="", fuel_recent_json="[]", battery_at="", engine_at="",
                               reported_json="[]", availability="", availability_note="", updated_at=_now())
        try:
            with db.begin_nested():
                db.add(row)
        except IntegrityError:
            row = db.query(FleetVehicleLive).filter(FleetVehicleLive.vehicle_id == vehicle_id).one()
    return row


# ── the lifecycle ─────────────────────────────────────────────────────

def _key(kind: str, code: str, vehicle: FleetVehicle | None, imei: str) -> str:
    return f"{vehicle.id if vehicle else (imei or 'fleet')}|{kind}|{code}"


def active(db, kind: str, vehicle: FleetVehicle | None = None, imei: str = "", code: str = "") -> FleetIssue | None:
    return db.query(FleetIssue).filter(FleetIssue.active_key == _key(kind, code, vehicle, imei)).first()


def _log(db, issue: FleetIssue, kind: str, who: str = "", detail: str = "", at: str = "", obs: str = "") -> bool:
    """False when this exact report is already in the history."""
    obs_key = obs or str(uuid.uuid4())
    if obs and (db.query(FleetIssueEvent.id).filter(FleetIssueEvent.issue_id == issue.id,
                                                    FleetIssueEvent.obs_key == obs_key).first()):
        return False
    db.add(FleetIssueEvent(id=str(uuid.uuid4()), issue_id=issue.id, obs_key=obs_key, at=at or _now(), kind=kind,
                           who=who, detail=detail[:1000]))
    db.flush()
    return True


def observe(db, kind: str, title: str, detail: str = "", vehicle: FleetVehicle | None = None, imei: str = "",
            code: str = "", at: str = "", severity: str = "attention", obs: str = "") -> FleetIssue:
    """The problem was reported at `at`. Opens an issue or adds to the open one."""
    at = at or _now()
    key = _key(kind, code, vehicle, imei)
    obs = "seen|" + (obs or at)
    row = db.query(FleetIssue).filter(FleetIssue.active_key == key).first()
    if row is None:
        prev = (db.query(FleetIssue).filter(FleetIssue.base_key == key)
                .order_by(FleetIssue.first_at.desc()).first())
        if prev is not None and prev.closed_at and _dt(at) <= _dt(prev.closed_at):
            # A late or replayed report from before it closed: history only.
            if _log(db, prev, "seen", at=at, obs=obs):
                prev.count = (prev.count or 0) + 1
                prev.first_at = min(prev.first_at, at)
            return prev
        now = _now()
        row = FleetIssue(id=str(uuid.uuid4()), base_key=key, active_key=key, kind=kind, code=code,
                         vehicle_id=vehicle.id if vehicle else None, imei=imei,
                         is_test=bool(vehicle and vehicle.mode == "test"), severity=severity, title=title, detail=detail,
                         first_at=at, last_at=at, count=0, status="open", missed=0, missed_at="", closed_at="",
                         serviced_at="", assigned_to="", service_on="", previous_id=prev.id if prev else None,
                         created_at=now, updated_at=now)
        try:
            with db.begin_nested():
                db.add(row)
        except IntegrityError:           # someone else opened it a moment ago
            row = db.query(FleetIssue).filter(FleetIssue.active_key == key).one()
    if not _log(db, row, "seen", at=at, obs=obs):
        return row
    row.count = (row.count or 0) + 1
    row.first_at, row.last_at = min(row.first_at, at), max(row.last_at, at)
    if at >= row.last_at:
        row.title, row.detail = title, detail or row.detail
        row.missed = 0
    if ORDER[severity] < ORDER[row.severity]:
        _log(db, row, "worse", detail=title)
        row.severity = severity
    if row.status == "serviced" and _dt(at) > _dt(row.serviced_at):
        row.status = "open"
        _log(db, row, "still_reporting", detail="Marked serviced, but the truck reported it again.", at=at)
    row.updated_at = _now()
    return row


def close(db, row: FleetIssue | None, how: str, at: str = "", who: str = "", detail: str = "") -> bool:
    """Close an active issue. A "clear" older than the last report is ignored."""
    if row is None or row.active_key is None:
        return False
    at = at or _now()
    if how in ("cleared", "dropped") and _dt(at) < _dt(row.last_at):
        return False
    row.active_key, row.status = None, "closed"
    row.closed_at, row.closed_how, row.closed_by, row.updated_at = at, how, who, _now()
    _log(db, row, "close" if how in ("manual", "system") else how, who=who, detail=detail, at=at)
    return True


def clear(db, kind: str, vehicle: FleetVehicle | None = None, imei: str = "", code: str = "", at: str = "",
          how: str = "cleared", detail: str = "") -> bool:
    return close(db, active(db, kind, vehicle, imei, code), how, at=at, detail=detail)


# ── what the truck reports ────────────────────────────────────────────

def parse_codes(raw) -> dict[str, str]:
    """'P0420,P0430', ['P0420'] or [{'code','name':[..]}] -> {code: meaning}."""
    out: dict[str, str] = {}
    for c in (re.split(r"[,;\s]+", raw) if isinstance(raw, str) else (raw or [])):
        name = ""
        if isinstance(c, dict):
            n = c.get("name")
            name = ", ".join(str(x) for x in n) if isinstance(n, list) else str(n or "")
            c = c.get("code")
        c = str(c or "").strip().upper()
        if c:
            out[c] = CODE_MEANING.get(c) or name
    return out


def _engine_open(db, v: FleetVehicle) -> list[FleetIssue]:
    return db.query(FleetIssue).filter(FleetIssue.vehicle_id == v.id, FleetIssue.kind == "engine",
                                       FleetIssue.active_key.isnot(None)).all()


def engine_on(db, v: FleetVehicle, raw_codes, at: str, imei: str = "") -> None:
    row = live(db, v.id)
    codes = parse_codes(raw_codes)
    if not codes:
        # Light on, no code sent. Only worth its own card when no code is open.
        if not [i for i in _engine_open(db, v) if i.code]:
            observe(db, "engine", "Check engine light on", "Bouncie didn't send a code.", v, imei, at=at)
    for code, meaning in codes.items():
        observe(db, "engine", f"Check engine: {code}", meaning, v, imei, code=code, at=at)
    if codes:
        for i in _engine_open(db, v):
            if i.code in codes or _dt(at) <= _dt(i.last_at) or (i.missed_at and _dt(at) <= _dt(i.missed_at)):
                continue
            if not i.code:
                close(db, i, "system", at=at, detail="The code arrived: " + ", ".join(codes))
                continue
            i.missed, i.missed_at = (i.missed or 0) + 1, at
            if i.missed >= DROP_AFTER:
                close(db, i, "dropped", at=at,
                      detail=f"Not in the last {DROP_AFTER} engine reports, which listed {', '.join(codes)}.")
    if at >= (row.engine_at or ""):
        row.engine_at, v.mil_on = at, True
        if codes:
            v.dtc_json = json.dumps(sorted(codes))


def engine_off(db, v: FleetVehicle, at: str) -> None:
    """Bouncie says outright that the light is off."""
    row = live(db, v.id)
    if at < (row.engine_at or ""):
        return
    row.engine_at, v.mil_on, v.dtc_json = at, False, "[]"
    for i in _engine_open(db, v):
        close(db, i, "cleared", at=at, detail="Bouncie reports the check engine light is off.")


def battery(db, v: FleetVehicle, status: str, at: str, imei: str = "") -> None:
    row = live(db, v.id)
    if status not in ("normal", "low", "critical") or at < (row.battery_at or ""):
        return
    row.battery_at, v.battery_status = at, status
    if status == "normal":
        clear(db, "battery", v, imei, at=at, detail="Battery back to normal.")
    else:
        observe(db, "battery", f"Battery {status}", "Bouncie's own rating. It doesn't send a voltage.", v, imei, at=at,
                severity="urgent" if status == "critical" else "attention")


def fuel(db, v: FleetVehicle, pct, at: str, imei: str = "") -> None:
    try:
        pct = float(pct)
    except (TypeError, ValueError):
        return
    row = live(db, v.id)
    if not at or not 0 <= pct <= 100 or at <= (row.fuel_at or ""):
        return
    recent = (json.loads(row.fuel_recent_json or "[]") + [round(pct, 1)])[-3:]
    row.fuel_pct, row.fuel_at, row.fuel_recent_json = round(pct, 1), at, json.dumps(recent)
    v.fuel_level_pct = round(pct, 1)
    level = sorted(recent)[len(recent) // 2]       # middle of the last 3: one odd reading changes nothing
    warn, crit = setting(db, "fleet_low_fuel_warn"), setting(db, "fleet_low_fuel_critical")
    if level >= warn + FUEL_HYSTERESIS:
        clear(db, "low_fuel", v, imei, at=at, detail=f"Fuel back up to {round(pct)}%.")
    elif level <= warn and datetime.now(timezone.utc) - _dt(at) <= FUEL_FRESH:
        urgent = level <= crit
        i = observe(db, "low_fuel", "Very low fuel" if urgent else "Low fuel", "", v, imei, at=at,
                    severity="urgent" if urgent else "attention", obs=at[:10] + ("|urgent" if urgent else ""))
        if i.severity == "urgent" and level >= crit + FUEL_HYSTERESIS:     # some gas went in, still low
            i.severity, i.title = "attention", "Low fuel"


def power_back(db, v: FleetVehicle, at: str, imei: str = "") -> None:
    """Any reading after an unplug proves the tracker has power again."""
    for kind in ("unplugged", "silent"):
        i = active(db, kind, v, imei)
        if i is not None and _dt(at) > _dt(i.last_at):
            close(db, i, "cleared", at=at, detail="The tracker is reporting again.")


def check_silence(db) -> None:
    days = setting(db, "fleet_silent_days")
    now = datetime.now(timezone.utc)
    for v in db.query(FleetVehicle).filter(FleetVehicle.status == "active", FleetVehicle.enabled.is_(True),
                                           FleetVehicle.mode == "business", FleetVehicle.last_seen_at != "").all():
        quiet = now - _dt(v.last_seen_at)
        i = active(db, "silent", v)
        if i is not None and _dt(v.last_seen_at) > _dt(i.first_at):
            close(db, i, "cleared", at=v.last_seen_at, detail="The tracker is reporting again.")
        elif i is None and quiet > timedelta(days=days):
            observe(db, "silent", f"No signal for {quiet.days} days",
                    "Normal if the truck hasn't moved: a parked tracker goes to sleep.", v, severity="info")


def backfill(db) -> int:
    """Once: rebuild engine and battery issues from the saved events, so the old
    pile of daily alerts becomes one issue per code with its real first date."""
    if SystemConfig.get(db, CFG_BACKFILLED, "0") == "1":
        return 0
    n = 0
    trucks = {v.id: v for v in db.query(FleetVehicle).all()}
    for ev in (db.query(FleetEvent).filter(FleetEvent.event_type.in_(("mil", "battery")), FleetEvent.status == "processed")
               .order_by(FleetEvent.observed_at).all()):
        v = trucks.get(ev.vehicle_id)
        if v is None:
            continue
        p = json.loads(ev.payload_json or "{}")
        if ev.event_type == "mil":
            d = p.get("mil") or {}
            if str(d.get("value") or "").upper() == "ON":
                engine_on(db, v, d.get("codes"), ev.observed_at, ev.imei)
        else:
            battery(db, v, str((p.get("battery") or {}).get("value") or ""), ev.observed_at, ev.imei)
        n += 1
    SystemConfig.set(db, CFG_BACKFILLED, "1")
    db.commit()
    return n


# ── what a person does ────────────────────────────────────────────────

ACTIONS = ("acknowledge", "assign", "schedule", "serviced", "note", "close")


def act(db, issue_id: str, action: str, who: str, value: str = "", note: str = "") -> FleetIssue:
    row = db.query(FleetIssue).filter(FleetIssue.id == issue_id).first()
    if row is None:
        raise LookupError("No such issue")
    if action not in ACTIONS:
        raise ValueError("Unknown action")
    value, note = (value or "").strip()[:120], (note or "").strip()
    if row.active_key is None and action != "note":
        raise ValueError("This one is already closed")
    if action == "acknowledge":
        if row.status == "open":
            row.status = "acknowledged"
    elif action == "assign":
        row.assigned_to = value
        if value and row.status == "open":
            row.status = "acknowledged"
    elif action == "schedule":
        try:
            row.service_on = datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        except ValueError:
            raise ValueError("Pick a service date")
        row.status = "scheduled"
    elif action == "serviced":
        row.status, row.serviced_at = "serviced", _now()
    elif action == "note":
        if not note:
            raise ValueError("Write the note first")
    elif action == "close":
        if row.kind in SELF_CLEARING:
            raise ValueError("The truck closes this one itself once it stops reporting it. Mark it serviced instead.")
        close(db, row, "manual", who=who, detail=note)
        return row
    row.updated_at = _now()
    _log(db, row, action, who=who, detail=" · ".join(x for x in (value, note) if x))
    return row


def to_dict(row: FleetIssue, label: str = "") -> dict:
    return {
        "id": row.id, "kind": row.kind, "code": row.code, "vehicle_id": row.vehicle_id, "vehicle_label": label,
        "imei_tail": (row.imei or "")[-4:], "is_test": bool(row.is_test), "severity": row.severity, "title": row.title,
        "detail": row.detail, "next_step": NEXT_STEP.get(row.kind, ""), "first_at": row.first_at, "last_at": row.last_at,
        "count": row.count, "status": row.status, "assigned_to": row.assigned_to or "", "service_on": row.service_on or "",
        "serviced_at": row.serviced_at or "", "closed_at": row.closed_at or "", "closed_how": row.closed_how or "",
        "closed_by": row.closed_by or "", "came_back": bool(row.previous_id), "can_close": row.kind not in SELF_CLEARING,
    }


def listing(db, status: str = "open", vehicle_id: str = "", include_test: bool = False) -> list[dict]:
    q = db.query(FleetIssue)
    if status == "open":
        q = q.filter(FleetIssue.active_key.isnot(None))
    elif status == "closed":
        q = q.filter(FleetIssue.active_key.is_(None))
    if vehicle_id:
        q = q.filter(FleetIssue.vehicle_id == vehicle_id)
    if not include_test:
        q = q.filter(FleetIssue.is_test.isnot(True))
    labels = {v.id: v.label for v in db.query(FleetVehicle).all()}
    rows = q.order_by(FleetIssue.last_at.desc()).limit(200).all()
    rows.sort(key=lambda r: ORDER.get(r.severity, 3))
    return [to_dict(r, labels.get(r.vehicle_id, "")) for r in rows]


def history(db, issue_id: str) -> dict:
    row = db.query(FleetIssue).filter(FleetIssue.id == issue_id).first()
    if row is None:
        raise LookupError("No such issue")
    v = db.query(FleetVehicle).filter(FleetVehicle.id == row.vehicle_id).first() if row.vehicle_id else None
    evs = (db.query(FleetIssueEvent).filter(FleetIssueEvent.issue_id == issue_id)
           .order_by(FleetIssueEvent.at.desc()).limit(500).all())
    seen = [e for e in evs if e.kind == "seen"]
    prev = db.query(FleetIssue).filter(FleetIssue.id == row.previous_id).first() if row.previous_id else None
    return {"issue": to_dict(row, v.label if v else ""),
            "log": [{"at": e.at, "kind": e.kind, "who": e.who, "detail": e.detail} for e in evs if e.kind != "seen"],
            "reports": [e.at for e in seen],
            "previous": to_dict(prev, v.label if v else "") if prev else None}
