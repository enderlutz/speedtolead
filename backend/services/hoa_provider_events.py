"""Authenticated provider events for HOA sends (Phase 2B, 2026-12-21).

Candidate schema (Bulko docs read 2026-12-21; confirm against the live
account before use): headers Bulko-Event, Bulko-Event-Id,
Bulko-Signature "t=<unix>,v1=<hex>" = HMAC-SHA256(secret, t + "." + raw body);
body {id, type, created_at, data:{email, source, message_id, smtp_code,
enhanced_code, response, bounce_type, suppressed}}; types delivered | bounced
(bounce_type hard|soft|block|expired) | complained | unsubscribed; 2xx within
10 s; retries; duplicates possible.

Order of work: verify the signature on the RAW body (constant-time), reject
a stale/future timestamp, only then parse; dedupe on the event id; map the
message id to our saved event (MIME Message-ID or provider id); apply.
Out-of-order: a later "delivered" never undoes a bounce; duplicates are
no-ops. Nothing here touches residential webhooks.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone

from hoa_models import HoaContact, HoaOutreachEvent, HoaProviderEvent
from services.hoa_eligibility import audit, now_iso

TOLERANCE_SECONDS = 300


class BadSignature(Exception):
    pass


def verify_signature(raw: bytes, header: str, secret: str, *, now: float | None = None,
                     tolerance: int = TOLERANCE_SECONDS) -> int:
    """Returns the signed timestamp or raises BadSignature."""
    if not secret or not header:
        raise BadSignature("missing")
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit() or not v1:
        raise BadSignature("malformed")
    now = time.time() if now is None else now
    if abs(now - int(t)) > tolerance:
        raise BadSignature("timestamp outside the replay window")
    expected = hmac.new(secret.encode(), t.encode() + b"." + raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, v1.strip().lower()):
        raise BadSignature("mismatch")
    return int(t)


def sign(raw: bytes, secret: str, t: int) -> str:
    """Tests and the owner's webhook test only."""
    return f"t={t},v1=" + hmac.new(secret.encode(), str(t).encode() + b"." + raw, hashlib.sha256).hexdigest()


def _find_event(db, message_id: str) -> HoaOutreachEvent | None:
    if not message_id:
        return None
    mid = message_id.strip()
    bare = mid.strip("<>")
    return (db.query(HoaOutreachEvent).filter(HoaOutreachEvent.mime_message_id.in_((mid, f"<{bare}>", bare))).first()
            or db.query(HoaOutreachEvent).filter(HoaOutreachEvent.provider_message_id == bare).first())


def handle(db, raw: bytes, headers: dict, secret: str, *, provider: str = "bulko", now: float | None = None) -> dict:
    """Verify, dedupe, apply. Raises BadSignature before parsing anything."""
    from services import hoa_outreach as ho
    lower = {k.lower(): v for k, v in headers.items()}
    verify_signature(raw, lower.get("bulko-signature", ""), secret, now=now)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"result": "unparseable"}
    eid = str(body.get("id") or lower.get("bulko-event-id") or "")
    if not eid:
        return {"result": "no event id"}
    if db.get(HoaProviderEvent, eid) is not None:
        return {"result": "duplicate"}
    data = body.get("data") or {}
    kind = str(body.get("type") or lower.get("bulko-event") or "")
    sub = str(data.get("bounce_type") or "")
    ev = _find_event(db, str(data.get("message_id") or ""))
    row = HoaProviderEvent(id=eid, provider=provider, kind=kind, detail_kind=sub, message_id=str(data.get("message_id") or "")[:200],
                           outreach_event_id=ev.id if ev else "", occurred_at=str(body.get("created_at") or ""),
                           received_at=now_iso())
    db.add(row)
    if ev is None:
        # Unknown message: kept for review, no action on anyone.
        row.result = "unmatched"
        audit(db, "provider", "provider_event_unmatched", eid, kind=kind)
        db.commit()
        return {"result": "unmatched"}
    c = db.get(HoaContact, ev.contact_id)
    email = c.email if c else str(data.get("email") or "")
    at = datetime.now(timezone.utc)
    if kind == "delivered":
        if not (ev.delivery_status or "").startswith("bounced"):
            ev.delivery_status, ev.updated_at = "delivered", now_iso()
            if ev.status == "uncertain":
                ev.status, ev.send_outcome, ev.reconciled_at = "sent", "accepted", now_iso()
            row.result = "applied"
        else:
            row.result = "ignored_older"
        db.commit()
    elif kind == "bounced":
        hard = sub == "hard"
        ev.delivery_status = "bounced_hard" if hard else "bounced_soft"
        if ev.status == "uncertain":
            ev.status, ev.send_outcome, ev.reconciled_at = "sent", "accepted", now_iso()
        row.result = "applied"
        db.commit()
        ho.record_inbound(db, email, "bounce_hard" if hard else "bounce_soft",
                          provider_message_id=ev.provider_message_id or ev.mime_message_id,
                          detail=f"provider bounce ({sub or 'unknown'})", at=at, by="provider")
    elif kind == "complained":
        row.result = "applied"
        db.commit()
        ho.record_inbound(db, email, "complaint", provider_message_id=ev.provider_message_id or ev.mime_message_id,
                          detail="provider complaint", at=at, by="provider")
    elif kind == "unsubscribed":
        from services.hoa_unsubscribe import opt_out
        row.result = "applied"
        db.commit()
        opt_out(db, contact=c, email=email, via=f"provider:{provider}")
    else:
        row.result = "ignored_unknown_type"
        db.commit()
    return {"result": row.result, "kind": kind}


def reconcile_suppressions(db, provider_emails: list[str], *, by: str = "system") -> dict:
    """Pull the provider's suppression list into ours (never the other way
    without approval). Uncertain provider state = caller holds sending."""
    from hoa_models import HoaSuppression
    added = 0
    local = {s.email_norm for s in db.query(HoaSuppression)}
    for e in {x.strip().lower() for x in provider_emails if x and "@" in x}:
        if e not in local:
            db.add(HoaSuppression(email_norm=e, reason="provider_suppressed", source="provider_sync", created_at=now_iso()))
            c = db.query(HoaContact).filter(HoaContact.email_norm == e).first()
            if c is not None:
                c.suppressed, c.suppressed_reason, c.send_approved = 1, "provider_suppressed", 0
            added += 1
    only_local = len(local - {x.strip().lower() for x in provider_emails})
    audit(db, by, "suppression_sync", "", added=added, only_local=only_local)
    db.commit()
    return {"added_from_provider": added, "only_in_local": only_local}
