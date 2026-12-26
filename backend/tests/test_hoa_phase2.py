"""HOA Phase 2 (2026-12-21): client matching, live send checks, sender
outcomes, unsubscribe, signed provider events, reply ingestion, worker lease
and caps, discovery, mailbox validation and the pilot preview.

Made-up names, emails and domains only. No network: SMTP, mailbox and web
fetches are fakes. Mailbox validation is ON here (the Phase 2 default).
"""
import json
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hoa_models as hm
from api.auth import get_current_user
from database import FollowUpRun, Lead, SystemConfig
from services import hoa_clients
from services import hoa_discovery as disc
from services import hoa_eligibility as el
from services import hoa_guard
from services import hoa_import as imp
from services import hoa_outreach as ho
from services import hoa_provider_events as pe
from services import hoa_registry as reg
from services import hoa_replies
from services import hoa_transport as tr
from services import hoa_unsubscribe as unsub
from services import hoa_worker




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

CERT = "https://example.test/certs/{}.pdf"
SECRET = "u" * 40
WH = "whsec_testsecret"
IDENT = {"from_name": "Test Sender", "from_email": "sender@example.test", "reply_to_email": "replies@example.test",
         "valid_company_postal_address": "1 Test Way, Testville, TX 00000", "unsubscribe_endpoint_tested_by": "t",
         "domain_auth_confirmed_by": "t", "in_house_crews_statement_confirmed_by": "t",
         "provider_terms_checked_by": "t", "reply_and_bounce_routing_confirmed_by": "t",
         "links_and_phone_confirmed_by": "t"}
MON = datetime(2027, 1, 11, 16, 0, tzinfo=timezone.utc)       # Mon 10:00 Houston
OK = lambda d: "mx_ok"  # noqa: E731


def raw_row(name, city, county="Harris", type_="POA", cert=None):
    return {"name": name, "city": city, "county": county, "zip": "77429", "type": type_,
            "certificate": {"url": cert or CERT.format(uuid.uuid4().hex[:8])}}


def pilot_row(rec, gid, name, email, contact="Pat Tester", company="Mgmt One", city="Cypress"):
    return {k: None for k in imp.PILOT_FIELDS} | {
        "record_id": rec, "association_group_id": gid, "association_name": name, "city_reported": city,
        "county_reported": "Harris", "zip_reported": "77429", "certificate_url": CERT.format(rec),
        "management_company": company, "contact_name": contact, "contact_role": "Community Manager",
        "professional_email": email, "professional_phone": "", "contact_source_type": "official_website",
        "contact_source_url": "https://example.test/contact", "qualification_tier": "C_research_candidate",
        "wood_fence_fit": "unknown", "fence_ownership": "unknown", "channel_type": "business_candidate",
        "next_action": "Verify."}


def _registry(db, names):
    rows, summary = reg.filter_registry([raw_row(n, c) for n, c in names], "2026-12-21")
    imp.import_registry(db, rows, summary, dry_run=False)
    return {r["association_name"]: r for r in rows}


def _hoa_with_contact(db, name="Test Oaks Community Association", email="pat.tester@mgmt-one.test", valid=True, **kw):
    rows = _registry(db, [(name, "Cypress")])
    r = rows[name]
    imp.import_pilot_seeds(db, [pilot_row(r["record_id"], r["association_group_id"], name, email, **kw)], dry_run=False)
    c = db.query(hm.HoaContact).filter(hm.HoaContact.email_norm == email.lower()).one()
    if valid:
        c.mailbox_validation, c.mailbox_validation_source = "valid", "approved-verifier-test"
    db.commit()
    el.screen_all(db, domain_checker=OK)
    a = db.get(hm.HoaAssociation, db.get(hm.HoaSourceRecord, r["record_id"]).association_id)
    return db.get(hm.HoaContact, c.id), a


def _on(db, monkeypatch, transport, fresh=True):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    if fresh:
        monkeypatch.setattr(hoa_replies, "inbound_fresh", lambda db, now=None: True)
    ho.set_cfg(db, ho.PROVIDER_DAILY_LIMIT, "100")
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    for k, v in ((ho.CAMPAIGN_ON, "1"), (ho.SENDER_ON, "1"), (ho.DRY_RUN, "0"), (ho.MIN_GAP_SECONDS, "0")):
        ho.set_cfg(db, k, v)
    monkeypatch.setattr(ho, "_TRANSPORT", transport)


def _pilot(db, start=MON):
    b = ho.build_batch(db, "pilot", by="alanbonner")
    for m in db.query(hm.HoaBatchMember).filter(hm.HoaBatchMember.batch_id == b.id):
        ho.review_member(db, m.id, by="alanbonner", ok=True)
    ho.approve_batch(db, b.id, by="alanbonner")
    return ho.enroll_batch(db, b.id, by="alanbonner", start=start)


def _enrolled(db, monkeypatch, t, **kw):
    c, a = _hoa_with_contact(db, **kw)
    _on(db, monkeypatch, t)
    _pilot(db)
    return c, a, db.query(hm.HoaEnrollment).one()


# ── 2A: existing-client protection ───────────────────────────────────────

def test_look_alike_names_are_held_separately_never_merged_or_called_clients(db):
    hoa_clients.set_watch_terms(db, ["maple ridge forest"], by="t")
    _registry(db, [("Maple Ridge Forest Community Association, Inc.", "Porter"),
                   ("Maple Ridge Forest Townhomes Association, Inc.", "Porter"),
                   ("Mapleforest Owners Association", "Conroe"),
                   ("Unrelated Pines HOA", "Porter")])
    st = {a.legal_name: a for a in db.query(hm.HoaAssociation)}
    comm, town = st["Maple Ridge Forest Community Association, Inc."], st["Maple Ridge Forest Townhomes Association, Inc."]
    assert comm.association_group_id != town.association_group_id           # never merged
    for a in (comm, town):
        assert a.status == "held" and a.existing_client == 0 and a.marker == "client_review"
    # A different spelling is NOT the same association and is not a match.
    assert st["Mapleforest Owners Association"].marker == "" and st["Unrelated Pines HOA"].marker == ""
    rep = hoa_clients.review_report(db)
    rows = {r["legal_name"]: r for r in rep["rows"]}
    assert any("similar name in the same city" in x for x in rows[town.legal_name]["ambiguity"])
    assert "Mapleforest Owners Association" not in rows


def test_compact_spelling_match_is_flagged_ambiguous_and_held(db):
    hoa_clients.set_watch_terms(db, ["mapleforest"], by="t")
    _registry(db, [("Maple Forest Village HOA", "Katy")])
    a = db.query(hm.HoaAssociation).one()
    assert hoa_clients.term_match("elmforest", "Brookelm Forest HOA") == ""       # not mid-word
    assert hoa_clients.term_match("elmforest", "Elm Forest Village") == "compact"
    r = hoa_clients.review_report(db)["rows"][0]
    assert "compact" in r["match_kinds"] and any("different spelling" in x for x in r["ambiguity"])
    assert a.status == "held" and a.existing_client == 0


def test_confirming_a_client_needs_a_record_and_stops_pending_steps(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    with pytest.raises(ValueError):
        hoa_clients.review(db, a.association_group_id, by="alan", status="confirmed_client", reason="our project")
    hoa_clients.review(db, a.association_group_id, by="alan", status="confirmed_client", reason="our project",
                       lead_id="lead-123")
    db.refresh(e)
    assert e.status == "stopped"
    assert db.query(hm.HoaOutreachEvent).filter(hm.HoaOutreachEvent.status == "scheduled").count() == 0
    assert db.get(hm.HoaAssociation, a.id).existing_client == 1
    assert ho.run_due(db, now=MON, transport=t)["sent"] == 0 and not t.sent


def test_releasing_a_hold_needs_a_reviewer_and_a_reason_and_is_logged(db):
    hoa_clients.set_watch_terms(db, ["birch hollow"], by="t")
    _registry(db, [("Birch Hollow HOA", "Spring")])
    a = db.query(hm.HoaAssociation).one()
    with pytest.raises(ValueError):
        hoa_clients.review(db, a.association_group_id, by="alan", status="not_client", reason="")
    hoa_clients.review(db, a.association_group_id, by="alan", status="not_client", reason="different HOA, checked")
    hoa_clients.apply_holds(db, by="t")      # a later import never re-holds a reviewed release
    db.refresh(a)
    assert a.marker == "" and a.status == "imported"
    assert db.query(hm.HoaAuditLog).filter(hm.HoaAuditLog.action == "client_review").count() == 1


def test_legacy_keyword_holds_stay_held_until_reviewed(db):
    _registry(db, [("Old Hold HOA", "Katy")])
    a = db.query(hm.HoaAssociation).one()
    a.priority, a.existing_client, a.marker = "existing_client_check", 1, "existing_customer"
    db.commit()
    hoa_clients.apply_holds(db, by="t")
    m = hoa_clients.mappings_by_group(db)[a.association_group_id]
    assert m.status == "possible" and m.matched_by == "legacy_keyword"
    el.screen_all(db)
    assert db.get(hm.HoaAssociation, a.id).status == "held"


def test_unknown_fence_fit_with_a_good_contact_is_still_eligible(db):
    c, a = _hoa_with_contact(db)
    assert (a.fence_material, a.fence_ownership, a.commercial_fit) == ("unknown", "unknown", "unknown")
    assert c.eligibility == "eligible"


def test_new_residential_lead_after_import_blocks_the_send_and_holds(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    db.add(Lead(id="res-1", contact_name="Someone", contact_email="Pat.Tester@mgmt-one.test"))
    db.commit()
    r = ho.run_due(db, now=MON, transport=t)
    assert r["sent"] == 0 and r["blocked"] == 1 and not t.sent
    c = db.get(hm.HoaContact, c.id)
    assert c.residential_overlap.startswith("residential_lead") and c.eligibility == "held"
    assert db.get(hm.HoaEnrollment, e.id).status == "stopped"


def test_active_residential_followup_by_phone_is_a_conflict(db):
    c, a = _hoa_with_contact(db)
    c.phone = "(281) 555-0142"
    db.add(Lead(id="res-2", contact_name="X", contact_phone="+1 281-555-0142"))
    db.add(FollowUpRun(id="run-1", lead_id="res-2", sequence_id="seq", status="active"))
    db.commit()
    assert hoa_guard.residential_conflict(db, c) == "residential_followup_active"


def test_new_hoa_opportunity_stops_and_blocks(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    db.add(hm.HoaOpportunity(id="o1", association_id=a.id, stage="commercial_qualification"))
    db.commit()
    assert ho.run_due(db, now=MON, transport=t)["sent"] == 0
    assert "open HOA opportunity" in db.query(hm.HoaOutreachEvent).filter_by(step=1).one().reason


# ── 2B: sender outcomes ──────────────────────────────────────────────────

def test_disabled_sender_is_the_default_and_a_tick_is_a_no_op(db):
    assert isinstance(ho.get_transport(db), tr.DisabledTransport)
    assert tr.readiness(db)["ready"] is False and "HOA_TRANSPORT" in tr.readiness(db)["env_missing"]
    out = hoa_worker.tick(db, now=MON)
    assert out["send"]["ran"] is False and out["inbound"]["ran"] is False


def test_readiness_incomplete_keeps_the_relay_disabled_even_with_env(db, monkeypatch):
    for k, v in {"HOA_TRANSPORT": "smtp_relay", "HOA_SMTP_HOST": "smtp.example.test", "HOA_SMTP_PORT": "587",
                 "HOA_SMTP_TLS": "starttls", "HOA_SMTP_USERNAME": "u", "HOA_SMTP_PASSWORD": "p",
                 "HOA_UNSUBSCRIBE_SECRET": SECRET, "HOA_PUBLIC_BASE_URL": "https://example.test",
                 "HOA_WEBHOOK_SECRET": WH}.items():
        monkeypatch.setenv(k, v)
    assert isinstance(tr.from_config(db), tr.DisabledTransport)
    db.add(SystemConfig(key="hoa_provider_readiness", value=json.dumps({k: "t" for k in tr.READINESS_ITEMS})))
    db.commit()
    assert isinstance(tr.from_config(db), tr.SmtpRelayTransport)


class FakeSMTP:
    """Records one conversation; `mode` decides how DATA ends."""
    def __init__(self, mode="ok"):
        self.mode, self.rcpts, self.raw, self.closed = mode, [], None, False

    def login(self, u, p):
        if self.mode == "auth":
            import smtplib
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def mail(self, f):
        return 250, b"ok"

    def rcpt(self, to):
        self.rcpts.append(to)
        return (550, b"5.1.1 no such user") if self.mode == "rcpt550" else (250, b"ok")

    def data(self, raw):
        self.raw = raw
        if self.mode == "drop":
            import smtplib
            raise smtplib.SMTPServerDisconnected("gone")
        if self.mode == "421":
            return 421, b"4.7.0 try later"
        return 250, b"2.0.0 OK queued as 4Zk9QmT"

    def quit(self):
        self.closed = True


def _relay(fake):
    return tr.SmtpRelayTransport(host="smtp.example.test", port=587, tls="starttls", username="u", password="p",
                                 provider="candidate", smtp_factory=lambda self: fake)


def _hdrs():
    return {"_from_name": "Test Sender", "_from_email": "sender@example.test", "Reply-To": "replies@example.test",
            "_unsubscribe_url": "https://example.test/api/public/hoa/u/abc.def"}


def test_relay_accepted_keeps_message_id_and_provider_id_apart_with_one_recipient():
    f = FakeSMTP()
    r = _relay(f).send(to="a@co.test", subject="Hi", body="Body", headers=_hdrs(), message_id="<hoa.x.1@example.test>")
    assert r.outcome == tr.ACCEPTED and r.provider_message_id == "4Zk9QmT"
    raw = f.raw.decode()
    assert "Message-ID: <hoa.x.1@example.test>" in raw and "List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw
    assert "Reply-To: replies@example.test" in raw and f.rcpts == ["a@co.test"] and f.closed
    with pytest.raises(tr.TransportError):
        _relay(FakeSMTP()).send(to="a@co.test, b@co.test", subject="Hi", body="B", headers=_hdrs(), message_id="<m@x>")
    with pytest.raises(tr.TransportError):
        _relay(FakeSMTP()).send(to="a@co.test", subject="Hi", body="B", headers=_hdrs(), message_id="")


@pytest.mark.parametrize("mode,outcome", [("drop", tr.UNCERTAIN), ("421", tr.DEFERRED), ("rcpt550", tr.REJECTED)])
def test_relay_outcomes_map_accurately(mode, outcome):
    r = _relay(FakeSMTP(mode)).send(to="a@co.test", subject="Hi", body="B", headers=_hdrs(), message_id="<m@x>")
    assert r.outcome == outcome


def test_relay_auth_failure_is_an_auth_error():
    with pytest.raises(tr.TransportError) as e:
        _relay(FakeSMTP("auth")).send(to="a@co.test", subject="Hi", body="B", headers=_hdrs(), message_id="<m@x>")
    assert e.value.kind == "auth"


def test_uncertain_outcome_is_never_resent_and_blocks_further_sending(db, monkeypatch):
    t = ho.MockTransport(fail="uncertain")
    c, a, e = _enrolled(db, monkeypatch, t)
    r = ho.run_due(db, now=MON, transport=t)
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    assert r["uncertain"] == 1 and ev.status == "uncertain" and ev.mime_message_id.startswith("<hoa.")
    assert db.get(hm.HoaEnrollment, e.id).status == "paused"
    again = ho.run_due(db, now=MON + timedelta(hours=1), transport=ho.MockTransport())
    assert again["ran"] is False and "uncertain" in again["why"]
    assert db.query(hm.HoaTask).filter_by(kind="reconcile_send").count() == 1
    ho.settle_uncertain(db, ev.id, by="alan", outcome="sent", note="provider log shows accepted")
    assert db.get(hm.HoaOutreachEvent, ev.id).status == "sent"


def test_stuck_sending_becomes_uncertain_or_is_settled_by_the_provider(db, monkeypatch):
    c, a, e = _enrolled(db, monkeypatch, ho.MockTransport())
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    ev.status, ev.attempted_at, ev.mime_message_id = "sending", (MON - timedelta(hours=1)).isoformat(), "<m1@x>"
    db.commit()
    assert ho.reconcile_stuck(db, MON)["uncertain"] == 1
    ev.status = "sending"
    db.commit()
    assert ho.reconcile_stuck(db, MON, lookup=lambda mid: "accepted")["settled_sent"] == 1
    assert db.get(hm.HoaOutreachEvent, ev.id).status == "sent"


def test_caps_are_reserved_atomically_and_released_when_blocked(db):
    caps = {"first": 2, "total": 3}
    got = [ho.reserve_slot(db, "2027-01-11", True, caps) for _ in range(4)]
    assert got == [True, True, False, False]
    assert ho.reserve_slot(db, "2027-01-11", False, caps) is True
    assert ho.reserve_slot(db, "2027-01-11", False, caps) is False
    ho.release_slot(db, "2027-01-11", False)
    assert ho.reserve_slot(db, "2027-01-11", False, caps) is True


def test_worker_lease_lets_only_one_worker_run(db):
    assert hoa_worker.acquire(db, holder="A", now=MON) is True
    assert hoa_worker.acquire(db, holder="B", now=MON) is False
    assert hoa_worker.acquire(db, holder="B", now=MON + timedelta(minutes=5)) is True     # expired lease
    assert hoa_worker.tick(db, now=MON + timedelta(minutes=6), holder="C")["ran"] is False


def test_provider_limit_unknown_blocks_sending(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    ho.set_cfg(db, ho.PROVIDER_DAILY_LIMIT, "0")
    r = ho.run_due(db, now=MON, transport=t)
    assert r["ran"] is False and "provider daily limit unknown" in r["why"]


# ── 2B: unsubscribe ──────────────────────────────────────────────────────

def _public(db):
    import api.hoa_public as hp
    app = FastAPI()
    app.include_router(hp.router, prefix="/api")
    return TestClient(app)


def test_unsubscribe_get_is_scanner_safe_post_suppresses_and_is_idempotent(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    link = unsub.link_for(db, c, create=True)
    db.commit()
    path = link.replace("https://example.test", "")
    assert c.email_norm not in link and c.id not in link
    cl = _public(db)
    g = cl.get(path)
    assert g.status_code == 200 and "Unsubscribe" in g.text
    assert db.get(hm.HoaSuppression, c.email_norm) is None                  # a GET never opts out
    p = cl.post(path)
    assert p.status_code == 200 and "unsubscribed" in p.text
    assert db.get(hm.HoaSuppression, c.email_norm) is not None
    assert db.get(hm.HoaEnrollment, e.id).status == "stopped"
    assert cl.post(path).status_code == 200                                  # duplicate: fine, no error
    assert db.query(hm.HoaSuppression).count() == 1
    assert db.query(hm.HoaInboundEvent).filter_by(kind="reply").count() == 0   # never counted as engagement


def test_one_click_post_and_tampered_or_unknown_tokens(db, monkeypatch):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    c, a = _hoa_with_contact(db)
    path = unsub.link_for(db, c, create=True).replace("https://example.test", "")
    db.commit()
    cl = _public(db)
    bad = path[:-3] + "AAA"
    assert cl.get(bad).status_code == 200 and "didn't work" in cl.get(bad).text
    assert cl.post(bad, data={"List-Unsubscribe": "One-Click"}).status_code == 404
    assert db.query(hm.HoaSuppression).count() == 0
    r = cl.post(path, content=b"List-Unsubscribe=One-Click",
                headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert db.get(hm.HoaSuppression, c.email_norm).source == "one_click"


def test_fallback_form_opts_out_without_revealing_anything(db, monkeypatch):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    cl = _public(db)
    r1 = cl.post("/api/public/hoa/unsubscribe", data={"email": "Someone@Else.test"})
    r2 = cl.post("/api/public/hoa/unsubscribe", data={"email": "nobody"})
    assert r1.text == r2.text and r1.status_code == 200
    assert db.get(hm.HoaSuppression, "someone@else.test") is not None


def test_opted_out_contact_can_never_be_enrolled_again(db, monkeypatch):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    c, a = _hoa_with_contact(db)
    unsub.opt_out(db, contact=c, via="link")
    el.screen_all(db)
    b = ho.build_batch(db, "pilot", by="alan")
    assert db.query(hm.HoaBatchMember).filter_by(batch_id=b.id).count() == 0
    with pytest.raises(ho.Blocked):
        ho.approve_batch(db, b.id, by="alan")


def test_all_eight_emails_render_with_a_working_link_and_no_open_fields(db, monkeypatch):
    monkeypatch.setenv("HOA_UNSUBSCRIBE_SECRET", SECRET)
    monkeypatch.setenv("HOA_PUBLIC_BASE_URL", "https://example.test")
    c, a = _hoa_with_contact(db)
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    n = 0
    for key in ho.CAMPAIGNS:
        for day, _s, _b in ho.CAMPAIGNS[key]["steps"]:
            m = ho.compose(db, None, c, a, None, key, day, create_link=True)
            assert m["unresolved"] == [] and "/api/public/hoa/u/" in m["body"] and "{{" not in m["body"]
            assert "photos of completed projects" not in m["body"]
            n += 1
    assert n == 8 and ho.CAMPAIGN_VERSION == "2026-12-22.v4"


def test_without_the_unsubscribe_secret_nothing_can_render_for_sending(db):
    c, a = _hoa_with_contact(db)
    ho.set_cfg(db, ho.IDENTITY, json.dumps(IDENT))
    m = ho.compose(db, None, c, a, None, "A_community_manager", 1, create_link=True)
    assert "working_unsubscribe_link" in m["unresolved"]


def test_opt_out_and_send_on_the_same_contact_serialise(db, monkeypatch):
    """The send path re-checks suppression after locking the contact, so an
    opt-out that lands after the claim still stops the provider call."""
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    real_claim = ho._claim

    def claim_then_opt_out(db_, ev_id, now, mid=""):
        ok = real_claim(db_, ev_id, now, mid)
        unsub.opt_out(db_, contact=db_.get(hm.HoaContact, c.id), via="link")
        return ok
    monkeypatch.setattr(ho, "_claim", claim_then_opt_out)
    r = ho.run_due(db, now=MON, transport=t)
    assert r["sent"] == 0 and not t.sent


# ── 2B: signed provider events ───────────────────────────────────────────

def _sent_one(db, monkeypatch):
    t = ho.MockTransport()
    c, a, e = _enrolled(db, monkeypatch, t)
    ho.run_due(db, now=MON, transport=t)
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    assert ev.status == "sent"
    return c, ev


def _post_event(db, body: dict, *, secret=WH, t=None, sig=None):
    raw = json.dumps(body).encode()
    t = int(time.time()) if t is None else t
    return pe.handle(db, raw, {"Bulko-Signature": sig or pe.sign(raw, secret, t)}, WH)


def test_webhook_signature_is_checked_before_parsing(db):
    with pytest.raises(pe.BadSignature):
        pe.handle(db, b"{not json", {"Bulko-Signature": "t=1,v1=00"}, WH)
    raw = b'{"id":"e1","type":"delivered","data":{}}'
    old = int(time.time()) - 3600
    with pytest.raises(pe.BadSignature):
        pe.handle(db, raw, {"Bulko-Signature": pe.sign(raw, WH, old)}, WH)            # replay window
    with pytest.raises(pe.BadSignature):
        pe.handle(db, raw, {"Bulko-Signature": pe.sign(raw, "other", int(time.time()))}, WH)
    assert db.query(hm.HoaProviderEvent).count() == 0


def test_webhook_route_rejects_bad_signatures_and_needs_the_secret(db, monkeypatch):
    cl = _public(db)
    assert cl.post("/api/public/hoa/provider-events/bulko", content=b"{}").status_code == 404     # no secret set
    monkeypatch.setenv("HOA_WEBHOOK_SECRET", WH)
    assert cl.post("/api/public/hoa/provider-events/bulko", content=b"{}",
                   headers={"Bulko-Signature": "t=1,v1=00"}).status_code == 401
    assert cl.post("/api/public/hoa/provider-events/other", content=b"{}").status_code == 404


def test_hard_bounce_suppresses_and_a_late_delivered_does_not_undo_it(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    b = {"id": "e-b", "type": "bounced", "data": {"message_id": ev.mime_message_id, "bounce_type": "hard"}}
    assert _post_event(db, b)["result"] == "applied"
    assert _post_event(db, b)["result"] == "duplicate"
    assert _post_event(db, {"id": "e-d", "type": "delivered", "data": {"message_id": ev.mime_message_id}})["result"] == "ignored_older"
    assert db.get(hm.HoaOutreachEvent, ev.id).delivery_status == "bounced_hard"
    assert db.get(hm.HoaSuppression, c.email_norm).reason == "bounce_hard"


def test_complaint_pauses_the_pilot_and_unknown_messages_do_nothing(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    assert _post_event(db, {"id": "e-x", "type": "complained", "data": {"message_id": "<nope@x>"}})["result"] == "unmatched"
    assert ho.switches(db)["pause_reason"] == ""
    _post_event(db, {"id": "e-c", "type": "complained", "data": {"message_id": ev.mime_message_id}})
    assert ho.switches(db)["pause_reason"] and db.get(hm.HoaSuppression, c.email_norm) is not None


def test_provider_unsubscribe_and_suppression_sync(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    _post_event(db, {"id": "e-u", "type": "unsubscribed", "data": {"message_id": ev.mime_message_id, "source": "link"}})
    assert db.get(hm.HoaContact, c.id).suppressed == 1
    out = pe.reconcile_suppressions(db, ["other@co.test", c.email_norm])
    assert out["added_from_provider"] == 1 and db.get(hm.HoaSuppression, "other@co.test") is not None


# ── 2B: replies ──────────────────────────────────────────────────────────

class FakeMailbox:
    name, configured = "fake", True

    def __init__(self, msgs, fail=False):
        self.msgs, self.fail = msgs, fail

    def fetch(self, cursor):
        if self.fail:
            raise ConnectionError("down")
        return self.msgs, "cursor-2"


def _reply(ev, sender, body="Thanks, tell me more", subject="Re: Fence", mid="r1", **headers):
    return {"id": mid, "from": sender, "subject": subject, "body": body,
            "headers": {"In-Reply-To": ev.mime_message_id, **headers}}


def test_reply_before_the_next_step_stops_everything_and_makes_a_task(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    out = hoa_replies.ingest(db, FakeMailbox([_reply(ev, "Pat Tester <pat.tester@mgmt-one.test>")]),
                             now=MON + timedelta(days=2))
    assert out["matched"] == 1
    assert db.query(hm.HoaOutreachEvent).filter_by(status="scheduled").count() == 0
    assert db.query(hm.HoaTask).filter_by(kind="reply_triage").count() == 1
    assert hoa_replies.ingest(db, FakeMailbox([_reply(ev, "pat.tester@mgmt-one.test")]))["duplicate"] == 1
    assert db.get(hm.HoaWorkerState, hoa_replies.CURSOR).value == "cursor-2"


def test_out_of_office_and_opt_out_wording(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    m = _reply(ev, "pat.tester@mgmt-one.test", subject="Automatic reply: away", mid="o1")
    assert hoa_replies.classify(m) == "out_of_office"
    assert hoa_replies.classify({"subject": "Re", "body": "Please remove me from your list", "headers": {}}) == "opt_out"
    assert hoa_replies.classify({"subject": "x", "body": "hi", "headers": {"Auto-Submitted": "auto-replied"}}) == "out_of_office"
    hoa_replies.ingest(db, FakeMailbox([_reply(ev, "pat.tester@mgmt-one.test", body="unsubscribe", mid="u1")]))
    assert db.get(hm.HoaSuppression, c.email_norm) is not None


def test_unknown_thread_is_kept_as_metadata_only_and_ambiguous_still_stops(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    hoa_replies.ingest(db, FakeMailbox([{"id": "z1", "from": "stranger@else.test", "subject": "hello",
                                         "body": "private stuff", "headers": {}}]))
    row = db.get(hm.HoaInboundMessage, "z1")
    assert row.match == "unmatched" and row.snippet == "" and db.query(hm.HoaInboundEvent).count() == 0
    hoa_replies.ingest(db, FakeMailbox([_reply(ev, "someone@other-domain.test", mid="z2")]))
    assert db.get(hm.HoaInboundMessage, "z2").match == "ambiguous"
    assert db.query(hm.HoaOutreachEvent).filter_by(status="scheduled").count() == 0


def test_stale_or_failing_reply_ingestion_pauses_sending(db, monkeypatch):
    t = ho.MockTransport()
    c, a = _hoa_with_contact(db)
    _on(db, monkeypatch, t, fresh=False)
    _pilot(db)
    hoa_replies.mark_fresh(db, MON)
    assert ho.run_due(db, now=MON, transport=t)["sent"] == 1
    assert hoa_replies.ingest(db, FakeMailbox([], fail=True))["ran"] is False
    later = MON + timedelta(days=5)
    r = ho.run_due(db, now=later, transport=t)
    assert r["ran"] is False and "reply mailbox not read" in r["why"]


# ── 2C: discovery and validation ─────────────────────────────────────────

class FakeWeb:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def fetch(self, url):
        self.calls.append(url)
        if url not in self.pages:
            return 404, ""
        return 200, self.pages[url]


PAGE = """<html><body><h2>Our communities</h2>
<div><b>Cedar Bluff Estates</b><br>Jordan Smith, Community Manager<br>
<a href="mailto:jsmith@mgmtco.test">Email Jordan</a></div>
<div>Questions about your website? webmaster@mgmtco.test</div>
<div><b>Willow Glen Village</b><br>Casey Brown, Community Manager<br>casey.brown@gmail.com</div>
<div>Resident portal help: help@mgmtco.test</div>
<div>Press: press@mgmtco.test</div>
<p>Vendors: to be considered for bids email vendors@mgmtco.test</p>
</body></html>"""


def _source(db, approve=True):
    _registry(db, [("Cedar Bluff Estates HOA", "Spring"), ("Willow Glen Village HOA", "Katy")])
    s = disc.propose_source(db, by="va", name="Mgmt Co site", adapter="mgmt_company_site",
                            url_prefix="https://www.mgmtco.test/communities", start_urls=["https://www.mgmtco.test/communities"],
                            purpose="published community-manager contacts for vendor outreach")
    if approve:
        disc.decide_source(db, s.id, by="alan", approve=True, terms_evidence="ToS read 2026-12-21: no scraping ban",
                           robots_checked_at="2026-12-21")
    return s


def test_unapproved_sources_and_urls_outside_the_prefix_are_refused(db):
    s = _source(db, approve=False)
    with pytest.raises(disc.SourceNotAllowed):
        disc.enqueue(db, s.id)
    with pytest.raises(disc.SourceNotAllowed):
        disc.decide_source(db, s.id, by="alan", approve=True)              # no terms evidence
    with pytest.raises(disc.SourceNotAllowed):
        disc.propose_source(db, by="va", name="x", adapter="mgmt_company_site", url_prefix="http://plain.test/",
                            start_urls=[], purpose="x")
    s.status = "approved"
    assert disc.url_allowed(s, "https://www.mgmtco.test/private/x") == "url_outside_approved_prefix"
    assert disc.url_allowed(s, "https://evil.test/communities") == "url_outside_approved_host"


def test_live_fetch_is_off_by_default(db):
    with pytest.raises(disc.SourceNotAllowed):
        disc.LiveFetcher(db)


def test_discovery_records_only_professional_contacts_printed_on_the_page(db):
    s = _source(db)
    disc.enqueue(db, s.id)
    web = FakeWeb({"https://www.mgmtco.test/robots.txt": "User-agent: *\nDisallow: /private\n",
                   "https://www.mgmtco.test/communities": PAGE})
    out = disc.run_queue(db, web, budget=5, now=MON)
    emails = {c.email_norm: c for c in db.query(hm.HoaContact)}
    assert set(emails) == {"jsmith@mgmtco.test", "casey.brown@gmail.com", "vendors@mgmtco.test"}
    assert out["skipped"]["routing_only_inbox"] >= 2 and out["skipped"]["no_professional_role_or_vendor_channel"] == 1
    js = emails["jsmith@mgmtco.test"]
    link = db.query(hm.HoaContactLink).filter_by(contact_id=js.id).one()
    assert db.get(hm.HoaAssociation, link.association_id).legal_name == "Cedar Bluff Estates HOA"
    ev = db.query(hm.HoaDiscoveryEvidence).filter_by(contact_id=js.id).one()
    assert ev.source_url == "https://www.mgmtco.test/communities" and ev.adapter == "mgmt_company_site"
    # Mailbox not validated by an approved method yet = held (MX is not validation).
    assert js.eligibility == "held" and "mailbox_not_validated" in json.loads(js.eligibility_reasons_json)
    gm = emails["casey.brown@gmail.com"]
    assert gm.mailbox_validation == "personal" and "personal_mailbox_needs_review" in json.loads(gm.eligibility_reasons_json)
    # Cached: a second run reads nothing new.
    disc.enqueue(db, s.id)
    n = len(web.calls)
    disc.run_queue(db, web, budget=5, now=MON + timedelta(minutes=1))
    assert len(web.calls) == n


def test_robots_disallow_and_unknown_robots_hold_the_job(db):
    s = _source(db)
    disc.enqueue(db, s.id)
    out = disc.run_queue(db, FakeWeb({"https://www.mgmtco.test/robots.txt": "User-agent: *\nDisallow: /\n"}), now=MON)
    j = db.query(hm.HoaDiscoveryJob).one()
    assert out["held"] == 1 and j.hold_reason == "robots_disallow" and db.query(hm.HoaContact).count() == 0


class Boom:
    def fetch(self, url):
        if url.endswith("robots.txt"):
            return 404, ""
        raise TimeoutError("slow")


def test_fetch_errors_back_off_then_fail(db):
    s = _source(db)
    disc.enqueue(db, s.id)
    t0 = MON
    for i in range(3):
        disc.run_queue(db, Boom(), now=t0)
        t0 = t0 + timedelta(hours=9)
    j = db.query(hm.HoaDiscoveryJob).one()
    assert j.status == "failed" and j.attempts == 3


def test_mailbox_validation_states(db):
    c, a = _hoa_with_contact(db, valid=False)
    assert c.eligibility == "held" and "mailbox_not_validated" in json.loads(c.eligibility_reasons_json)
    disc.set_validation(db, c.id, "catch_all", by="alan", source="approved verifier export")
    assert db.get(hm.HoaContact, c.id).eligibility == "held"
    disc.set_validation(db, c.id, "invalid", by="alan", source="approved verifier export")
    assert db.get(hm.HoaContact, c.id).eligibility == "excluded"
    disc.set_validation(db, c.id, "valid", by="alan", source="approved verifier export")
    assert db.get(hm.HoaContact, c.id).eligibility == "eligible"
    with pytest.raises(ValueError):
        disc.set_validation(db, c.id, "valid", by="alan", source="")
    assert disc.validate_pending(db, disc.DisabledValidator())["ran"] is False


def test_pilot_preview_writes_nothing_and_is_honest_about_small_numbers(db):
    c1, a1 = _hoa_with_contact(db)
    rows = _registry(db, [("Second Lake HOA", "Spring")])
    r = rows["Second Lake HOA"]
    imp.import_pilot_seeds(db, [pilot_row(r["record_id"], r["association_group_id"], "Second Lake HOA",
                                          "lee.doe@mgmt-one.test", contact="Lee Doe")], dry_run=False)
    c2 = db.query(hm.HoaContact).filter_by(email_norm="lee.doe@mgmt-one.test").one()
    c2.mailbox_validation = "valid"
    db.commit()
    el.screen_all(db, domain_checker=OK)
    from services import hoa_pipeline as _pl
    db.delete(db.get(_pl.SystemConfig, _pl.PILOT_MIN_KEY))      # back to the real default minimum (10)
    db.commit()
    before = (db.query(hm.HoaBatch).count(), db.query(hm.HoaAuditLog).count())
    p = ho.pilot_preview(db)
    assert (db.query(hm.HoaBatch).count(), db.query(hm.HoaAuditLog).count()) == before
    # Same company: only one of the two managers (one conversation per company).
    assert p["would_pick"] == 1 and p["enough_for_pilot"] is False and "Fewer than 10" in p["note"]
    assert p["skipped"].get("same company already picked (one conversation per company)") == 1


def test_coverage_counts_are_separate(db):
    _hoa_with_contact(db, valid=False)
    cov = disc.coverage(db)
    assert cov["grouped_associations"] == 1 and cov["distinct_professional_contacts"] == 1
    assert cov["mailbox_validated"] == 0 and cov["eligible"] == 0 and cov["provider_acceptance"] == "not verified"
    assert cov["live_fetch_enabled"] is False


# ── Admin API ────────────────────────────────────────────────────────────

VA = {"sub": "va_tester", "name": "VA", "role": "va", "perms": ["hoa_commercial"]}
ADMIN = {"sub": "alanbonner", "name": "Alan", "role": "admin"}


@pytest.fixture
def api(db, monkeypatch):
    import api.hoa as api_hoa
    import api.permissions as perms

    def fake(key):
        def check(user):
            if user.get("role") == "admin" or key in (user.get("perms") or []):
                return user
            from fastapi import HTTPException
            raise HTTPException(403, "no")
        return check
    monkeypatch.setattr(perms, "require_perm", fake)
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    return {"c": TestClient(app), "who": who}


def test_admin_only_phase2_routes_and_no_secrets(api, monkeypatch, db):
    c, who = api["c"], api["who"]
    monkeypatch.setenv("HOA_SMTP_PASSWORD", "super-secret-value")
    for path in ("/api/hoa/clients/review", "/api/hoa/readiness", "/api/hoa/pilot-preview"):
        assert c.get(path).status_code == 403
    assert c.post("/api/hoa/discovery/run").status_code == 403
    assert c.get("/api/hoa/coverage").status_code == 200
    who["u"] = ADMIN
    r = c.get("/api/hoa/readiness")
    assert r.status_code == 200 and "super-secret-value" not in r.text and r.json()["ready"] is False
    assert c.put("/api/hoa/readiness/webhook_signed_test_passed", json={"confirmation": "yes", "note": "x"}).status_code == 400
    ok = c.put("/api/hoa/readiness/webhook_signed_test_passed",
               json={"confirmation": "I tested webhook_signed_test_passed", "note": "signed test event verified"})
    assert ok.status_code == 200 and ok.json()["items"]["webhook_signed_test_passed"]
    assert c.post("/api/hoa/discovery/run").status_code == 409          # live fetching off
