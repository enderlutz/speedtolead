"""Alan opening a customer's estimate is never the customer (2026-12-15)."""
import pytest
from fastapi.testclient import TestClient
from jose import jwt

UA = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X) Safari/604.1"}
DASH = "https://admin.atpressurewash.com"


@pytest.fixture
def client(db):
    from main import app
    return TestClient(app, follow_redirects=False)


def _login():
    from datetime import datetime, timedelta, timezone
    from config import get_settings
    return jwt.encode({"sub": "alan", "name": "Alan", "role": "admin",
                       "exp": datetime.now(timezone.utc) + timedelta(days=1)}, get_settings().auth_secret, algorithm="HS256")


def _step(client):
    r = client.get("/api/team-device/link", params={"back": DASH + "/leads/1"}, headers={"Authorization": f"Bearer {_login()}"})
    assert r.status_code == 200
    return client.get("/api/team-device?k=" + r.json()["url"].split("k=")[1])


def test_the_browser_goes_out_and_straight_back_with_our_mark(client):
    r = _step(client)
    assert r.status_code == 302 and r.headers["location"] == DASH + "/leads/1"
    c = r.headers["set-cookie"]
    assert c.startswith("at_team=") and "HttpOnly" in c and "Secure" in c


def test_our_open_does_not_count_and_a_customers_does(client, db, monkeypatch):
    from api import proposals
    from database import Estimate, Lead, Proposal
    monkeypatch.setattr(proposals, "send_sms", lambda *a, **k: True)
    db.add_all([Lead(id="L", contact_name="Test Customer", status="sent"), Estimate(id="E", lead_id="L", status="sent"),
                Proposal(id="P", token="tok", estimate_id="E", lead_id="L", status="sent", pdf_page_count=0)])
    db.commit()
    mark = _step(client).headers["set-cookie"].split("at_team=")[1].split(";")[0]
    client.cookies.clear()
    client.get("/api/proposal/tok", headers={**UA, "cookie": f"at_team={mark}"})
    db.expire_all()
    assert (db.query(Proposal).one().view_count or 0) == 0
    client.get("/api/proposal/tok", headers={**UA, "cookie": "at_team=made-up"})
    db.expire_all()
    assert db.query(Proposal).one().view_count == 1


def test_the_mark_cannot_log_anybody_in(client):
    mark = _step(client).headers["set-cookie"].split("at_team=")[1].split(";")[0]
    r = client.get("/api/team-device/link", params={"back": DASH}, headers={"Authorization": f"Bearer {mark}"})
    assert r.status_code == 401


def test_only_our_addresses_and_only_fresh_links(client):
    h = {"Authorization": f"Bearer {_login()}"}
    assert client.get("/api/team-device/link", params={"back": "https://evil.example/x"}, headers=h).status_code == 400
    assert client.get("/api/team-device/link", params={"back": DASH}).status_code == 401
    assert client.get("/api/team-device?k=nope").status_code == 400
    assert client.get(f"/api/team-device?k={_login()}").status_code == 400      # a login is not a team link
