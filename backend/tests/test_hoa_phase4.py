"""HOA Phase 4 (2026-12-22): the owner test send used for the controlled
launch tests. Made-up addresses only; the sender is a mock, no network.
"""
import json
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hoa_models as hm
from api.auth import get_current_user
from services import hoa_eligibility as el
from services import hoa_outreach as ho
from services import hoa_owner_test as ot
from services import hoa_provider_events as pe
from services import hoa_replies
from services import hoa_transport as tr
from services import hoa_unsubscribe as unsub
from test_hoa_phase2 import ADMIN, IDENT, MON, SECRET, VA, FakeMailbox, _hoa_with_contact, _reply




@pytest.fixture(autouse=True)
def _small_test_pilots(request):
    """These tests build 1-7 person pilots to exercise sending. The real
    minimum (10, services/hoa_pipeline.py) is tested in test_hoa_sourcing.py."""
    if "db" in request.fixturenames:
        import json as _json
        from services import hoa_pipeline as _pl
        _db = request.getfixturevalue("db")
        _pl._set(_db, _pl.PILOT_MIN_KEY, _json.dumps({"value": 1, "by": "test"}))
        _db.commit()

OWNER = "owner.inbox@example.test"


def _ready(db, monkeypatch, transport=None):
    monkeypatch.setenv("HOA_TEST_RECIPIENTS", f"{OWNER}, second.owner@example.test")
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    t = transport or ho.MockTransport()
    monkeypatch.setattr(ho, "_TRANSPORT", t)
    return t


def test_owner_test_sends_one_real_email_with_the_campaign_still_off(db, monkeypatch):
    t = _ready(db, monkeypatch)
    out = ot.send(db, OWNER, by="alan", now=MON)
    assert out["status"] == "sent" and len(t.sent) == 1
    sw = ho.switches(db)
    assert not sw["campaign_on"] and not sw["sender_on"] and sw["dry_run"]          # nothing switched on
    m = t.sent[0]
    assert m["to"] == OWNER and m["headers"]["Reply-To"] == IDENT["reply_to_email"]
    assert m["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert m["headers"]["List-Unsubscribe"].startswith("<https://example.test/")
    assert "Test Oaks Community (owner test)" in m["subject"] and "{{" not in m["body"]
    c = db.query(hm.HoaContact).filter_by(email_norm=OWNER).one()
    assert c.source_type == "owner_test" and c.eligibility == "excluded"            # can never join a batch
    el.screen_all(db, domain_checker=lambda d: "mx_ok")
    c.mailbox_validation = "valid"
    db.commit()
    el.screen_all(db, domain_checker=lambda d: "mx_ok")
    assert db.get(hm.HoaContact, c.id).eligibility == "excluded"                    # re-screening never frees it
    assert db.query(hm.HoaEnrollment).count() == 0


def test_owner_test_refuses_unlisted_addresses_real_contacts_and_no_sender(db, monkeypatch):
    _ready(db, monkeypatch)
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, "someone.else@example.test", by="alan", now=MON)               # not in HOA_TEST_RECIPIENTS
    real, _ = _hoa_with_contact(db)
    monkeypatch.setenv("HOA_TEST_RECIPIENTS", real.email_norm)
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, real.email_norm, by="alan", now=MON)                           # a real HOA contact
    monkeypatch.setenv("HOA_TEST_RECIPIENTS", OWNER)
    monkeypatch.setattr(ho, "_TRANSPORT", tr.DisabledTransport())
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, OWNER, by="alan", now=MON)                                     # no sender configured
    assert db.query(hm.HoaOutreachEvent).count() == 0


def test_owner_test_never_sends_the_same_test_twice_and_caps_the_day(db, monkeypatch):
    t = _ready(db, monkeypatch)
    ot.send(db, OWNER, by="alan", now=MON)
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, OWNER, by="alan", now=MON)                                     # duplicate prevention
    for step in (5, 12, 24):
        ot.send(db, OWNER, by="alan", step=step, now=MON)
    ot.send(db, "second.owner@example.test", by="alan", now=MON)
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, "second.owner@example.test", by="alan", step=5, now=MON)      # 5 a day at most
    assert len(t.sent) == 5


def test_unclear_result_is_held_and_never_resent(db, monkeypatch):
    t = _ready(db, monkeypatch, ho.MockTransport(fail="uncertain"))
    out = ot.send(db, OWNER, by="alan", now=MON)
    assert out["status"] == "uncertain"
    assert any("uncertain" in b for b in ho.health_blocks(db))                     # a person reconciles first
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, OWNER, by="alan", now=MON)
    assert t.sent == []


def test_reply_bounce_and_unsubscribe_match_the_owner_test_like_a_real_send(db, monkeypatch):
    _ready(db, monkeypatch)
    out = ot.send(db, OWNER, by="alan", now=MON)
    ev = db.get(hm.HoaOutreachEvent, out["event_id"])
    # a reply (to Reply-To or straight to From) is matched by its In-Reply-To header
    got = hoa_replies.ingest(db, FakeMailbox([_reply(ev, f"Owner <{OWNER}>")]), now=MON)
    assert got["matched"] == 1
    # the signed webhook's delivered event lands on this send
    r = pe.apply_event(db, event_id="evt-1", kind="delivered", data={"message_id": ev.mime_message_id, "email": OWNER},
                       created_at=MON.isoformat(), provider="bulko", via="test")
    assert r in ("applied", {"result": "applied"}) or "applied" in str(r)
    # unsubscribing stops any later owner test to that address
    c = db.query(hm.HoaContact).filter_by(email_norm=OWNER).one()
    unsub.opt_out(db, contact=c, via="test")
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, OWNER, by="alan", step=5, now=MON)


def test_hard_bounce_on_an_owner_test_suppresses_the_address(db, monkeypatch):
    _ready(db, monkeypatch)
    out = ot.send(db, "second.owner@example.test", by="alan", now=MON)
    ev = db.get(hm.HoaOutreachEvent, out["event_id"])
    pe.apply_event(db, event_id="evt-b", kind="bounced",
                   data={"message_id": ev.mime_message_id, "email": "second.owner@example.test", "bounce_type": "hard"},
                   created_at=MON.isoformat(), provider="bulko", via="test")
    assert ho.is_suppressed(db, "second.owner@example.test")
    with pytest.raises(ot.OwnerTestRefused):
        ot.send(db, "second.owner@example.test", by="alan", step=5, now=MON)


def test_owner_test_route_is_admin_only_and_needs_the_typed_words(db, monkeypatch):
    import api.hoa as api_hoa
    _ready(db, monkeypatch)
    monkeypatch.setattr(ot, "_clock", lambda: MON)       # pinned: the route has no `now` of its own
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    c = TestClient(app)
    body = {"to": OWNER, "confirmation": f"Send one HOA test email to {OWNER}"}
    assert c.post("/api/hoa/owner-test/send", json=body).status_code == 403
    who["u"] = ADMIN
    assert c.post("/api/hoa/owner-test/send", json={**body, "confirmation": "yes"}).status_code == 400
    assert c.post("/api/hoa/owner-test/send", json=body).json()["status"] == "sent"
    assert c.post("/api/hoa/owner-test/send", json=body).status_code == 409        # same test twice: refused
    plan = c.get("/api/hoa/validation/plan").json()
    assert plan["emails"] == []                                                    # owner test address is never checked


# ── Gmail OAuth reader: one mailbox only (Phase 4) ───────────────────────

import base64  # noqa: E402

import httpx  # noqa: E402

from test_hoa_phase3 import _raw  # noqa: E402


def _google(scope="https://www.googleapis.com/auth/gmail.readonly", who="hoa@example.test", seen=None):
    seen = {} if seen is None else seen
    raw = base64.urlsafe_b64encode(_raw("a@co.test", "Re: x", "hello", mid="<g1@co>")).decode().rstrip("=")

    def handler(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            seen["grant"] = dict(httpx.QueryParams(req.content.decode()))
            return httpx.Response(200, json={"access_token": "tok", "scope": scope})
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": who})
        if req.url.path.endswith("/messages"):
            seen["listed"] = True
            return httpx.Response(200, json={"messages": [{"id": "g1"}]})
        return httpx.Response(200, json={"id": "g1", "internalDate": "1799000000000", "raw": raw})
    return httpx.MockTransport(handler)


def _oauth(t):
    return hoa_replies.GmailOAuthMailbox(client_id="cid", client_secret="cs", refresh_token="rt",
                                         user="HOA@example.test", http=t)


def test_gmail_oauth_reads_only_the_one_read_only_mailbox():
    seen = {}
    msgs, cur = _oauth(_google(seen=seen)).fetch("")
    assert seen["grant"]["grant_type"] == "refresh_token" and msgs[0]["id"] == "<g1@co>" and cur == "1799000000000"


@pytest.mark.parametrize("scope,who", [
    ("https://www.googleapis.com/auth/gmail.readonly https://mail.google.com/", "hoa@example.test"),  # too broad
    ("https://mail.google.com/", "hoa@example.test"),
    ("https://www.googleapis.com/auth/gmail.readonly", "alan@example.test"),                         # wrong mailbox
])
def test_gmail_oauth_refuses_a_broad_token_or_another_mailbox(scope, who):
    seen = {}
    with pytest.raises(RuntimeError):
        _oauth(_google(scope=scope, who=who, seen=seen)).fetch("")
    assert "listed" not in seen                                                     # nothing was read


def test_gmail_oauth_source_is_off_unless_fully_configured(monkeypatch):
    monkeypatch.setenv("HOA_REPLY_SOURCE", "gmail_oauth")
    for k in ("HOA_REPLY_OAUTH_CLIENT_ID", "HOA_REPLY_OAUTH_CLIENT_SECRET", "HOA_REPLY_OAUTH_REFRESH_TOKEN",
              "HOA_REPLY_GMAIL_USER"):
        monkeypatch.delenv(k, raising=False)
    assert hoa_replies.mailbox_from_env().name == "none"
    for k, v in (("HOA_REPLY_OAUTH_CLIENT_ID", "c"), ("HOA_REPLY_OAUTH_CLIENT_SECRET", "s"),
                 ("HOA_REPLY_OAUTH_REFRESH_TOKEN", "r")):
        monkeypatch.setenv(k, v)
    assert hoa_replies.mailbox_from_env().name == "none"                            # which mailbox is required
    monkeypatch.setenv("HOA_REPLY_GMAIL_USER", "hoa@example.test")
    assert hoa_replies.mailbox_from_env().name == "gmail_oauth"


# ── v4 email text (2026-12-22) ───────────────────────────────────────────

def _all_eight(db, c, a):
    out = {}
    for key in ho.CAMPAIGNS:
        for day, _s, _b in ho.CAMPAIGNS[key]["steps"]:
            out[(key, day)] = ho.compose(db, None, c, a, None, key, day, create_link=True)
    return out


def test_v4_emails_one_ask_each_no_made_up_numbers_and_approvals_gate_the_claims(db, monkeypatch):
    _ready(db, monkeypatch)
    c, a = _hoa_with_contact(db)
    assert ho.switches(db)["assessment_offer_approved"] is True       # Alan approved it in writing 2026-12-22
    assert ho.ASSESSMENT_APPROVED in _all_eight(db, c, a)[("B_mgmt_company", 12)]["body"]
    ho.set_cfg(db, ho.ASSESSMENT_OK, "0")                              # the switch still turns it off
    msgs = _all_eight(db, c, a)
    assert len(msgs) == 8 and ho.CAMPAIGN_VERSION == "2026-12-22.v4"
    for (key, day), m in msgs.items():
        body = m["body"].split("Alan Bonner\nOwner | Sterling Fence Staining")[0]
        assert m["unresolved"] == [] and "{{" not in m["body"]
        words = re.sub(r"https?://\S+", "", body)                                   # the reviews link has a ?
        assert words.count("?") == 1 and words.rstrip().endswith("?"), (key, day)   # one ask, at the end
        low = m["body"].lower()
        for banned in ("%", "guarantee", "save you", "savings", "stars", "five-star", "5-star", "warranty",
                       "this year", "next year", "last year"):                   # evergreen: no budget year
            assert banned not in low, (key, day, banned)
        assert not re.search(r"\b20[0-9]{2}\b", re.sub(r"https?://\S+", "", body)), (key, day)
        assert "complimentary" not in low and "woodridge" not in low and "3.6" not in low
        assert "/api/public/hoa/u/" in m["body"] and "1 Test Way, Testville, TX 00000" in m["body"]
    a_bodies = " ".join(msgs[("A_community_manager", d)]["body"] for d in ho.STEP_DAYS)
    b_bodies = " ".join(msgs[("B_mgmt_company", d)]["body"] for d in ho.STEP_DAYS)
    assert a.display_name in a_bodies and "communities" in b_bodies
    assert ho.ASSESSMENT_DEFAULT in msgs[("A_community_manager", 12)]["body"]

    ho.set_cfg(db, ho.ASSESSMENT_OK, "1")
    ho.set_cfg(db, ho.CASE_STUDY_OK, "1")
    after = _all_eight(db, c, a)
    for key in ho.CAMPAIGNS:
        b = after[(key, 12)]["body"]
        assert ho.ASSESSMENT_APPROVED in b and ho.CASE_STUDY_APPROVED in b
    assert ho.switches(db)["assessment_offer_approved"] is True


def test_assessment_offer_needs_a_typed_approval(db, monkeypatch):
    import api.hoa as api_hoa
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    monkeypatch.setattr(api_hoa, "get_db", lambda: db)
    monkeypatch.setattr(type(db), "close", lambda self: None)
    cl = TestClient(app)
    assert cl.put("/api/hoa/switches", json={"assessment_offer_approved": False}).status_code == 200
    assert cl.put("/api/hoa/switches", json={"assessment_offer_approved": True}).status_code == 400
    assert ho.switches(db)["assessment_offer_approved"] is False
    ok = cl.put("/api/hoa/switches", json={"assessment_offer_approved": True,
                                           "confirm": api_hoa.CONFIRM_ASSESSMENT})
    assert ok.status_code == 200 and ho.switches(db)["assessment_offer_approved"] is True


# ── Client management companies (2026-12-22) ─────────────────────────────

def test_client_mgmt_company_by_domain_or_exact_name_is_excluded_lookalike_held(db, monkeypatch):
    from services import hoa_clients, hoa_discovery as disc, hoa_guard
    t = _ready(db, monkeypatch)
    c, a = _hoa_with_contact(db)                                   # company "Mgmt One", eligible today
    assert c.eligibility == "eligible"
    assert hoa_clients.mgmt_match({"names": [], "domains": []}, "Mgmt One", c.email_norm) == ""

    hoa_clients.set_client_mgmt(db, [], ["mgmt-one.test"], by="alan")    # by email domain
    el.screen_all(db)
    db.refresh(c)
    assert c.eligibility == "excluded" and "management_company_existing_client" in c.eligibility_reasons_json
    assert all(x.id != c.id for x in disc.validation_queue(db))          # never sent to a paid check
    assert "management company is an existing client" in hoa_guard.live_blocks(db, c, association=a, campaign_key="A_community_manager")

    hoa_clients.set_client_mgmt(db, ["Mgmt One Association Management"], [], by="alan")   # same name, legal words differ
    assert hoa_clients.mgmt_match(hoa_clients.client_mgmt(db), "MGMT ONE Association Management, Inc.", "x@other.test") == "client"
    hoa_clients.set_client_mgmt(db, ["Mgmt One Association Management"], [], by="alan")
    assert hoa_clients.mgmt_match(hoa_clients.client_mgmt(db), "Mgmt Partners Group", "x@other.test") == "review"
    assert hoa_clients.mgmt_match(hoa_clients.client_mgmt(db), "Summgmt Services", "x@other.test") == ""

    hoa_clients.set_client_mgmt(db, ["Mgmt Partners"], [], by="alan")    # only a look-alike now: held, not excluded
    el.screen_all(db)
    db.refresh(c)
    assert c.eligibility == "held" and "management_company_client_review" in c.eligibility_reasons_json
    assert all(x.id != c.id for x in disc.validation_queue(db))

    hoa_clients.set_client_mgmt(db, [], [], by="alan")                   # cleared on purpose: eligible again
    el.screen_all(db)
    db.refresh(c)
    assert c.eligibility == "eligible"
    assert hoa_clients.client_mgmt(db)["set"] is True


def test_client_mgmt_api_is_admin_only_and_rescreens(db, monkeypatch):
    import api.hoa as api_hoa
    _ready(db, monkeypatch)
    c, a = _hoa_with_contact(db)
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    monkeypatch.setattr(api_hoa, "get_db", lambda: db)
    monkeypatch.setattr(type(db), "close", lambda self: None)
    cl = TestClient(app)
    assert cl.put("/api/hoa/clients/mgmt", json={"domains": ["mgmt-one.test"]}).status_code == 403
    who["u"] = ADMIN
    r = cl.put("/api/hoa/clients/mgmt", json={"names": [], "domains": ["@MGMT-ONE.test"]})
    assert r.status_code == 200 and r.json()["domains"] == ["mgmt-one.test"]
    db.refresh(c)
    assert c.eligibility == "excluded"


def test_postal_address_comes_from_the_server_setting_and_a_saved_one_wins(db, monkeypatch):
    monkeypatch.delenv("HOA_POSTAL_ADDRESS", raising=False)
    assert "valid_company_postal_address" in ho.identity_missing(db)          # nothing set: every send blocked
    monkeypatch.setenv("HOA_POSTAL_ADDRESS", "  100 Example Rd, Testville, TX 00000 ")
    assert ho.identity(db)["valid_company_postal_address"] == "100 Example Rd, Testville, TX 00000"
    _ready(db, monkeypatch)                                                     # saves IDENT, which has its own address
    assert ho.identity(db)["valid_company_postal_address"] == IDENT["valid_company_postal_address"]
    ho.set_cfg(db, ho.IDENTITY, json.dumps({k: v for k, v in IDENT.items() if k != "valid_company_postal_address"}))
    c, a = _hoa_with_contact(db)
    m = ho.compose(db, None, c, a, None, "A_community_manager", 1, create_link=True)
    assert m["unresolved"] == [] and "100 Example Rd, Testville, TX 00000" in m["body"]   # templates unchanged


# ── Owner-test readiness kept apart from launch readiness (2026-12-23) ──

VALUES_ONLY = {"from_name": "Test Sender", "from_email": "sender@example.test",
               "reply_to_email": "sender@example.test",
               "valid_company_postal_address": "1 Test Way, Testville, TX 00000"}   # no "confirmed by" sign-offs


def _real_relay(db, monkeypatch, fake):
    """The production path: HOA_TRANSPORT + SMTP settings, no mock sender,
    no launch checks recorded, no sign-offs. The SMTP server is a fake."""
    from test_hoa_phase2 import FakeSMTP  # noqa: F401  (type of `fake`)
    monkeypatch.setattr(ho, "_TRANSPORT", None)
    monkeypatch.setenv("HOA_TEST_RECIPIENTS", OWNER)
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    for k, v in {"HOA_TRANSPORT": "smtp_relay", "HOA_SMTP_HOST": "smtp.example.test", "HOA_SMTP_PORT": "587",
                 "HOA_SMTP_TLS": "starttls", "HOA_SMTP_USERNAME": "u", "HOA_SMTP_PASSWORD": "p",
                 "HOA_SMTP_PROVIDER": "bulko"}.items():
        monkeypatch.setenv(k, v)
    orig = tr.SmtpRelayTransport.from_env.__func__
    monkeypatch.setattr(tr.SmtpRelayTransport, "from_env",
                        classmethod(lambda cls, smtp_factory=None: orig(cls, smtp_factory=lambda s: fake)))
    ho.set_cfg(db, ho.IDENTITY, json.dumps(VALUES_ONLY))


def test_owner_test_sends_before_the_launch_checks_and_real_outreach_stays_blocked(db, monkeypatch):
    from test_hoa_phase2 import FakeSMTP
    fake = FakeSMTP()
    _real_relay(db, monkeypatch, fake)
    assert tr.readiness(db)["ready"] is False                     # no launch check recorded
    assert ho.identity_missing(db)                                # campaign sign-offs still blank
    out = ot.send(db, OWNER, by="alan", now=MON)
    assert out["status"] == "sent" and fake.rcpts == [OWNER]
    # Real outreach is unchanged: still no sender, still blocked on every launch check.
    assert isinstance(ho.get_transport(db), tr.DisabledTransport)
    assert isinstance(tr.from_config(db), tr.DisabledTransport)
    assert set(ho.identity_missing(db)) >= set(ot.CONFIRMED_ONLY_BY_A_TEST)
    assert not any(tr.readiness(db)["items"].values())             # the test records nothing by itself
    assert db.query(hm.HoaEnrollment).count() == 0


def test_owner_test_still_needs_the_relay_the_sender_details_and_a_working_day(db, monkeypatch):
    from datetime import datetime, timezone
    from test_hoa_phase2 import FakeSMTP
    fake = FakeSMTP()
    _real_relay(db, monkeypatch, fake)
    monkeypatch.delenv("HOA_TRANSPORT")
    with pytest.raises(ot.OwnerTestRefused, match="no sender"):
        ot.send(db, OWNER, by="alan", now=MON)                    # relay not switched to smtp_relay
    monkeypatch.setenv("HOA_TRANSPORT", "smtp_relay")
    monkeypatch.delenv("HOA_SMTP_PASSWORD")
    with pytest.raises(ot.OwnerTestRefused, match="no sender"):
        ot.send(db, OWNER, by="alan", now=MON)                    # SMTP login not configured
    monkeypatch.setenv("HOA_SMTP_PASSWORD", "p")
    ho.set_cfg(db, ho.IDENTITY, json.dumps({**VALUES_ONLY, "valid_company_postal_address": ""}))
    monkeypatch.delenv("HOA_POSTAL_ADDRESS", raising=False)
    with pytest.raises(ot.OwnerTestRefused, match="valid_company_postal_address"):
        ot.send(db, OWNER, by="alan", now=MON)                    # mailing address required
    ho.set_cfg(db, ho.IDENTITY, json.dumps(VALUES_ONLY))
    for day in (datetime(2026, 12, 24, 17, 0, tzinfo=timezone.utc), datetime(2026, 12, 25, 17, 0, tzinfo=timezone.utc),
                datetime(2027, 1, 1, 17, 0, tzinfo=timezone.utc)):
        with pytest.raises(ot.OwnerTestRefused, match="holiday"):
            ot.send(db, OWNER, by="alan", now=day)
    assert fake.rcpts == [] and db.query(hm.HoaOutreachEvent).count() == 0


def test_owner_test_route_still_refuses_on_a_holiday(db, monkeypatch):
    """The test clock only pins the date; the holiday rule is unchanged."""
    from datetime import datetime, timezone
    import api.hoa as api_hoa
    _ready(db, monkeypatch)
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    c = TestClient(app)
    body = {"to": OWNER, "confirmation": f"Send one HOA test email to {OWNER}"}
    for day in (datetime(2026, 12, 25, 16, tzinfo=timezone.utc), datetime(2027, 1, 1, 16, tzinfo=timezone.utc)):
        monkeypatch.setattr(ot, "_clock", lambda d=day: d)
        r = c.post("/api/hoa/owner-test/send", json=body)
        assert r.status_code == 409 and "holiday" in r.json()["detail"]
    assert db.query(hm.HoaOutreachEvent).count() == 0
