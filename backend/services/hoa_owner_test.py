"""Owner test sends (Phase 4, 2026-12-22): one real campaign email to an
address Alan owns, so the controlled launch tests (SMTP login + delivery,
DKIM over List-Unsubscribe, Reply-To, direct replies, signed webhooks, bounce
suppression, unsubscribe, duplicate prevention) can run with the campaign,
the sender switch and the worker all still OFF.

Locks, all required:
  * the address is listed in HOA_TEST_RECIPIENTS (a server setting Alan types
    in Railway; nothing in the app or the API can add to it);
  * a real, configured relay (HOA_TRANSPORT=smtp_relay + the SMTP settings),
    the sender's details (name, From, Reply-To, postal address, phone,
    website) complete and the unsubscribe link configured. The launch
    checklist and the "confirmed by" sign-offs are NOT required here: some
    of them can only be proven by this test (see owner_transport());
  * never on a holiday (hoa_outreach.holidays: Christmas Eve, Christmas,
    New Year's Day and the other federal holidays);
  * the address is not suppressed (so the unsubscribe test proves itself);
  * the same address + campaign + step only once per Houston day, and at
    most TEST_DAILY_MAX owner tests per day in total;
  * an admin types the confirmation (api/hoa.py).

The test address gets its own HOA contact marked excluded (source_type
"owner_test"), so it can never join a batch or a campaign, while provider
events, replies and the unsubscribe link still match it like a real send.
Never retried: an unclear result is held "uncertain" like any other send.
"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from hoa_models import HoaAssociation, HoaContact, HoaOutreachEvent
from services import hoa_outreach as ho
from services.hoa_eligibility import audit
from services.hoa_transport import ACCEPTED, DEFERRED, REJECTED, UNCERTAIN, SendResult, TransportError

ENV = "HOA_TEST_RECIPIENTS"
SOURCE = "owner_test"
VERSION_PREFIX = "owner-test/"
TEST_DAILY_MAX = 5
TEST_COMMUNITY = "Test Oaks Community (owner test)"


class OwnerTestRefused(ValueError):
    pass


def recipients() -> set[str]:
    return {a.strip().lower() for a in (os.environ.get(ENV) or "").split(",") if "@" in a}


# Owner-test readiness is kept apart from launch readiness (Alan, 2026-12-23).
# The test needs a configured relay and the sender's own details. It never
# needs the launch checks or "confirmed by" sign-offs that only this test can
# prove. Real outreach is unchanged: it still goes through
# hoa_transport.from_config() and identity_missing(), which need everything.
IDENTITY_REQUIRED = ("from_name", "from_email", "reply_to_email", "valid_company_postal_address",
                     "verified_business_phone", "verified_business_website")
# Sign-offs a person can only give after a controlled test has run:
CONFIRMED_ONLY_BY_A_TEST = ("unsubscribe_endpoint_tested_by", "reply_and_bounce_routing_confirmed_by",
                            "domain_auth_confirmed_by")


def owner_transport():
    """The relay for owner tests: HOA_TRANSPORT=smtp_relay plus every SMTP
    setting, else disabled. The launch checklist is not consulted here."""
    from services.hoa_transport import DisabledTransport, SmtpRelayTransport, env
    if ho._TRANSPORT is not None:          # tests inject a mock sender
        return ho._TRANSPORT
    if env("HOA_TRANSPORT") != "smtp_relay":
        return DisabledTransport()
    t = SmtpRelayTransport.from_env()
    return t if t.configured else DisabledTransport()


def identity_missing(db) -> list[str]:
    ident = ho.identity(db)
    return [k for k in IDENTITY_REQUIRED if not (ident.get(k) or "").strip()]


def _contact(db, email_norm: str) -> HoaContact:
    c = db.query(HoaContact).filter(HoaContact.email_norm == email_norm).first()
    if c is not None:
        if c.source_type != SOURCE:
            raise OwnerTestRefused("that address is a real HOA contact, not an owner test address")
        return c
    now = ho.now_iso()
    c = HoaContact(id=str(uuid.uuid4()), email=email_norm, email_norm=email_norm, name="Owner test",
                   first_name="Test", mailbox_kind="named_person", source_type=SOURCE, syntax_valid=1,
                   eligibility="excluded", eligibility_reasons_json='["owner_test_address"]',
                   hold_reason="owner test address: never in a batch or campaign", suppressed=0,
                   notes="Created by an owner test send.", created_at=now, updated_at=now)
    db.add(c)
    db.flush()
    return c


def _clock() -> datetime:
    """The send time when none is given. Tests replace this to pin a date;
    the holiday and per-day rules are the same either way."""
    return datetime.now(timezone.utc)


def send(db, to: str, *, by: str, campaign_key: str = "A_community_manager", step: int = 1,
         transport=None, now: datetime | None = None) -> dict:
    now = now or _clock()
    email_norm = (to or "").strip().lower()
    if email_norm not in recipients():
        raise OwnerTestRefused(f"not an owner test address: list it in {ENV} on the server first")
    if campaign_key not in ho.CAMPAIGNS or step not in ho.STEP_DAYS:
        raise OwnerTestRefused("unknown campaign or step")
    local_day = now.astimezone(ho.HOUSTON).date()
    if local_day in ho.holidays(local_day.year):
        raise OwnerTestRefused(f"no test emails on {local_day.isoformat()} (holiday)")
    t = transport or owner_transport()
    if not getattr(t, "configured", False):
        raise OwnerTestRefused("no sender configured (HOA_TRANSPORT and the SMTP settings)")
    missing = identity_missing(db)
    if missing:
        raise OwnerTestRefused("sender details incomplete: " + ", ".join(missing))
    if ho.is_suppressed(db, email_norm):
        raise OwnerTestRefused("that address is suppressed (unsubscribed, bounced or complained): nothing is sent")
    day = now.astimezone(ho.HOUSTON).date().isoformat()
    today = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.campaign_version.like(VERSION_PREFIX + "%"),
                                              HoaOutreachEvent.attempted_day == day).count()
    if today >= TEST_DAILY_MAX:
        raise OwnerTestRefused(f"{TEST_DAILY_MAX} owner tests already today")
    key = f"owner-test:{email_norm}:{campaign_key}:{step}:{day}"
    if db.query(HoaOutreachEvent).filter(HoaOutreachEvent.idempotency_key == key).first() is not None:
        raise OwnerTestRefused("this exact test (address, campaign, step) already went today: not sent twice")

    c = _contact(db, email_norm)
    if c.suppressed:
        raise OwnerTestRefused("that address is suppressed: nothing is sent")
    # A made-up community name fills {{hoa_name}}; it is never saved.
    fake = HoaAssociation(display_name=TEST_COMMUNITY)
    msg = ho.compose(db, None, c, fake, None, campaign_key, step, create_link=True)
    if msg["unresolved"]:
        db.rollback()
        raise OwnerTestRefused("unfilled fields: " + ", ".join(msg["unresolved"]))
    ident = ho.identity(db)
    ev = HoaOutreachEvent(id=str(uuid.uuid4()), idempotency_key=key, contact_id=c.id, campaign_key=campaign_key,
                          campaign_version=VERSION_PREFIX + ho.CAMPAIGN_VERSION, step=step, status="sending",
                          subject=msg["subject"], body=msg["body"], attempts=1, attempted_at=now.isoformat(),
                          attempted_day=day, created_at=ho.now_iso(), updated_at=ho.now_iso())
    ev.mime_message_id = ho.make_message_id(ev.id, now, ident.get("from_email", ""))
    db.add(ev)
    audit(db, by, "owner_test_claimed", ev.id, to=email_norm, campaign=campaign_key, step=step)
    db.commit()   # claimed before the provider sees it: a crash can never cause a second send

    headers = {"_from_name": ident["from_name"], "_from_email": ident["from_email"],
               "Reply-To": ident.get("reply_to_email") or ident["from_email"],
               "_unsubscribe_url": msg.get("unsubscribe_url", ""),
               "From": f"{ident['from_name']} <{ident['from_email']}>",
               "List-Unsubscribe": f"<{msg.get('unsubscribe_url', '')}>",
               "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
               "X-Sterling-Campaign": f"hoa-owner-test:{campaign_key}:{ho.CAMPAIGN_VERSION}:{step}"}
    try:
        res = t.send(to=c.email, subject=msg["subject"], body=msg["body"], headers=headers,
                     message_id=ev.mime_message_id)
    except TransportError as exc:
        ev.status, ev.send_outcome, ev.reason, ev.updated_at = "failed", "not_accepted", str(exc)[:300], ho.now_iso()
        audit(db, by, "owner_test_failed", ev.id, error=str(exc)[:300])
        db.commit()
        return _out(ev)
    except Exception as exc:  # noqa: BLE001 - maybe handed over: uncertain, never resent
        ho._hold_uncertain(db, ev, None, f"{type(exc).__name__} during owner test send")
        db.commit()
        return _out(ev)
    if isinstance(res, str):
        res = SendResult(ACCEPTED, provider_message_id=res)
    ev.provider_response = (res.response or "")[:300]
    if res.outcome == UNCERTAIN:
        ho._hold_uncertain(db, ev, None, res.response or "uncertain")
    elif res.outcome in (REJECTED, DEFERRED):
        ev.status, ev.send_outcome, ev.reason = "failed", res.outcome, (res.response or "")[:300]
    else:
        ev.status, ev.send_outcome = "sent", ACCEPTED
        ev.provider = getattr(t, "provider", "") or t.name
        ev.provider_message_id = res.provider_message_id or ""
        ev.sent_at = now.isoformat()
    ev.updated_at = ho.now_iso()
    audit(db, by, "owner_test_" + ev.status, ev.id, outcome=ev.send_outcome)
    db.commit()
    return _out(ev)


def _out(ev: HoaOutreachEvent) -> dict:
    return {"event_id": ev.id, "status": ev.status, "outcome": ev.send_outcome, "message_id": ev.mime_message_id,
            "reason": ev.reason or "", "note": "SMTP accepted is not delivered: watch the webhook for 'delivered'."}
