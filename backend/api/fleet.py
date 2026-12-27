"""Fleet (Bouncie truck trackers): the HTTP endpoints. Plan: docs/fleet-bouncie.md.

  GET  /integrations/bouncie/auth-url     admin: start the Bouncie sign-in (PKCE)
  GET  /integrations/bouncie/callback     Bouncie sends the browser back here; checked by one-time state
  POST /integrations/bouncie/webhook      Bouncie pushes events; checked by the webhook key
  POST /integrations/bouncie/disconnect   admin
  POST /integrations/bouncie/sync         admin: refresh vehicles and catch up trips now
  GET  /fleet/health | overview | devices | quarantine | audit | staff
  GET  /fleet/report | trips | trips.csv  ?from=&to=&vehicle=   (Houston days, both included)
  GET  /fleet/trips/{id}                 one trip with its route and stops
  GET  /fleet/issues | /fleet/issues/{id}
  POST /fleet/devices/setup | /fleet/devices/transfer
  POST /fleet/vehicles/{id} (label, enabled, notes)
  POST /fleet/vehicles/{id}/reporting (start business reporting) | DELETE (stop it)
  POST /fleet/vehicles/{id}/classify (company truck or test) | /driver | /availability
  POST /fleet/issues/{id}/{acknowledge|assign|schedule|serviced|note|close}
  POST /fleet/settings (gas price, low-fuel levels)
  POST /fleet/flags

Everything except the callback and the webhook is admin-only. Locations,
VINs and tokens never reach a non-admin. Tokens never reach any browser.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from api.auth import require_admin
from config import get_settings
from database import Employee, SystemConfig, get_db
from services import bouncie_client as bc
from services import fleet_ingest as fi
from services import fleet_issues, fleet_stats
from services.fleet_models import FleetAudit, FleetDeviceAssignment, FleetEvent, FleetTrip, FleetVehicle

router = APIRouter()
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _who(user: dict) -> str:
    return str(user.get("sub") or "")


def _bad(e: Exception):
    raise HTTPException(status_code=404 if isinstance(e, LookupError) else 400, detail=str(e))


# ── Bouncie sign-in ───────────────────────────────────────────────────

@router.get("/integrations/bouncie/auth-url")
def bouncie_auth_url(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        missing = bc.missing_config()
        if missing:
            raise HTTPException(status_code=400, detail="Set these on the server first: " + ", ".join(missing))
        url = bc.build_auth_url(db, _who(user))
        fi.audit(db, _who(user), "connect_started")
        db.commit()
        return {"url": url}
    except bc.BouncieError as e:
        _bad(e)
    finally:
        db.close()


@router.get("/integrations/bouncie/callback")
def bouncie_callback(code: str = "", state: str = "", error: str = ""):
    back = (get_settings().frontend_url or "").rstrip("/") + "/fleet"
    db = get_db()
    try:
        if error:
            fi.audit(db, "", "connect_failed", f"provider error: {error[:80]}")
            db.commit()
            return RedirectResponse(url=f"{back}?bouncie=error")
        try:
            verifier, who = bc.consume_state(db, state)
        except bc.BouncieError as e:
            fi.audit(db, "", "connect_failed", str(e)[:200])
            db.commit()
            return RedirectResponse(url=f"{back}?bouncie=state")
        if not code:
            return RedirectResponse(url=f"{back}?bouncie=error")
        try:
            bc.exchange_code(db, code, verifier, who)
        except bc.BouncieError as e:
            fi.audit(db, who, "connect_failed", str(e)[:200])
            db.commit()
            return RedirectResponse(url=f"{back}?bouncie=token")
        fi.audit(db, who, "connected")
        db.commit()
        try:
            fi.sync_all(db, days=30)     # first backfill: last 30 days, in 7-day windows
        except Exception:
            logger.exception("First Bouncie sync failed")
        return RedirectResponse(url=f"{back}?bouncie=connected")
    finally:
        db.close()


@router.post("/integrations/bouncie/disconnect")
def bouncie_disconnect(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        bc.disconnect(db, _who(user))
        fi.audit(db, _who(user), "disconnected")
        db.commit()
        return {"ok": True}
    finally:
        db.close()


class SyncBody(BaseModel):
    days: int = 3


@router.post("/integrations/bouncie/sync")
def bouncie_sync(body: SyncBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        left = fi.cooldown_left(db)
        if left:
            raise HTTPException(status_code=429, detail=f"Just synced. Try again in {left} seconds.")
        out = fi.sync_all(db, days=max(1, min(body.days, 60)), wait=0)
        if out.get("busy"):
            raise HTTPException(status_code=409, detail="A sync is already running")
        if out.get("skipped"):
            raise HTTPException(status_code=409, detail="Bouncie isn't connected. Reconnect it under Devices.")
        if out.get("error"):
            raise HTTPException(status_code=502, detail="Bouncie sync failed: " + out["error"])
        fi.process_pending(db)
        return out
    finally:
        db.close()


# ── webhook ───────────────────────────────────────────────────────────

def _process_in_background():
    db = get_db()
    try:
        fi.process_pending(db)
    except Exception:
        logger.exception("Fleet background processing failed")
    finally:
        db.close()


@router.post("/integrations/bouncie/webhook")
async def bouncie_webhook(request: Request, background: BackgroundTasks):
    # Never send an Authorization header back: Bouncie treats one in our reply
    # as a new webhook key.
    ok, why = fi.check_webhook_auth(request.headers.get("authorization"),
                                    request.headers.get("x-bouncie-authorization"))
    if not ok:
        db = get_db()
        try:
            fi.audit(db, "bouncie", "webhook_rejected", why)
            db.commit()
        finally:
            db.close()
        return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > fi.MAX_BODY_BYTES:
        return JSONResponse({"ok": False, "error": "too large"}, status_code=413)
    raw = await request.body()
    if len(raw) > fi.MAX_BODY_BYTES:
        return JSONResponse({"ok": False, "error": "too large"}, status_code=413)
    try:
        payload = json.loads(raw or b"null")
    except ValueError:
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)

    db = get_db()
    try:
        row = bc.integration(db)
        row.last_webhook_at = _now()
        db.commit()
        problem = fi.validate_payload(payload)
        if problem:
            # Save it marked ignored and still answer 200. A schema we don't know
            # should never make Bouncie retry until it switches the webhook off.
            ev, dup = fi.store_event(db, payload if isinstance(payload, dict) else {"raw": payload})
            if ev is not None:
                ev.status, ev.reason = "ignored", problem
                db.commit()
            return {"ok": True, "ignored": problem}
        ev, dup = fi.store_event(db, payload)
    finally:
        db.close()
    if not dup:
        background.add_task(_process_in_background)
    return {"ok": True, "duplicate": dup}


# ── fleet page ────────────────────────────────────────────────────────

@router.get("/fleet/health")
def fleet_health(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fi.health(db)
    finally:
        db.close()


@router.get("/fleet/overview")
def fleet_overview(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        if not fi.flag(db, "fleet_ui"):
            return {"off": True, "vehicles": []}
        return fleet_stats.overview(db)
    finally:
        db.close()


@router.get("/fleet/devices")
def fleet_devices(user: dict = Depends(require_admin)):
    """Every tracker Bouncie lists or we have set up, and which truck it's in."""
    db = get_db()
    try:
        return {"devices": fleet_stats.devices(db)}
    finally:
        db.close()


@router.get("/fleet/staff")
def fleet_staff(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        rows = db.query(Employee).filter(Employee.status == "active").order_by(Employee.first_name).all()
        return {"names": [(e.display_name or f"{e.first_name} {e.last_name}").strip() for e in rows]}
    finally:
        db.close()


# ── numbers and trips ─────────────────────────────────────────────────

@router.get("/fleet/report")
def fleet_report(start: str = Query(alias="from"), end: str = Query(alias="to"), vehicle: str = "",
                 user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fleet_stats.report(db, start, end, vehicle)
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


@router.get("/fleet/trips.csv")
def fleet_trips_csv(start: str = Query(alias="from"), end: str = Query(alias="to"), vehicle: str = "",
                    user: dict = Depends(require_admin)):
    db = get_db()
    try:
        text = fleet_stats.trips_csv(db, start, end, vehicle)
        fi.audit(db, _who(user), "export_trips", f"{start} to {end}")
        db.commit()
        return Response(text, media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="fleet-trips-{start[:10]}-to-{end[:10]}.csv"'})
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


@router.get("/fleet/trips")
def fleet_trips(start: str = Query(alias="from"), end: str = Query(alias="to"), vehicle: str = "", offset: int = 0,
                limit: int = 50, routes: bool = False, oldest_first: bool = False, include_test: bool = False,
                user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fleet_stats.trips_page(db, start, end, vehicle, offset, limit, newest_first=not oldest_first, routes=routes,
                                      include_test=include_test)
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


@router.get("/fleet/trips/{trip_id}")
def fleet_trip(trip_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fleet_stats.trip_detail(db, trip_id)
    except LookupError as e:
        _bad(e)
    finally:
        db.close()


class SetupBody(BaseModel):
    imei: str
    vin: str
    label: str
    mode: str                    # no default: "test" used to be one, and Truck 002 went in as a test by accident
    start_at: str = ""
    make: str = ""
    model: str = ""
    year: int | None = None


def _backfill(db) -> None:
    """Right after a setup or a move: pull the truck's last spot and the last
    30 days of trips now instead of waiting for the 30-minute catch-up (the
    first pull on connect skipped them because no truck was set up yet)."""
    try:
        fi.sync_all(db, days=30)
    except Exception:
        logger.exception("Fleet backfill after setup failed")


@router.post("/fleet/devices/setup")
def fleet_setup(body: SetupBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        v = fi.setup_device(db, _who(user), body.imei, body.vin, body.label, body.mode, body.start_at,
                            body.make, body.model, body.year)
        _backfill(db)
        if body.mode == "business" and v.mode == "business" and not v.reporting_from:
            fi.classify_vehicle(db, _who(user), v.id, "business", body.start_at)     # counts from its first trip
        return {"vehicle": fi.vehicle_dict(v)}
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


class TransferBody(BaseModel):
    imei: str
    new_vin: str
    effective_at: str
    label: str = "Company truck"
    make: str = ""
    model: str = ""
    year: int | None = None


@router.post("/fleet/devices/transfer")
def fleet_transfer(body: TransferBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        v = fi.confirm_transfer(db, _who(user), body.imei, body.new_vin, body.effective_at, body.label,
                                body.make, body.model, body.year)
        _backfill(db)
        return {"vehicle": fi.vehicle_dict(v)}
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


class VehicleBody(BaseModel):
    label: str | None = None
    enabled: bool | None = None
    notes: str | None = None


@router.post("/fleet/vehicles/{vehicle_id}")
def fleet_vehicle_edit(vehicle_id: str, body: VehicleBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        v = db.query(FleetVehicle).filter(FleetVehicle.id == vehicle_id).first()
        if v is None:
            raise HTTPException(status_code=404, detail="No such vehicle")
        changes = []
        if body.label is not None and body.label.strip():
            changes.append(f"label {v.label!r}->{body.label.strip()!r}")
            v.label = body.label.strip()
        if body.enabled is not None and body.enabled != bool(v.enabled):
            changes.append(f"enabled->{body.enabled}")
            v.enabled = body.enabled
        if body.notes is not None:
            v.notes = body.notes[:2000]
            changes.append("notes")
        v.updated_at = _now()
        fi.audit(db, _who(user), "edit_vehicle", f"{v.vin}: " + ", ".join(changes))
        db.commit()
        if body.enabled:
            fi.requeue_quarantined(db)
            fi.process_pending(db)
        return {"vehicle": fi.vehicle_dict(v)}
    finally:
        db.close()


class ClassifyBody(BaseModel):
    mode: str                    # business | test
    from_at: str = ""            # company truck: count from here ("" = from its first trip)


@router.post("/fleet/vehicles/{vehicle_id}/classify")
def fleet_classify(vehicle_id: str, body: ClassifyBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fi.classify_vehicle(db, _who(user), vehicle_id, body.mode, body.from_at)
    except (ValueError, LookupError) as e:
        _bad(e)
    finally:
        db.close()


class DriverBody(BaseModel):
    name: str = ""


@router.post("/fleet/vehicles/{vehicle_id}/driver")
def fleet_driver(vehicle_id: str, body: DriverBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        fi.set_driver(db, _who(user), vehicle_id, body.name)
        return {"ok": True}
    except (ValueError, LookupError) as e:
        _bad(e)
    finally:
        db.close()


class AvailabilityBody(BaseModel):
    state: str = ""              # "" | ready | hold
    note: str = ""


@router.post("/fleet/vehicles/{vehicle_id}/availability")
def fleet_availability(vehicle_id: str, body: AvailabilityBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        fi.set_availability(db, _who(user), vehicle_id, body.state, body.note)
        return {"ok": True}
    except (ValueError, LookupError) as e:
        _bad(e)
    finally:
        db.close()


class ReportingBody(BaseModel):
    from_at: str


@router.post("/fleet/vehicles/{vehicle_id}/reporting")
def fleet_reporting_on(vehicle_id: str, body: ReportingBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"vehicle": fi.vehicle_dict(fi.approve_reporting(db, _who(user), vehicle_id, body.from_at))}
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


@router.delete("/fleet/vehicles/{vehicle_id}/reporting")
def fleet_reporting_off(vehicle_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"vehicle": fi.vehicle_dict(fi.stop_reporting(db, _who(user), vehicle_id))}
    except ValueError as e:
        _bad(e)
    finally:
        db.close()


@router.get("/fleet/quarantine")
def fleet_quarantine(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        rows = (db.query(FleetEvent).filter(FleetEvent.status.in_(("quarantined", "error", "ignored")))
                .order_by(FleetEvent.observed_at.desc()).limit(200).all())
        return {"events": [{"id": e.id, "status": e.status, "type": e.event_type, "imei_tail": e.imei[-4:],
                            "vin": e.vin, "observed_at": e.observed_at, "reason": e.reason} for e in rows]}
    finally:
        db.close()


# ── issues ────────────────────────────────────────────────────────────

@router.get("/fleet/issues")
def fleet_issue_list(status: str = "open", vehicle: str = "", include_test: bool = False, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"issues": fleet_issues.listing(db, status, vehicle, include_test)}
    finally:
        db.close()


@router.get("/fleet/issues/{issue_id}")
def fleet_issue(issue_id: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fleet_issues.history(db, issue_id)
    except LookupError as e:
        _bad(e)
    finally:
        db.close()


class IssueBody(BaseModel):
    value: str = ""              # who it's assigned to, or the service date
    note: str = ""


@router.post("/fleet/issues/{issue_id}/{action}")
def fleet_issue_act(issue_id: str, action: str, body: IssueBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        row = fleet_issues.act(db, issue_id, action, _who(user), body.value, body.note)
        fi.audit(db, _who(user), f"issue_{action}", f"{row.title}: {body.value} {body.note}".strip())
        db.commit()
        return fleet_issues.history(db, issue_id)
    except (ValueError, LookupError) as e:
        _bad(e)
    finally:
        db.close()


class SettingsBody(BaseModel):
    gas_price: float | None = None
    low_fuel_warn: float | None = None
    low_fuel_critical: float | None = None


@router.post("/fleet/settings")
def fleet_settings(body: SettingsBody, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        if body.gas_price is not None and not 0 <= body.gas_price <= 20:
            _bad(ValueError("Gas price should be dollars per gallon, like 2.79"))
        warn = body.low_fuel_warn if body.low_fuel_warn is not None else fleet_issues.setting(db, "fleet_low_fuel_warn")
        crit = body.low_fuel_critical if body.low_fuel_critical is not None else fleet_issues.setting(db, "fleet_low_fuel_critical")
        if not 0 < crit < warn <= 60:
            _bad(ValueError("Low fuel must be 60% or less, and very low must be under it"))
        for key, val in (("fleet_gas_price", body.gas_price), ("fleet_low_fuel_warn", body.low_fuel_warn),
                         ("fleet_low_fuel_critical", body.low_fuel_critical)):
            if val is not None:
                SystemConfig.set(db, key, str(val) if val else "")
        fi.audit(db, _who(user), "settings", str(body.model_dump(exclude_none=True)))
        db.commit()
        return {"gas_price": fleet_issues.setting(db, "fleet_gas_price"), "low_fuel_warn": warn, "low_fuel_critical": crit}
    finally:
        db.close()


class FlagBody(BaseModel):
    name: str
    on: bool


@router.post("/fleet/flags")
def fleet_flag(body: FlagBody, user: dict = Depends(require_admin)):
    if body.name not in fi.FLAGS:
        raise HTTPException(status_code=400, detail="Unknown flag")
    if body.name in ("fleet_job_matching", "fleet_payroll_review") and body.on:
        raise HTTPException(status_code=400, detail="That part isn't built yet")
    db = get_db()
    try:
        SystemConfig.set(db, body.name, "1" if body.on else "0")
        fi.audit(db, _who(user), "flag", f"{body.name}={'on' if body.on else 'off'}")
        db.commit()
        if body.name == "fleet_ingest" and body.on:
            fi.process_pending(db)
        return {"flags": {k: fi.flag(db, k) for k in fi.FLAGS}}
    finally:
        db.close()


@router.get("/fleet/audit")
def fleet_audit(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        rows = db.query(FleetAudit).order_by(FleetAudit.at.desc()).limit(100).all()
        return {"audit": [{"at": r.at, "who": r.who, "action": r.action, "detail": r.detail} for r in rows]}
    finally:
        db.close()


def sync_tick() -> None:
    """Background loop, every 2 minutes: work through saved events, refresh
    everything every 30 minutes, and re-read the trucks soon after a trip ends
    (for the address it parked at, fuel and the engine light)."""
    db = get_db()
    try:
        fleet_issues.backfill(db)
        fi.process_pending(db)
        fleet_issues.check_silence(db)
        db.commit()
        row = bc.integration(db)
        if row.status != "connected":
            return
        last = row.last_sync_at
        if not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() > 1800:
            fi.sync_all(db, days=2, wait=0)
            fi.process_pending(db)
            return
        ended = db.query(FleetTrip.end_at).filter(FleetTrip.status == "ended").order_by(FleetTrip.end_at.desc()).first()
        if ended and ended[0] > (fi.sync_status(db).get("inventory_at") or ""):
            try:
                fi.sync_inventory(db)
            except bc.BouncieError as e:         # the 30-minute sync reports it if it lasts
                db.rollback()
                logger.warning(f"Fleet refresh after a trip failed: {e}")
    finally:
        db.close()


# Imported so create_all builds the tables before the app starts.
_ = (FleetDeviceAssignment,)
