"""Existing-client protection for HOA outreach (Phase 2A, 2026-12-21).

The registry used to mark a client by a name keyword. That was wrong both
ways: it held look-alike associations that are not clients and missed the
real client, whose registry name differs. Now:

  * A client is an explicit row in hoa_client_mappings, keyed by the stable
    registry association_group_id, with a durable link to the project record
    (a lead id or an HOA opportunity id) and evidence. Only a person makes it
    `confirmed_client`.
  * Watch terms (kept in config, never in this public code) only PROPOSE
    matches. Every proposed match is HELD (`possible`) until reviewed. Two
    different names (e.g. "X Forest" vs "Xforest") are never assumed to be the
    same association, and related entities (a townhome association with the
    same stem) are held separately, never merged.
  * Legacy keyword holds stay held until a person reviews them.
  * Releasing a hold (`not_client`) needs a reviewer and a reason.

The report is read-only. apply_holds() writes holds only; it never releases.
"""
from __future__ import annotations

import json
import re
import uuid
from collections import defaultdict

from database import SystemConfig
from hoa_models import HoaAssociation, HoaClientMapping, HoaContactLink, HoaEnrollment
from services.hoa_eligibility import audit, now_iso

WATCH_KEY = "hoa_client_watch_terms"       # JSON list of name stems (private, per install)
HOLD_STATUSES = ("possible", "confirmed_client", "related_entity_held")
STATUSES = HOLD_STATUSES + ("not_client",)
LEGACY_PRIORITY = "existing_client_check"
_SUFFIX = re.compile(r"\b(inc|incorporated|corp|corporation|llc|the|of|association|assoc|assn|homeowners?|home owners|"
                     r"owners|property|poa|hoa|community|civic|maintenance|fund|residential|section|dba)\b")


def _norm(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def stem(name: str) -> str:
    """The distinctive part of a name: legal words dropped."""
    return re.sub(r"\s+", " ", _SUFFIX.sub(" ", _norm(name))).strip()


def watch_terms(db) -> list[str]:
    row = db.get(SystemConfig, WATCH_KEY)
    try:
        terms = json.loads(row.value) if row is not None and row.value else []
    except ValueError:
        terms = []
    return [_norm(t) for t in terms if _norm(t)]


# Management companies that already work with us (2026-12-22). Kept in
# config, never in this public code: {"names": [...], "domains": [...]}.
# A contact at one of these domains, or at a company whose name matches one
# exactly, is never cold-emailed and never sent to a paid check. A company
# whose name only partly matches is held until a person reviews it.
MGMT_KEY = "hoa_client_mgmt"


def _domain(d: str) -> str:
    d = (d or "").strip().lower().lstrip("@")
    return d[4:] if d.startswith("www.") else d


def client_mgmt(db) -> dict:
    row = db.get(SystemConfig, MGMT_KEY)
    try:
        d = json.loads(row.value) if row is not None and row.value else {}
    except ValueError:
        d = {}
    return {"set": row is not None,
            "names": sorted({stem(n) for n in d.get("names", []) if stem(n)}),
            "domains": sorted({_domain(x) for x in d.get("domains", []) if _domain(x)})}


def set_client_mgmt(db, names: list[str], domains: list[str], *, by: str) -> dict:
    clean = {"names": sorted({(n or "").strip() for n in names if stem(n or "")}),
             "domains": sorted({_domain(x) for x in domains if _domain(x)})}
    row = db.get(SystemConfig, MGMT_KEY)
    if row is None:
        db.add(SystemConfig(key=MGMT_KEY, value=json.dumps(clean), updated_at=now_iso()))
    else:
        row.value, row.updated_at = json.dumps(clean), now_iso()
    audit(db, by, "client_mgmt", "", names=len(clean["names"]), domains=len(clean["domains"]))
    db.commit()
    return client_mgmt(db)


def mgmt_match(cfg: dict, org_name: str, email: str) -> str:
    """'client' (exclude), 'review' (hold for a person) or ''."""
    dom = _domain((email or "").rsplit("@", 1)[-1]) if "@" in (email or "") else ""
    if dom and any(dom == d or dom.endswith("." + d) for d in cfg.get("domains", [])):
        return "client"
    s = stem(org_name or "")
    if not s:
        return ""
    words = set(s.split())
    for n in cfg.get("names", []):
        if s == n:
            return "client"
        first = n.split()[0]
        if first in words:          # shares the distinctive word: maybe the same company
            return "review"
    return ""


def set_watch_terms(db, terms: list[str], *, by: str) -> list[str]:
    clean = sorted({_norm(t) for t in terms if _norm(t)})
    row = db.get(SystemConfig, WATCH_KEY)
    if row is None:
        db.add(SystemConfig(key=WATCH_KEY, value=json.dumps(clean), updated_at=now_iso()))
    else:
        row.value, row.updated_at = json.dumps(clean), now_iso()
    audit(db, by, "client_watch_terms", "", count=len(clean))
    db.commit()
    return clean


def term_match(term: str, name: str) -> str:
    """'' | 'phrase' (the whole term appears as words) | 'compact' (it appears
    only when spaces are ignored: a DIFFERENT spelling, always ambiguous)."""
    n = _norm(name)
    t = _norm(term)
    if not t or not n:
        return ""
    if re.search(rf"(^| ){re.escape(t)}( |$)", n):
        return "phrase"
    # Spaces ignored, but only from the start of a word: "Elm Forest" and
    # "Elmforest" resemble each other; "Brookelm Forest" does not.
    words, tc = n.split(" "), t.replace(" ", "")
    if any("".join(words[i:]).startswith(tc) for i in range(len(words))):
        return "compact"
    return ""


def mappings_by_group(db) -> dict[str, HoaClientMapping]:
    """The newest mapping per group (one decision per group)."""
    out: dict[str, HoaClientMapping] = {}
    for m in db.query(HoaClientMapping).order_by(HoaClientMapping.updated_at).all():
        out[m.association_group_id] = m
    return out


def client_state(db) -> dict[str, str]:
    """association_id -> mapping status, for every association a mapping covers."""
    groups = mappings_by_group(db)
    if not groups:
        return {}
    out = {}
    for a in db.query(HoaAssociation).filter(HoaAssociation.association_group_id.in_(list(groups))):
        out[a.id] = groups[a.association_group_id].status
    return out


# ── Review report (read-only) ────────────────────────────────────────────

def review_report(db, terms: list[str] | None = None) -> dict:
    """Every association that a watch term, a legacy keyword hold or an
    existing mapping touches, with the reason, the ambiguity and the
    proposed status. Writes nothing."""
    terms = [_norm(t) for t in (terms if terms is not None else watch_terms(db)) if _norm(t)]
    maps = mappings_by_group(db)
    rows, by_term = [], defaultdict(list)
    for a in db.query(HoaAssociation).all():
        reasons, kinds = [], set()
        for t in terms:
            k = term_match(t, a.legal_name)
            if k:
                reasons.append(f"name {'contains' if k == 'phrase' else 'resembles (spaces ignored)'} watch term '{t}'")
                kinds.add(k)
                by_term[t].append(a.id)
        legacy = a.priority == LEGACY_PRIORITY or (a.existing_client and a.marker == "existing_customer")
        if legacy:
            reasons.append("held by the old name-keyword rule (not evidence of a client)")
        m = maps.get(a.association_group_id)
        if not reasons and m is None:
            continue
        rows.append({"association_id": a.id, "association_group_id": a.association_group_id,
                     "legal_name": a.legal_name, "city": a.city, "county": a.county, "stem": stem(a.legal_name),
                     "reasons": reasons, "match_kinds": sorted(kinds), "legacy_hold": bool(legacy),
                     "mapping_status": m.status if m else "", "mapping_relation": m.relation if m else "",
                     "linked_lead_id": m.lead_id if m else "", "reviewed_by": m.reviewed_by if m else ""})
    # Ambiguity: the same term hitting several groups, a compact-only hit, or
    # several entities sharing a stem in one city (e.g. community + townhomes).
    stems_city = defaultdict(list)
    for r in rows:
        stems_city[(r["stem"].split(" ")[0] if r["stem"] else "", (r["city"] or "").lower())].append(r["association_id"])
    for r in rows:
        amb = []
        if "compact" in r["match_kinds"]:
            amb.append("different spelling: do not assume the same association")
        hits = [t for t in terms if r["association_id"] in by_term[t]]
        if any(len(by_term[t]) > 1 for t in hits):
            amb.append("this watch term matches more than one registry group")
        sib = stems_city[(r["stem"].split(" ")[0] if r["stem"] else "", (r["city"] or "").lower())]
        if len(sib) > 1:
            amb.append("another entity with a similar name in the same city (possible related entity, kept separate)")
        r["ambiguity"] = amb
        if r["mapping_status"]:
            r["proposed_status"] = r["mapping_status"]
        elif r["legacy_hold"] and not r["match_kinds"]:
            r["proposed_status"] = "possible"            # keep the old hold until a person reviews it
        elif "phrase" in r["match_kinds"] and not amb:
            r["proposed_status"] = "possible"            # still held: only a person confirms a client
        else:
            r["proposed_status"] = "related_entity_held" if sib and len(sib) > 1 else "possible"
        r["action_needed"] = ("none (reviewed)" if r["reviewed_by"] else
                              "Confirm client (link the project record) or mark not a client with a reason")
    rows.sort(key=lambda r: (r["legal_name"] or "").lower())
    return {"watch_terms": terms, "groups": len({r["association_group_id"] for r in rows}), "rows": rows,
            "note": "Read-only. Nothing is merged; every row stays held until reviewed."}


# ── Writes ───────────────────────────────────────────────────────────────

def _upsert(db, group_id: str, **fields) -> HoaClientMapping:
    m = mappings_by_group(db).get(group_id)
    ts = now_iso()
    if m is None:
        m = HoaClientMapping(id=str(uuid.uuid4()), association_group_id=group_id, created_at=ts)
        db.add(m)
    for k, v in fields.items():
        setattr(m, k, v)
    m.updated_at = ts
    return m


def apply_holds(db, *, by: str, terms: list[str] | None = None, commit: bool = True) -> dict:
    """Hold every proposed match (never release one). Existing reviewed
    decisions are kept. Pending steps for newly held groups stop."""
    rep = review_report(db, terms)
    maps = mappings_by_group(db)
    added = 0
    for r in rep["rows"]:
        if r["association_group_id"] in maps:
            continue
        _upsert(db, r["association_group_id"], association_id=r["association_id"], status=r["proposed_status"],
                relation="related_entity" if r["proposed_status"] == "related_entity_held" else "",
                matched_by="legacy_keyword" if r["legacy_hold"] and not r["match_kinds"] else "watch_term",
                match_term=", ".join(t for t in rep["watch_terms"] if term_match(t, r["legal_name"])),
                reason="; ".join(r["reasons"]), ambiguity="; ".join(r["ambiguity"]))
        added += 1
    db.flush()
    stopped = sync_associations(db, by=by)
    audit(db, by, "client_holds", "", added=added, stopped=stopped)
    db.commit() if commit else db.flush()
    return {"mappings_added": added, "enrollments_stopped": stopped, "rows": len(rep["rows"])}


def review(db, association_group_id: str, *, by: str, status: str, reason: str, lead_id: str = "",
           opportunity_id: str = "", relation: str = "", evidence: str = "") -> HoaClientMapping:
    """A person's decision. Confirming a client needs a linked record;
    releasing a hold needs a reason. Look-alike groups are decided one by one."""
    if status not in STATUSES:
        raise ValueError("unknown status")
    if not (by or "").strip() or not (reason or "").strip():
        raise ValueError("a reviewer and a reason are required")
    if status == "confirmed_client" and not (lead_id or opportunity_id or evidence):
        raise ValueError("link the project record (lead or opportunity) or give evidence")
    a = db.query(HoaAssociation).filter(HoaAssociation.association_group_id == association_group_id).first()
    if a is None:
        raise ValueError("no such association group")
    m = _upsert(db, association_group_id, association_id=a.id, status=status, reason=reason, lead_id=lead_id,
                opportunity_id=opportunity_id, relation=relation or ("current_project" if status == "confirmed_client" else ""),
                evidence=evidence, matched_by=mappings_by_group(db).get(association_group_id).matched_by
                if association_group_id in mappings_by_group(db) else "manual",
                reviewed_by=by, reviewed_at=now_iso())
    db.flush()
    stopped = sync_associations(db, by=by)
    audit(db, by, "client_review", association_group_id, status=status, reason=reason, lead_id=lead_id,
          opportunity_id=opportunity_id, stopped=stopped)
    db.commit()
    return m


def sync_associations(db, *, by: str) -> int:
    """Copy mapping decisions onto the associations; stop any pending steps
    for a held group. Returns enrollments stopped."""
    from services.hoa_outreach import _stop
    groups = mappings_by_group(db)
    stopped = 0
    if not groups:
        return 0
    held_ids = []
    for a in db.query(HoaAssociation).filter(HoaAssociation.association_group_id.in_(list(groups))):
        m = groups[a.association_group_id]
        if m.status == "confirmed_client":
            a.existing_client, a.marker, a.status = 1, "existing_customer", "held"
            a.hold_reason = "existing_client_confirmed"
            held_ids.append(a.id)
        elif m.status in ("possible", "related_entity_held"):
            if a.marker not in ("existing_customer",) or not m.reviewed_by:
                a.marker = a.marker if a.marker == "existing_customer" else "client_review"
            if a.status in ("imported", "contact_discovery", "eligibility_checked", "eligible", "held",
                            "approved_batch", "outreach"):
                a.status = "held"
            a.hold_reason = "possible_existing_client_review"
            held_ids.append(a.id)
        elif m.status == "not_client" and m.reviewed_by:
            # Released by a person: clear only what client matching set.
            if a.marker in ("existing_customer", "client_review"):
                a.marker = ""
            a.existing_client = 0
            if a.priority == LEGACY_PRIORITY:
                a.priority = "P1_core_city" if a.county else "P3_geography_review"
            if a.hold_reason in ("existing_client_check", "possible_existing_client_review", "existing_client_confirmed"):
                a.hold_reason, a.status = "", "imported"
        a.updated_at = now_iso()
    if held_ids:
        linked = {l.contact_id for l in db.query(HoaContactLink).filter(HoaContactLink.association_id.in_(held_ids))}
        for e in db.query(HoaEnrollment).filter(HoaEnrollment.status.in_(("active", "paused"))).all():
            if e.association_id in held_ids or (e.campaign_key == "A_community_manager" and e.contact_id in linked):
                _stop(db, e, "existing client or possible client under review")
                stopped += 1
    return stopped
