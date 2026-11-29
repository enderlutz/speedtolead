"""Fleet (Bouncie truck trackers): the HTTP endpoints. Plan: docs/fleet-bouncie.md.

  GET  /integrations/bouncie/auth-url     admin: start the Bouncie sign-in (PKCE)
  GET  /integrations/bouncie/callback     Bouncie sends the browser back here; checked by one-time state
  POST /integrations/bouncie/webhook      Bouncie pushes events; checked by the webhook key
  POST /integrations/bouncie/disconnect   admin
  POST /integrations/bouncie/sync         admin: refresh vehicles and catch up trips now
  GET  /fleet/health | overview | devices | quarantine | alerts | audit
  GET  /fleet/vehicles/{id}?day=YYYY-MM-DD
  POST /fleet/devices/setup | /fleet/devices/transfer
  POST /fleet/vehicles/{id} (label, enabled, notes)
  POST /fleet/vehicles/{id}/reporting (start business reporting) | DELETE (stop it)
  POST /fleet/alerts/{id}/ack | /resolve
  POST /fleet/flags

Everything except the callback and the webhook is admin-only. Locations,
VINs and tokens never reach a non-admin. Tokens never reach any browser.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from api.auth import require_admin
from config import get_settings
from database import SystemConfig, get_db
from services import bouncie_client as bc
from services import fleet_ingest as fi
from services.fleet_models import FleetAlert, FleetAudit, FleetDeviceAssignment, FleetEvent, FleetVehicle

router = APIRouter()
logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _who(user: dict) -> str:
    return str(user.get("sub") or "")


def _bad(e: Exception):
    raise HTTPException(status_code=400, detail=str(e))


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
        out = fi.sync_all(db, days=max(1, min(body.days, 60)))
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
        return fi.overview(db)
    finally:
        db.close()


@router.get("/fleet/vehicles/{vehicle_id}")
def fleet_vehicle(vehicle_id: str, day: str = "", user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return fi.vehicle_detail(db, vehicle_id, day or None)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    finally:
        db.close()


@router.get("/fleet/devices")
def fleet_devices(user: dict = Depends(require_admin)):
    """What Bouncie last said is plugged in where, next to what we have set up."""
    db = get_db()
    try:
        out = []
        for d in fi.inventory(db):
            a = fi.assignment_at(db, d["imei"], _now())
            v = db.query(FleetVehicle).filter(FleetVehicle.id == a.vehicle_id).first() if a else None
            state = "not_set_up" if v is None else ("matches" if not d["vin"] or d["vin"] == v.vin else "vin_changed")
            out.append({**d, "state": state, "vehicle_id": v.id if v else None, "vehicle_label": v.label if v else "",
                        "vehicle_vin": v.vin if v else "", "vehicle_mode": v.mode if v else ""})
        return {"devices": out}
    finally:
        db.close()


class SetupBody(BaseModel):
    imei: str
    vin: str
    label: str
    mode: str = "test"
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


@router.get("/fleet/alerts")
def fleet_alerts(open_only: bool = True, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        q = db.query(FleetAlert)
        if open_only:
            q = q.filter(FleetAlert.resolved_at == "")
        return {"alerts": [fi.alert_dict(a) for a in q.order_by(FleetAlert.last_at.desc()).limit(100).all()]}
    finally:
        db.close()


def _alert_action(alert_id: str, user: dict, field: str):
    db = get_db()
    try:
        a = db.query(FleetAlert).filter(FleetAlert.id == alert_id).first()
        if a is None:
            raise HTTPException(status_code=404, detail="No such alert")
        if field == "ack":
            a.acknowledged_at, a.acknowledged_by = _now(), _who(user)
        else:
            a.resolved_at = _now()
            a.acknowledged_at = a.acknowledged_at or _now()
            a.acknowledged_by = a.acknowledged_by or _who(user)
        fi.audit(db, _who(user), f"alert_{field}", f"{a.kind}: {a.message[:120]}")
        db.commit()
        return {"alert": fi.alert_dict(a)}
    finally:
        db.close()


@router.post("/fleet/alerts/{alert_id}/ack")
def fleet_alert_ack(alert_id: str, user: dict = Depends(require_admin)):
    return _alert_action(alert_id, user, "ack")


@router.post("/fleet/alerts/{alert_id}/resolve")
def fleet_alert_resolve(alert_id: str, user: dict = Depends(require_admin)):
    return _alert_action(alert_id, user, "resolve")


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
    """Background loop: work through saved events, and every 30 minutes refresh
    vehicles and catch up trips."""
    db = get_db()
    try:
        fi.process_pending(db)
        row = bc.integration(db)
        last = row.last_sync_at
        due = not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() > 1800
        if row.status == "connected" and due:
            fi.sync_all(db, days=2)
            fi.process_pending(db)
    finally:
        db.close()


# Imported so create_all builds the tables before the app starts.
_ = (FleetDeviceAssignment,)
