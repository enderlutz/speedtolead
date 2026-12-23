"""Live checks at enrollment and immediately before each send (Phase 2A).

Import-time screening goes stale: a residential lead can appear after the
import, a person can open an HOA opportunity, a client can be confirmed, an
opt-out can land a second before the send. So right before the provider
call the send path:

  1. locks the contact row (SELECT ... FOR UPDATE on Postgres; SQLite
     serialises writers on its own), and the org row;
  2. re-reads, inside that same transaction: global suppression, the
     contact's own suppressed flag, do-not-contact markers, open HOA
     opportunities for the contact or its communities, client mappings for
     its communities, live residential overlap (any lead or contact with the
     same email; any lead with the same phone), an active residential
     follow-up for such a lead, and the org's one-conversation lock.

Any hit blocks the send and HOLDS the record (never auto-released because a
name looks similar). Race handling: an opt-out handler takes the same row
lock before it suppresses, so the two serialise; the only remaining window
is between this check and the provider accepting the message (seconds),
which is documented in the runbook and covered by the provider-side
suppression sync.
"""
from __future__ import annotations

import re

from sqlalchemy import func

from hoa_models import (
    HoaAssociation, HoaContact, HoaContactLink, HoaMgmtOrg, HoaOpportunity, HoaSuppression,
)


def _digits(s: str | None) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else ""


def lock_contact(db, contact_id: str) -> HoaContact | None:
    q = db.query(HoaContact).filter(HoaContact.id == contact_id)
    try:
        if db.get_bind().dialect.name == "postgresql":
            q = q.with_for_update()
    except Exception:  # noqa: BLE001 - no bind info = no row lock (SQLite)
        pass
    return q.one_or_none()


def residential_conflict(db, c: HoaContact) -> str:
    """'' or why this professional contact overlaps residential work now."""
    from database import Contact, FollowUpRun, Lead
    e = (c.email_norm or "").strip().lower()
    lead_ids: list[str] = []
    if e:
        lead_ids += [i for (i,) in db.query(Lead.id).filter(func.lower(Lead.contact_email) == e).limit(5)]
        if not lead_ids and db.query(Contact.id).filter(func.lower(Contact.email) == e).first():
            return "residential_contact"
    ph = _digits(c.phone)
    if ph and not lead_ids:
        for lid, p in db.query(Lead.id, Lead.contact_phone).filter(Lead.contact_phone.isnot(None)).filter(
                Lead.contact_phone.like(f"%{ph[-4:]}")).limit(200):
            if _digits(p) == ph:
                lead_ids.append(lid)
    if not lead_ids:
        return ""
    try:
        active = db.query(FollowUpRun.id).filter(FollowUpRun.lead_id.in_(lead_ids),
                                                  FollowUpRun.status.in_(("active", "running", "scheduled"))).first()
    except Exception:  # noqa: BLE001 - schema without that column: still a conflict
        active = None
    return "residential_followup_active" if active else "residential_lead"


def live_blocks(db, c: HoaContact, *, association: HoaAssociation | None, campaign_key: str,
                hold: bool = True) -> list[str]:
    """Reasons this contact cannot be contacted right now. With hold=True a
    new conflict is written onto the record (held, not suppressed)."""
    from services.hoa_clients import client_state
    out: list[str] = []
    e = c.email_norm or ""
    if e and db.query(HoaSuppression).filter(HoaSuppression.email_norm == e).first() is not None:
        out.append("suppressed (checked at send)")
    if c.suppressed:
        out.append("contact suppressed")
    links = [l.association_id for l in db.query(HoaContactLink).filter(HoaContactLink.contact_id == c.id,
                                                                       HoaContactLink.association_id != "")]
    community = set(links) | ({association.id} if association is not None else set())
    if community:
        assocs = db.query(HoaAssociation).filter(HoaAssociation.id.in_(list(community))).all()
        if any(a.marker == "do_not_contact" for a in assocs):
            out.append("a linked community is do-not-contact")
        states = client_state(db)
        relevant = {association.id} if (association is not None and campaign_key == "A_community_manager") else community
        hits = [states[a] for a in relevant if a in states]
        if "confirmed_client" in hits:
            out.append("existing client (confirmed mapping)")
        elif any(h in ("possible", "related_entity_held") for h in hits):
            out.append("possible existing client under review")
        opp = db.query(HoaOpportunity.id).filter(HoaOpportunity.stage.notin_(("won", "lost")),
                                                 HoaOpportunity.association_id.in_(list(relevant or community))).first()
        if opp:
            out.append("open HOA opportunity for this community")
    if db.query(HoaOpportunity.id).filter(HoaOpportunity.stage.notin_(("won", "lost")),
                                          HoaOpportunity.decision_maker_contact_id == c.id).first():
        out.append("open HOA opportunity with this contact")
    res = residential_conflict(db, c)
    if res:
        out.append(f"residential overlap found at send: {res}")
        if hold and not (c.residential_overlap or "").startswith(res):
            c.residential_overlap = f"{res} (found live)"
            c.eligibility, c.hold_reason = "held", "residential_overlap_review"
    org = db.get(HoaMgmtOrg, c.org_id) if c.org_id else None
    from services.hoa_clients import client_mgmt, mgmt_match
    mm = mgmt_match(client_mgmt(db), org.name if org is not None else "", c.email_norm or c.email or "")
    if (org is not None and org.existing_client) or mm == "client":
        out.append("management company is an existing client")
    elif mm == "review":
        out.append("company may be a client management company: held for review")
    if c.org_id:
        if org is not None and org.lock_contact_id and org.lock_contact_id != c.id and not org.independent_managers_ok:
            out.append("company conversation lock held by another contact")
    return out
