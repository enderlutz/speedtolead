"""HOA / Commercial routes (brief V2, 2026-12-19). Research, screening,
batches, preview, pipeline and audit. Nothing here sends a campaign email: a
batch only plans steps, and the send worker is not started by the server.
The one exception is POST /hoa/owner-test/send (admin, typed confirmation):
one test email to an address listed in HOA_TEST_RECIPIENTS on the server.

  hoa_commercial (VA or admin):
    GET   /api/hoa/summary, /metrics, /audit
    GET   /api/hoa/associations            filters: q priority tier status county org marker va geography
                                           has_contact eligibility fit ownership material hold next_action
    GET   /api/hoa/associations/{id}, PATCH (research fields; later pipeline stages)
    POST  /api/hoa/associations/{id}/qualify   after a reply only
    GET   /api/hoa/orgs, /api/hoa/orgs/{id}
    GET   /api/hoa/contacts                filters: q kind eligibility reason campaign org approved
    GET   /api/hoa/contacts/{id}, PATCH
    POST  /api/hoa/contacts/{id}/corroborate   a current allowed source for a held contact
    POST  /api/hoa/evidence                a contact found on an allowed source (never guessed)
    GET   /api/hoa/discovery               the contact-discovery queue + adapter state
    POST  /api/hoa/screen                  re-run the automatic screening
    POST  /api/hoa/preview                 dry-run render + schedule + every block
    GET   /api/hoa/batches, /batches/{id}
    GET   /api/hoa/tasks, PATCH; opportunities GET/POST/PATCH; activity; inbound POST
  admin only:
    POST  /api/hoa/batches (build a draft), /batches/members/{id}/review, /batches/{id}/approve,
          /batches/{id}/enroll, /batches/{id}/cancel
    POST  /api/hoa/contacts/{id}/revoke, /api/hoa/pause, /api/hoa/suppressions
    PATCH /api/hoa/orgs/{id}               separate-manager approval, existing client
    PUT   /api/hoa/switches                anything that could send needs typed confirmation
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, or_

from api.auth import get_current_user, require_admin
from database import get_db
from hoa_models import (
    HoaAssociation, HoaContact, HoaContactLink, HoaDraft, HoaEnrollment, HoaImportRun, HoaInboundEvent,
    HoaMgmtOrg, HoaOpportunity, HoaOutreachEvent, HoaSideResearch, HoaSourceRecord, HoaSuppression, HoaTask,
)
from services import hoa_eligibility as el
from services import hoa_outreach as ho
from hoa_models import HoaAuditLog, HoaBatch, HoaBatchMember, HoaDiscoveryEvidence

router = APIRouter(prefix="/hoa")

STAGES = ["imported", "contact_discovery", "eligibility_checked", "eligible", "held", "approved_batch", "outreach",
          "responded", "commercial_qualification", "walkthrough_scheduled", "proposal_sent", "board_decision",
          "won", "lost", "nurture"]
# Set by the screening, batches and replies, never by hand.
SYSTEM_STAGES = {"imported", "contact_discovery", "eligibility_checked", "eligible", "held", "approved_batch",
                 "outreach", "responded", "commercial_qualification"}
OPP_STAGES = ["commercial_qualification", "walkthrough_scheduled", "proposal_sent", "board_decision", "won", "lost",
              "nurture"]
CONFIRM_BATCH = "I approve this HOA batch"
CONFIRM_RAMP = "I approve the HOA ramp"
CONFIRM_CASE_STUDY = "Woodridge Forest is approved for outreach"
CONFIRM_ASSESSMENT = "I approve offering a complimentary fence assessment"
MARKERS = ["", "existing_customer", "disqualified_non_wood", "vendor_only", "do_not_contact", "ownership_unknown",
           "material_transition", "commercial_review", "stain_policy"]


def _hoa(user: dict = Depends(get_current_user)) -> dict:
    from api.permissions import require_perm
    require_perm("hoa_commercial")(user)
    return user


def _who(user: dict) -> str:
    return user.get("sub") or "unknown"


def _j(raw, default):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def _cols(row, names):
    return {n: getattr(row, n) for n in names}


ASSOC_COLS = ["id", "association_group_id", "legal_name", "display_name", "neighborhood", "county", "city",
              "physical_address", "geography_status", "priority", "dedupe_status", "possible_duplicate_count",
              "mgmt_org_id", "qualification_tier", "tier", "wood_fence_fit", "fence_material", "fence_ownership",
              "fence_condition", "linear_ft", "linear_ft_source", "stain_requirements", "assessment_status",
              "current_vendor", "bid_cycle", "conflict_flag", "status", "marker", "hold_reason", "existing_client",
              "commercial_fit", "contact_eligibility",
              "assigned_va", "next_action", "next_review_at", "updated_at"]
CONTACT_COLS = ["id", "email", "name", "first_name", "last_name", "role", "phone", "org_id", "mailbox_kind",
                "channel_type", "source_type", "source_url", "source_date", "verification_status", "verified_by",
                "verified_at", "deliverability", "consent", "send_approved", "approved_by", "approved_at",
                "generic_override_reason", "suppressed", "suppressed_reason", "residential_overlap", "hold_reason",
                "last_outreach_at", "reply_count", "notes", "syntax_valid", "domain_check", "source_use",
                "channel_purpose", "eligibility", "eligibility_checked_at", "suggested_campaign", "best_association_id",
                "corroborated_url", "corroborated_at"]


def _assoc(a: HoaAssociation, orgs: dict | None = None) -> dict:
    d = _cols(a, ASSOC_COLS)
    d["evidence"] = _j(a.evidence_json, [])
    d["checklist"] = _j(a.checklist_json, {})
    if orgs is not None:
        d["org_name"] = orgs.get(a.mgmt_org_id, "")
    return d


def _contact(db, c: HoaContact) -> dict:
    d = _cols(c, CONTACT_COLS)
    d["evidence"] = _j(c.evidence_json, [])
    codes = _j(c.eligibility_reasons_json, [])
    d["reason_codes"] = codes
    d["reasons"] = [ho._label(x) for x in codes]
    return d


# ── Summary ──────────────────────────────────────────────────────────────

@router.get("/summary")
def summary(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        def grouped(col):
            return {k or "": n for k, n in db.query(col, func.count()).group_by(col).all()}
        contacts = db.query(HoaContact)
        won = db.query(HoaOpportunity).filter(HoaOpportunity.stage == "won").all()
        last_runs = db.query(HoaImportRun).order_by(HoaImportRun.started_at.desc()).limit(5).all()
        return {
            "source_records": db.query(HoaSourceRecord).count(),
            "source_historical_only": db.query(HoaSourceRecord).filter(HoaSourceRecord.historical_only == 1).count(),
            "associations": db.query(HoaAssociation).count(),
            "provisional_groups": db.query(HoaAssociation).filter(HoaAssociation.dedupe_status == "provisional_group").count(),
            "by_priority": grouped(HoaAssociation.priority),
            "by_tier": grouped(HoaAssociation.tier),
            "by_status": grouped(HoaAssociation.status),
            "by_marker": grouped(HoaAssociation.marker),
            "orgs": db.query(HoaMgmtOrg).count(),
            "contacts": contacts.count(),
            "contacts_with_email": contacts.filter(HoaContact.email_norm.isnot(None)).count(),
            "contacts_by_kind": grouped(HoaContact.mailbox_kind),
            "contacts_verified": contacts.filter(HoaContact.verification_status == "verified").count(),
            "contacts_by_eligibility": grouped(HoaContact.eligibility),
            "contacts_approved": contacts.filter(HoaContact.send_approved == 1).count(),
            "suppressed": db.query(HoaSuppression).count(),
            "enrollments": grouped(HoaEnrollment.status),
            "steps": grouped(HoaOutreachEvent.status),
            "open_tasks": db.query(HoaTask).filter(HoaTask.status == "open").count(),
            "opportunities_open": db.query(HoaOpportunity).filter(HoaOpportunity.stage.notin_(("won", "lost"))).count(),
            # Measured only: what was actually won, never a forecast.
            "won_count": len(won),
            "won_value_cents": sum(o.quoted_value_cents or 0 for o in won),
            "switches": ho.switches(db),
            "global_blocks": ho.global_blocks(db),
            "metrics": (m := ho.snapshot_today(db)),
            "planning": ho.planning(db, m["channel_eligible"]),
            "imports": [{"kind": r.kind, "dry_run": bool(r.dry_run), "at": r.finished_at or r.started_at,
                         "counts": _j(r.counts_json, {})} for r in last_runs],
        }
    finally:
        db.close()


# ── Associations ─────────────────────────────────────────────────────────

@router.get("/associations")
def list_associations(q: str = "", priority: str = "", tier: str = "", status: str = "", county: str = "",
                      org: str = "", marker: str = "", va: str = "", geography: str = "", has_contact: str = "",
                      eligibility: str = "", fit: str = "", ownership: str = "", material: str = "", hold: str = "",
                      next_action: str = "", limit: int = 100, offset: int = 0, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        qy = db.query(HoaAssociation)
        if q:
            like = f"%{q.lower()}%"
            qy = qy.filter(or_(func.lower(HoaAssociation.legal_name).like(like), func.lower(HoaAssociation.city).like(like),
                               func.lower(HoaAssociation.display_name).like(like)))
        for col, val in ((HoaAssociation.priority, priority), (HoaAssociation.tier, tier), (HoaAssociation.status, status),
                         (HoaAssociation.mgmt_org_id, org), (HoaAssociation.assigned_va, va),
                         (HoaAssociation.geography_status, geography), (HoaAssociation.contact_eligibility, eligibility),
                         (HoaAssociation.commercial_fit, fit), (HoaAssociation.fence_ownership, ownership),
                         (HoaAssociation.hold_reason, hold)):
            if val:
                qy = qy.filter(col == ("" if val == "none" else val))
        if marker:
            qy = qy.filter(HoaAssociation.marker == ("" if marker == "none" else marker))
        if county:
            qy = qy.filter(func.lower(HoaAssociation.county).like(f"%{county.lower()}%"))
        if material:
            like = f"%{material.lower()}%"
            qy = qy.filter(or_(func.lower(HoaAssociation.fence_material).like(like), func.lower(HoaAssociation.wood_fence_fit).like(like)))
        if next_action == "has":
            qy = qy.filter(HoaAssociation.next_action != "")
        elif next_action == "none":
            qy = qy.filter(HoaAssociation.next_action == "")
        if has_contact == "1":
            ids = db.query(HoaContactLink.association_id).filter(HoaContactLink.association_id != "")
            qy = qy.filter(HoaAssociation.id.in_(ids))
        total = qy.count()
        # Researched first (A, B, C, hold), then by priority and name.
        rows = (qy.order_by((HoaAssociation.contact_eligibility != "eligible").asc(), (HoaAssociation.tier == "").asc(),
                            HoaAssociation.tier, HoaAssociation.priority,
                            HoaAssociation.legal_name).offset(max(0, offset)).limit(min(max(1, limit), 500)).all())
        orgs = {o.id: o.name for o in db.query(HoaMgmtOrg).all()}
        return {"total": total, "rows": [_assoc(a, orgs) for a in rows]}
    finally:
        db.close()


@router.get("/associations/{aid}")
def get_association(aid: str, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        a = db.get(HoaAssociation, aid)
        if a is None:
            raise HTTPException(404, "Not found")
        org = db.get(HoaMgmtOrg, a.mgmt_org_id) if a.mgmt_org_id else None
        links = db.query(HoaContactLink).filter(HoaContactLink.association_id == aid).all()
        contacts = {c.id: c for c in db.query(HoaContact).filter(HoaContact.id.in_([l.contact_id for l in links])).all()} if links else {}
        return {
            "association": _assoc(a),
            "org": _cols(org, ["id", "name", "market", "priority", "lock_contact_id", "existing_client"]) if org else None,
            "sources": [{**_cols(s, ["id", "association_name", "county_reported", "city_reported", "zip_reported",
                                     "certificate_url", "priority", "geography_status", "source_kind", "source_date",
                                     "in_latest_export", "historical_only", "review_flag", "possible_duplicate_group_size"]),
                         "matched_counties": _j(s.matched_counties_json, [])}
                        for s in db.query(HoaSourceRecord).filter(HoaSourceRecord.association_id == aid)],
            "contacts": [{**_contact(db, contacts[l.contact_id]), "link": _cols(l, ["relationship", "source_ref", "source_url", "observed_name", "observed_role"])}
                         for l in links if l.contact_id in contacts],
            "community_holds": [ho._label(x) for x in el.association_holds(a, el._open_opps(db)[0])],
            "tasks": [_cols(t, ["id", "kind", "title", "status", "due_at", "assigned_to", "note"])
                      for t in db.query(HoaTask).filter(HoaTask.association_id == aid)],
            "opportunities": [_opp(o) for o in db.query(HoaOpportunity).filter(HoaOpportunity.association_id == aid)],
            "drafts": [_cols(d, ["id", "contact_id", "subject", "body", "notes", "status"]) | {"evidence": _j(d.evidence_json, [])}
                       for d in db.query(HoaDraft).filter(HoaDraft.association_id == aid)],
            "stages": STAGES, "system_stages": sorted(SYSTEM_STAGES), "markers": MARKERS,
        }
    finally:
        db.close()


class AssocPatch(BaseModel):
    display_name: str | None = None
    neighborhood: str | None = None
    physical_address: str | None = None
    wood_fence_fit: str | None = None
    fence_material: str | None = None
    fence_ownership: str | None = None
    fence_condition: str | None = None
    linear_ft: int | None = None
    linear_ft_source: str | None = None
    stain_requirements: str | None = None
    assessment_status: str | None = None
    current_vendor: str | None = None
    bid_cycle: str | None = None
    conflict_flag: str | None = None
    tier: str | None = None
    status: str | None = None
    marker: str | None = None
    hold_reason: str | None = None
    assigned_va: str | None = None
    next_action: str | None = None
    next_review_at: str | None = None
    dedupe_status: str | None = None
    geography_status: str | None = None
    checklist: dict | None = None
    add_evidence: dict | None = None   # {url, note}


@router.patch("/associations/{aid}")
def patch_association(aid: str, body: AssocPatch, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        a = db.get(HoaAssociation, aid)
        if a is None:
            raise HTTPException(404, "Not found")
        data = body.model_dump(exclude_unset=True)
        if "status" in data:
            if data["status"] not in STAGES:
                raise HTTPException(400, "Unknown stage")
            if data["status"] in SYSTEM_STAGES:
                raise HTTPException(400, "That stage is set by the screening, a batch or a reply, not by hand")
            if a.status not in ("commercial_qualification",) + tuple(OPP_STAGES):
                raise HTTPException(409, "Later stages come only after a reply and qualification")
        if "geography_status" in data and data["geography_status"] not in ("county_match", "city_zip_fallback_review", "confirmed"):
            raise HTTPException(400, "Unknown geography status")
        if "marker" in data and data["marker"] not in MARKERS:
            raise HTTPException(400, "Unknown marker")
        if "tier" in data and data["tier"] not in ("", "A", "B", "C", "hold"):
            raise HTTPException(400, "Unknown tier")
        if "linear_ft" in data and data["linear_ft"] is not None and not data.get("linear_ft_source") and not a.linear_ft_source:
            raise HTTPException(400, "Say where the footage came from (measured or documented)")
        if "checklist" in data:
            a.checklist_json = json.dumps(data.pop("checklist") or {})
        ev = data.pop("add_evidence", None)
        if ev and (ev.get("url") or ev.get("note")):
            lst = _j(a.evidence_json, [])
            lst.append({"url": ev.get("url", ""), "note": ev.get("note", ""), "source": _who(user),
                        "date": datetime.now(timezone.utc).date().isoformat()})
            a.evidence_json = json.dumps(lst)
        for k, v in data.items():
            setattr(a, k, v)
        a.updated_at = ho.now_iso()
        el.audit(db, _who(user), "patch_association", a.id, **{k: v for k, v in data.items() if k != "checklist"})
        if {"marker", "geography_status", "tier", "status"} & set(data):
            db.flush()
            el.rescreen(db, [c.id for c in ho.contacts_for_association(db, a.id)], by=_who(user))
        db.commit()
        return _assoc(a)
    finally:
        db.close()


class QualifyIn(BaseModel):
    outcome: str
    controls_wood: str = ""
    scope: str = ""
    timing: str = ""
    decision_maker: str = ""
    assessment_useful: str = ""
    note: str = ""


@router.post("/associations/{aid}/qualify")
def qualify(aid: str, body: QualifyIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        try:
            a = ho.qualify(db, aid, by=_who(user), **body.model_dump())
        except ho.Blocked as b:
            raise HTTPException(409, {"blocked": b.reasons})
        return _assoc(a)
    finally:
        db.close()


# ── Management companies ─────────────────────────────────────────────────

@router.get("/orgs")
def list_orgs(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        n_assoc = dict(db.query(HoaAssociation.mgmt_org_id, func.count()).group_by(HoaAssociation.mgmt_org_id).all())
        n_contacts = dict(db.query(HoaContact.org_id, func.count()).group_by(HoaContact.org_id).all())
        return [{**_cols(o, ["id", "name", "market", "priority", "website", "vendor_onboarding_url", "lock_contact_id",
                             "lock_since", "independent_managers_ok", "existing_client", "assigned_contact_id", "notes"]),
                 "source_urls": _j(o.source_urls_json, []), "communities": n_assoc.get(o.id, 0),
                 "contacts": n_contacts.get(o.id, 0)}
                for o in db.query(HoaMgmtOrg).order_by(HoaMgmtOrg.priority, HoaMgmtOrg.name)]
    finally:
        db.close()


@router.get("/orgs/{oid}")
def get_org(oid: str, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        o = db.get(HoaMgmtOrg, oid)
        if o is None:
            raise HTTPException(404, "Not found")
        return {"org": {**_cols(o, ["id", "name", "market", "priority", "website", "vendor_onboarding_url",
                                    "lock_contact_id", "lock_since", "independent_managers_ok", "existing_client", "notes"]),
                        "source_urls": _j(o.source_urls_json, [])},
                "communities": [_assoc(a) for a in db.query(HoaAssociation).filter(HoaAssociation.mgmt_org_id == oid)],
                "contacts": [_contact(db, c) for c in db.query(HoaContact).filter(HoaContact.org_id == oid)]}
    finally:
        db.close()


class OrgPatch(BaseModel):
    independent_managers_ok: bool | None = None
    existing_client: bool | None = None
    vendor_onboarding_url: str | None = None
    notes: str | None = None


@router.patch("/orgs/{oid}")
def patch_org(oid: str, body: OrgPatch, user: dict = Depends(require_admin)):
    """Separate conversations with several managers at one company happen
    only when Alan says so here. A vendor portal becomes a hand task: no
    form is ever submitted automatically."""
    db = get_db()
    try:
        o = db.get(HoaMgmtOrg, oid)
        if o is None:
            raise HTTPException(404, "Not found")
        data = body.model_dump(exclude_unset=True)
        for k, v in data.items():
            setattr(o, k, int(v) if isinstance(v, bool) else v)
        if data.get("vendor_onboarding_url"):
            key = f"vendor_portal:{o.id}"
            if db.query(HoaTask).filter(HoaTask.dedupe_key == key).first() is None:
                db.add(HoaTask(id=str(__import__("uuid").uuid4()), dedupe_key=key, kind="vendor_portal", org_id=o.id,
                               title=f"{o.name} has a vendor portal: a person applies by hand (never an automated form).",
                               status="open", created_at=ho.now_iso()))
        o.updated_at = ho.now_iso()
        el.audit(db, _who(user), "patch_org", o.id, **data)
        db.flush()
        el.rescreen(db, [c.id for c in db.query(HoaContact).filter(HoaContact.org_id == o.id)], by=_who(user))
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# ── Contacts ─────────────────────────────────────────────────────────────

@router.get("/contacts")
def list_contacts(q: str = "", kind: str = "", verification: str = "", org: str = "", approved: str = "",
                  eligibility: str = "", reason: str = "", campaign: str = "", user: dict = Depends(_hoa)):
    db = get_db()
    try:
        qy = db.query(HoaContact)
        if q:
            like = f"%{q.lower()}%"
            qy = qy.filter(or_(func.lower(HoaContact.email).like(like), func.lower(HoaContact.name).like(like)))
        if kind:
            qy = qy.filter(HoaContact.mailbox_kind == kind)
        if verification:
            qy = qy.filter(HoaContact.verification_status == verification)
        if org:
            qy = qy.filter(HoaContact.org_id == org)
        if approved in ("0", "1"):
            qy = qy.filter(HoaContact.send_approved == int(approved))
        if eligibility:
            qy = qy.filter(HoaContact.eligibility == eligibility)
        if reason:
            qy = qy.filter(HoaContact.eligibility_reasons_json.like(f'%"{reason}"%'))
        if campaign:
            qy = qy.filter(HoaContact.suggested_campaign == campaign)
        orgs = {o.id: o.name for o in db.query(HoaMgmtOrg).all()}
        n_links = dict(db.query(HoaContactLink.contact_id, func.count()).group_by(HoaContactLink.contact_id).all())
        return [{**_contact(db, c), "org_name": orgs.get(c.org_id, ""), "links": n_links.get(c.id, 0)}
                for c in qy.order_by((HoaContact.eligibility != "eligible").asc(), (HoaContact.eligibility == "excluded").asc(),
                                     HoaContact.name).limit(500)]
    finally:
        db.close()


@router.get("/contacts/{cid}")
def get_contact(cid: str, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        c = db.get(HoaContact, cid)
        if c is None:
            raise HTTPException(404, "Not found")
        links = db.query(HoaContactLink).filter(HoaContactLink.contact_id == cid).all()
        assoc = {a.id: a for a in db.query(HoaAssociation).filter(HoaAssociation.id.in_([l.association_id for l in links if l.association_id]))}
        live = el.classify(db, c)
        return {
            "contact": _contact(db, c),
            "live_reasons": [ho._label(x) for x in live["reasons"] + live["community_reasons"]],
            "discovery_evidence": [_cols(x, ["source_url", "source_kind", "retrieved_at", "match_note", "role",
                                             "channel_purpose", "inquiry_evidence", "adapter", "created_by"])
                                   for x in db.query(HoaDiscoveryEvidence).filter(HoaDiscoveryEvidence.contact_id == cid)],
            "links": [{**_cols(l, ["relationship", "source_ref", "source_url", "observed_name", "observed_role", "association_id"]),
                       "association": hoa_name(assoc.get(l.association_id))} for l in links],
            "enrollments": [_cols(e, ["id", "campaign_key", "campaign_version", "status", "stop_reason", "enrolled_at", "association_id"])
                            for e in db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == cid)],
            "events": [_event(e) for e in db.query(HoaOutreachEvent).filter(HoaOutreachEvent.contact_id == cid).order_by(HoaOutreachEvent.step)],
            "inbound": [_cols(i, ["kind", "detail", "received_at", "handled_by"]) for i in db.query(HoaInboundEvent).filter(HoaInboundEvent.contact_id == cid)],
        }
    finally:
        db.close()


def hoa_name(a):
    return ho.hoa_display_name(a) if a else ""


class ContactPatch(BaseModel):
    verification_status: str | None = None   # unverified | wrong_person | stale (verified = /corroborate)
    role: str | None = None
    first_name: str | None = None
    notes: str | None = None
    generic_override_reason: str | None = None   # admin
    overlap_reviewed: bool | None = None          # admin


@router.patch("/contacts/{cid}")
def patch_contact(cid: str, body: ContactPatch, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        c = db.get(HoaContact, cid)
        if c is None:
            raise HTTPException(404, "Not found")
        data = body.model_dump(exclude_unset=True)
        if ({"generic_override_reason", "overlap_reviewed"} & set(data)) and user.get("role") != "admin":
            raise HTTPException(403, "Only Alan can clear a shared inbox or a residential overlap")
        if "verification_status" in data:
            if data["verification_status"] not in ("unverified", "wrong_person", "stale"):
                raise HTTPException(400, "Use Corroborate (with the current source) to verify")
            c.verified_by, c.verified_at = _who(user), ho.now_iso()
            if data["verification_status"] != "unverified" and c.send_approved:
                ho.revoke_contact(db, c.id, _who(user))
        if data.pop("overlap_reviewed", None) and c.residential_overlap and not c.residential_overlap.startswith("reviewed"):
            c.residential_overlap = f"reviewed:{c.residential_overlap}:{_who(user)}"
        for k, v in data.items():
            setattr(c, k, v)
        c.updated_at = ho.now_iso()
        el.audit(db, _who(user), "patch_contact", c.id, **data)
        db.flush()
        el.rescreen(db, [c.id], by=_who(user))
        db.commit()
        return _contact(db, c)
    finally:
        db.close()


class CorroborateIn(BaseModel):
    source_url: str
    source_kind: str
    retrieved_at: str
    note: str = ""


@router.post("/contacts/{cid}/corroborate")
def corroborate(cid: str, body: CorroborateIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        try:
            c = el.corroborate(db, cid, by=_who(user), **body.model_dump())
        except el.EvidenceError as x:
            raise HTTPException(400, str(x))
        return _contact(db, c)
    finally:
        db.close()


class EvidenceIn(BaseModel):
    source_url: str
    source_kind: str
    retrieved_at: str
    inquiry_evidence: str
    email_seen_on_source: bool = False
    email: str = ""
    name: str = ""
    role: str = ""
    phone: str = ""
    association_id: str = ""
    org_id: str = ""
    match_note: str = ""


@router.post("/evidence")
def add_evidence(body: EvidenceIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        try:
            c = el.record_evidence(db, by=_who(user), **body.model_dump())
        except el.EvidenceError as x:
            raise HTTPException(400, str(x))
        return _contact(db, c)
    finally:
        db.close()


@router.get("/discovery")
def discovery(limit: int = 100, offset: int = 0, user: dict = Depends(_hoa)):
    """P1 first, then P2. Held communities never appear here."""
    db = get_db()
    try:
        qy = db.query(HoaAssociation).filter(HoaAssociation.status == "contact_discovery")
        total = qy.count()
        rows = (qy.order_by(HoaAssociation.priority, HoaAssociation.city, HoaAssociation.legal_name)
                .offset(max(0, offset)).limit(min(max(1, limit), 500)).all())
        sw = ho.switches(db)
        return {"total": total, "rows": [_assoc(a) for a in rows],
                "allowed_source_kinds": sorted(el.DISCOVERY_SOURCE_KINDS),
                "adapters": sorted(el.ADAPTERS), "approved_sources": sw["discovery_sources"],
                "automated": bool(el.ADAPTERS and sw["discovery_sources"]),
                "why_off": "" if (el.ADAPTERS and sw["discovery_sources"]) else
                "Automated discovery is off: no source's terms and robots rules have been approved yet. Add contacts by hand from allowed sources."}
    finally:
        db.close()


@router.post("/screen")
def screen(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return el.screen_all(db, by=_who(user))
    finally:
        db.close()


@router.post("/contacts/{cid}/revoke")
def revoke(cid: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        ho.revoke_contact(db, cid, _who(user))
        return {"ok": True}
    finally:
        db.close()


# ── Preview / enroll / pause / switches ─────────────────────────────────

class PreviewIn(BaseModel):
    contact_id: str
    campaign_key: str
    association_id: str = ""
    custom_subject_1: str = ""
    custom_body_1: str = ""


@router.post("/preview")
def preview(body: PreviewIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        try:
            return ho.preview(db, body.contact_id, body.campaign_key, body.association_id,
                              custom_subject_1=body.custom_subject_1, custom_body_1=body.custom_body_1)
        except ho.Blocked as b:
            raise HTTPException(404, {"blocked": b.reasons})
    finally:
        db.close()


@router.post("/pause")
def pause(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"paused": ho.pause_all(db, _who(user))}
    finally:
        db.close()


class SwitchesIn(BaseModel):
    campaign_on: bool | None = None
    sender_on: bool | None = None
    dry_run: bool | None = None
    pilot_cap: int | None = None
    batch_max: int | None = None
    identity: dict | None = None
    ramp_phase: str | None = None
    provider_daily_limit: int | None = None
    min_gap_seconds: int | None = None
    case_study_approved: bool | None = None
    assessment_offer_approved: bool | None = None
    confirm: str = ""


CONFIRM_TEXT = "I approve HOA sending"


@router.put("/switches")
def put_switches(body: SwitchesIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        turning_on = body.campaign_on or body.sender_on or body.dry_run is False
        if turning_on and body.confirm.strip() != CONFIRM_TEXT:
            raise HTTPException(400, f'Type "{CONFIRM_TEXT}" to turn any HOA sending switch on')
        who = _who(user)
        if body.ramp_phase is not None:
            if body.ramp_phase not in ho.RAMP:
                raise HTTPException(400, "Unknown ramp phase")
            if body.ramp_phase != ho.daily_caps(db)["phase"] and body.confirm.strip() != CONFIRM_RAMP:
                raise HTTPException(400, f'Type "{CONFIRM_RAMP}" after reviewing bounces, complaints and replies')
            ho.set_cfg(db, ho.RAMP_PHASE, body.ramp_phase, by=who)
        if body.case_study_approved:
            if body.confirm.strip() != CONFIRM_CASE_STUDY:
                raise HTTPException(400, f'Type "{CONFIRM_CASE_STUDY}" once the client said yes')
            ho.set_cfg(db, ho.CASE_STUDY_OK, "1", by=who)
        elif body.case_study_approved is False:
            ho.set_cfg(db, ho.CASE_STUDY_OK, "0", by=who)
        if body.assessment_offer_approved:
            if body.confirm.strip() != CONFIRM_ASSESSMENT:
                raise HTTPException(400, f'Type "{CONFIRM_ASSESSMENT}" to put "complimentary" in the emails')
            ho.set_cfg(db, ho.ASSESSMENT_OK, "1", by=who)
        elif body.assessment_offer_approved is False:
            ho.set_cfg(db, ho.ASSESSMENT_OK, "0", by=who)
        if body.campaign_on is not None:
            ho.set_cfg(db, ho.CAMPAIGN_ON, "1" if body.campaign_on else "0", by=who)
            if body.campaign_on:
                ho.set_cfg(db, ho.PAUSE_REASON, "", by=who)   # Alan restarting clears a risk pause
        if body.sender_on is not None:
            ho.set_cfg(db, ho.SENDER_ON, "1" if body.sender_on else "0", by=who)
        if body.dry_run is not None:
            ho.set_cfg(db, ho.DRY_RUN, "1" if body.dry_run else "0", by=who)
        if body.pilot_cap is not None:
            ho.set_cfg(db, ho.PILOT_CAP, str(max(0, min(body.pilot_cap, 15))), by=who)
        if body.batch_max is not None:
            ho.set_cfg(db, ho.BATCH_MAX, str(max(0, min(body.batch_max, 200))), by=who)
        if body.provider_daily_limit is not None:
            ho.set_cfg(db, ho.PROVIDER_DAILY_LIMIT, str(max(0, body.provider_daily_limit)), by=who)
        if body.min_gap_seconds is not None:
            ho.set_cfg(db, ho.MIN_GAP_SECONDS, str(max(60, body.min_gap_seconds)), by=who)
        if body.identity is not None:
            cur = ho.identity(db)
            cur.update({k: str(v).strip() for k, v in body.identity.items() if k in ho.IDENTITY_FIELDS})
            ho.set_cfg(db, ho.IDENTITY, json.dumps(cur), by=who)
        return ho.switches(db)
    finally:
        db.close()


# ── Batches ──────────────────────────────────────────────────────────────

def _batch(db, b: HoaBatch, members: bool = False) -> dict:
    d = _cols(b, ["id", "kind", "status", "size_limit", "created_by", "approved_by", "approved_at", "enrolled_at",
                  "notes", "created_at"])
    ms = db.query(HoaBatchMember).filter(HoaBatchMember.batch_id == b.id).all()
    d["counts"] = {"members": len(ms), "ok": sum(m.review_status == "ok" for m in ms),
                   "rejected": sum(m.review_status == "rejected" for m in ms),
                   "pending": sum(m.review_status == "pending" for m in ms)}
    if members:
        out = []
        for m in ms:
            c = db.get(HoaContact, m.contact_id)
            a = db.get(HoaAssociation, m.association_id) if m.association_id else None
            org = db.get(HoaMgmtOrg, c.org_id) if c and c.org_id else None
            out.append({**_cols(m, ["id", "contact_id", "association_id", "campaign_key", "review_status", "reviewed_by",
                                    "reviewed_at", "review_note", "custom_subject_1", "custom_body_1"]),
                        "contact": _contact(db, c) if c else None, "community": hoa_name(a),
                        "community_tier": a.tier if a else "", "company": org.name if org else "",
                        "blocks": ho.contact_blocks(db, c, association=a, campaign_key=m.campaign_key, need_approval=False) if c else ["contact gone"]})
        d["members"] = out
    return d


@router.get("/batches")
def list_batches(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [_batch(db, b) for b in db.query(HoaBatch).order_by(HoaBatch.created_at.desc())]
    finally:
        db.close()


@router.get("/batches/{bid}")
def get_batch(bid: str, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        b = db.get(HoaBatch, bid)
        if b is None:
            raise HTTPException(404, "Not found")
        return _batch(db, b, members=True)
    finally:
        db.close()


class BatchIn(BaseModel):
    kind: str = "pilot"
    size: int | None = None


@router.post("/batches")
def create_batch(body: BatchIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        try:
            b = ho.build_batch(db, body.kind, by=_who(user), size=body.size)
        except ho.Blocked as x:
            raise HTTPException(409, {"blocked": x.reasons})
        return _batch(db, b, members=True)
    finally:
        db.close()


class ReviewIn(BaseModel):
    ok: bool
    note: str = ""
    custom_subject_1: str = ""
    custom_body_1: str = ""


@router.post("/batches/members/{mid}/review")
def review_member(mid: str, body: ReviewIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        try:
            ho.review_member(db, mid, by=_who(user), **body.model_dump())
        except ho.Blocked as x:
            raise HTTPException(409, {"blocked": x.reasons})
        return {"ok": True}
    finally:
        db.close()


class ConfirmIn(BaseModel):
    confirm: str = ""


@router.post("/batches/{bid}/approve")
def approve_batch(bid: str, body: ConfirmIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        if body.confirm.strip() != CONFIRM_BATCH:
            raise HTTPException(400, f'Type "{CONFIRM_BATCH}"')
        try:
            b = ho.approve_batch(db, bid, by=_who(user))
        except ho.Blocked as x:
            raise HTTPException(409, {"blocked": x.reasons})
        return _batch(db, b)
    finally:
        db.close()


@router.post("/batches/{bid}/enroll")
def enroll_batch(bid: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        try:
            return ho.enroll_batch(db, bid, by=_who(user))
        except ho.Blocked as x:
            raise HTTPException(409, {"blocked": x.reasons})
    finally:
        db.close()


@router.post("/batches/{bid}/cancel")
def cancel_batch(bid: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        b = db.get(HoaBatch, bid)
        if b is None or b.status not in ("draft", "approved"):
            raise HTTPException(409, "Only a draft or approved (not enrolled) batch can be cancelled")
        b.status = "cancelled"
        for m in db.query(HoaBatchMember).filter(HoaBatchMember.batch_id == b.id):
            c = db.get(HoaContact, m.contact_id)
            if c is not None and c.send_approved and not db.query(HoaEnrollment).filter(HoaEnrollment.contact_id == c.id).first():
                c.send_approved = 0
        el.audit(db, _who(user), "cancel_batch", b.id)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


@router.get("/metrics")
def get_metrics(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        m = ho.metrics(db)
        return {"metrics": m, "planning": ho.planning(db, m["channel_eligible"]), "caps": ho.daily_caps(db)}
    finally:
        db.close()


@router.get("/audit")
def get_audit(limit: int = 200, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [{**_cols(r, ["id", "at", "actor", "action", "target"]), "detail": _j(r.detail_json, {})}
                for r in db.query(HoaAuditLog).order_by(HoaAuditLog.at.desc()).limit(min(max(1, limit), 1000))]
    finally:
        db.close()


# ── Tasks ────────────────────────────────────────────────────────────────

@router.get("/tasks")
def list_tasks(status: str = "open", kind: str = "", user: dict = Depends(_hoa)):
    db = get_db()
    try:
        qy = db.query(HoaTask)
        if status:
            qy = qy.filter(HoaTask.status == status)
        if kind:
            qy = qy.filter(HoaTask.kind == kind)
        assoc = {a.id: a for a in db.query(HoaAssociation).filter(HoaAssociation.id.in_(db.query(HoaTask.association_id)))}
        contacts = {c.id: c for c in db.query(HoaContact).filter(HoaContact.id.in_(db.query(HoaTask.contact_id)))}
        out = []
        for t in qy.order_by(HoaTask.kind == "reply_triage", HoaTask.due_at).limit(500):
            c = contacts.get(t.contact_id)
            out.append({**_cols(t, ["id", "kind", "title", "status", "due_at", "assigned_to", "note", "association_id", "contact_id", "created_at"]),
                        "association": hoa_name(assoc.get(t.association_id)),
                        "contact": (c.name or c.email) if c else ""})
        out.sort(key=lambda t: (t["kind"] != "reply_triage", t["due_at"] or "9", t["created_at"]))
        return out
    finally:
        db.close()


class TaskPatch(BaseModel):
    status: str | None = None
    assigned_to: str | None = None
    note: str | None = None


@router.patch("/tasks/{tid}")
def patch_task(tid: str, body: TaskPatch, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        t = db.get(HoaTask, tid)
        if t is None:
            raise HTTPException(404, "Not found")
        data = body.model_dump(exclude_unset=True)
        if "status" in data:
            if data["status"] not in ("open", "done", "dismissed"):
                raise HTTPException(400, "Unknown status")
            t.done_at = ho.now_iso() if data["status"] != "open" else ""
        for k, v in data.items():
            setattr(t, k, v)
        db.commit()
        return {"ok": True}
    finally:
        db.close()


# ── Opportunities ────────────────────────────────────────────────────────

OPP_COLS = ["id", "association_id", "decision_maker_contact_id", "stage", "quoted_value_cents", "expected_value_cents",
            "proposal_scope", "job_scope", "board_decision_date", "next_action", "owner", "notes", "won_at",
            "lost_reason", "created_at", "updated_at"]


def _opp(o: HoaOpportunity) -> dict:
    return {**_cols(o, OPP_COLS), "links": _j(o.links_json, [])}


@router.get("/opportunities")
def list_opps(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        assoc = {a.id: a for a in db.query(HoaAssociation).filter(HoaAssociation.id.in_(db.query(HoaOpportunity.association_id)))}
        return [{**_opp(o), "association": hoa_name(assoc.get(o.association_id))}
                for o in db.query(HoaOpportunity).order_by(HoaOpportunity.updated_at.desc())]
    finally:
        db.close()


class OppIn(BaseModel):
    association_id: str
    decision_maker_contact_id: str = ""
    stage: str = "commercial_qualification"
    next_action: str = ""
    notes: str = ""


@router.post("/opportunities")
def create_opp(body: OppIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        if db.get(HoaAssociation, body.association_id) is None:
            raise HTTPException(404, "No such association")
        if body.stage not in OPP_STAGES:
            raise HTTPException(400, "Unknown stage")
        o = ho.open_opportunity(db, body.association_id, by=_who(user), decision_maker_contact_id=body.decision_maker_contact_id,
                                stage=body.stage, next_action=body.next_action, notes=body.notes)
        return _opp(o)
    finally:
        db.close()


class OppPatch(BaseModel):
    stage: str | None = None
    quoted_value_cents: int | None = None
    expected_value_cents: int | None = None
    proposal_scope: str | None = None
    job_scope: str | None = None
    board_decision_date: str | None = None
    next_action: str | None = None
    notes: str | None = None
    lost_reason: str | None = None
    add_link: str | None = None


@router.patch("/opportunities/{oid}")
def patch_opp(oid: str, body: OppPatch, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        o = db.get(HoaOpportunity, oid)
        if o is None:
            raise HTTPException(404, "Not found")
        data = body.model_dump(exclude_unset=True)
        if "stage" in data:
            if data["stage"] not in OPP_STAGES:
                raise HTTPException(400, "Unknown stage")
            if data["stage"] == "won" and not o.won_at:
                o.won_at = ho.now_iso()
            a = db.get(HoaAssociation, o.association_id)
            if a is not None:
                a.status = data["stage"]
        link = data.pop("add_link", None)
        if link:
            o.links_json = json.dumps(_j(o.links_json, []) + [link])
        for k, v in data.items():
            setattr(o, k, v)
        o.updated_at = ho.now_iso()
        db.commit()
        return _opp(o)
    finally:
        db.close()


# ── Activity, inbound, audit ─────────────────────────────────────────────

def _event(e: HoaOutreachEvent) -> dict:
    return _cols(e, ["id", "contact_id", "campaign_key", "campaign_version", "step", "status", "scheduled_for",
                     "sent_at", "subject", "provider", "provider_message_id", "delivery_status", "reply_at",
                     "opt_out_at", "reason", "attempts"])


@router.get("/activity")
def activity(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        contacts = {c.id: c for c in db.query(HoaContact).filter(HoaContact.id.in_(db.query(HoaEnrollment.contact_id)))}
        return {
            "caps": ho.daily_caps(db),
            "today": {k: v for k, v in ho.day_counts(db, datetime.now(timezone.utc).astimezone(ho.HOUSTON).date().isoformat()).items() if k != "contacts"},
            "enrollments": [{**_cols(e, ["id", "contact_id", "campaign_key", "campaign_version", "status", "stop_reason", "enrolled_at", "approved_by", "batch_id"]),
                             "contact": (contacts[e.contact_id].name or contacts[e.contact_id].email) if e.contact_id in contacts else ""}
                            for e in db.query(HoaEnrollment).order_by(HoaEnrollment.enrolled_at.desc()).limit(200)],
            "events": [_event(e) for e in db.query(HoaOutreachEvent).order_by(HoaOutreachEvent.scheduled_for.desc()).limit(300)],
            "inbound": [_cols(i, ["id", "email_norm", "contact_id", "kind", "sentiment", "detail", "received_at", "handled_by"])
                        for i in db.query(HoaInboundEvent).order_by(HoaInboundEvent.received_at.desc()).limit(200)],
        }
    finally:
        db.close()


class InboundIn(BaseModel):
    email: str
    kind: str
    detail: str = ""
    sentiment: str = ""   # replies: positive | negative | neutral | unknown


@router.post("/inbound")
def log_inbound(body: InboundIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        try:
            if body.sentiment and body.sentiment not in ("positive", "negative", "neutral", "unknown"):
                raise ValueError(body.sentiment)
            return ho.record_inbound(db, body.email, body.kind, detail=body.detail, sentiment=body.sentiment, by=_who(user))
        except ValueError:
            raise HTTPException(400, "Unknown kind")
    finally:
        db.close()


@router.get("/imports")
def imports(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [{**_cols(r, ["id", "kind", "dry_run", "source", "source_date", "started_at", "finished_at", "notes", "run_by"]),
                 "counts": _j(r.counts_json, {})}
                for r in db.query(HoaImportRun).order_by(HoaImportRun.started_at.desc()).limit(50)]
    finally:
        db.close()


@router.get("/side-research")
def side_research(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [{**_cols(s, ["id", "kind", "name", "note", "historical_amount_cents", "status"]),
                 "source_urls": _j(s.source_urls_json, [])} for s in db.query(HoaSideResearch)]
    finally:
        db.close()


@router.get("/drafts")
def drafts(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [{**_cols(d, ["id", "contact_id", "association_id", "subject", "body", "notes", "status"]),
                 "evidence": _j(d.evidence_json, [])} for d in db.query(HoaDraft)]
    finally:
        db.close()


@router.get("/suppressions")
def suppressions(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return [_cols(s, ["email_norm", "reason", "source", "created_at"]) for s in db.query(HoaSuppression).order_by(HoaSuppression.created_at.desc())]
    finally:
        db.close()


class SuppressIn(BaseModel):
    email: str
    reason: str = "do_not_contact"


@router.post("/suppressions")
def add_suppression(body: SuppressIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return ho.record_inbound(db, body.email, "do_not_contact", detail=f"added by {_who(user)}", by=_who(user))
    finally:
        db.close()



# ── Phase 2 (2026-12-21): client review, readiness, discovery, coverage ──
# Admin only for anything that changes a decision. Secrets are never
# returned: readiness lists missing environment variable NAMES only.

from services import hoa_clients, hoa_discovery as disc  # noqa: E402
from services.hoa_transport import READINESS_ITEMS, readiness as _readiness  # noqa: E402


class WatchIn(BaseModel):
    terms: list[str]


class ClientReviewIn(BaseModel):
    status: str
    reason: str
    lead_id: str = ""
    opportunity_id: str = ""
    relation: str = ""
    evidence: str = ""


@router.get("/clients/review")
def client_review(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return hoa_clients.review_report(db)
    finally:
        db.close()


@router.put("/clients/watch-terms")
def put_watch_terms(body: WatchIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"terms": hoa_clients.set_watch_terms(db, body.terms, by=_who(user))}
    finally:
        db.close()


class ClientMgmtIn(BaseModel):
    names: list[str] = []
    domains: list[str] = []


@router.get("/clients/mgmt")
def get_client_mgmt(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return hoa_clients.client_mgmt(db)
    finally:
        db.close()


@router.put("/clients/mgmt")
def put_client_mgmt(body: ClientMgmtIn, user: dict = Depends(require_admin)):
    """Management companies that are clients: their contacts are never
    cold-emailed. Re-screens right away so nothing waits on the next run."""
    db = get_db()
    try:
        out = hoa_clients.set_client_mgmt(db, body.names, body.domains, by=_who(user))
        from services import hoa_eligibility as el
        el.screen_all(db, by=_who(user))
        return out
    finally:
        db.close()


@router.post("/clients/apply-holds")
def apply_client_holds(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return hoa_clients.apply_holds(db, by=_who(user))
    finally:
        db.close()


@router.post("/clients/{group_id}/review")
def review_client(group_id: str, body: ClientReviewIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        m = hoa_clients.review(db, group_id, by=_who(user), status=body.status, reason=body.reason,
                               lead_id=body.lead_id, opportunity_id=body.opportunity_id, relation=body.relation,
                               evidence=body.evidence)
        return {"group": m.association_group_id, "status": m.status, "reviewed_by": m.reviewed_by}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


@router.get("/coverage")
def get_coverage(user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return disc.coverage(db)
    finally:
        db.close()


@router.get("/pilot-preview")
def get_pilot_preview(size: int = 15, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return ho.pilot_preview(db, size=size)
    finally:
        db.close()


class ReadinessIn(BaseModel):
    confirmation: str
    note: str


@router.get("/readiness")
def get_readiness(user: dict = Depends(require_admin)):
    db = get_db()
    try:
        r = _readiness(db)
        from services import hoa_unsubscribe
        return {**r, "unsubscribe_configured": hoa_unsubscribe.configured(), "health_blocks": ho.health_blocks(db),
                "global_blocks": ho.global_blocks(db)}
    finally:
        db.close()


@router.put("/readiness/{item}")
def put_readiness(item: str, body: ReadinessIn, user: dict = Depends(require_admin)):
    """Record one tested readiness item. Typed confirmation required."""
    from database import SystemConfig
    if item not in READINESS_ITEMS:
        raise HTTPException(404, "unknown item")
    if body.confirmation != f"I tested {item}" or not body.note.strip():
        raise HTTPException(400, f'Type "I tested {item}" and say what you checked')
    db = get_db()
    try:
        row = db.get(SystemConfig, "hoa_provider_readiness")
        cur = json.loads(row.value) if row is not None and row.value else {}
        cur[item] = f"{_who(user)} · {datetime.now(timezone.utc).date().isoformat()} · {body.note.strip()[:300]}"
        if row is None:
            db.add(SystemConfig(key="hoa_provider_readiness", value=json.dumps(cur), updated_at=ho.now_iso()))
        else:
            row.value, row.updated_at = json.dumps(cur), ho.now_iso()
        el.audit(db, _who(user), "readiness_item", item, note=body.note[:300])
        db.commit()
        return _readiness(db)
    finally:
        db.close()


class SettleIn(BaseModel):
    outcome: str
    note: str


@router.post("/sends/{event_id}/settle")
def settle_send(event_id: str, body: SettleIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        ev = ho.settle_uncertain(db, event_id, by=_who(user), outcome=body.outcome, note=body.note)
        return {"id": ev.id, "status": ev.status}
    except ho.Blocked as e:
        raise HTTPException(400, "; ".join(e.reasons))
    finally:
        db.close()


class ValidationIn(BaseModel):
    state: str
    source: str


@router.post("/contacts/{cid}/mailbox-validation")
def set_mailbox_validation(cid: str, body: ValidationIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        c = disc.set_validation(db, cid, body.state, by=_who(user), source=body.source)
        return {"id": c.id, "mailbox_validation": c.mailbox_validation, "eligibility": c.eligibility}
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


class SourceIn(BaseModel):
    name: str
    adapter: str
    url_prefix: str
    start_urls: list[str]
    purpose: str
    terms_url: str = ""
    constraints: str = ""
    org_id: str = ""
    association_id: str = ""


class SourceDecisionIn(BaseModel):
    approve: bool
    terms_evidence: str = ""
    robots_checked_at: str = ""
    note: str = ""


def _src(s) -> dict:
    return {k: getattr(s, k) for k in ("id", "name", "adapter", "host", "url_prefix", "purpose", "terms_url",
                                       "terms_evidence", "robots_checked_at", "constraints", "status", "approved_by",
                                       "approved_at", "check_date", "org_id", "association_id")} | {
        "start_urls": json.loads(s.start_urls_json or "[]")}


@router.get("/discovery/sources")
def list_sources(user: dict = Depends(_hoa)):
    from hoa_models import HoaDiscoverySource
    db = get_db()
    try:
        return {"sources": [_src(s) for s in db.query(HoaDiscoverySource).order_by(HoaDiscoverySource.created_at)],
                "live_fetch_enabled": disc.live_fetch_enabled(db)}
    finally:
        db.close()


@router.post("/discovery/sources")
def propose_source(body: SourceIn, user: dict = Depends(_hoa)):
    db = get_db()
    try:
        return _src(disc.propose_source(db, by=_who(user), **body.model_dump()))
    except disc.SourceNotAllowed as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


@router.post("/discovery/sources/{sid}/decide")
def decide_source(sid: str, body: SourceDecisionIn, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return _src(disc.decide_source(db, sid, by=_who(user), approve=body.approve, terms_evidence=body.terms_evidence,
                                       robots_checked_at=body.robots_checked_at, note=body.note))
    except disc.SourceNotAllowed as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


@router.post("/discovery/sources/{sid}/enqueue")
def enqueue_source(sid: str, user: dict = Depends(require_admin)):
    db = get_db()
    try:
        return {"queued": disc.enqueue(db, sid, by=_who(user))}
    except disc.SourceNotAllowed as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


@router.post("/discovery/run")
def run_discovery(budget: int = 5, user: dict = Depends(require_admin)):
    """Reads approved sources only, and only once live fetching is approved."""
    db = get_db()
    try:
        try:
            fetcher = disc.LiveFetcher(db)
        except disc.SourceNotAllowed as e:
            raise HTTPException(409, str(e))
        return disc.run_queue(db, fetcher, budget=max(1, min(budget, 20)), by=_who(user))
    finally:
        db.close()


# ── Phase 3 (2026-12-22): Bulko relay, reply mailbox, verification ───────
# Admin only. None of these send mail. Bulko calls use the READ-ONLY key,
# except validation/run, which needs Alan's written approval and a cap.

@router.get("/provider/status")
def provider_status(user: dict = Depends(require_admin)):
    from services import hoa_bulko, hoa_replies
    db = get_db()
    try:
        mb = hoa_replies.mailbox_from_env()
        return {**hoa_bulko.status(db), "reply_source": mb.name, "reply_source_configured": mb.configured,
                "reply_fresh": hoa_replies.inbound_fresh(db)}
    finally:
        db.close()


@router.post("/provider/smtp-health")
def smtp_health(user: dict = Depends(require_admin)):
    """Connect + TLS + login, no message. For the health_check_passed item."""
    from services.hoa_transport import SmtpRelayTransport
    t = SmtpRelayTransport.from_env()
    if not t.configured:
        raise HTTPException(409, "SMTP settings are not all set on the server")
    ok, why = t.health_check()
    return {"ok": ok, "detail": why, "host": t.host, "port": t.port, "tls": t.tls}


@router.post("/provider/sync")
def provider_sync(user: dict = Depends(require_admin)):
    """Read Bulko's event log + suppression list into ours (one way)."""
    from services import hoa_bulko, hoa_worker
    api = hoa_worker.provider_api()
    if api is None:
        raise HTTPException(409, "Bulko is not the configured provider or HOA_BULKO_API_KEY is not set")
    db = get_db()
    try:
        try:
            return {"events": hoa_bulko.poll_events(db, api), "uncertain": hoa_bulko.annotate_uncertain(db, api),
                    "suppressions": hoa_bulko.pull_suppressions(db, api, by=_who(user))}
        except hoa_bulko.BulkoError as e:
            raise HTTPException(502, f"Bulko said {e.code or e.status}")
    finally:
        db.close()


@router.post("/inbound/poll")
def inbound_poll(user: dict = Depends(require_admin)):
    """Read the reply mailbox once (read-only). For reply_mailbox_ingest_tested."""
    from services import hoa_replies
    db = get_db()
    try:
        return hoa_replies.ingest(db, hoa_replies.mailbox_from_env())
    finally:
        db.close()


class ValidationApprovalIn(BaseModel):
    confirmation: str
    max_checks: int
    note: str


@router.put("/validation/approval")
def put_validation_approval(body: ValidationApprovalIn, user: dict = Depends(require_admin)):
    """Alan's written OK to send contact emails to Bulko's verifier, capped."""
    from services import hoa_bulko
    want = f"I approve checking up to {body.max_checks} HOA emails with Bulko"
    if body.confirmation != want:
        raise HTTPException(400, f'Type "{want}" and add a note')
    db = get_db()
    try:
        return hoa_bulko.set_approval(db, by=_who(user), max_checks=body.max_checks, note=body.note)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        db.close()


class OwnerTestIn(BaseModel):
    to: str
    campaign_key: str = "A_community_manager"
    step: int = 1
    confirmation: str


@router.post("/owner-test/send")
def post_owner_test(body: OwnerTestIn, user: dict = Depends(require_admin)):
    """One real campaign email to an owner test address (HOA_TEST_RECIPIENTS on
    the server), with the campaign still off. For the launch tests only."""
    from services import hoa_owner_test as ot
    want = f"Send one HOA test email to {body.to.strip().lower()}"
    if body.confirmation.strip() != want:
        raise HTTPException(400, f'Type "{want}"')
    db = get_db()
    try:
        return ot.send(db, body.to, by=_who(user), campaign_key=body.campaign_key, step=body.step)
    except ot.OwnerTestRefused as e:
        raise HTTPException(409, str(e))
    finally:
        db.close()


@router.get("/validation/plan")
def get_validation_plan(user: dict = Depends(require_admin)):
    """Free: who the next approved check run would send to Bulko, and the most
    credits it could use. Calls nothing outside."""
    db = get_db()
    try:
        return disc.validation_plan(db)
    finally:
        db.close()


@router.post("/validation/run")
def run_validation(limit: int = 10, user: dict = Depends(require_admin)):
    from services import hoa_bulko
    db = get_db()
    try:
        from services import hoa_pipeline as pl
        if not pl.verify_live(db) or pl.halted(db):
            raise HTTPException(409, pl.halted(db) or "live verification is off (Sourcing tab, needs Alan's typed approval)")
        v = hoa_bulko.BulkoVerifier(db)
        if not v.configured:
            raise HTTPException(409, "needs HOA_BULKO_VERIFY_API_KEY on the server and a written approval with a cap")
        return disc.validate_pending(db, v, limit=max(1, min(limit, 100)), by=_who(user))
    finally:
        db.close()


# ── Sourcing pipeline (handoff 2026-12-25): review, verification ledger ──
# Every route here is admin-only. None sends email, enrolls anyone or buys
# credits; the one provider call (submit/poll/reconcile) needs live
# verification turned on with Alan's typed sentence.
from fastapi.responses import PlainTextResponse  # noqa: E402

from services import hoa_pipeline as pl  # noqa: E402


def _pl(fn):
    db = get_db()
    try:
        return fn(db)
    except pl.PipelineBlocked as e:
        db.rollback()
        raise HTTPException(409, "; ".join(e.reasons))
    finally:
        db.close()


def _verify_api():
    from services.hoa_bulko import BulkoApi
    from services.hoa_transport import env
    key = env("HOA_BULKO_VERIFY_API_KEY")
    return BulkoApi(key) if key else None


@router.get("/sourcing")
def get_sourcing(user: dict = Depends(require_admin)):
    """Funnel, flags, policy and one row per contact with why it is there."""
    return _pl(pl.overview)


class ReviewDecisionIn(BaseModel):
    decision: str
    reason: str
    inbox_reason: str = ""
    source_url: str = ""
    source_checked_at: str = ""


@router.post("/sourcing/contacts/{cid}/review")
def post_review(cid: str, body: ReviewDecisionIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.review_contact(db, cid, by=_who(user), decision=body.decision, reason=body.reason,
                                            inbox_reason=body.inbox_reason, source_url=body.source_url,
                                            source_checked_at=body.source_checked_at))


@router.get("/sourcing/verify/plan")
def get_verify_plan(user: dict = Depends(require_admin)):
    return _pl(pl.verify_plan)


@router.get("/sourcing/verify/jobs")
def get_verify_jobs(user: dict = Depends(require_admin)):
    return _pl(pl.jobs)


class VerifyJobIn(BaseModel):
    contact_ids: list[str]
    credit_cap: int
    note: str = ""
    reverify_ids: list[str] = []


@router.post("/sourcing/verify/jobs")
def post_verify_job(body: VerifyJobIn, user: dict = Depends(require_admin)):
    """Authorize a job (no provider call). The same addresses again return the
    existing job."""
    def run(db):
        j, created = pl.create_job(db, body.contact_ids, by=_who(user), credit_cap=body.credit_cap, note=body.note,
                                   reverify_ids=body.reverify_ids)
        return {"job_id": j.id, "created": created, "status": j.status, "members": j.member_count}
    return _pl(run)


@router.get("/sourcing/verify/jobs/{jid}/upload.csv", response_class=PlainTextResponse)
def get_verify_upload(jid: str, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.job_emails_csv(db, jid))


class ManualSubmittedIn(BaseModel):
    provider_job_id: str


@router.post("/sourcing/verify/jobs/{jid}/manual-submitted")
def post_manual_submitted(jid: str, body: ManualSubmittedIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: {"status": pl.mark_manual_submitted(db, jid, by=_who(user),
                                                              provider_job_id=body.provider_job_id).status})


class ResultsCsvIn(BaseModel):
    csv: str
    provider_job_id: str = ""


@router.post("/sourcing/verify/jobs/{jid}/results-csv")
def post_results_csv(jid: str, body: ResultsCsvIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.import_results_csv(db, jid, body.csv, by=_who(user),
                                                provider_job_id=body.provider_job_id))


class ReasonIn(BaseModel):
    reason: str = ""


@router.post("/sourcing/verify/jobs/{jid}/cancel")
def post_cancel_job(jid: str, body: ReasonIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: {"status": pl.cancel_job(db, jid, by=_who(user), reason=body.reason).status})


@router.post("/sourcing/verify/jobs/{jid}/submit")
def post_submit_job(jid: str, user: dict = Depends(require_admin)):
    return _pl(lambda db: {"status": pl.submit_job(db, jid, _verify_api(), by=_who(user)).status})


@router.post("/sourcing/verify/jobs/{jid}/poll")
def post_poll_job(jid: str, user: dict = Depends(require_admin)):
    def run(db):
        if not pl.verify_live(db):
            raise pl.PipelineBlocked("live verification is off")
        return pl.poll_job(db, jid, _verify_api(), by=_who(user))
    return _pl(run)


@router.post("/sourcing/verify/jobs/{jid}/reconcile")
def post_reconcile_job(jid: str, user: dict = Depends(require_admin)):
    def run(db):
        if not pl.verify_live(db):
            raise pl.PipelineBlocked("live verification is off")
        return {"status": pl.reconcile_job(db, jid, _verify_api(), by=_who(user)).status}
    return _pl(run)


class CandidatesIn(BaseModel):
    rows: list[dict]
    apply: bool = False


@router.post("/sourcing/candidates")
def post_candidates(body: CandidatesIn, user: dict = Depends(require_admin)):
    """Dry run by default: every row gets a decision and a reason."""
    if len(body.rows) > 200:
        raise HTTPException(400, "at most 200 rows at a time")
    return _pl(lambda db: pl.import_candidates(db, body.rows, by=_who(user), apply=body.apply))


class PolicyIn(BaseModel):
    changes: dict


@router.put("/sourcing/policy")
def put_policy(body: PolicyIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.set_policy(db, body.changes, by=_who(user)))


class KillIn(BaseModel):
    on: bool
    reason: str = ""


@router.post("/sourcing/kill")
def post_kill(body: KillIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.set_kill(db, body.on, by=_who(user), reason=body.reason))


class LiveIn(BaseModel):
    on: bool
    confirm: str = ""


@router.post("/sourcing/verify-live")
def post_verify_live(body: LiveIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.set_verify_live(db, body.on, by=_who(user), confirm=body.confirm))


class PilotMinIn(BaseModel):
    value: int
    confirm: str
    note: str = ""


@router.get("/sourcing/pilot-minimum")
def get_pilot_minimum(user: dict = Depends(require_admin)):
    """What a smaller pilot (e.g. six) still needs. Changes nothing."""
    return _pl(pl.pilot_minimum_readiness)


@router.post("/sourcing/pilot-minimum")
def post_pilot_minimum(body: PilotMinIn, user: dict = Depends(require_admin)):
    return _pl(lambda db: pl.set_pilot_minimum(db, body.value, by=_who(user), confirm=body.confirm, note=body.note))
