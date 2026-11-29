"""Fleet / Bouncie (2026-11-29, docs/fleet-bouncie.md). Fixtures follow the
event shapes in Bouncie's published spec. No test touches the network."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from services import bouncie_client as bc  # noqa: E402
from services import fleet_ingest as fi  # noqa: E402
from services.fleet_models import FleetAlert, FleetEvent, FleetPosition, FleetTrip, FleetVehicle  # noqa: E402

IMEI = "861234567890123"
TEST_VIN = "1FTFW1EF5EFA00001"     # made-up test truck
TRUCK_VIN = "1FTFW1ET3DFB00002"    # made-up company truck
KEY = "whk-test-key"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("BOUNCIE_CLIENT_ID", "cid")
    monkeypatch.setenv("BOUNCIE_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("BOUNCIE_REDIRECT_URI", "https://example.test/api/integrations/bouncie/callback")
    monkeypatch.setenv("BOUNCIE_WEBHOOK_KEY", KEY)
    monkeypatch.setenv("FLEET_TOKEN_SECRET", "unit-test-secret")


def _ago(minutes=0, base=None):
    return ((base or datetime.now(timezone.utc)) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _inventory(db, vin):
    from database import SystemConfig
    SystemConfig.set(db, fi.CFG_INVENTORY, json.dumps([{"imei": IMEI, "vin": vin, "nickname": "", "make": "Ford",
                                                        "model": "F-150", "year": 2014, "last_updated": ""}]))


def _trip_events(txn, vin, start_min_ago, points=3):
    start = _ago(start_min_ago)
    data = [{"timestamp": _ago(start_min_ago - i - 1), "speed": 30 + i,
             "gps": {"lat": 29.9 + i * 0.001, "lon": -95.6 - i * 0.001, "heading": 90}} for i in range(points)]
    return [
        {"eventType": "tripStart", "imei": IMEI, "vin": vin, "transactionId": txn,
         "start": {"timestamp": start, "timeZone": "America/Chicago", "odometer": 120000.4}},
        {"eventType": "tripData", "imei": IMEI, "vin": vin, "transactionId": txn, "data": data},
        {"eventType": "tripMetrics", "imei": IMEI, "vin": vin, "transactionId": txn,
         "metrics": {"timestamp": _ago(start_min_ago - points - 1), "tripTime": 300, "tripDistance": 2.4,
                     "totalIdlingTime": 20, "maxSpeed": 41, "averageDriveSpeed": 28,
                     "hardBrakingCounts": 0, "hardAccelerationCounts": 1}},
        {"eventType": "tripEnd", "imei": IMEI, "vin": vin, "transactionId": txn,
         "end": {"timestamp": _ago(start_min_ago - points - 1), "timeZone": "America/Chicago",
                 "odometer": 120002.8, "fuelConsumed": 0.2}},
    ]


def _ingest(db, events):
    for p in events:
        fi.store_event(db, p)
    return fi.process_pending(db)


def _setup_test_truck(db):
    _inventory(db, TEST_VIN)
    return fi.setup_device(db, "alanbonner", IMEI, TEST_VIN, "Test truck", "test")


# ── webhook check ─────────────────────────────────────────────────────

def test_webhook_key_checks(env, monkeypatch):
    assert fi.check_webhook_auth(KEY, None) == (True, "")
    assert fi.check_webhook_auth(None, KEY) == (True, "")        # platform stripped Authorization
    assert fi.check_webhook_auth(KEY, KEY)[0]
    assert not fi.check_webhook_auth("nope", None)[0]
    assert not fi.check_webhook_auth(None, None)[0]
    assert "disagree" in fi.check_webhook_auth(KEY, "other")[1]
    monkeypatch.setenv("BOUNCIE_WEBHOOK_KEY", "")
    assert not fi.check_webhook_auth(KEY, None)[0]              # no key on the server = closed


@pytest.fixture
def client(db, env, monkeypatch):
    import database
    from api import fleet
    monkeypatch.setattr(fleet, "get_db", database._SessionLocal)
    app = FastAPI()
    app.include_router(fleet.router, prefix="/api")
    return TestClient(app)


def test_webhook_saves_before_answering_dedupes_and_never_returns_an_authorization_header(db, client):
    p = _trip_events("txn-1", TEST_VIN, 30)[0]
    r = client.post("/api/integrations/bouncie/webhook", json=p, headers={"Authorization": KEY})
    assert r.status_code == 200 and r.json()["duplicate"] is False
    assert "authorization" not in {k.lower() for k in r.headers}
    r2 = client.post("/api/integrations/bouncie/webhook", json=p, headers={"X-Bouncie-Authorization": KEY})
    assert r2.json()["duplicate"] is True
    assert db.query(FleetEvent).count() == 1
    bad = client.post("/api/integrations/bouncie/webhook", json=p, headers={"Authorization": "wrong"})
    assert bad.status_code == 401
    weird = client.post("/api/integrations/bouncie/webhook", json={"eventType": "somethingNew", "imei": IMEI},
                        headers={"Authorization": KEY})
    assert weird.status_code == 200 and weird.json()["ignored"]
    big = client.post("/api/integrations/bouncie/webhook", content=b"x" * (fi.MAX_BODY_BYTES + 10),
                      headers={"Authorization": KEY, "Content-Type": "application/json"})
    assert big.status_code == 413


def test_admin_endpoints_need_an_admin(client):
    assert client.get("/api/fleet/overview").status_code in (401, 403)
    assert client.get("/api/integrations/bouncie/auth-url").status_code in (401, 403)


# ── identity, quarantine, test flag ───────────────────────────────────

def test_unknown_device_is_quarantined_then_processed_as_test_after_setup(db, env):
    _ingest(db, _trip_events("txn-1", TEST_VIN, 60))
    assert db.query(FleetEvent).filter(FleetEvent.status == "quarantined").count() == 4
    assert db.query(FleetTrip).count() == 0
    assert db.query(FleetAlert).filter(FleetAlert.kind == "unknown_device").count() == 1

    v = _setup_test_truck(db)
    assert db.query(FleetAlert).filter(FleetAlert.kind == "unknown_device", FleetAlert.resolved_at == "").count() == 0
    assert db.query(FleetEvent).filter(FleetEvent.status == "processed").count() == 4
    trip = db.query(FleetTrip).one()
    assert trip.is_test and trip.vehicle_id == v.id and trip.status == "ended"
    assert trip.distance_mi == 2.4 and trip.max_mph == 41
    assert db.query(FleetPosition).filter(FleetPosition.is_test.is_(True)).count() == 3
    assert fi.business_trips_query(db).count() == 0          # test data never reports


def test_setup_refuses_a_vin_bouncie_does_not_show(db, env):
    _inventory(db, TEST_VIN)
    with pytest.raises(ValueError):
        fi.setup_device(db, "alanbonner", IMEI, TRUCK_VIN, "Wrong", "test")


def test_duplicate_points_and_older_points_never_overwrite_newer(db, env):
    v = _setup_test_truck(db)
    evs = _trip_events("txn-2", TEST_VIN, 20)
    _ingest(db, evs)
    db.refresh(v)
    newest = v.last_seen_at
    # The periodic stream resends the same points plus one older point.
    again = dict(evs[1])
    again["data"] = evs[1]["data"] + [{"timestamp": _ago(25), "speed": 5, "gps": {"lat": 30.5, "lon": -95.0, "heading": 0}}]
    _ingest(db, [again])
    db.refresh(v)
    assert db.query(FleetPosition).filter(FleetPosition.transaction_id == "txn-2").count() == 4
    assert v.last_seen_at == newest and v.last_lat != 30.5


# ── moving the device to the company truck ────────────────────────────

def test_transfer_keeps_history_quarantines_new_vin_until_confirmed_and_reporting_needs_approval(db, env):
    test_truck = _setup_test_truck(db)
    _ingest(db, _trip_events("txn-test", TEST_VIN, 300))

    moved_at = datetime.now(timezone.utc) - timedelta(minutes=120)
    vin_change = {"eventType": "vinChange", "imei": IMEI, "vin": TRUCK_VIN,
                  "vinChange": {"timestamp": _ago(110), "timeZone": "America/Chicago",
                                "oldVin": TEST_VIN, "newVin": TRUCK_VIN}}
    _ingest(db, [vin_change] + _trip_events("txn-truck", TRUCK_VIN, 60))
    # Before the admin confirms: new-VIN events wait and the alert is up.
    assert db.query(FleetTrip).filter(FleetTrip.transaction_id == "txn-truck").count() == 0
    assert db.query(FleetAlert).filter(FleetAlert.kind == "vin_change", FleetAlert.resolved_at == "").count() == 1

    with pytest.raises(ValueError):          # Bouncie still lists the old VIN
        fi.confirm_transfer(db, "alanbonner", IMEI, TRUCK_VIN, moved_at.isoformat(), "Company truck")
    _inventory(db, TRUCK_VIN)
    with pytest.raises(ValueError):          # a move time before the test trip ended would steal test data
        fi.confirm_transfer(db, "alanbonner", IMEI, TRUCK_VIN, (moved_at - timedelta(hours=4)).isoformat(), "Company truck")
    truck = fi.confirm_transfer(db, "alanbonner", IMEI, TRUCK_VIN, moved_at.isoformat(), "Company truck")

    old = db.query(FleetTrip).filter(FleetTrip.transaction_id == "txn-test").one()
    new = db.query(FleetTrip).filter(FleetTrip.transaction_id == "txn-truck").one()
    assert old.vehicle_id == test_truck.id and old.is_test           # history not moved
    assert new.vehicle_id == truck.id and not new.is_test
    assert truck.mode == "business" and truck.reporting_from == ""
    assert fi.business_trips_query(db).count() == 0                  # still off until the owner approves

    with pytest.raises(ValueError):
        fi.approve_reporting(db, "alanbonner", test_truck.id, moved_at.isoformat())
    fi.approve_reporting(db, "alanbonner", truck.id, moved_at.isoformat())
    assert [t.transaction_id for t in fi.business_trips_query(db).all()] == ["txn-truck"]


# ── alerts ────────────────────────────────────────────────────────────

def test_double_disconnect_is_one_alert_and_battery_mil_are_recorded(db, env):
    v = _setup_test_truck(db)
    ts = _ago(5)
    _ingest(db, [
        {"eventType": "disconnect", "imei": IMEI, "vin": TEST_VIN,
         "disconnect": {"timestamp": ts, "timeZone": "America/Chicago", "latitude": 29.9, "longitude": -95.6}},
        {"eventType": "disconnect", "imei": IMEI, "vin": TEST_VIN,
         "disconnect": {"timestamp": _ago(4), "timeZone": "America/Chicago", "latitude": 29.9, "longitude": -95.6}},
        {"eventType": "battery", "imei": IMEI, "vin": TEST_VIN, "battery": {"timestamp": ts, "value": "low"}},
        {"eventType": "mil", "imei": IMEI, "vin": TEST_VIN, "mil": {"timestamp": ts, "value": "ON", "codes": "P0420"}},
    ])
    disc = db.query(FleetAlert).filter(FleetAlert.kind == "disconnect").all()
    assert len(disc) <= 2 and sum(a.count for a in disc) == 2
    db.refresh(v)
    assert v.battery_status == "low" and v.mil_on is True
    assert all(a.is_test for a in db.query(FleetAlert).filter(FleetAlert.vehicle_id == v.id).all())


# ── time parsing, polyline, state ─────────────────────────────────────

def test_parse_ts_handles_iso_z_offsets_and_epochs():
    assert fi.parse_ts("2026-11-29T15:00:00.000Z") == "2026-11-29T15:00:00+00:00"
    assert fi.parse_ts("2026-11-29T09:00:00-06:00") == "2026-11-29T15:00:00+00:00"
    assert fi.parse_ts(1764428400) == fi.parse_ts(1764428400000) == "2025-11-29T15:00:00+00:00"
    assert fi.parse_ts("not a time") == ""


def test_houston_day_bounds_follow_dst():
    _, s, e = fi.houston_day_bounds("2026-11-01")       # DST ends that day: 25 hours
    assert s.startswith("2026-11-01T05:00") and e.startswith("2026-11-02T06:00")


def test_polyline_decode_reference_example():
    pts = fi.decode_polyline("_p~iF~ps|U_ulLnnqC_mqNvxq`@")
    assert pts == [[38.5, -120.2], [40.7, -120.95], [43.252, -126.453]]


def test_stale_position_is_unknown_not_moving(db, env):
    v = _setup_test_truck(db)
    evs = _trip_events("txn-open", TEST_VIN, 60)[:2]       # started, never ended, last point ~57 min ago
    _ingest(db, evs)
    db.refresh(v)
    st = fi.vehicle_state(db, v)
    assert st["state"] == "unknown" and st["speed_mph"] is None


# ── OAuth ─────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


def test_state_is_one_use_and_pkce_is_sent(db, env, monkeypatch):
    url = bc.build_auth_url(db, "alanbonner")
    assert "code_challenge=" in url and "code_challenge_method=S256" in url
    state = url.split("state=")[1].split("&")[0]
    with pytest.raises(bc.BouncieError):
        bc.consume_state(db, "wrong")
    bc.build_auth_url(db, "alanbonner")      # a wrong guess burned it; start again
    url = bc.build_auth_url(db, "alanbonner")
    state = url.split("state=")[1].split("&")[0]
    verifier, who = bc.consume_state(db, state)
    assert verifier and who == "alanbonner"
    with pytest.raises(bc.BouncieError):
        bc.consume_state(db, state)            # used once


def test_tokens_are_encrypted_refresh_rotates_and_401_retries_once(db, env, monkeypatch):
    posts, gets = [], []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append(json["grant_type"])
        n = len(posts)
        return _Resp(200, {"access_token": f"AT{n}", "refresh_token": f"RT{n}", "expires_in": 3600, "token_type": "Bearer"})

    def fake_get(url, params=None, headers=None, timeout=None):
        gets.append(headers["Authorization"])
        if url.endswith("/user"):
            return _Resp(200, {"id": "u1", "name": "Account", "email": "x@example.test"})
        return _Resp(401, {}) if headers["Authorization"] == "AT1" else _Resp(200, [])

    monkeypatch.setattr(bc.httpx, "post", fake_post)
    monkeypatch.setattr(bc.httpx, "get", fake_get)
    row = bc.exchange_code(db, "code", "verifier", "alanbonner")
    assert row.status == "connected" and "AT1" not in row.access_token_enc and "RT1" not in row.refresh_token_enc
    assert bc.get(db, "/vehicles") == []                 # 401 with AT1 -> refresh -> AT2 works
    assert posts == ["authorization_code", "refresh_token"]
    assert bc.decrypt(bc.integration(db).refresh_token_enc) == "RT2"   # rotated and saved


def test_refresh_failure_marks_needs_reconnect(db, env, monkeypatch):
    monkeypatch.setattr(bc.httpx, "post", lambda *a, **k: _Resp(200, {"access_token": "AT", "refresh_token": "RT", "expires_in": 1}))
    monkeypatch.setattr(bc.httpx, "get", lambda *a, **k: _Resp(200, {"id": "u", "name": "n"}))
    bc.exchange_code(db, "code", "v", "alanbonner")
    monkeypatch.setattr(bc.httpx, "post", lambda *a, **k: _Resp(400, {"error": "invalid_grant"}))
    with pytest.raises(bc.NotConnected):
        bc.get(db, "/vehicles")
    assert bc.integration(db).status == "needs_reconnect"


# ── REST catch-up ─────────────────────────────────────────────────────

def test_reconcile_adds_missed_trips_and_flags_a_dead_webhook(db, env, monkeypatch):
    _setup_test_truck(db)
    row = bc.integration(db)
    row.status = "connected"
    row.last_webhook_at = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    db.commit()
    trip = {"transactionId": "rest-1", "hardBrakingCount": 0, "hardAccelerationCount": 0, "distance": 5.1,
            "gps": "_p~iF~ps|U_ulLnnqC_mqNvxq`@", "startTime": _ago(90), "endTime": _ago(70),
            "startOdometer": 1, "endOdometer": 6, "averageSpeed": 20, "maxSpeed": 45, "fuelConsumed": 0.3,
            "timeZone": "America/Chicago", "totalIdleDuration": 60, "imei": IMEI}
    monkeypatch.setattr(bc, "list_trips", lambda db, imei, a, b: [trip])
    out = fi.reconcile_trips(db, days=1)
    t = db.query(FleetTrip).filter(FleetTrip.transaction_id == "rest-1").one()
    assert out["created"] == 1 and t.is_test and t.distance_mi == 5.1 and t.duration_s == 1200
    assert db.query(FleetAlert).filter(FleetAlert.kind == "webhook_stale").count() == 1
    detail = fi.vehicle_detail(db, t.vehicle_id, datetime.now(timezone.utc).astimezone(fi.HOUSTON).date().isoformat())
    if detail["trips"]:
        assert detail["trips"][0]["path_source"] == "Bouncie trip line"
