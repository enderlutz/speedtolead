"""Fleet tables (Bouncie truck trackers). Plan: docs/fleet-bouncie.md.

Lives outside database.py, like services/crew_location.py: create_all builds
these because api/fleet.py imports this module before the app starts.

Identity rules:
- A device (IMEI) is not a vehicle. fleet_device_assignments says which
  vehicle an IMEI was in, and from when to when. A move to another truck closes
  the old assignment and opens a new one. History is never moved to the new VIN.
- Every telemetry row carries is_test, copied from the vehicle's mode when it
  was processed. Test rows never count for business reporting (KPIs, jobs,
  hours, pay, maintenance).
- A business vehicle only reports from reporting_from onward. That time is set
  by an admin after the move is checked, never automatically.

All times are UTC ISO strings, the same as the rest of the app. Screens show
them in Houston time.
"""
from __future__ import annotations

from sqlalchemy import Boolean, Column, Float, Index, Integer, Text, UniqueConstraint

from database import Base


class FleetIntegration(Base):
    """One row per provider account ("bouncie"). Tokens are encrypted and
    never leave the server."""
    __tablename__ = "fleet_integrations"

    id = Column(Text, primary_key=True)                 # "bouncie"
    status = Column(Text, default="disconnected")       # connected | disconnected | needs_reconnect
    account_user_id = Column(Text, default="")          # Bouncie /v1/user id
    account_label = Column(Text, default="")            # Bouncie account name (not shown to non-admins)
    access_token_enc = Column(Text, default="")
    refresh_token_enc = Column(Text, default="")
    access_expires_at = Column(Text, default="")
    connected_at = Column(Text, default="")
    connected_by = Column(Text, default="")
    last_refresh_at = Column(Text, default="")
    last_webhook_at = Column(Text, default="")
    last_sync_at = Column(Text, default="")
    last_error = Column(Text, default="")
    last_error_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class FleetVehicle(Base):
    __tablename__ = "fleet_vehicles"
    __table_args__ = (Index("idx_fleet_vehicles_vin", "vin"),)

    id = Column(Text, primary_key=True)
    vin = Column(Text, default="")
    label = Column(Text, default="")                    # "Company truck", "Test truck"
    make = Column(Text, default="")
    model = Column(Text, default="")
    year = Column(Integer, nullable=True)
    nickname = Column(Text, default="")                 # Bouncie nickName
    mode = Column(Text, default="test")                 # test | business
    enabled = Column(Boolean, default=True)
    reporting_from = Column(Text, default="")           # business reporting starts here (admin-approved); "" = off
    reporting_approved_by = Column(Text, default="")
    status = Column(Text, default="active")             # active | retired
    # Latest provider snapshot. A newer point always wins and an older one never
    # overwrites it.
    last_lat = Column(Float, nullable=True)
    last_lng = Column(Float, nullable=True)
    last_heading = Column(Float, nullable=True)
    last_speed_mph = Column(Float, nullable=True)
    last_address = Column(Text, default="")
    last_seen_at = Column(Text, default="")             # time of the newest known position
    is_running = Column(Boolean, nullable=True)
    odometer_mi = Column(Float, nullable=True)
    odometer_source = Column(Text, default="")          # bouncie | manual
    odometer_at = Column(Text, default="")
    fuel_level_pct = Column(Float, nullable=True)
    battery_status = Column(Text, default="")           # normal | low | critical
    mil_on = Column(Boolean, nullable=True)
    dtc_json = Column(Text, default="[]")
    notes = Column(Text, default="")
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class FleetDeviceAssignment(Base):
    __tablename__ = "fleet_device_assignments"
    __table_args__ = (Index("idx_fleet_assign_imei", "imei", "start_at"),)

    id = Column(Text, primary_key=True)
    imei = Column(Text, nullable=False)
    vehicle_id = Column(Text, nullable=False)
    start_at = Column(Text, nullable=False)             # inclusive
    end_at = Column(Text, nullable=True)                # exclusive; None = still in this vehicle
    verified_vin = Column(Text, default="")             # VIN the device reported when an admin confirmed it
    confirmed_by = Column(Text, default="")
    confirmed_at = Column(Text, default="")
    note = Column(Text, default="")


class FleetEvent(Base):
    """Every webhook body, saved before we answer 200. The raw payload is kept
    for a limited time (see RAW_RETENTION_DAYS in fleet_ingest)."""
    __tablename__ = "fleet_events"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_fleet_events_dedup"),
        Index("idx_fleet_events_status", "status", "received_at"),
        Index("idx_fleet_events_imei", "imei", "observed_at"),
    )

    id = Column(Text, primary_key=True)
    dedup_key = Column(Text, nullable=False)
    source = Column(Text, default="webhook")            # webhook | rest
    event_type = Column(Text, default="")
    imei = Column(Text, default="")
    vin = Column(Text, default="")
    transaction_id = Column(Text, default="")
    observed_at = Column(Text, default="")              # the device's time
    received_at = Column(Text, default="")
    payload_json = Column(Text, default="{}")
    status = Column(Text, default="pending")            # pending | processed | quarantined | error | ignored
    reason = Column(Text, default="")                   # why it was quarantined or failed
    vehicle_id = Column(Text, nullable=True)
    assignment_id = Column(Text, nullable=True)
    is_test = Column(Boolean, default=True)
    attempts = Column(Integer, default=0)
    processed_at = Column(Text, default="")


class FleetTrip(Base):
    __tablename__ = "fleet_trips"
    __table_args__ = (
        UniqueConstraint("transaction_id", name="uq_fleet_trips_txn"),
        Index("idx_fleet_trips_vehicle_start", "vehicle_id", "start_at"),
    )

    id = Column(Text, primary_key=True)
    transaction_id = Column(Text, nullable=False)
    imei = Column(Text, default="")
    vin = Column(Text, default="")
    vehicle_id = Column(Text, nullable=True)
    assignment_id = Column(Text, nullable=True)
    is_test = Column(Boolean, default=True)
    start_at = Column(Text, default="")
    end_at = Column(Text, default="")
    time_zone = Column(Text, default="")
    distance_mi = Column(Float, nullable=True)
    duration_s = Column(Float, nullable=True)
    idle_s = Column(Float, nullable=True)
    max_mph = Column(Float, nullable=True)
    avg_mph = Column(Float, nullable=True)
    fuel_gal = Column(Float, nullable=True)
    start_odometer = Column(Float, nullable=True)
    end_odometer = Column(Float, nullable=True)
    hard_braking = Column(Integer, nullable=True)
    hard_accel = Column(Integer, nullable=True)
    gps_polyline = Column(Text, default="")             # from REST (gps-format=polyline)
    status = Column(Text, default="open")               # open | ended
    reconciled_at = Column(Text, default="")            # last matched against GET /v1/trips
    source = Column(Text, default="webhook")            # webhook | rest | both
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class FleetPosition(Base):
    __tablename__ = "fleet_positions"
    __table_args__ = (
        UniqueConstraint("transaction_id", "at", "lat", "lng", name="uq_fleet_positions_point"),
        Index("idx_fleet_positions_vehicle_at", "vehicle_id", "at"),
    )

    id = Column(Text, primary_key=True)
    transaction_id = Column(Text, default="")
    imei = Column(Text, default="")
    vehicle_id = Column(Text, nullable=True)
    is_test = Column(Boolean, default=True)
    at = Column(Text, nullable=False)
    lat = Column(Float, nullable=False)
    lng = Column(Float, nullable=False)
    speed_mph = Column(Float, nullable=True)
    heading = Column(Float, nullable=True)


class FleetAlert(Base):
    __tablename__ = "fleet_alerts"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_fleet_alerts_dedup"),
        Index("idx_fleet_alerts_open", "resolved_at", "first_at"),
    )

    id = Column(Text, primary_key=True)
    dedup_key = Column(Text, nullable=False)
    kind = Column(Text, default="")        # disconnect | battery | mil | vin_change | unknown_device | webhook_stale | sync_error
    vehicle_id = Column(Text, nullable=True)
    imei = Column(Text, default="")
    is_test = Column(Boolean, default=True)
    message = Column(Text, default="")
    first_at = Column(Text, default="")
    last_at = Column(Text, default="")
    count = Column(Integer, default=1)
    acknowledged_at = Column(Text, default="")
    acknowledged_by = Column(Text, default="")
    resolved_at = Column(Text, default="")


class FleetAudit(Base):
    """Who changed or connected what. Also logs failed webhook checks and sync errors."""
    __tablename__ = "fleet_audit"
    __table_args__ = (Index("idx_fleet_audit_at", "at"),)

    id = Column(Text, primary_key=True)
    at = Column(Text, nullable=False)
    who = Column(Text, default="")
    action = Column(Text, default="")
    detail = Column(Text, default="")


# ── Fleet command center (2026-12-26). New tables only, so an older build of
# the app keeps working next to them and a rollback loses nothing. ─────────

class FleetIssue(Base):
    """One problem on one truck, from the first report until it clears. The
    truck can report it a hundred times; it stays one row (services/fleet_issues.py).

    active_key is filled while the problem is active and NULL once it's closed.
    It's unique, so the database itself refuses a second active copy."""
    __tablename__ = "fleet_issues"
    __table_args__ = (
        UniqueConstraint("active_key", name="uq_fleet_issues_active"),
        Index("idx_fleet_issues_base", "base_key", "first_at"),
        Index("idx_fleet_issues_vehicle", "vehicle_id", "status"),
    )

    id = Column(Text, primary_key=True)
    base_key = Column(Text, nullable=False)             # vehicle (or device) | kind | code
    active_key = Column(Text, nullable=True)
    kind = Column(Text, default="")                     # engine | battery | low_fuel | unplugged | silent | not_shared | device_setup | vin_change | webhook | sync
    code = Column(Text, default="")                     # P0430, ...
    vehicle_id = Column(Text, nullable=True)
    imei = Column(Text, default="")
    is_test = Column(Boolean, default=False)
    severity = Column(Text, default="attention")        # urgent | attention | info
    title = Column(Text, default="")
    detail = Column(Text, default="")
    first_at = Column(Text, default="")                 # truck's time, not ours
    last_at = Column(Text, default="")
    count = Column(Integer, default=0)                  # different reports, never redeliveries
    status = Column(Text, default="open")               # open | acknowledged | scheduled | serviced | closed
    assigned_to = Column(Text, default="")
    service_on = Column(Text, default="")               # YYYY-MM-DD
    serviced_at = Column(Text, default="")              # a person said it was fixed
    closed_at = Column(Text, default="")
    closed_how = Column(Text, default="")               # cleared (the truck said so) | dropped (code left the reports) | manual | system
    closed_by = Column(Text, default="")
    missed = Column(Integer, default=0)                 # newer engine reports that no longer list this code
    missed_at = Column(Text, default="")
    previous_id = Column(Text, nullable=True)           # the earlier episode, when it came back
    created_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class FleetIssueEvent(Base):
    """An issue's history: every separate report and everything a person did."""
    __tablename__ = "fleet_issue_events"
    __table_args__ = (UniqueConstraint("issue_id", "obs_key", name="uq_fleet_issue_events_obs"),)

    id = Column(Text, primary_key=True)
    issue_id = Column(Text, nullable=False)
    obs_key = Column(Text, nullable=False)              # "seen|<time>" for reports, a uuid for people's actions
    at = Column(Text, default="")
    kind = Column(Text, default="")                     # seen | acknowledge | assign | schedule | serviced | note | close | cleared | dropped | worse | still_reporting
    who = Column(Text, default="")
    detail = Column(Text, default="")


class FleetVehicleLive(Base):
    """Readings that need their own time next to fleet_vehicles' snapshot."""
    __tablename__ = "fleet_vehicle_live"

    vehicle_id = Column(Text, primary_key=True)
    fuel_pct = Column(Float, nullable=True)
    fuel_at = Column(Text, default="")
    fuel_recent_json = Column(Text, default="[]")       # the last 3 readings; the float bounces while driving
    battery_at = Column(Text, default="")
    engine_at = Column(Text, default="")                # last time the engine light's state was reported, on or off
    reported_json = Column(Text, default="[]")          # what this truck's computer says it can report
    availability = Column(Text, default="")             # "" (nobody decided) | ready | hold. Always a person's call.
    availability_note = Column(Text, default="")
    availability_by = Column(Text, default="")
    availability_at = Column(Text, default="")
    updated_at = Column(Text, default="")


class FleetDriver(Base):
    """Who normally drives a truck, and since when."""
    __tablename__ = "fleet_drivers"
    __table_args__ = (Index("idx_fleet_drivers_vehicle", "vehicle_id", "start_at"),)

    id = Column(Text, primary_key=True)
    vehicle_id = Column(Text, nullable=False)
    name = Column(Text, default="")
    start_at = Column(Text, default="")
    end_at = Column(Text, nullable=True)
    set_by = Column(Text, default="")


class FleetTripPlace(Base):
    """The address Bouncie gave for where a trip ended. Only kept when it was
    read right after that trip, never guessed later."""
    __tablename__ = "fleet_trip_places"

    trip_id = Column(Text, primary_key=True)
    end_address = Column(Text, default="")
    at = Column(Text, default="")
