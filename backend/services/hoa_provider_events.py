"""Authenticated provider events for HOA sends (Phase 2B, 2026-12-21).

Schema (Bulko KB + openapi.yaml, re-read 2026-12-22): headers Bulko-Event, Bulko-Event-Id,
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


def _keys(secret: str) -> list[bytes]:
    """Bulko shows the secret as "whsec_..." but its sample code signs with
    the string as given; which one is the HMAC key isn't documented. Both
    are the same secret, so we accept either, and the owner's signed test
    event records which one matched."""
    keys = [secret.encode()]
    if secret.startswith("whsec_") and len(secret) > 6:
        keys.append(secret[6:].encode())
    return keys


def verify_signature(raw: bytes, header: str, secret: str, *, now: float | None = None,
                     tolerance: int = TOLERANCE_SECONDS) -> int:
    """Returns the signed timestamp or raises BadSignature."""
    if not secret or not header:
        raise BadSignature("missing")
    parts = dict(p.strip().split("=", 1) for p in header.split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not t.isdigit() or not v1:
        raise BadSignature("malformed")
    now = time.time() if now is None else now
    if abs(now - int(t)) > tolerance:
        raise BadSignature("timestamp outside the replay window")
    ok = False
    for k in _keys(secret):            # constant-time per key; no early exit on the first
        expected = hmac.new(k, t.encode() + b"." + raw, hashlib.sha256).hexdigest()
        ok = hmac.compare_digest(expected, v1.strip().lower()) or ok
    if not ok:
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


SUPPRESSING = ("bounced_hard", "complained", "unsubscribed")
KNOWN = ("delivered", "bounced", "complained", "unsubscribed", "replied", "resubscribed")


def handle(db, raw: bytes, headers: dict, secret: str, *, provider: str = "bulko", now: float | None = None) -> dict:
    """Webhook entry: verify the raw body BEFORE parsing, then apply."""
    lower = {k.lower(): v for k, v in headers.items()}
    verify_signature(raw, lower.get("bulko-signature", ""), secret, now=now)
    try:
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"result": "unparseable"}
    eid = str(body.get("id") or lower.get("bulko-event-id") or "")
    if not eid:
        return {"result": "no event id"}
    return apply_event(db, event_id=eid, kind=str(body.get("type") or lower.get("bulko-event") or ""),
                       data=body.get("data") or {}, created_at=str(body.get("created_at") or ""),
                       provider=provider, via="webhook")


def apply_event(db, *, event_id: str, kind: str, data: dict, created_at: str = "", provider: str = "bulko",
                via: str = "webhook") -> dict:
    """Shared by the signed webhook and the event-log backfill. Dedupe twice:
    on the event id (Bulko retries), and on (message, outcome) so the same
    bounce seen by both paths is counted once."""
    from services import hoa_outreach as ho
    if db.get(HoaProviderEvent, event_id) is not None:
        return {"result": "duplicate"}
    sub = str(data.get("bounce_type") or "")
    mid = str(data.get("message_id") or "")[:200]
    ev = _find_event(db, mid)
    outcome = f"bounced_{'hard' if sub == 'hard' else 'soft'}" if kind == "bounced" else kind
    row = HoaProviderEvent(id=event_id, provider=provider, kind=kind, detail_kind=sub, message_id=mid,
                           outreach_event_id=ev.id if ev else "", occurred_at=created_at, received_at=now_iso())
    db.add(row)
    same = None
    if mid and kind in KNOWN:
        same = (db.query(HoaProviderEvent)
                .filter(HoaProviderEvent.message_id.in_(_forms(mid)), HoaProviderEvent.kind == kind,
                        HoaProviderEvent.detail_kind == sub, HoaProviderEvent.result == "applied",
                        HoaProviderEvent.id != event_id).first())
    if same is not None:
        row.result = "duplicate_same_message"
        db.commit()
        return {"result": row.result, "kind": kind}
    c = db.get(HoaContact, ev.contact_id) if ev else None
    email = (c.email if c else "") or str(data.get("email") or "")
    if c is None and outcome in SUPPRESSING and email:
        # No matching send (e.g. Bulko's own unsubscribe page): the address
        # still gets suppressed if it is an HOA contact. Safer, never looser.
        c = db.query(HoaContact).filter(HoaContact.email_norm == email.strip().lower()).first()
    if ev is None and c is None:
        row.result = "unmatched" if str(data.get("source") or "smtp") != "campaign" else "not_ours"
        audit(db, "provider", "provider_event_unmatched", event_id, kind=kind)
        db.commit()
        return {"result": row.result}
    at = datetime.now(timezone.utc)
    ref = (ev.provider_message_id or ev.mime_message_id) if ev else ""
    if kind == "delivered":
        if ev is not None and not (ev.delivery_status or "").startswith("bounced"):
            ev.delivery_status, ev.updated_at = "delivered", now_iso()
            if ev.status == "uncertain":
                ev.status, ev.send_outcome, ev.reconciled_at = "sent", "accepted", now_iso()
            row.result = "applied"
        else:
            row.result = "ignored_older"
        db.commit()
    elif kind == "bounced":
        hard = sub == "hard"
        if ev is not None:
            ev.delivery_status = "bounced_hard" if hard else "bounced_soft"
            if ev.status == "uncertain":
                ev.status, ev.send_outcome, ev.reconciled_at = "sent", "accepted", now_iso()
        row.result = "applied"
        db.commit()
        ho.record_inbound(db, email, "bounce_hard" if hard else "bounce_soft", provider_message_id=ref,
                          detail=f"provider bounce ({sub or 'unknown'}) via {via}", at=at, by="provider")
    elif kind == "complained":
        row.result = "applied"
        db.commit()
        ho.record_inbound(db, email, "complaint", provider_message_id=ref, detail=f"provider complaint via {via}",
                          at=at, by="provider")
    elif kind == "unsubscribed":
        from services.hoa_unsubscribe import opt_out
        row.result = "applied"
        db.commit()
        opt_out(db, contact=c, email=email, via=f"provider:{provider}")
    elif kind == "replied":
        # Only Bulko's campaign "hosted replies" make this; we don't use it,
        # but if one comes, it stops the sequence like any reply.
        row.result = "applied"
        db.commit()
        ho.record_inbound(db, email, "reply", provider_message_id=ref, detail="provider reported a reply", at=at,
                          by="provider")
    elif kind == "resubscribed":
        # Never re-enables anyone here: an HOA opt-out stays until a person
        # reviews it in writing.
        row.result = "logged_not_applied"
        audit(db, "provider", "provider_resubscribed_ignored", event_id)
        db.commit()
    else:
        row.result = "ignored_unknown_type"
        db.commit()
    return {"result": row.result, "kind": kind}


def _forms(mid: str) -> tuple[str, ...]:
    bare = mid.strip().strip("<>")
    return (mid, f"<{bare}>", bare)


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
