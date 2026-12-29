"""Explicit customer communication restrictions (Phase 2B, 2026-12-02;
owner brief v2 §9 and §18.6).

"Don't contact me until Monday" is a send-level restriction: every
automated touch that falls inside it is recorded as blocked and skipped
(services/eligibility.active_restriction + the engine's skip branch). The
campaign anchor and the rest of the 365-day calendar never move, nothing is
sent late in a burst, and when the period ends the agreed human reconnect
is the first touch: automated outreach waits until that task is attempted.

An ordinary promised callback ("call me Thursday") is NOT a restriction and
never comes through here: it is an extra human task alongside the campaign.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

CHANNELS = ("all", "sms", "email", "call")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def record_no_contact_until(db, lead, until_iso: str, *, actor: str, reason: str = "", channels: str = "all",
                            source: str = "", reconnect: bool = True, ambiguous: bool = False,
                            starts_at: str = "", commit: bool = True):
    """Record an explicit no-contact period and (by default) the agreed human
    reconnect task at its end. ambiguous=True holds automated outreach for a
    person to read instead of assuming permission either way."""
    from database import ContactRestriction
    when = datetime.fromisoformat(str(until_iso).replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    until = when.astimezone(timezone.utc).isoformat()
    chans = ",".join(c for c in (x.strip().lower() for x in (channels or "all").split(",")) if c in CHANNELS) or "all"
    row = ContactRestriction(id=str(uuid.uuid4()), lead_id=lead.id, kind="no_contact_until", channels=chans,
                             starts_at=starts_at or _now(), until=until, reason=(reason or "")[:500],
                             source=source or "",
                             status="needs_review" if ambiguous else "active", created_by=actor or "",
                             created_at=_now())
    db.add(row)
    db.flush()
    if reconnect:
        from services import sales_tasks
        task = sales_tasks.create_task(db, lead.id, "agreed_reconnect", assigned_to=actor or "", due_at=until,
                                       note=f"Agreed reconnect after the customer's no-contact period. {reason}".strip(),
                                       created_by=actor or "system")
        row.reconnect_task_id = task.id
    from services.sales_stage import audit
    audit(db, lead.id, actor=actor, event="contact_restriction", to_value=f"{chans} until {until}",
          reason=reason or source)
    if commit:
        db.commit()
    return row


def record_channel_only(db, lead, channels: str, *, actor: str, reason: str = "", commit: bool = True):
    """'Texts only' / 'email only': every other channel is restricted."""
    from database import ContactRestriction
    row = ContactRestriction(id=str(uuid.uuid4()), lead_id=lead.id, kind="channel_only", channels=channels,
                             starts_at=_now(), until="", reason=(reason or "")[:500], source="staff",
                             status="active", created_by=actor or "", created_at=_now())
    db.add(row)
    if commit:
        db.commit()
    return row


# ── Phase 2D (2026-12-02): channel preferences, recorded once ─────────────
#
# One vocabulary for "how may we reach this customer", whatever said it (a
# rep on a call, a STOP reply, a GHL DND switch or tag mirrored locally):
#
#   text_only         only texts            -> channel_only  sms
#   email_only        only email            -> channel_only  email
#   no_calls          never call            -> channel_block call
#   no_texts          never text            -> channel_block sms
#   no_email          never email           -> channel_block email
#   no_contact_until  nothing until a date  -> no_contact_until (+ reconnect task)
#   stop              STOP / opted out      -> lead.do_not_contact + channel_block all
#
# Enforced by services/eligibility (automated sends always; person-sent ones
# when sales_flags channel_prefs_on), the sales action queue (never suggests
# a blocked channel) and the one-automated-touch-a-day cap, which is checked
# after these. Recording from staff screens is behind channel_prefs_on; the
# GHL mapping below reads only the local contacts mirror (no GHL API call).

PREFERENCES = ("text_only", "email_only", "no_calls", "no_texts", "no_email", "no_contact_until", "stop")
_PREF_ROW = {
    "text_only": ("channel_only", "sms"),
    "email_only": ("channel_only", "email"),
    "no_calls": ("channel_block", "call"),
    "no_texts": ("channel_block", "sms"),
    "no_email": ("channel_block", "email"),
    "stop": ("channel_block", "all"),
}
STATUS_CHANNELS = ("sms", "email", "call")
_CHANNEL_WORDS = {"sms": "texts", "email": "email", "call": "calls", "all": "all contact"}


def _active_row(db, lead_id: str, kind: str, channels: str, source: str = ""):
    from database import ContactRestriction
    q = db.query(ContactRestriction).filter(ContactRestriction.lead_id == lead_id,
                                            ContactRestriction.kind == kind,
                                            ContactRestriction.channels == channels,
                                            ContactRestriction.status == "active")
    if source:
        q = q.filter(ContactRestriction.source == source)
    return q.first()


def record_preference(db, lead, preference: str, *, actor: str, reason: str = "", until: str = "",
                      source: str = "staff", commit: bool = True):
    """Record one channel preference (idempotent: the same active preference
    from the same source is returned, never stacked). Returns the row."""
    from database import ContactRestriction
    pref = (preference or "").strip().lower()
    if pref not in PREFERENCES:
        raise ValueError(f"preference must be one of {PREFERENCES}")
    if pref == "no_contact_until":
        if not until:
            raise ValueError("no_contact_until needs a date")
        return record_no_contact_until(db, lead, until, actor=actor, reason=reason, source=source, commit=commit)
    kind, chans = _PREF_ROW[pref]
    row = _active_row(db, lead.id, kind, chans, source)
    if row is None:
        row = ContactRestriction(id=str(uuid.uuid4()), lead_id=lead.id, kind=kind, channels=chans,
                                 starts_at=_now(), until="", reason=(reason or pref)[:500], source=source,
                                 status="active", created_by=actor or "", created_at=_now())
        db.add(row)
        db.flush()
        from services.sales_stage import audit
        audit(db, lead.id, actor=actor, event="contact_preference", to_value=pref, reason=reason or source)
    if pref == "stop" and not lead.do_not_contact:
        lead.do_not_contact = True
        try:
            from services import followup_engine
            followup_engine.stop_runs(db, lead, "opted_out")
        except Exception:  # noqa: BLE001 - the restriction row already blocks every send
            pass
    if commit:
        db.commit()
    return row


def clear_preference(db, restriction_id: str, *, actor: str, commit: bool = True) -> bool:
    """Cancel one restriction (kept for the record). STOP stays: a STOP is
    only lifted by the customer, never by clearing a row here."""
    from database import ContactRestriction
    row = db.query(ContactRestriction).filter(ContactRestriction.id == restriction_id).first()
    if row is None or row.status == "cancelled":
        return False
    row.status = "cancelled"
    from services.sales_stage import audit
    audit(db, row.lead_id, actor=actor, event="contact_preference_cleared", to_value=row.kind,
          reason=row.channels)
    if commit:
        db.commit()
    return True


def load_many(db, leads) -> dict[str, tuple]:
    """{lead id: (GHL contact, open restrictions)} in two queries, for a list:
    pass each as channel_status(preloaded=...)."""
    from collections import defaultdict
    from database import Contact, ContactRestriction
    leads = list(leads)
    people = {c.ghl_contact_id: c for c in db.query(Contact).filter(
        Contact.ghl_contact_id.in_({l.ghl_contact_id for l in leads if l.ghl_contact_id})).all()}
    limits = defaultdict(list)
    for r in db.query(ContactRestriction).filter(ContactRestriction.lead_id.in_({l.id for l in leads}),
                                                 ContactRestriction.status.in_(("active", "needs_review"))).all():
        limits[r.lead_id].append(r)
    return {l.id: (people.get(l.ghl_contact_id or ""), limits[l.id]) for l in leads}


def channel_status(db, lead, now=None, *, preloaded: tuple | None = None) -> dict:
    """Read-only: may a PERSON reach this lead on each channel right now?
    {"sms": {"allowed", "reason", "words"}, "email": ..., "call": ...,
     "no_contact": bool, "summary": plain words}. Reasons: dnc (STOP),
    dnd (GHL do-not-disturb), restricted (a recorded preference or a
    no-contact period), awaiting_reconnect, no_email, no_phone."""
    from services import eligibility
    out: dict = {}
    contact, limits = preloaded if preloaded is not None else (eligibility._contact(db, lead), None)
    phone = (getattr(lead, "contact_phone", "") or "").strip() or (getattr(contact, "phone", "") or "").strip()
    email = (getattr(lead, "contact_email", "") or "").strip() or (getattr(contact, "email", "") or "").strip()
    for ch in STATUS_CHANNELS:
        reason = ""
        if getattr(lead, "do_not_contact", False):
            reason = "dnc"
        elif contact is not None and getattr(contact, "dnd", False):
            reason = "dnd"
        elif ch == "sms" and contact is not None and getattr(contact, "dnd_sms", False):
            reason = "dnd"
        else:
            reason = eligibility.active_restriction(db, lead, ch, now, rows=limits)
        if not reason and ch == "email" and not email:
            reason = "no_email"
        if not reason and ch in ("sms", "call") and not phone:
            reason = "no_phone"
        out[ch] = {"allowed": not reason, "reason": reason, "words": _reason_words(db, lead, ch, reason)}
    blocked = [ch for ch in STATUS_CHANNELS if not out[ch]["allowed"] and out[ch]["reason"] not in ("no_email", "no_phone")]
    out["no_contact"] = all(not out[ch]["allowed"] for ch in STATUS_CHANNELS)
    if getattr(lead, "do_not_contact", False):
        out["summary"] = "Do not contact (STOP)"
    elif not blocked:
        out["summary"] = ""
    elif out["no_contact"]:
        out["summary"] = next((out[ch]["words"] for ch in STATUS_CHANNELS if out[ch]["words"]), "Do not contact")
    else:
        ok = [_CHANNEL_WORDS[ch] for ch in STATUS_CHANNELS if out[ch]["allowed"]]
        out["summary"] = ("Only " + " and ".join(ok)) if ok else "Do not contact"
    return out


def _reason_words(db, lead, ch: str, reason: str) -> str:
    if not reason:
        return ""
    if reason == "dnc":
        return "Customer said STOP"
    if reason == "dnd":
        return "Do-not-disturb in GHL" + (" for texts" if ch == "sms" else "")
    if reason == "no_email":
        return "No email on file"
    if reason == "no_phone":
        return "No phone on file"
    if reason == "awaiting_reconnect":
        return "Waiting for the agreed reconnect call"
    from database import ContactRestriction
    rows = (db.query(ContactRestriction)
            .filter(ContactRestriction.lead_id == lead.id,
                    ContactRestriction.status.in_(("active", "needs_review"))).all())
    for r in rows:
        if r.kind == "no_contact_until" and r.until:
            return f"No contact until {r.until[:10]}"
        if r.kind == "channel_only":
            return f"{_CHANNEL_WORDS.get(r.channels, r.channels).capitalize()} only"
        if r.kind == "channel_block":
            return f"No {_CHANNEL_WORDS.get(r.channels, r.channels)}"
    return "Restricted"


# GHL DND switches and tags (as mirrored in the local contacts table) ->
# preferences. Tags are matched lower-case, spaces/dashes/underscores alike.
GHL_TAG_PREFS = {
    "dnd": "stop", "do not contact": "stop", "opted out": "stop", "stop": "stop", "unsubscribed": "stop",
    "dnd sms": "no_texts", "no texts": "no_texts", "no sms": "no_texts",
    "dnd calls": "no_calls", "dnd call": "no_calls", "no calls": "no_calls", "do not call": "no_calls",
    "dnd email": "no_email", "no email": "no_email",
    "text only": "text_only", "texts only": "text_only", "sms only": "text_only",
    "email only": "email_only",
}


def _norm_tag(t: str) -> str:
    import re
    return re.sub(r"[\s_\-]+", " ", str(t or "").strip().lower())


def ghl_preferences(contact) -> list[tuple[str, str]]:
    """[(preference, why)] the GHL mirror row says. Pure, no DB, no API.
    The GHL all-channel DND maps to 'stop' only as a restriction row here;
    it never flips the lead's own do_not_contact (that stays a STOP reply
    or a person's decision)."""
    out: list[tuple[str, str]] = []
    if contact is None:
        return out
    if getattr(contact, "dnd", False):
        out.append(("all_dnd", "GHL DND (all channels)"))
    if getattr(contact, "dnd_sms", False):
        out.append(("no_texts", "GHL DND for texts" + (f": {contact.dnd_note}" if getattr(contact, "dnd_note", "") else "")))
    import json as _json
    try:
        tags = _json.loads(getattr(contact, "tags_json", "") or "[]") or []
    except ValueError:
        tags = []
    for t in tags:
        pref = GHL_TAG_PREFS.get(_norm_tag(t))
        if pref:
            out.append((pref, f"GHL tag '{t}'"))
    return out


def sync_from_ghl_mirror(db, lead, *, actor: str = "ghl_mirror", commit: bool = True) -> dict:
    """Bring the lead's GHL-sourced restriction rows in line with the local
    contacts mirror: add what GHL now says, cancel GHL-sourced rows GHL no
    longer says. Staff-recorded rows are never touched. No GHL API call."""
    from database import Contact, ContactRestriction
    cid = getattr(lead, "ghl_contact_id", "") or ""
    contact = db.query(Contact).filter(Contact.ghl_contact_id == cid).first() if cid else None
    want: dict[str, tuple[str, str, str]] = {}
    for pref, why in ghl_preferences(contact):
        # A GHL 'stop'-style tag or the all-channel DND blocks every channel
        # as a restriction row; it does not set lead.do_not_contact.
        kind, chans = ("channel_block", "all") if pref in ("stop", "all_dnd") else _PREF_ROW[pref]
        want[f"ghl:{kind}:{chans}"] = (kind, chans, why)
    have = {r.source: r for r in db.query(ContactRestriction)
            .filter(ContactRestriction.lead_id == lead.id, ContactRestriction.status == "active",
                    ContactRestriction.source.like("ghl:%")).all()}
    added, removed = [], []
    for src, (kind, chans, why) in want.items():
        if src in have:
            continue
        db.add(ContactRestriction(id=str(uuid.uuid4()), lead_id=lead.id, kind=kind, channels=chans,
                                  starts_at=_now(), until="", reason=why[:500], source=src, status="active",
                                  created_by=actor, created_at=_now()))
        added.append(src)
    for src, row in have.items():
        if src not in want:
            row.status = "cancelled"
            removed.append(src)
    if added or removed:
        from services.sales_stage import audit
        audit(db, lead.id, actor=actor, event="contact_preference_ghl_sync",
              to_value=",".join(added), from_value=",".join(removed))
    if commit:
        db.commit()
    return {"added": added, "removed": removed}
