"""Reply ingestion from the dedicated HOA mailbox (Phase 2B, 2026-12-21).

Provider-neutral: a MailboxSource returns new messages after a cursor. The
only source this build ships is DisabledMailbox; a real one (e.g. read-only
OAuth to an owner-created hoa@ mailbox, or a provider's signed inbound route)
is added only after Alan approves it. The SMTP relay itself is outgoing only.

Matching, in order:
  1. thread: In-Reply-To / References contains a Message-ID we saved;
     sender is that contact (or the same business domain) -> matched;
     sender from another domain -> "ambiguous": still stops that contact's
     sequence (safer) and asks a person.
  2. sender: no thread headers, but the From address is a known contact.
  3. otherwise unmatched: kept as metadata only (no body), no action.
Every matched reply - out-of-office, negative and referral included - stops
all pending steps for that contact before anyone triages it. An opt-out
wording suppresses globally. Nothing re-enrolls anyone.

Freshness: each successful poll stamps `inbound_last_ok`. If polling fails
or falls behind, sending stops (see inbound_fresh()) instead of assuming
there were no replies.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr

from hoa_models import HoaContact, HoaInboundMessage, HoaOutreachEvent, HoaWorkerState
from services.hoa_eligibility import audit, now_iso

FRESH_MINUTES = 30
CURSOR = "inbound_cursor"
LAST_OK = "inbound_last_ok"
_MSGID = re.compile(r"<[^<>\s]+>")
_OPT_OUT = re.compile(r"\b(unsubscribe|remove me|take me off|stop emailing|do not (email|contact)|don'?t (email|contact)|"
                      r"opt[- ]?out|no more emails)\b|^\s*stop\s*$", re.I | re.M)
_OOO_SUBJ = re.compile(r"(out of (the )?office|automatic reply|auto[- ]?reply|autoreply|away from my desk|on vacation)", re.I)


class DisabledMailbox:
    name = "none"
    configured = False

    def fetch(self, cursor: str) -> tuple[list[dict], str]:  # pragma: no cover
        raise RuntimeError("no HOA reply mailbox is configured")


def _state(db, name: str) -> HoaWorkerState:
    row = db.get(HoaWorkerState, name)
    if row is None:
        row = HoaWorkerState(name=name, value="", updated_at=now_iso())
        db.add(row)
        db.flush()
    return row


def mark_fresh(db, at: datetime | None = None) -> None:
    _state(db, LAST_OK).value = (at or datetime.now(timezone.utc)).isoformat()
    db.commit()


def inbound_fresh(db, now: datetime | None = None) -> bool:
    row = db.get(HoaWorkerState, LAST_OK)
    if row is None or not row.value:
        return False
    try:
        last = datetime.fromisoformat(row.value)
    except ValueError:
        return False
    return (now or datetime.now(timezone.utc)) - last <= timedelta(minutes=FRESH_MINUTES)


def classify(msg: dict) -> str:
    h = {k.lower(): str(v) for k, v in (msg.get("headers") or {}).items()}
    auto = h.get("auto-submitted", "").lower()
    if (auto and auto != "no") or "x-autoreply" in h or "x-autorespond" in h or h.get("precedence", "").lower() in ("auto_reply",):
        return "out_of_office"
    if _OOO_SUBJ.search(msg.get("subject") or ""):
        return "out_of_office"
    body = (msg.get("body") or "")[:4000]
    first = "\n".join(ln for ln in body.splitlines() if not ln.startswith(">"))[:1500]
    if _OPT_OUT.search(first) or _OPT_OUT.search(msg.get("subject") or ""):
        return "opt_out"
    return "reply"


def _thread_ids(msg: dict) -> list[str]:
    h = {k.lower(): str(v) for k, v in (msg.get("headers") or {}).items()}
    return _MSGID.findall(h.get("in-reply-to", "") + " " + h.get("references", ""))


def match(db, msg: dict) -> tuple[str, HoaContact | None, HoaOutreachEvent | None]:
    sender = parseaddr(msg.get("from") or "")[1].strip().lower()
    ids = _thread_ids(msg)
    ev = db.query(HoaOutreachEvent).filter(HoaOutreachEvent.mime_message_id.in_(ids)).first() if ids else None
    if ev is not None:
        c = db.get(HoaContact, ev.contact_id)
        if c is not None and c.email_norm and sender:
            if sender == c.email_norm:
                return "thread", c, ev
            if sender.split("@")[-1] == c.email_norm.split("@")[-1]:
                return "thread", c, ev          # a colleague at the same company answering the thread
        return "ambiguous", c, ev
    c = db.query(HoaContact).filter(HoaContact.email_norm == sender).first() if sender else None
    if c is not None:
        return "sender", c, None
    return "unmatched", None, None


def ingest(db, source, *, now: datetime | None = None) -> dict:
    """Read new mail after the saved cursor. Any error = not fresh; the
    cursor only moves after every message in the page was processed."""
    from services import hoa_outreach as ho
    now = now or datetime.now(timezone.utc)
    if not getattr(source, "configured", False):
        return {"ran": False, "why": "no reply mailbox configured"}
    cur = _state(db, CURSOR)
    try:
        msgs, next_cursor = source.fetch(cur.value or "")
    except Exception as e:  # noqa: BLE001 - stale ingestion pauses sending via inbound_fresh()
        audit(db, "system", "inbound_poll_failed", "", error=type(e).__name__)
        db.commit()
        return {"ran": False, "why": f"poll failed: {type(e).__name__}"}
    out = {"ran": True, "new": 0, "duplicate": 0, "matched": 0, "ambiguous": 0, "unmatched": 0}
    for m in msgs:
        mid = str(m.get("id") or (m.get("headers") or {}).get("Message-ID") or "")[:300]
        if not mid:
            continue
        if db.get(HoaInboundMessage, mid) is not None:
            out["duplicate"] += 1
            continue
        how, c, ev = match(db, m)
        kind = classify(m) if c is not None else "unmatched"
        row = HoaInboundMessage(id=mid, source=getattr(source, "name", ""), received_at=str(m.get("date") or now.isoformat()),
                                from_norm=parseaddr(m.get("from") or "")[1].lower()[:254], matched_contact_id=c.id if c else "",
                                matched_event_id=ev.id if ev else "", match=how, classified_as=kind,
                                snippet=((m.get("body") or "")[:500] if c is not None else ""), processed_at=now_iso())
        db.add(row)
        db.commit()
        out["new"] += 1
        if c is None:
            out["unmatched"] += 1
            continue
        out["ambiguous" if how == "ambiguous" else "matched"] += 1
        detail = ("Reply on our thread from a different address: a person checks who it is. " if how == "ambiguous" else "") + \
                 (m.get("subject") or "")[:200]
        ho.record_inbound(db, c.email, kind, detail=detail,
                          provider_message_id=(ev.provider_message_id or "") if ev else "", at=now, by="mailbox")
        if kind == "opt_out":
            from services.hoa_unsubscribe import opt_out
            opt_out(db, contact=c, via="reply")
    cur.value, cur.updated_at = next_cursor or cur.value, now_iso()
    _state(db, LAST_OK).value = now.isoformat()
    db.commit()
    return out
