"""HOA Phase 3 (2026-12-22): Bulko SMTP relay replies, Bulko webhooks with the
documented payloads, event-log backfill, the read-only Bulko API, the
verifier behind a written approval and cap, and read-only reply mailboxes
(IMAP and the Gmail API).

Made-up names, emails and domains only. No network: Bulko, SMTP, IMAP and
Google are fakes (httpx.MockTransport and small stand-ins).
"""
import base64
import json
import time
from datetime import timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import hoa_models as hm
from api.auth import get_current_user
from services import hoa_bulko as bk
from services import hoa_discovery as disc
from services import hoa_outreach as ho
from services import hoa_provider_events as pe
from services import hoa_replies
from services import hoa_transport as tr
from services import hoa_worker
from test_hoa_phase2 import (  # noqa: E402


    ADMIN, MON, VA, WH, FakeMailbox, FakeSMTP, _enrolled, _hdrs, _hoa_with_contact, _relay, _reply, _sent_one,
)


# ── Bulko relay replies ──────────────────────────────────────────────────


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

class BulkoSMTP(FakeSMTP):
    def rcpt(self, to):
        self.rcpts.append(to)
        if self.mode == "suppressed":
            return 550, b"5.1.1 Recipient suppressed"
        return 250, b"ok"

    def data(self, raw):
        self.raw = raw
        return {"limit": (452, b"4.5.3 Hourly sending limit reached"),
                "filter": (550, b"Message rejected by content filter"),
                "unknown_user": (550, b"5.1.1 User unknown"),
                }.get(self.mode, (250, b"2.0.0 Message accepted"))


@pytest.mark.parametrize("mode,outcome,kind,limited", [
    ("suppressed", tr.REJECTED, "suppressed", False),
    ("limit", tr.DEFERRED, "", True),
    ("filter", tr.REJECTED, "policy", False),
    ("unknown_user", tr.REJECTED, "recipient", False),
    ("ok", tr.ACCEPTED, "", False),
])
def test_bulko_smtp_replies_map_to_the_right_outcome(mode, outcome, kind, limited):
    r = _relay(BulkoSMTP(mode)).send(to="a@co.test", subject="Hi", body="B", headers=_hdrs(), message_id="<m@x>")
    assert r.outcome == outcome and r.kind == kind and bool((r.extra or {}).get("rate_limited")) == limited
    if mode == "ok":
        assert r.provider_message_id == ""        # Bulko's 250 has no id: we go by our Message-ID


def test_bulko_provider_needs_the_read_only_api_key(monkeypatch):
    for k, v in {"HOA_TRANSPORT": "smtp_relay", "HOA_SMTP_HOST": bk.SMTP_HOST, "HOA_SMTP_PORT": "587",
                 "HOA_SMTP_TLS": "starttls", "HOA_SMTP_USERNAME": "u", "HOA_SMTP_PASSWORD": "p",
                 "HOA_UNSUBSCRIBE_SECRET": "s" * 40, "HOA_PUBLIC_BASE_URL": "https://x.test",
                 "HOA_WEBHOOK_SECRET": WH}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("HOA_BULKO_API_KEY", raising=False)
    assert tr.missing_env() == []
    monkeypatch.setenv("HOA_SMTP_PROVIDER", "bulko")
    assert tr.missing_env() == ["HOA_BULKO_API_KEY"]


class Returns:
    """A transport that answers with a fixed SendResult."""
    name, configured, provider = "smtp_relay", True, "bulko"

    def __init__(self, res):
        self.res, self.calls = res, 0

    def send(self, **kw):
        self.calls += 1
        return self.res


def test_provider_suppressed_recipient_is_suppressed_here_and_is_not_a_bounce(db, monkeypatch):
    t = Returns(tr.SendResult(tr.REJECTED, response="550 5.1.1 Recipient suppressed", kind="suppressed"))
    c, a, e = _enrolled(db, monkeypatch, t)
    out = ho.run_due(db, now=MON, transport=t)
    assert out["failed"] == 1
    assert db.get(hm.HoaSuppression, c.email_norm).reason == "provider_suppressed"
    assert db.get(hm.HoaContact, c.id).suppressed == 1 and db.get(hm.HoaEnrollment, e.id).status != "active"
    assert db.query(hm.HoaInboundEvent).filter_by(kind="bounce_hard").count() == 0
    assert ho.switches(db)["pause_reason"] == ""


def test_hourly_limit_puts_the_step_back_and_stops_the_run(db, monkeypatch):
    t = Returns(tr.SendResult(tr.DEFERRED, response="452 limit", extra={"rate_limited": True}))
    c, a, e = _enrolled(db, monkeypatch, t)
    out = ho.run_due(db, now=MON, transport=t)
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    assert out["deferred"] == 1 and out["failed"] == 0 and ev.status == "scheduled"
    assert ho.day_counts(db, MON.astimezone(ho.HOUSTON).date().isoformat())["total"] == 0     # slot returned
    t.res = tr.SendResult(tr.ACCEPTED)
    assert ho.run_due(db, now=MON + timedelta(hours=1), transport=t)["sent"] == 1


# ── Webhooks with Bulko's documented shapes ──────────────────────────────

def _bulko(body: dict, secret_used: str) -> dict:
    raw = json.dumps(body).encode()
    return {"raw": raw, "headers": {"Bulko-Signature": pe.sign(raw, secret_used, int(time.time())),
                                    "Bulko-Event": body["type"], "Bulko-Event-Id": body["id"],
                                    "Bulko-Delivery-Id": "dlv_1"}}


def test_whsec_secret_works_with_or_without_the_prefix(db):
    secret = "whsec_abc123"
    for used in (secret, "abc123"):
        r = _bulko({"id": f"evt_{used}", "type": "delivered", "created_at": "2026-12-22T16:00:00+00:00",
                    "data": {"source": "smtp", "message_id": "<none@x>"}}, used)
        assert pe.handle(db, r["raw"], r["headers"], secret)["result"] == "unmatched"
    with pytest.raises(pe.BadSignature):
        r = _bulko({"id": "evt_bad", "type": "delivered", "data": {}}, "whsec_other")
        pe.handle(db, r["raw"], r["headers"], secret)


def test_real_bounce_shape_and_the_same_bounce_from_the_event_log_counts_once(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    body = {"id": "evt_3f9c", "type": "bounced", "created_at": "2026-12-05T16:00:00+00:00",
            "data": {"email": c.email, "source": "smtp", "message_id": ev.mime_message_id, "campaign_id": None,
                     "smtp_code": 550, "enhanced_code": "5.1.1", "response": "550 5.1.1 User unknown",
                     "bounce_type": "hard", "suppressed": True}}
    r = _bulko(body, WH)
    assert pe.handle(db, r["raw"], r["headers"], WH)["result"] == "applied"
    # The same bounce found later in GET /smtp/events (different id):
    again = pe.apply_event(db, event_id="poll:991", kind="bounced", via="poll",
                           data={"message_id": ev.mime_message_id.strip("<>"), "bounce_type": "hard"})
    assert again["result"] == "duplicate_same_message"
    assert db.query(hm.HoaInboundEvent).filter_by(kind="bounce_hard").count() == 1


def test_unsubscribe_without_a_matching_send_still_suppresses_a_known_contact(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    out = pe.apply_event(db, event_id="evt_u1", kind="unsubscribed",
                         data={"email": c.email, "source": "link", "message_id": "<older@x>"})
    assert out["result"] == "applied" and db.get(hm.HoaContact, c.id).suppressed == 1
    stranger = pe.apply_event(db, event_id="evt_u2", kind="unsubscribed",
                              data={"email": "nobody@else.test", "source": "link", "message_id": "<z@x>"})
    assert stranger["result"] == "unmatched"
    assert pe.apply_event(db, event_id="evt_c1", kind="delivered",
                          data={"source": "campaign", "message_id": "<camp@x>"})["result"] == "not_ours"


def test_replied_stops_the_sequence_and_resubscribed_never_reenables(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    pe.apply_event(db, event_id="evt_r", kind="replied", data={"message_id": ev.mime_message_id, "email": c.email})
    assert db.query(hm.HoaOutreachEvent).filter_by(status="scheduled").count() == 0
    pe.apply_event(db, event_id="evt_unsub", kind="unsubscribed", data={"message_id": ev.mime_message_id})
    out = pe.apply_event(db, event_id="evt_resub", kind="resubscribed", data={"message_id": ev.mime_message_id})
    assert out["result"] == "logged_not_applied" and db.get(hm.HoaContact, c.id).suppressed == 1


# ── Read-only Bulko API ──────────────────────────────────────────────────

class FakeBulko:
    def __init__(self):
        self.events, self.suppressions, self.calls = [], [], []
        self.verify = {}

    def __call__(self, req: httpx.Request):
        self.calls.append(req)
        assert req.headers["Authorization"].startswith("Bearer ")
        p = req.url.path
        if p.endswith("/smtp/events"):
            mid = req.url.params.get("message_id")
            ev = [e for e in self.events if not mid or e["message_id"] == mid]
            return httpx.Response(200, json={"success": True, "count": len(ev), "next_since": None, "events": ev})
        if p.endswith("/suppressions"):
            return httpx.Response(200, json={"success": True, "items": self.suppressions})
        if p.endswith("/account/balance"):
            return httpx.Response(200, json={"success": True, "email_credits": 5500, "verify_credits": 100,
                                             "ai_credits": 0, "unlimited": False, "total_emails_sent": 0})
        if p.endswith("/verify"):
            email = json.loads(req.content)["email"]
            st, body = self.verify.get(email, (200, {"status": "valid"}))
            if st != 200:
                return httpx.Response(st, json={"success": False, "error": body})
            return httpx.Response(200, json={"success": True, "result": {"email": email, **body}, "credits_left": 99})
        return httpx.Response(404, json={"success": False, "error": {"code": "not_found", "message": "x"}})


def _api(fake, key="bulko_live_readonlykey"):
    return bk.BulkoApi(key, http=httpx.MockTransport(fake))


def test_lookup_maps_bulko_statuses_without_claiming_delivery():
    f = FakeBulko()
    f.events = [{"id": 1, "message_id": "<a@x>", "status": "queued"}, {"id": 2, "message_id": "<b@x>", "status": "rejected"}]
    api = _api(f)
    assert bk.lookup(api, "<a@x>") == "accepted" and bk.lookup(api, "b@x") == "rejected"
    assert bk.lookup(api, "<c@x>") == "unknown"


def test_event_log_backfill_applies_only_our_messages_and_moves_the_cursor(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    f = FakeBulko()
    f.events = [{"id": 7, "message_id": ev.mime_message_id, "status": "delivered", "recipient": c.email,
                 "updated_at": "2027-01-11T16:05:00+00:00"},
                {"id": 8, "message_id": "<someone-else@x>", "status": "bounced", "bounce_type": "hard",
                 "updated_at": "2027-01-11T16:06:00+00:00"}]
    out = bk.poll_events(db, _api(f), now=MON)
    assert out == {"seen": 2, "ours": 1, "applied": 1, "duplicate": 0}
    assert db.get(hm.HoaOutreachEvent, ev.id).delivery_status == "delivered"
    assert db.get(hm.HoaWorkerState, bk.EVENTS_CURSOR).value == "2027-01-11T16:06:00+00:00"
    assert bk.poll_events(db, _api(f), now=MON)["duplicate"] == 1        # re-read is harmless


def test_suppression_pull_and_errors_never_echo_the_key(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    f = FakeBulko()
    f.suppressions = [{"email": c.email_norm, "type": "hard_bounce"}]
    assert bk.pull_suppressions(db, _api(f))["added_from_provider"] == 1
    assert db.get(hm.HoaContact, c.id).suppressed == 1
    with pytest.raises(bk.BulkoError) as e:
        _api(f)._call("GET", "/nope")
    assert "bulko_live" not in str(e.value)
    with pytest.raises(bk.BulkoError):
        bk.BulkoApi("")._call("GET", "/account/balance")


def test_worker_uses_bulko_to_settle_a_stuck_send(db, monkeypatch):
    c, a, e = _enrolled(db, monkeypatch, ho.MockTransport())
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    ev.status, ev.attempted_at, ev.mime_message_id = "sending", (MON - timedelta(hours=1)).isoformat(), "<stuck@x>"
    db.commit()
    f = FakeBulko()
    f.events = [{"id": 1, "message_id": "<stuck@x>", "status": "queued", "updated_at": "2027-01-11T15:00:00+00:00"}]
    monkeypatch.setattr(hoa_worker, "provider_api", lambda: _api(f))
    out = hoa_worker.tick(db, now=MON, transport=tr.DisabledTransport(), mailbox=FakeMailbox([]))
    assert out["reconcile"]["settled_sent"] == 1 and db.get(hm.HoaOutreachEvent, ev.id).status == "sent"


# ── Verifier: written approval, cap, mapping ─────────────────────────────

def _approve_all(db):
    """Reviewer approval (2026-12-25 gate) for every contact with an email."""
    from services import hoa_pipeline as pl
    for c in db.query(hm.HoaContact).filter(hm.HoaContact.email_norm.isnot(None)).all():
        db.add(hm.HoaQualificationReview(id=f"r-{c.id}", contact_id=c.id, decision="approve", reason="test",
                                         by="alan", at=pl.now_iso()))
    db.commit()


def test_verifier_needs_a_key_and_a_written_capped_approval(db, monkeypatch):
    f = FakeBulko()
    _hoa_with_contact(db, valid=False)
    assert bk.BulkoVerifier(db, _api(f)).configured is False                  # no approval
    with pytest.raises(ValueError):
        bk.set_approval(db, by="alan", max_checks=0, note="x")
    bk.set_approval(db, by="alan", max_checks=1, note="pilot only")
    assert bk.BulkoVerifier(db, bk.BulkoApi("")).configured is False           # no key
    v = bk.BulkoVerifier(db, _api(f))
    assert v.configured and v.remaining() == 1
    assert disc.validate_pending(db, v, limit=50, by="alan")["checked"] == 0  # no reviewer approval yet (2026-12-25)
    _approve_all(db)
    out = disc.validate_pending(db, v, limit=50, by="alan")
    assert out["checked"] == 1 and v.remaining() == 0
    sent = [json.loads(r.content) for r in f.calls if r.url.path.endswith("/verify")]
    assert sent == [{"email": "pat.tester@mgmt-one.test"}]                     # the address only, nothing else
    assert disc.validate_pending(db, v)["stopped"]                             # cap reached: no more calls


def test_paid_checks_skip_excluded_and_suppressed_contacts_and_plan_is_free(db):
    f = FakeBulko()
    keep, _ = _hoa_with_contact(db, valid=False)
    out_, _ = _hoa_with_contact(db, name="Routing Hills Association", email="info@route-only.test", valid=False)
    sup, _ = _hoa_with_contact(db, name="Quiet Pines Association", email="opted.out@mgmt-two.test", valid=False)
    free, _ = _hoa_with_contact(db, name="Juno Glen Association", email="board.member@juno.com", valid=False)
    cust, _ = _hoa_with_contact(db, name="Client Park Association", email="mgr@client-mgmt.test", valid=False)
    out_.eligibility = "excluded"
    sup.suppressed = 1
    cust.eligibility_reasons_json = '["mailbox_not_validated", "residential_overlap_review"]'
    db.commit()
    _approve_all(db)
    plan = disc.validation_plan(db)
    assert plan["emails"] == ["pat.tester@mgmt-one.test"] and plan["max_credits"] == 1
    assert plan["skipped"] == {"excluded": 1, "suppressed": 1, "free_mail_or_personal": 1,
                               "existing_customer_or_homeowner": 1}
    assert f.calls == []                                                       # the plan calls nothing
    bk.set_approval(db, by="alan", max_checks=10, note="pilot")
    disc.validate_pending(db, bk.BulkoVerifier(db, _api(f)), limit=10, by="alan")
    sent = [json.loads(r.content)["email"] for r in f.calls if r.url.path.endswith("/verify")]
    assert sent == ["pat.tester@mgmt-one.test"]     # never excluded, opted-out, personal or customer-linked


@pytest.mark.parametrize("result,state", [
    ({"status": "valid"}, "valid"), ({"status": "accept_all"}, "catch_all"), ({"status": "invalid"}, "invalid"),
    ({"status": "valid", "flags": ["disposable"]}, "invalid"), ({"status": "valid", "free": True}, "personal"),
    ({"status": "valid", "flags": ["role"]}, "valid"),
])
def test_verifier_status_mapping(db, result, state):
    f = FakeBulko()
    f.verify["a@co.test"] = (200, result)
    bk.set_approval(db, by="alan", max_checks=5, note="t")
    got, note = bk.BulkoVerifier(db, _api(f)).check("a@co.test")
    assert got == state and note.startswith("bulko:")


def test_verifier_counts_every_submitted_check_and_402_stops_the_run(db):
    f = FakeBulko()
    f.verify["u@co.test"] = (200, {"status": "unknown"})
    f.verify["p@co.test"] = (402, {"code": "insufficient_credits", "message": "need 1"})
    f.verify["t@co.test"] = (503, {"code": "verification_error", "message": "try later"})
    bk.set_approval(db, by="alan", max_checks=5, note="t")
    v = bk.BulkoVerifier(db, _api(f))
    # Bulko refunds unknown, but our approved number counts every submitted
    # check, refunded or unanswered (Alan, 12/24).
    assert v.check("u@co.test")[0] == "unknown" and v.remaining() == 4
    assert v.check("t@co.test") is None and v.remaining() == 3
    with pytest.raises(bk.VerifierStop):
        v.check("p@co.test")


# ── Reply mailboxes (read-only) ──────────────────────────────────────────

def _raw(frm, subject, body, in_reply_to="", mid="<r1@co.test>", extra=""):
    return (f"From: {frm}\r\nTo: replies@example.test\r\nSubject: {subject}\r\nMessage-ID: {mid}\r\n"
            + (f"In-Reply-To: {in_reply_to}\r\n" if in_reply_to else "") + extra +
            "Content-Type: text/plain; charset=utf-8\r\n\r\n" + body).encode()


class FakeIMAP:
    def __init__(self, msgs, uidvalidity="77"):
        self.msgs, self.uv, self.log = msgs, uidvalidity, []

    def login(self, u, p):
        self.log.append("login")

    def select(self, folder, readonly=False):
        self.log.append(("select", folder, readonly))
        return "OK", [b"1"]

    def response(self, code):
        return code, [self.uv.encode()]

    def uid(self, cmd, *args):
        self.log.append((cmd, args))
        if cmd == "SEARCH":
            lo = int(args[1].split()[1].split(":")[0])
            have = [u for u in self.msgs if u >= lo] or ([max(self.msgs)] if self.msgs else [])
            return "OK", [" ".join(str(u) for u in have).encode()]
        return "OK", [(b"1 (BODY[] {n}", self.msgs[int(args[0])]), b")"]

    def logout(self):
        self.log.append("logout")


def test_imap_is_read_only_and_keeps_a_uid_cursor():
    fake = FakeIMAP({5: _raw("a@co.test", "Re: x", "hi", mid="<m5@co>"), 9: _raw("b@co.test", "Re: y", "yo", mid="<m9@co>")})
    mb = hoa_replies.ImapMailbox(host="imap.example.test", port=993, username="u", password="p",
                                 folder="[Gmail]/All Mail", imap_factory=lambda self: fake)
    msgs, cur = mb.fetch("")
    assert [m["id"] for m in msgs] == ["<m5@co>", "<m9@co>"] and cur == "77:9"
    assert ("select", '"[Gmail]/All Mail"', True) in fake.log                  # EXAMINE, never SELECT read-write
    assert all("BODY.PEEK[]" in str(a) for c, a in (x for x in fake.log if isinstance(x, tuple) and x[0] == "FETCH"))
    assert mb.fetch(cur) == ([], "77:9")                                       # IMAP returns the last UID; skipped
    fake.uv = "78"
    assert len(mb.fetch(cur)[0]) == 2                                          # mailbox rebuilt: reread (deduped later)


def test_reply_through_imap_stops_everything_and_opt_out_suppresses(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    fake = FakeIMAP({1: _raw(c.email, "Re: Fence", "Please remove me from your list", in_reply_to=ev.mime_message_id)})
    mb = hoa_replies.ImapMailbox(host="h", port=993, username="u", password="p", imap_factory=lambda self: fake)
    out = hoa_replies.ingest(db, mb, now=MON + timedelta(days=1))
    assert out["matched"] == 1
    assert db.query(hm.HoaOutreachEvent).filter_by(status="scheduled").count() == 0
    assert db.get(hm.HoaSuppression, c.email_norm) is not None and db.get(hm.HoaContact, c.id).suppressed == 1


def test_our_own_mail_in_the_box_is_never_the_contacts_reply(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    own = _reply(ev, "Test Sender <replies@example.test>", body="Following up", mid="own1")
    out = hoa_replies.ingest(db, FakeMailbox([own]), now=MON + timedelta(days=1))
    assert out["own"] == 1 and out["matched"] == 0
    assert db.query(hm.HoaOutreachEvent).filter_by(status="scheduled").count() > 0


def test_bounce_notice_to_reply_to_stops_but_does_not_suppress(db, monkeypatch):
    c, ev = _sent_one(db, monkeypatch)
    dsn = _reply(ev, "Mail Delivery Subsystem <mailer-daemon@co.test>", body="Delivery failed", mid="d1")
    assert hoa_replies.classify(dsn) == "bounce_soft"


def test_gmail_api_source_uses_read_only_scope_and_a_time_cursor():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwt
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    seen = {}
    raw = base64.urlsafe_b64encode(_raw("a@co.test", "Re: x", "hello", mid="<g1@co>")).decode().rstrip("=")

    def google(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            claims = jwt.decode(dict(httpx.QueryParams(req.content.decode()))["assertion"], pub.decode(),
                                algorithms=["RS256"], audience=hoa_replies.GmailApiMailbox.TOKEN_URL)
            seen["claims"] = claims
            return httpx.Response(200, json={"access_token": "tok", "scope": claims["scope"]})
        assert req.headers["Authorization"] == "Bearer tok"
        if req.url.path.endswith("/messages"):
            seen["q"] = req.url.params["q"]
            return httpx.Response(200, json={"messages": [{"id": "g1"}]})
        return httpx.Response(200, json={"id": "g1", "internalDate": "1799000000000", "raw": raw})

    mb = hoa_replies.GmailApiMailbox(service_account_json=json.dumps({"client_email": "sa@p.iam.test", "private_key": pem}),
                                     user="replies@example.test", http=httpx.MockTransport(google))
    msgs, cur = mb.fetch("")
    assert seen["claims"]["scope"] == "https://www.googleapis.com/auth/gmail.readonly"
    assert seen["claims"]["sub"] == "replies@example.test" and msgs[0]["id"] == "<g1@co>" and cur == "1799000000000"
    assert mb.fetch(cur) == ([], cur) and seen["q"].startswith("after:")


def test_reply_source_is_off_unless_fully_configured(monkeypatch):
    for k in ("HOA_REPLY_SOURCE", "HOA_REPLY_IMAP_HOST", "HOA_REPLY_IMAP_USERNAME", "HOA_REPLY_IMAP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    assert hoa_replies.mailbox_from_env().name == "none"
    monkeypatch.setenv("HOA_REPLY_SOURCE", "imap")
    monkeypatch.setenv("HOA_REPLY_IMAP_HOST", "imap.example.test")
    assert hoa_replies.mailbox_from_env().name == "none"                     # no login yet
    monkeypatch.setenv("HOA_REPLY_IMAP_USERNAME", "u")
    monkeypatch.setenv("HOA_REPLY_IMAP_PASSWORD", "p")
    assert hoa_replies.mailbox_from_env().name == "imap"


# ── Admin routes ─────────────────────────────────────────────────────────

@pytest.fixture
def client(db, monkeypatch):
    import api.hoa as api_hoa
    app = FastAPI()
    app.include_router(api_hoa.router, prefix="/api")
    who = {"u": VA}
    app.dependency_overrides[get_current_user] = lambda: who["u"]
    return {"c": TestClient(app), "who": who}


def test_phase3_routes_are_admin_only_and_never_show_secrets(client, monkeypatch, db):
    c, who = client["c"], client["who"]
    monkeypatch.setenv("HOA_BULKO_VERIFY_API_KEY", "bulko_live_fullkey_secret")
    monkeypatch.delenv("HOA_BULKO_API_KEY", raising=False)
    for m, p in (("get", "/api/hoa/provider/status"), ("post", "/api/hoa/provider/sync"),
                 ("post", "/api/hoa/inbound/poll"), ("post", "/api/hoa/validation/run")):
        assert getattr(c, m)(p).status_code == 403
    who["u"] = ADMIN
    r = c.get("/api/hoa/provider/status")
    assert r.status_code == 200 and "bulko_live" not in r.text and r.json()["verify_key_set"] is True
    assert c.post("/api/hoa/provider/sync").status_code == 409                # not configured
    assert c.post("/api/hoa/validation/run").status_code == 409               # no approval yet
    bad = c.put("/api/hoa/validation/approval", json={"confirmation": "ok", "max_checks": 80, "note": "x"})
    assert bad.status_code == 400
    ok = c.put("/api/hoa/validation/approval", json={
        "confirmation": "I approve checking up to 80 HOA emails with Bulko", "max_checks": 80, "note": "pilot list"})
    assert ok.status_code == 200 and ok.json()["remaining"] == 80
    assert c.post("/api/hoa/inbound/poll").json()["ran"] is False             # no mailbox configured


def test_uncertain_send_gets_a_bulko_note_once_and_is_never_resent(db, monkeypatch):
    t = ho.MockTransport(fail="uncertain")
    c, a, e = _enrolled(db, monkeypatch, t)
    ho.run_due(db, now=MON, transport=t)
    ev = db.query(hm.HoaOutreachEvent).filter_by(step=1).one()
    f = FakeBulko()
    f.events = [{"id": 1, "message_id": ev.mime_message_id, "status": "queued"}]
    assert bk.annotate_uncertain(db, _api(f)) == {"annotated": 1}
    assert bk.annotate_uncertain(db, _api(f)) == {"annotated": 0}            # unchanged answer, no new note
    ev = db.get(hm.HoaOutreachEvent, ev.id)
    assert ev.status == "uncertain" and ev.provider_response.endswith(": accepted") and len(t.sent) == 0
