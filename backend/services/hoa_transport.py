"""HOA sender transports (Phase 2B, 2026-12-21). Provider-neutral.

DisabledTransport is the default and the only one used unless EVERY
readiness item holds (see readiness()). A configured SMTP relay:

  * one recipient per message, TLS verified (STARTTLS on 587/2525 or
    implicit TLS on 465), explicit timeouts;
  * truthful From and Reply-To from the confirmed sender identity;
  * the RFC Message-ID is made and SAVED by the caller before this runs;
  * a 250 after DATA = "accepted" (NOT delivered); the provider's queue id
    from that reply is kept apart from the Message-ID;
  * a definite 4xx = "deferred" (not accepted), a definite 5xx = "rejected";
  * anything that breaks after the message body went out (timeout, dropped
    connection, odd reply) = "uncertain": never retried automatically.

Secrets come from the server environment only (names below); they are never
logged, returned by an API or written to the database.

Environment (names only):
  HOA_TRANSPORT            "smtp_relay" to use the relay (anything else = disabled)
  HOA_SMTP_PROVIDER        e.g. "bulko" (candidate; account not verified)
  HOA_SMTP_HOST            e.g. smtp.bulko.io (candidate docs)
  HOA_SMTP_PORT            587 | 465 | 2525
  HOA_SMTP_TLS             starttls | ssl
  HOA_SMTP_USERNAME / HOA_SMTP_PASSWORD
  HOA_SMTP_TIMEOUT_SECONDS default 30
  HOA_UNSUBSCRIBE_SECRET   HMAC key for unsubscribe links (32+ chars)
  HOA_PUBLIC_BASE_URL      https base the unsubscribe link lives under
  HOA_WEBHOOK_SECRET       provider webhook signing secret
  HOA_BULKO_API_KEY        Bulko READ-ONLY API key (event log, suppressions,
                           balance); required when HOA_SMTP_PROVIDER=bulko

Bulko relay replies (KB, 2026-12-22): 250 accepted (no provider id: Bulko
reports by OUR Message-ID); 452 hourly limit (not accepted: the step goes
back to scheduled and the run stops); 535 bad login; "550 5.1.1 Recipient
suppressed" at RCPT (Bulko already blocks this address: we suppress it too,
it is not counted as a bounce); other 550 = domain not verified, content
filter or no credits (policy: everything pauses).
"""
from __future__ import annotations

import os
import re
import smtplib
import socket
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formatdate

ACCEPTED, REJECTED, DEFERRED, UNCERTAIN = "accepted", "rejected", "deferred", "uncertain"

# Readiness: each is a separate owner/test confirmation in config
# hoa_provider_readiness (JSON {item: "who · when · note"}). All must be filled.
READINESS_ITEMS = (
    "provider_terms_confirmed",          # provider says in writing this use is allowed
    "sender_domain_verified",            # DKIM/SPF/return-path verified at the provider
    "dkim_covers_list_unsubscribe",      # a received test shows h= includes both List-Unsubscribe headers
    "webhook_signed_test_passed",        # a real signed provider event reached our endpoint and verified
    "reply_mailbox_ingest_tested",       # a test reply was read from the owned mailbox and matched
    "unsubscribe_link_tested",           # GET shows the page, POST suppresses, one-click works
    "provider_daily_limit_known",        # the account's real limit is set in hoa_provider_daily_limit
    "health_check_passed",               # SMTP connect + auth (no message) succeeded from the server
)


class TransportError(Exception):
    """kind: auth | rejected | policy | temporary | uncertain."""
    def __init__(self, msg: str, kind: str = "temporary"):
        super().__init__(msg)
        self.kind = kind


@dataclass
class SendResult:
    outcome: str                      # accepted | rejected | deferred | uncertain
    provider_message_id: str = ""     # the provider's id (queue id), never the MIME Message-ID
    response: str = ""                # short, redacted provider reply
    kind: str = ""                    # for rejected: auth | policy | recipient
    extra: dict = field(default_factory=dict)


def env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def missing_env() -> list[str]:
    need = ["HOA_SMTP_HOST", "HOA_SMTP_PORT", "HOA_SMTP_TLS", "HOA_SMTP_USERNAME", "HOA_SMTP_PASSWORD",
            "HOA_UNSUBSCRIBE_SECRET", "HOA_PUBLIC_BASE_URL", "HOA_WEBHOOK_SECRET"]
    if env("HOA_SMTP_PROVIDER").lower() == "bulko":
        need.append("HOA_BULKO_API_KEY")
    out = [n for n in need if not env(n)]
    if env("HOA_TRANSPORT") != "smtp_relay":
        out.insert(0, "HOA_TRANSPORT")
    return out


class DisabledTransport:
    name = "none"
    configured = False

    def send(self, **_kw) -> SendResult:  # pragma: no cover - never reached
        raise TransportError("No HOA sender is configured", "policy")


_QUEUE_ID = re.compile(r"(?:queued as|id[=: ])\s*([A-Za-z0-9._-]{4,64})", re.I)


def build_message(*, from_name: str, from_email: str, reply_to: str, to: str, subject: str, body: str,
                  message_id: str, list_unsubscribe: str, extra_headers: dict | None = None) -> EmailMessage:
    """Plain text, one recipient. No tracking pixel, no HTML."""
    if "\n" in subject or "\r" in subject or "," in to or ";" in to:
        raise TransportError("refusing a header injection or more than one recipient", "policy")
    m = EmailMessage()
    m["From"] = f"{from_name} <{from_email}>"
    m["To"] = to
    if reply_to:
        m["Reply-To"] = reply_to
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=False, usegmt=True)
    m["Message-ID"] = message_id
    if list_unsubscribe:
        m["List-Unsubscribe"] = f"<{list_unsubscribe}>"
        m["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    for k, v in (extra_headers or {}).items():
        m[k] = v
    m.set_content(body, charset="utf-8")
    return m


class SmtpRelayTransport:
    """A standards SMTP relay. Usable only when readiness() is complete."""
    name = "smtp_relay"

    def __init__(self, *, host: str, port: int, tls: str, username: str, password: str, timeout: float = 30.0,
                 provider: str = "", smtp_factory=None):
        self.host, self.port, self.tls = host, int(port), tls
        self._user, self._pw = username, password
        self.timeout = float(timeout)
        self.provider = provider or "smtp"
        self._factory = smtp_factory        # tests inject a fake server
        self.configured = bool(host and port and tls in ("starttls", "ssl") and username and password)

    @classmethod
    def from_env(cls, smtp_factory=None) -> "SmtpRelayTransport":
        return cls(host=env("HOA_SMTP_HOST"), port=int(env("HOA_SMTP_PORT") or 0), tls=env("HOA_SMTP_TLS"),
                   username=env("HOA_SMTP_USERNAME"), password=env("HOA_SMTP_PASSWORD"),
                   timeout=float(env("HOA_SMTP_TIMEOUT_SECONDS") or 30), provider=env("HOA_SMTP_PROVIDER"),
                   smtp_factory=smtp_factory)

    def _connect(self):
        ctx = ssl.create_default_context()          # verifies the certificate and host name
        if self._factory is not None:
            return self._factory(self)
        if self.tls == "ssl":
            s = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=ctx)
            s.ehlo()
            return s
        s = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
        s.ehlo()
        s.starttls(context=ctx)
        s.ehlo()
        return s

    def health_check(self) -> tuple[bool, str]:
        """Connect + TLS + auth, no message. For the readiness checklist."""
        try:
            s = self._connect()
            s.login(self._user, self._pw)
            s.quit()
            return True, "ok"
        except smtplib.SMTPAuthenticationError:
            return False, "auth failed"
        except Exception as e:  # noqa: BLE001
            return False, type(e).__name__

    def send(self, *, to: str, subject: str, body: str, headers: dict, message_id: str = "") -> SendResult:
        if not message_id:
            raise TransportError("a saved Message-ID is required before sending", "policy")
        msg = build_message(from_name=headers.get("_from_name", ""), from_email=headers.get("_from_email", ""),
                            reply_to=headers.get("Reply-To", ""), to=to, subject=subject, body=body,
                            message_id=message_id, list_unsubscribe=headers.get("_unsubscribe_url", ""),
                            extra_headers={k: v for k, v in headers.items()
                                           if not k.startswith("_") and k not in ("Reply-To", "From", "List-Unsubscribe")})
        stage = "connect"
        s = None
        try:
            s = self._connect()
            stage = "auth"
            s.login(self._user, self._pw)
            stage = "envelope"
            code, resp = s.mail(headers.get("_from_email", ""))
            if code != 250:
                return self._refused(code, resp, "policy")
            code, resp = s.rcpt(to)
            if code not in (250, 251):
                return self._refused(code, resp, "recipient")
            stage = "data"
            # From here the provider may have the message: errors = uncertain.
            code, resp = s.data(msg.as_bytes())
            text = (resp or b"").decode("utf-8", "replace")[:200] if isinstance(resp, bytes) else str(resp)[:200]
            if code == 250:
                m = _QUEUE_ID.search(text)
                return SendResult(ACCEPTED, provider_message_id=m.group(1) if m else "", response=text)
            if 400 <= code < 500:
                return SendResult(DEFERRED, response=text, extra=_limit_flag(code, text))
            if 500 <= code < 600:
                return SendResult(REJECTED, response=text, kind=_data_kind(code, text))
            return SendResult(UNCERTAIN, response=f"unexpected reply {code}")
        except smtplib.SMTPAuthenticationError:
            raise TransportError("SMTP authentication failed", "auth")
        except smtplib.SMTPResponseException as e:
            if stage == "data":
                return SendResult(UNCERTAIN, response=f"{e.smtp_code} during DATA")
            return self._refused(e.smtp_code, e.smtp_error, "policy")
        except (socket.timeout, TimeoutError, smtplib.SMTPServerDisconnected, ConnectionError, OSError) as e:
            if stage == "data":
                return SendResult(UNCERTAIN, response=f"{type(e).__name__} after the message was handed over")
            raise TransportError(f"{type(e).__name__} before the message was handed over", "temporary")
        finally:
            if s is not None:
                try:
                    s.quit()
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _refused(code: int, resp, kind: str) -> SendResult:
        text = (resp or b"").decode("utf-8", "replace")[:200] if isinstance(resp, bytes) else str(resp)[:200]
        if 400 <= int(code) < 500:
            return SendResult(DEFERRED, response=f"{code} {text}", extra=_limit_flag(int(code), text))
        if kind == "recipient" and "suppressed" in text.lower():
            kind = "suppressed"
        return SendResult(REJECTED, response=f"{code} {text}", kind=kind)


def _limit_flag(code: int, text: str) -> dict:
    t = text.lower()
    return {"rate_limited": True} if code == 452 or "limit" in t or "rate" in t else {}


_RECIPIENT_HINTS = ("5.1.1", "5.1.2", "5.1.10", "user unknown", "no such user", "mailbox unavailable", "does not exist")


def _data_kind(code: int, text: str) -> str:
    """A 5xx after DATA from a relay is almost always about us (content
    filter, credits, domain), so it pauses everything; only a clear
    recipient answer is treated as one address."""
    t = text.lower()
    if "suppressed" in t:
        return "suppressed"
    if any(h in t for h in _RECIPIENT_HINTS):
        return "recipient"
    return "policy"


def readiness(db) -> dict:
    """Everything that must be true before a real transport is used."""
    import json

    from database import SystemConfig
    row = db.get(SystemConfig, "hoa_provider_readiness")
    try:
        done = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        done = {}
    items = {k: (done.get(k) or "").strip() for k in READINESS_ITEMS}
    return {"env_missing": missing_env(), "items": items,
            "items_missing": [k for k, v in items.items() if not v],
            "ready": not missing_env() and all(items.values())}


def from_config(db, smtp_factory=None):
    """The transport the worker should use: disabled unless fully ready."""
    if not readiness(db)["ready"]:
        return DisabledTransport()
    t = SmtpRelayTransport.from_env(smtp_factory=smtp_factory)
    return t if t.configured else DisabledTransport()
