"""Mistyped customer emails (Alan 2026-12-15): obvious slips are fixed on the
way in, real or doubtful addresses are never touched, and a bad one never
stops a payment."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import stripe  # noqa: E402

from api import stripe_pay  # noqa: E402
from api.leads import ContactUpdate, update_contact  # noqa: E402
from database import AutomationLog, Lead  # noqa: E402
from services.email_fix import clean_email, valid_email  # noqa: E402
from tests.test_stripe_pay import STAFF, _lead, _session, _settings  # noqa: E402


@pytest.mark.parametrize("typed,right", [
    ("ana@gmailcom", "ana@gmail.com"), ("ana@gmial.com", "ana@gmail.com"), ("ana@gmsil.com", "ana@gmail.com"),
    ("ana@gmail.con", "ana@gmail.com"), ("ana@gmail.comm", "ana@gmail.com"), ("ana@gmail.co", "ana@gmail.com"),
    ("ana@gmail", "ana@gmail"), ("ana@gmail,com", "ana@gmail.com"), ("ana@gmail..com", "ana@gmail.com"),
    ("ana@@gmail.com", "ana@gmail.com"), ("anagmail.com", "ana@gmail.com"), ("ana @ gmail.com", "ana@gmail.com"),
    ("Ana@Yahoo.Con", "Ana@yahoo.com"), ("ana@yahoocom", "ana@yahoo.com"), ("ana@comsast.net", "ana@comcast.net"),
    ("ana@sbcglobal.netl", "ana@sbcglobal.net"), ("ana@outlook.con", "ana@outlook.com"), ("ana.@gmail.com", "ana@gmail.com"),
    (" ana@gmail.com. ", "ana@gmail.com"), ("mailto:ana@gmail.com", "ana@gmail.com"), ("ana@gmialcom", "ana@gmail.com"),
    ("ana@smithfence.con", "ana@smithfence.com"),
])
def test_obvious_slips_are_fixed(typed, right):
    assert clean_email(typed) == right


@pytest.mark.parametrize("real", [
    "Her@Example.com", "ana@ymail.com", "ana@mail.com", "ana@me.com", "ana@yahoo.co.uk", "ana@yahoo.fr", "ana@hotmail.es",
    "ana@live.it", "ana@proton.me", "ana@ca.rr.com", "ana@alumni.usc.edu", "ana@pmghouston.co", "ana@preventiva.com.mx",
    "ana@storm6.tech", "ana.b+fence@gmail.com", "o'neil@att.net", "ana@t-mobile.com", "ana@hmail.com",
    "ana2gmail.com", "ana@x.com, bob@y.com", "ana@x.com bob@y.com", "none", "n/a", "ana smith@gmail.com", "",
])
def test_real_or_doubtful_ones_are_left_alone(real):
    assert clean_email(real) == real


def test_valid_email():
    assert valid_email("ana@gmail.com") and valid_email("ana@yahoo.co.uk")
    for bad in ("ana@gmailcom", "ana", "", None, "a b@gmail.com", "ana@x.com, bob@y.com", "ana@.com", "ana..b@gmail.com"):
        assert not valid_email(bad)


def test_every_saved_lead_is_fixed_and_empty_stays_empty(db):
    lead = _lead(db)
    lead.contact_email = "ana@gmailcom"
    assert lead.contact_email == "ana@gmail.com"
    lead.contact_email = None
    assert lead.contact_email is None
    assert Lead(id="x", contact_email="ana@gmial.com").contact_email == "ana@gmail.com"


def test_typing_it_on_the_lead_page(db):
    lead = _lead(db)
    out = update_contact(lead.id, ContactUpdate(contact_email="ana@gmailcom"), user=STAFF)
    assert out["contact_email"] == "ana@gmail.com" and out["email_ok"] is True
    db.expire_all()
    assert db.query(AutomationLog).filter_by(lead_id=lead.id, event_type="email_typo_fixed").count() == 1
    out = update_contact(lead.id, ContactUpdate(contact_email="ana at work"), user=STAFF)
    assert out["contact_email"] == "ana at work" and out["email_ok"] is False


def _bad_on_file(db, lead, value):
    """An address saved before the fixer existed."""
    db.query(Lead).filter(Lead.id == lead.id).update({"contact_email": value})
    db.commit()


def _checkout(monkeypatch, refuse=""):
    calls = []

    def create(**p):
        calls.append(p)
        if refuse and p.get("customer_email") == refuse:
            raise stripe.InvalidRequestError(f"Invalid email address: {refuse}", "customer_email")
        return _session(id="cs_1", client_secret="sec_1")
    monkeypatch.setattr(stripe_pay, "_deposit_config", lambda s: "")
    monkeypatch.setattr(stripe_pay, "_ensure_domain", lambda s: None)
    monkeypatch.setattr(stripe_pay, "_stripe", lambda: SimpleNamespace(
        checkout=SimpleNamespace(Session=SimpleNamespace(create=create))))
    return calls


@pytest.mark.parametrize("on_file,sent,ask", [
    ("ana@gmailcom", "ana@gmail.com", False), ("ana at work", None, True), ("", None, True), ("ana@gmail.com", "ana@gmail.com", False),
])
def test_a_bad_email_never_stops_the_deposit(db, monkeypatch, on_file, sent, ask):
    _settings(monkeypatch)
    lead = _lead(db)
    token = stripe_pay.create_pay_link(lead.id, stripe_pay.CreateLinkBody(kind="deposit", tier="custom", job_total=1750), user=STAFF)["token"]
    _bad_on_file(db, lead, on_file)
    calls = _checkout(monkeypatch)
    out = stripe_pay.start_session(token, stripe_pay.SessionBody(elements=True))
    assert out["client_secret"] == "sec_1" and out.get("need_email", False) is ask
    assert calls[-1].get("customer_email") == sent
    assert stripe_pay.pay_info(token)["has_email"] is (not ask)


def test_stripe_refusing_the_email_goes_on_without_it(db, monkeypatch):
    _settings(monkeypatch)
    lead = _lead(db)
    token = stripe_pay.create_pay_link(lead.id, stripe_pay.CreateLinkBody(kind="deposit", tier="custom", job_total=1750), user=STAFF)["token"]
    calls = _checkout(monkeypatch, refuse="t@example.com")
    out = stripe_pay.start_session(token, stripe_pay.SessionBody(elements=True))
    assert out["client_secret"] == "sec_1" and out["need_email"] is True
    assert len(calls) == 2 and "customer_email" not in calls[1]


def test_the_email_typed_on_the_pay_page_replaces_a_bad_one(db, monkeypatch):
    _settings(monkeypatch)
    lead = _lead(db)
    token = stripe_pay.create_pay_link(lead.id, stripe_pay.CreateLinkBody(kind="deposit", tier="custom", job_total=1750), user=STAFF)["token"]
    _bad_on_file(db, lead, "ana at work")
    stripe_pay.pay_tapped(token, stripe_pay.TappedBody(email="ana@yahoo.com"), request=None)
    db.expire_all()
    assert db.query(Lead).filter(Lead.id == lead.id).first().contact_email == "ana@yahoo.com"
