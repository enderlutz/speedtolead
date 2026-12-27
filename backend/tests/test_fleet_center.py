"""Fleet command center (2026-12-26): one issue per problem, company or test,
safe syncing, and the trip totals. Shapes match what Bouncie really sent in
December (ISO times, "timezone", codes as "P0420,P0430"). No network."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from database import SystemConfig
from services import bouncie_client as bc
from services import fleet_ingest as fi
from services import fleet_issues as issues
from services import fleet_stats as fs
from services.fleet_models import FleetDriver, FleetEvent, FleetIssue, FleetIssueEvent, FleetPosition, FleetTrip, FleetVehicle

A, B = "861234567890001", "861234567890002"
VIN_A, VIN_B = "1FTFW1ET3DFB00001", "1FTFW1ET3DFB00002"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso(minutes_ago=0):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def listed(*imeis, **stats):
    vins = {A: VIN_A, B: VIN_B}
    return [{"imei": i, "vin": vins[i], "nickName": f"Truck\u00a0{n}", "model": {"make": "FORD", "name": "F-150", "year": 2013},
             "stats": {"lastUpdated": iso(5), **stats}} for n, i in enumerate(imeis, 1)]


@pytest.fixture
def trucks(db, monkeypatch):
    """Both trackers connected. A is a company truck, B went in as a test (as Truck 002 did)."""
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A, B))
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, a, b: [])
    monkeypatch.setattr(bc.time, "sleep", lambda s: None)
    bc.integration(db).status = "connected"
    db.commit()
    fi.sync_all(db)
    a = fi.setup_device(db, "alan", A, VIN_A, "Sterling Truck 001", "business")
    b = fi.setup_device(db, "alan", B, VIN_B, "Sterling Truck 002", "test")
    return a, b


def trip(db, v, imei, start, miles=10.0, minutes=30, idle_min=5, gal=0.5, status="ended", **kw):
    t = FleetTrip(id=f"t{db.query(FleetTrip).count()}", transaction_id=f"x{db.query(FleetTrip).count()}", imei=imei, vehicle_id=v.id,
                  is_test=v.mode == "test", start_at=start, status=status, distance_mi=miles, duration_s=minutes * 60,
                  idle_s=idle_min * 60, fuel_gal=gal, hard_braking=0, hard_accel=0, gps_polyline="", reconciled_at=start, source="both",
                  end_at=(datetime.fromisoformat(start) + timedelta(minutes=minutes)).isoformat())
    for k, x in kw.items():
        setattr(t, k, x)
    db.add(t)
    db.commit()
    return t


def mil(db, imei, vin, codes, minutes_ago):
    fi.store_event(db, {"eventType": "mil", "imei": imei, "vin": vin, "mil": {"timestamp": iso(minutes_ago), "value": "ON", "codes": codes}})
    fi.process_pending(db)


def engine(db):
    return {i.code: i for i in db.query(FleetIssue).filter(FleetIssue.kind == "engine").all()}


# ── one issue per problem ─────────────────────────────────────────────

def test_a_code_reported_for_weeks_is_one_issue_and_replays_dont_count(db, trucks):
    for day in range(27):
        mil(db, A, VIN_A, "P0430", 60 * 24 * (27 - day))
    mil(db, A, VIN_A, "P0430", 60 * 24 * 3)                      # the same event again
    i = db.query(FleetIssue).filter(FleetIssue.kind == "engine").one()
    assert i.count == 27 and i.status == "open" and i.title == "Check engine: P0430"
    assert (datetime.fromisoformat(i.last_at) - datetime.fromisoformat(i.first_at)).days == 26


def test_two_codes_then_one_drops_out_of_the_reports(db, trucks):
    for m in (900, 890):
        mil(db, A, VIN_A, "P0420,P0430", m)
    for m in range(800, 800 - 10 * (issues.DROP_AFTER - 1), -10):
        mil(db, A, VIN_A, "P0430", m)
    assert engine(db)["P0420"].active_key                         # not yet: too few reports to say so
    mil(db, A, VIN_A, "P0430", 700)
    got = engine(db)
    assert got["P0420"].closed_how == "dropped" and got["P0430"].active_key


def test_events_out_of_order_keep_the_real_first_and_last_times(db, trucks):
    for m in (10, 500, 100):
        mil(db, A, VIN_A, "P0430", m)
    i = engine(db)["P0430"]
    assert (i.first_at, i.last_at, i.count) == (iso(500), iso(10), 3)


def test_clear_then_back_again_is_a_new_linked_issue(db, trucks):
    a, _ = trucks
    mil(db, A, VIN_A, "P0430", 300)
    issues.engine_off(db, a, iso(400))                            # older than the report: proves nothing
    assert engine(db)["P0430"].active_key
    issues.engine_off(db, a, iso(200))
    first = engine(db)["P0430"]
    assert first.closed_how == "cleared" and a.mil_on is False
    mil(db, A, VIN_A, "P0430", 250)                               # late, from before it cleared: stays closed
    assert db.query(FleetIssue).filter(FleetIssue.kind == "engine").count() == 1
    mil(db, A, VIN_A, "P0430", 50)
    again = db.query(FleetIssue).filter(FleetIssue.kind == "engine", FleetIssue.active_key.isnot(None)).one()
    assert again.previous_id == first.id and again.count == 1


def test_an_empty_code_list_or_silence_never_clears_the_engine_light(db, trucks, monkeypatch):
    """Truck 001's list came back empty while the light was on, and the sync wiped the code."""
    a, _ = trucks
    mil(db, A, VIN_A, "P0430", 60)
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A, B, mil={"milOn": True, "lastUpdated": iso(5), "qualifiedDtcList": []}))
    fi.sync_all(db)
    db.refresh(a)
    assert a.mil_on is True and json.loads(a.dtc_json) == ["P0430"]
    assert engine(db)["P0430"].active_key
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A, B, mil={"milOn": False, "lastUpdated": iso(1), "qualifiedDtcList": []}))
    fi.sync_all(db)
    assert engine(db)["P0430"].closed_how == "cleared"


def test_people_can_work_an_issue_but_cant_hide_a_live_code(db, trucks):
    mil(db, A, VIN_A, "P0430", 60)
    i = engine(db)["P0430"]
    issues.act(db, i.id, "acknowledge", "alan")
    mil(db, A, VIN_A, "P0430", 50)
    assert i.status == "acknowledged"                             # a repeat doesn't reopen it
    issues.act(db, i.id, "assign", "alan", "Jose")
    issues.act(db, i.id, "schedule", "alan", "2027-01-04")
    assert (i.assigned_to, i.service_on, i.status) == ("Jose", "2027-01-04", "scheduled")
    with pytest.raises(ValueError):
        issues.act(db, i.id, "close", "alan")
    issues.act(db, i.id, "serviced", "alan", note="new sensor")
    i.serviced_at = iso(40)
    db.commit()
    mil(db, A, VIN_A, "P0430", 30)
    assert i.status == "open" and i.active_key                    # the truck disagrees
    kinds = [e["kind"] for e in issues.history(db, i.id)["log"]]
    assert {"acknowledge", "assign", "schedule", "serviced", "still_reporting"} <= set(kinds)


def test_the_database_refuses_a_second_active_copy(db, trucks):
    from sqlalchemy.exc import IntegrityError
    mil(db, A, VIN_A, "P0430", 60)
    key = engine(db)["P0430"].active_key
    db.add(FleetIssue(id="copy", base_key=key, active_key=key))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_low_fuel_ignores_one_odd_reading_and_clears_with_room_to_spare(db, trucks):
    a, _ = trucks
    def low():
        return issues.active(db, "low_fuel", a, A)
    for m, pct in ((60, 40), (58, 12), (56, 39)):                 # the float bounced once
        issues.fuel(db, a, pct, iso(m), A)
    assert low() is None
    for m, pct in ((50, 24), (48, 23), (46, 24)):
        issues.fuel(db, a, pct, iso(m), A)
    assert low().severity == "attention"
    for m, pct in ((40, 27), (38, 28), (36, 27)):                 # above 25 but not clearly
        issues.fuel(db, a, pct, iso(m), A)
    assert low() is not None
    for m, pct in ((30, 9), (28, 8), (26, 9)):
        issues.fuel(db, a, pct, iso(m), A)
    assert low().severity == "urgent"
    issues.fuel(db, a, 90, iso(500), A)                           # an old reading changes nothing
    assert issues.live(db, a.id).fuel_pct == 9
    for m, pct in ((10, 80), (8, 81)):
        issues.fuel(db, a, pct, iso(m), A)
    assert low() is None
    assert db.query(FleetIssue).filter(FleetIssue.kind == "low_fuel").count() == 1


def test_old_events_become_one_issue_once(db, trucks):
    for m in (3000, 1500, 60):
        mil(db, A, VIN_A, "P0430", m)
    db.query(FleetIssueEvent).delete()
    db.query(FleetIssue).delete()
    db.commit()
    assert issues.backfill(db) == 3 and engine(db)["P0430"].count == 3
    assert issues.backfill(db) == 0


# ── both trucks, company or test ──────────────────────────────────────

def test_marking_truck_002_as_company_counts_its_old_trips_and_can_be_undone(db, trucks):
    a, b = trucks
    fi.classify_vehicle(db, "alan", a.id, "business", iso(5000))
    trip(db, a, A, iso(300))
    trip(db, b, B, iso(3000), miles=20)
    trip(db, b, B, iso(200), miles=5)
    db.add(FleetPosition(id="p", transaction_id="x2", vehicle_id=b.id, is_test=True, at=iso(200), lat=29.9, lng=-95.6))
    db.commit()
    lo, hi = fs.houston_day(iso(5000)), fs.houston_day(iso(0))
    before = fs.report(db, lo, hi)
    assert before["total"]["miles"] == 10 and [x["label"] for x in before["not_counted"]] == ["Sterling Truck 002"]

    assert fi.classify_vehicle(db, "alan", b.id, "business") == {"trips": 2, "from": iso(3000)}
    after = fs.report(db, lo, hi)
    assert after["total"]["miles"] == 35 and after["not_counted"] == [] and len(after["trucks"]) == 2
    assert db.query(FleetPosition).filter(FleetPosition.is_test.is_(True)).count() == 0

    fi.classify_vehicle(db, "alan", b.id, "test")
    assert fs.report(db, lo, hi)["total"]["miles"] == 10
    with pytest.raises(ValueError):
        fi.classify_vehicle(db, "alan", b.id, "maybe")


def test_resync_and_reconnect_keep_name_kind_tracker_and_history(db, trucks):
    a, b = trucks
    fi.classify_vehicle(db, "alan", b.id, "business")
    b.label = "Chris's truck"
    db.commit()
    def snap():
        db.expire_all()
        return [(v.id, v.label, v.mode, v.reporting_from) for v in db.query(FleetVehicle).order_by(FleetVehicle.id).all()]
    was = snap()
    for _ in range(3):
        fi.sync_all(db)
    bc.disconnect(db, "alan")
    bc.integration(db).status = "connected"
    db.commit()
    fi.sync_all(db)
    assert snap() == was and len(fs.devices(db)) == 2
    with pytest.raises(ValueError):
        fi.setup_device(db, "alan", B, VIN_B, "Copy", "test")


def test_a_truck_that_leaves_bouncies_list_is_flagged_not_forgotten(db, trucks, monkeypatch):
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A))
    fi.sync_all(db)
    got = {d["imei_tail"]: d for d in fs.devices(db)}
    assert got["0002"]["shared"] is False and got["0002"]["vehicle_label"] == "Sterling Truck 002"
    assert issues.active(db, "not_shared", imei=B) and len(fs.overview(db)["vehicles"]) == 2
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A, B))
    fi.sync_all(db)
    assert issues.active(db, "not_shared", imei=B) is None


def test_test_trucks_never_reach_totals_trips_or_the_issue_list(db, trucks):
    _, b = trucks
    trip(db, b, B, iso(100))
    mil(db, B, VIN_B, "P0300", 60)
    d = fs.houston_day(iso(100))
    assert fs.trips_page(db, d, d)["total"] == 0 and fs.trips_page(db, d, d, include_test=True)["total"] == 1
    assert issues.listing(db) == [] and len(issues.listing(db, include_test=True)) == 1


# ── syncing ───────────────────────────────────────────────────────────

class Resp:
    def __init__(self, code, data=None, headers=None):
        self.status_code, self._d, self.text, self.headers = code, data, "", headers or {}

    def json(self):
        return self._d


def test_429_and_500_are_retried_and_an_outage_doesnt_force_a_new_sign_in(db, monkeypatch):
    monkeypatch.setenv("FLEET_TOKEN_SECRET", "s")
    waits, replies = [], [Resp(429, headers={"retry-after": "7"}), Resp(503), Resp(200, [])]
    monkeypatch.setattr(bc.time, "sleep", waits.append)
    monkeypatch.setattr(bc.httpx, "get", lambda *a, **k: replies.pop(0))
    row = bc.integration(db)
    row.status, row.access_token_enc, row.refresh_token_enc = "connected", bc.encrypt("AT"), bc.encrypt("RT")
    row.access_expires_at = (NOW + timedelta(hours=1)).isoformat()
    db.commit()
    assert bc.get(db, "/vehicles") == [] and waits[0] == 7 and waits[1] >= 2

    row.access_expires_at = iso(1)
    db.commit()
    monkeypatch.setattr(bc.httpx, "post", lambda *a, **k: Resp(503))
    assert "error" in fi.sync_all(db)
    assert bc.integration(db).status == "connected"               # just down: try again later
    monkeypatch.setattr(bc.httpx, "post", lambda *a, **k: Resp(400))
    fi.sync_all(db)
    assert bc.integration(db).status == "needs_reconnect"
    assert db.query(FleetIssue).filter(FleetIssue.kind == "sync").count() == 1


def test_overlapping_catch_ups_and_late_webhooks_never_double_a_trip(db, trucks, monkeypatch):
    a, _ = trucks
    done = {"transactionId": "txn", "distance": 12.5, "startTime": iso(90), "endTime": iso(70), "fuelConsumed": 0.7,
            "totalIdleDuration": 60, "maxSpeed": 60, "averageSpeed": 30, "hardBrakingCount": 1, "hardAccelerationCount": 0,
            "gps": "", "startOdometer": 100, "endOdometer": 112.5}
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, x, y: [done, done] if imei == A else [])
    fi.sync_all(db)
    # Live events for the same trip, late and only half complete.
    for p in ({"eventType": "tripMetrics", "metrics": {"timestamp": iso(80), "tripDistance": 4, "tripTime": 300}},
              {"eventType": "tripEnd", "end": {"timestamp": iso(70), "fuelConsumed": 0}}):
        fi.store_event(db, {"imei": A, "vin": VIN_A, "transactionId": "txn", **p})
    fi.process_pending(db)
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, x, y: [{**done, "distance": None}] if imei == A else [])
    fi.sync_all(db)
    t = db.query(FleetTrip).one()
    assert (t.distance_mi, t.fuel_gal, t.duration_s, t.source, t.vehicle_id) == (12.5, 0.7, 1200, "both", a.id)


def test_live_updates_issue_ignores_trips_from_before_the_sign_in(db, trucks, monkeypatch):
    """Truck 002's December trips came before it was shared. That's not a broken webhook."""
    def t(txn, s, e):
        return {"transactionId": txn, "distance": 1, "startTime": iso(s), "endTime": iso(e)}
    bc.integration(db).connected_at = iso(300)
    db.commit()
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, x, y: [t("old", 500, 480)] if imei == B else [])
    fi.sync_all(db)
    assert issues.active(db, "webhook", trucks[1], B) is None
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, x, y: [t("new", 200, 100)] if imei == B else [])
    fi.sync_all(db)
    assert issues.active(db, "webhook", trucks[1], B) is not None


def test_parked_address_is_saved_on_the_trip_and_never_kept_for_a_new_spot(db, trucks, monkeypatch):
    a, _ = trucks
    t = trip(db, a, A, iso(35), minutes=30)
    monkeypatch.setattr(bc, "list_vehicles", lambda db: listed(A, B, location={"lat": 29.95, "lon": -95.6, "address": "1 Main St"}))
    fi.sync_all(db)
    assert fs.trip_detail(db, t.id)["end_address"] == "1 Main St" and a.last_address == "1 Main St"
    fi._set_position(a, iso(1), 30.1, -95.2)
    assert a.last_address == ""


# ── numbers ───────────────────────────────────────────────────────────

def test_mpg_is_weighted_and_missing_numbers_are_none_not_zero(db, trucks):
    a, _ = trucks
    rows = [trip(db, a, A, iso(500), miles=100, gal=5), trip(db, a, A, iso(400), miles=2, gal=1),
            trip(db, a, A, iso(300), miles=0, gal=0.4, minutes=20, idle_min=20),       # sat with the engine on
            trip(db, a, A, iso(200), miles=8, gal=None, idle_s=None),
            trip(db, a, A, iso(100), miles=None, gal=None, status="open")]
    m = fs.metrics(rows, days=2, gas_price=3.0)
    assert m["mpg"] == 17.0                                       # 102 / 6, not the average of 20 and 2
    assert m["miles"] == 110 and m["gallons"] == 6.4 and m["fuel_cost_est"] == 19.2
    assert (m["trips"], m["active_trips"], m["no_move_trips"]) == (4, 1, 1)
    assert m["idle_s"] == 30 * 60 and m["trip_s"] == 80 * 60 and m["moving_s"] == 50 * 60 and m["idle_pct"] == 37.5
    assert m["coverage"]["fuel"] == 3 and m["coverage"]["mpg"] == 2 and m["coverage"]["time"] == 3
    empty = fs.metrics([])
    assert empty["mpg"] is None and empty["miles"] is None and empty["idle_pct"] is None and empty["fuel_cost_est"] is None


def test_days_are_houston_days_through_the_time_change_and_midnight(db, trucks):
    a, _ = trucks
    fi.classify_vehicle(db, "alan", a.id, "business", "2026-10-30T00:00:00-05:00")
    trip(db, a, A, "2026-11-01T05:30:00+00:00", miles=1)         # 12:30 AM CDT Nov 1
    trip(db, a, A, "2026-11-02T05:30:00+00:00", miles=2)         # 11:30 PM CST Nov 1, ends after midnight
    trip(db, a, A, "2026-11-02T06:00:00+00:00", miles=4)         # midnight CST Nov 2
    r = fs.report(db, "2026-11-01", "2026-11-02")
    assert [d["trucks"][a.id]["miles"] for d in r["days"]] == [3, 4] and r["total"]["miles"] == 7
    for bad in (("2026-11-02", "2026-11-01"), ("2020-01-01", "2026-01-01"), ("x", "y")):
        with pytest.raises(ValueError):
            fs.day_range(*bad)


def test_the_route_is_cut_at_signal_gaps_and_stops_come_from_real_points():
    def p(sec, mph, lat=29.9):
        return ((NOW + timedelta(seconds=sec)).isoformat(), lat, -95.6, mph)
    pts = [p(0, 30), p(5, 32), p(10, 0), p(100, 0), p(250, 0), p(255, 20), p(1000, 25, 29.99), p(1005, 25, 29.99)]
    r = fs.route(pts)
    assert len(r["legs"]) == 2 and r["gaps"] == 1 and [s["seconds"] for s in r["stops"]] == [245]
    many = fs.route([p(i, 30) for i in range(4000)])
    assert many["thinned"] and sum(len(x) for x in many["legs"]) <= fs.MAX_ROUTE_POINTS + 2
    assert fs.route([])["legs"] == []


def test_idling_needs_proof(db, trucks):
    a, _ = trucks
    t = trip(db, a, A, iso(20), status="open", end_at="")
    for m, mph in ((9, 30), (5, 0), (1, 0)):
        db.add(FleetPosition(id=f"p{m}", transaction_id=t.transaction_id, vehicle_id=a.id, at=iso(m), lat=29.9 + m / 100, lng=-95.6, speed_mph=mph))
        fi._set_position(a, iso(m), 29.9, -95.6, speed=mph)
    db.commit()
    st = fs.vehicle_state(db, a, NOW)
    assert (st["state"], st["since"]) == ("idling", iso(9))
    assert fs.vehicle_state(db, a, NOW + timedelta(minutes=30))["state"] == "stale"


# ── endpoints ─────────────────────────────────────────────────────────

@pytest.fixture
def client(db, trucks, monkeypatch):
    import database
    from api import fleet
    from api.auth import get_current_user
    monkeypatch.setattr(fleet, "get_db", database._SessionLocal)
    app = FastAPI()
    app.include_router(fleet.router, prefix="/api")
    who = {"role": "admin", "sub": "alanbonner"}
    app.dependency_overrides[get_current_user] = lambda: who
    c = TestClient(app)
    c.who = who
    return c


def test_only_admins_get_locations_and_exports(client):
    client.who["role"] = "va"
    d = fs.houston_day(iso())
    for path in ("overview", "devices", "issues", "staff", f"trips?from={d}&to={d}", f"report?from={d}&to={d}", f"trips.csv?from={d}&to={d}"):
        assert client.get(f"/api/fleet/{path}").status_code == 403, path


def test_sync_now_cools_down_and_classify_works_from_the_page(client, trucks, db):
    SystemConfig.set(db, fi.CFG_SYNC, "{}")
    assert client.post("/api/integrations/bouncie/sync", json={"days": 3}).status_code == 200
    r = client.post("/api/integrations/bouncie/sync", json={"days": 3})
    assert r.status_code == 429 and "seconds" in r.json()["detail"]
    b = trucks[1]
    assert client.post(f"/api/fleet/vehicles/{b.id}/classify", json={"mode": "business"}).status_code == 200
    assert client.post("/api/fleet/vehicles/nope/classify", json={"mode": "business"}).status_code == 404
    o = client.get("/api/fleet/overview").json()
    assert o["now"]["company"] == 2 and o["now"]["undecided"] == 2 and o["vehicles"][0]["fuel_pct"] is None
    assert client.post("/api/fleet/devices/setup", json={"imei": B, "vin": VIN_B, "label": "x"}).status_code == 422   # must choose


def test_driver_history_and_ready_are_kept(client, trucks, db):
    a = trucks[0]
    for name in ("Jose", "Jose", "Chris"):
        client.post(f"/api/fleet/vehicles/{a.id}/driver", json={"name": name})
    assert [(d.name, d.end_at is None) for d in db.query(FleetDriver).order_by(FleetDriver.start_at)] == [("Jose", False), ("Chris", True)]
    client.post(f"/api/fleet/vehicles/{a.id}/availability", json={"state": "hold", "note": "brakes"})
    card = client.get("/api/fleet/overview").json()["vehicles"][0]
    assert (card["driver"], card["availability"], card["availability_note"]) == ("Chris", "hold", "brakes")


def test_csv_has_the_trips_and_cant_run_formulas(client, trucks, db):
    a = trucks[0]
    a.label = "=cmd()"
    db.commit()
    fi.classify_vehicle(db, "alan", a.id, "business", iso(5000))
    trip(db, a, A, iso(100))
    text = client.get(f"/api/fleet/trips.csv?from={fs.houston_day(iso(5000))}&to={fs.houston_day(iso())}").text
    assert len(text.strip().splitlines()) == 2 and "'=cmd()" in text


def test_nothing_here_can_text_or_email_anyone():
    import inspect
    for mod in (issues, fs, fi):
        src = inspect.getsource(mod)
        assert "ghl" not in src.lower() and "send_sms" not in src and "twilio" not in src.lower()


def test_the_loop_opens_no_duplicate_events(db, trucks):
    mil(db, A, VIN_A, "P0430", 60)
    n = db.query(FleetEvent).count()
    mil(db, A, VIN_A, "P0430", 60)
    assert db.query(FleetEvent).count() == n
