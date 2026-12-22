"""Import the HOA registry and the researched seeds into the HOA tables
(brief 2026-12-19 §3). Safe to run again and again: every row has a stable
key (certificate hash, normalized email, normalized company name, seed id),
so a second run updates "last seen" and adds nothing.

Rules this file keeps:
  - Source records are kept exactly as the source gave them. Research lands
    on the association, and a disagreement is flagged, never overwritten.
  - A pilot certificate missing from the newest export stays, marked
    historical, with a review task. Nothing is dropped or merged by itself.
  - Same name + city is a provisional group, flagged for a person to confirm.
  - Every contact starts unverified, no consent, not approved, on hold.
  - Routing mailboxes (webmaster, service desk, customer service, payments,
    compliance, certificate inboxes) are marked routing_only: never sendable.
  - No address is ever made up; contacts without one are kept without one.

The seed files hold real people's work contact details, so they live in
private storage (never in this public repo); `parse_matrix` reads them.
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import func

from database import Contact, Lead
from hoa_models import (
    HoaAssociation, HoaContact, HoaContactLink, HoaDraft, HoaImportRun, HoaMgmtOrg,
    HoaSideResearch, HoaSourceRecord, HoaTask,
)
from services import hoa_registry as reg

logger = logging.getLogger(__name__)

PILOT_FIELDS = [
    "record_id", "association_group_id", "association_name", "city_reported", "county_reported",
    "zip_reported", "certificate_url", "management_company", "contact_name", "contact_role",
    "professional_email", "professional_phone", "contact_source_type", "contact_source_url",
    "qualification_tier", "wood_fence_fit", "fence_ownership", "fence_evidence_note",
    "fence_evidence_urls", "channel_type", "next_action",
]
MGMT_FIELDS = ["prospect_id", "priority", "company", "first_name", "last_name", "role", "email", "phone", "market", "source_urls"]
SEED_SOURCE_DATE = "2026-12-18"

# Local parts that only route mail inside a company. Never sendable.
ROUTING_WORDS = (
    "webmaster", "servicedesk", "customerservice", "customer.service", "support", "billing", "payment",
    "payments", "accounting", "compliance", "legal", "managementcertificate", "noreply", "no-reply",
    "donotreply",
)
# Shared inboxes: sendable only with Alan's written reason, never automatic.
GENERIC_LOCALS = {"info", "contact", "contactus", "office", "hello", "smile", "team", "admin", "mail", "manager"}
GENERIC_ROLE_RE = re.compile(r"mailbox|routing|general company|team|office|service desk|association office", re.I)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _id() -> str:
    return str(uuid.uuid4())


def parse_matrix(text: str, expected_fields: list[str] | None = None) -> list[dict]:
    """JSON-lines matrix: first line is the header array, each next line an
    array in the same order. null/"" = unknown."""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = json.loads(lines[0])
    if expected_fields is not None and header != expected_fields:
        raise ValueError(f"Seed header changed: {header}")
    out = []
    for n, ln in enumerate(lines[1:], start=2):
        vals = json.loads(ln)
        if len(vals) != len(header):
            raise ValueError(f"Seed line {n} has {len(vals)} values, header has {len(header)}")
        out.append({k: (None if v == "" else v) for k, v in zip(header, vals)})
    return out


def norm_email(email) -> str | None:
    e = (email or "").strip().lower()
    return e or None


def org_key(name) -> str:
    return reg.norm(name)


def tier_of(qualification_tier) -> str:
    q = (qualification_tier or "").strip()
    if q.startswith("hold"):
        return "hold"
    return q[:1] if q[:1] in ("A", "B", "C") else ""


def mailbox_kind(email: str | None, role: str | None, channel_type: str | None, name: str | None) -> str:
    """named_person | generic | routing_only (see the lists above)."""
    if not email:
        return ""
    local = email.split("@")[0].lower()
    if channel_type == "routing_role_only" or any(w in local for w in ROUTING_WORDS):
        return "routing_only"
    tokens = set(re.split(r"[._+\-0-9]+", local)) | {local}
    if tokens & GENERIC_LOCALS or GENERIC_ROLE_RE.search(role or ""):
        return "generic"
    return "named_person" if (name or "").strip() else "generic"


def name_mismatch(email: str | None, first: str | None, last: str | None) -> bool:
    """True when a named person's address shares nothing with their name
    (e.g. a directory listing one person with someone else's mailbox)."""
    if not email or not (first or last):
        return False
    local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
    parts = [p for p in re.split(r"[^a-z]+", f"{first or ''} {last or ''}".lower()) if len(p) >= 3]
    if not parts:
        return False
    return not any(p in local or local.startswith(p[:1] + parts[-1][:4]) for p in parts)


def _clean_name(name: str | None) -> str:
    # "Maria Ropati (2024 listing)" -> "Maria Ropati"; the original stays on the link.
    return re.sub(r"\s*\(.*?\)\s*", " ", name or "").strip()


def _split(name: str) -> tuple[str, str]:
    parts = name.split()
    if not parts:
        return "", ""
    return parts[0], " ".join(parts[1:])


def _evidence_add(raw: str, item: dict) -> str:
    try:
        lst = json.loads(raw or "[]")
    except ValueError:
        lst = []
    key = (item.get("url"), item.get("note"), item.get("source"))
    if not any((e.get("url"), e.get("note"), e.get("source")) == key for e in lst):
        lst.append(item)
    return json.dumps(lst)


def _task(db, key: str, kind: str, title: str, **kw) -> bool:
    if db.query(HoaTask).filter(HoaTask.dedupe_key == key).first():
        return False
    db.add(HoaTask(id=_id(), dedupe_key=key, kind=kind, title=title, status="open", created_at=now_iso(), **kw))
    return True


_DRY_RUN_IDS: set[str] = set()


def _start_run(db, kind: str, source: str, source_date: str, dry_run: bool, run_by: str) -> HoaImportRun:
    if dry_run and db.query(HoaImportRun.id).filter(HoaImportRun.id.in_(list(_DRY_RUN_IDS))).first() is None:
        _DRY_RUN_IDS.clear()
    run = HoaImportRun(id=_id(), kind=kind, dry_run=1 if dry_run else 0, source=source,
                       source_date=source_date, started_at=now_iso(), run_by=run_by)
    db.add(run)
    if dry_run:
        _DRY_RUN_IDS.add(run.id)
    return run


def _finish(db, run: HoaImportRun, counts: dict, dry_run: bool) -> dict:
    """A real run commits. A dry run only flushes, so later steps of the same
    dry run see earlier ones (honest counts); end_dry_run() throws it all
    away and keeps just the audit rows."""
    run.finished_at = now_iso()
    run.counts_json = json.dumps(counts)
    if dry_run:
        db.flush()
    else:
        db.commit()
    return {"run_id": run.id, "dry_run": dry_run, **counts}


def end_dry_run(db) -> int:
    """Roll back everything a dry run wrote, then keep its audit rows."""
    keep = [dict(id=r.id, kind=r.kind, dry_run=1, source=r.source, source_date=r.source_date,
                 started_at=r.started_at, finished_at=r.finished_at, counts_json=r.counts_json, run_by=r.run_by,
                 notes="dry run: nothing else was written")
            for r in db.query(HoaImportRun).filter(HoaImportRun.id.in_(list(_DRY_RUN_IDS))).all()]
    _DRY_RUN_IDS.clear()
    db.rollback()
    for k in keep:
        db.add(HoaImportRun(**k))
    db.commit()
    return len(keep)


# ── Registry ─────────────────────────────────────────────────────────────

def _association_for_group(db, gid: str, first: dict, size: int, cache: dict) -> tuple[HoaAssociation, bool]:
    a = cache.get(gid)
    if a is None:
        a = db.query(HoaAssociation).filter(HoaAssociation.association_group_id == gid).first()
    created = False
    if a is None:
        held = first["priority"] in ("exclude_commercial_review", "existing_client_check")
        a = HoaAssociation(
            id=_id(), association_group_id=gid, legal_name=first["association_name"] or "",
            county=", ".join(first.get("matched_counties") or []) or (first.get("county_reported") or ""),
            city=first.get("city_reported") or "", geography_status=first["geography_status"],
            priority=first["priority"], dedupe_status="provisional_group" if size > 1 else "single",
            possible_duplicate_count=size, status="imported",
            marker={"exclude_commercial_review": "commercial_review", "existing_client_check": "existing_customer"}.get(first["priority"], ""),
            hold_reason="existing_client_check" if first["priority"] == "existing_client_check"
            else "commercial_review" if held else "research_hold",
            existing_client=1 if first["priority"] == "existing_client_check" else 0,
            created_at=now_iso(), updated_at=now_iso(),
        )
        db.add(a)
        created = True
    cache[gid] = a
    return a, created


def import_registry(db, rows: list[dict], summary: dict, *, dry_run: bool = True, run_by: str = "") -> dict:
    """Upsert every filtered registry row. Rows seen before get last_seen
    updated; rows we hold that this export no longer has are kept and
    flagged (never deleted)."""
    run = _start_run(db, "trec_registry", summary.get("source", reg.DATASET_PAGE), summary.get("as_of", ""), dry_run, run_by)
    counts = {"rows_in_export": len(rows), "source_records_new": 0, "source_records_seen_again": 0,
              "associations_new": 0, "provisional_groups_flagged": 0, "kept_not_in_latest_export": 0,
              "certificate_review_tasks": 0}
    existing = {r.id: r for r in db.query(HoaSourceRecord).all()}
    seen: set[str] = set()
    cache: dict[str, HoaAssociation] = {}
    ts = now_iso()
    for r in rows:
        rid = r["record_id"]
        seen.add(rid)
        size = int(r.get("possible_duplicate_group_size") or 1)
        a, created = _association_for_group(db, r["association_group_id"], r, size, cache)
        counts["associations_new"] += int(created)
        if size > 1 and a.dedupe_status == "single":
            a.dedupe_status = "provisional_group"
            a.possible_duplicate_count = size
        src = existing.get(rid)
        if src is None:
            db.add(HoaSourceRecord(
                id=rid, association_name=r["association_name"] or "", association_type=r.get("association_type") or "",
                county_reported=r.get("county_reported") or "", matched_counties_json=json.dumps(r.get("matched_counties") or []),
                city_reported=r.get("city_reported") or "", zip_reported=r.get("zip_reported") or "",
                certificate_url=r["certificate_url"], association_group_id=r["association_group_id"],
                possible_duplicate_group_size=size, geography_status=r["geography_status"], priority=r["priority"],
                source_kind="trec_registry", source_url=summary.get("source", reg.DATASET_PAGE),
                source_date=r.get("source_date") or summary.get("as_of", ""), raw_json=json.dumps(r),
                in_latest_export=1, historical_only=0,
                review_flag="possible_duplicate_group" if size > 1 else "",
                association_id=a.id, first_import_run_id=run.id, last_import_run_id=run.id,
                first_seen_at=ts, last_seen_at=ts,
            ))
            counts["source_records_new"] += 1
        else:
            src.in_latest_export = 1
            src.historical_only = 0
            src.last_seen_at = ts
            src.last_import_run_id = run.id
            src.possible_duplicate_group_size = size
            if not src.association_id:
                src.association_id = a.id
            counts["source_records_seen_again"] += 1
    counts["provisional_groups_flagged"] = sum(1 for a in cache.values() if a.dedupe_status == "provisional_group")
    for rid, src in existing.items():
        if rid in seen:
            continue
        # Held but not in this export: keep it, mark it, ask a person.
        src.in_latest_export = 0
        src.historical_only = 1
        src.review_flag = "certificate_not_in_latest_export"
        counts["kept_not_in_latest_export"] += 1
        if _task(db, f"cert:{rid}", "certificate_conflict",
                 "A certificate we hold is not in the newest registry export. Check whether a newer filing replaced it.",
                 association_id=src.association_id):
            counts["certificate_review_tasks"] += 1
    # Existing-client protection (Phase 2A): hold proposed matches and keep
    # every reviewed decision; never release a hold here.
    from services import hoa_clients
    db.flush()
    held = hoa_clients.apply_holds(db, by=run_by or "import", commit=False)
    counts["client_match_holds_added"] = held["mappings_added"]
    return _finish(db, run, counts, dry_run)


# ── Pilot seed (49 communities) ─────────────────────────────────────────

def _org(db, name: str | None, ts: str, **fields) -> tuple[HoaMgmtOrg | None, bool]:
    if not name or reg.norm(name) in ("self managed", ""):
        return None, False
    key = org_key(name)
    o = db.query(HoaMgmtOrg).filter(HoaMgmtOrg.name_key == key).first()
    if o is not None:
        for k, v in fields.items():
            if v and not getattr(o, k):
                setattr(o, k, v)
        return o, False
    o = HoaMgmtOrg(id=_id(), name_key=key, name=name, created_at=ts, updated_at=ts, **fields)
    db.add(o)
    db.flush()
    return o, True


def _residential_overlap(db, email_n: str | None) -> str:
    """An HOA contact who is also a residential lead/contact goes to manual
    review before any cold campaign (read only)."""
    if not email_n:
        return ""
    if db.query(Lead.id).filter(func.lower(Lead.contact_email) == email_n).first():
        return "residential_lead"
    if db.query(Contact.id).filter(func.lower(Contact.email) == email_n).first():
        return "residential_contact"
    return ""


def _contact(db, *, email, name, first, last, role, phone, org_id, channel_type, source_type, source_url,
             source_ref, ts) -> tuple[HoaContact | None, bool]:
    """Find or make a contact. Keyed by normalized email; a person with no
    published email is keyed by name + source so re-imports don't double."""
    e = norm_email(email)
    c = None
    if e:
        c = db.query(HoaContact).filter(HoaContact.email_norm == e).first()
    elif name:
        link = db.query(HoaContactLink).filter(HoaContactLink.source_ref == source_ref).first()
        c = db.get(HoaContact, link.contact_id) if link else None
    else:
        return None, False
    evidence = {"source": source_ref, "url": source_url or "", "note": f"{name or '(no name)'} · {role or ''}".strip(" ·"),
                "date": SEED_SOURCE_DATE, "source_type": source_type or ""}
    if c is not None:
        c.evidence_json = _evidence_add(c.evidence_json, evidence)
        if not c.org_id and org_id:
            c.org_id = org_id
        # A named person beats a mailbox label, but never overwrite one name with another.
        if name and not c.name:
            c.name, c.first_name, c.last_name = name, first or "", last or ""
        # The stricter reading wins: any source calling it a routing inbox makes it one.
        if mailbox_kind(e, role, channel_type, name) == "routing_only" and c.mailbox_kind != "routing_only":
            c.mailbox_kind, c.hold_reason = "routing_only", "routing_only"
        return c, False
    kind = mailbox_kind(e, role, channel_type, name)
    notes = ""
    if kind == "named_person" and name_mismatch(e, first, last):
        notes = "Email does not match the listed name: confirm who reads this inbox."
    c = HoaContact(
        id=_id(), email_norm=e, email=(email or "").strip(), name=name or "", first_name=first or "",
        last_name=last or "", role=role or "", phone=phone or "", org_id=org_id or "", mailbox_kind=kind,
        channel_type=channel_type or "", source_type=source_type or "", source_url=source_url or "",
        source_date=SEED_SOURCE_DATE, evidence_json=json.dumps([evidence]),
        verification_status="unverified", deliverability="unverified", consent="none", send_approved=0,
        residential_overlap=_residential_overlap(db, e),
        hold_reason="routing_only" if kind == "routing_only" else "research_hold",
        notes=notes, created_at=ts, updated_at=ts,
    )
    db.add(c)
    db.flush()
    return c, True


def _link(db, contact_id, association_id, org_id, relationship, source_ref, source_url, observed_name, observed_role, ts) -> bool:
    exists = db.query(HoaContactLink).filter(
        HoaContactLink.contact_id == contact_id, HoaContactLink.association_id == (association_id or ""),
        HoaContactLink.source_ref == source_ref).first()
    if exists:
        return False
    db.add(HoaContactLink(id=_id(), contact_id=contact_id, association_id=association_id or "", org_id=org_id or "",
                          relationship=relationship, source_ref=source_ref, source_url=source_url or "",
                          source_date=SEED_SOURCE_DATE, observed_name=observed_name or "",
                          observed_role=observed_role or "", created_at=ts))
    return True


HOLD_MARKERS = {
    "hold_material_transition": "material_transition",
    "hold_material_review": "material_transition",
    "hold_stain_policy": "stain_policy",
}


def import_pilot_seeds(db, seeds: list[dict], *, dry_run: bool = True, run_by: str = "") -> dict:
    run = _start_run(db, "pilot_seed", "community_pilot_seeds.jsonl", SEED_SOURCE_DATE, dry_run, run_by)
    ts = now_iso()
    counts = {"seed_rows": len(seeds), "associations_matched": 0, "associations_new": 0,
              "source_records_matched": 0, "source_records_historical_only": 0, "orgs_new": 0,
              "contacts_new": 0, "contacts_reused": 0, "links_new": 0, "tasks_new": 0,
              "tier_counts": {}}
    for s in seeds:
        tier = tier_of(s["qualification_tier"])
        counts["tier_counts"][tier] = counts["tier_counts"].get(tier, 0) + 1
        src = db.get(HoaSourceRecord, s["record_id"])
        a = None
        if src is not None:
            counts["source_records_matched"] += 1
            a = db.get(HoaAssociation, src.association_id) if src.association_id else None
        if a is None:
            a = db.query(HoaAssociation).filter(HoaAssociation.association_group_id == s["association_group_id"]).first()
        if a is None:
            a = HoaAssociation(id=_id(), association_group_id=s["association_group_id"],
                               legal_name=s["association_name"] or "", city=s["city_reported"] or "",
                               county=s["county_reported"] or "", status="imported", created_at=ts)
            db.add(a)
            db.flush()
            counts["associations_new"] += 1
        else:
            counts["associations_matched"] += 1
        if src is None:
            # The pilot was researched from this certificate but the registry
            # (as imported) doesn't hold it: keep the historical record, flag it.
            db.add(HoaSourceRecord(
                id=s["record_id"], association_name=s["association_name"] or "", association_type="POA",
                county_reported=s["county_reported"] or "", city_reported=s["city_reported"] or "",
                zip_reported=s["zip_reported"] or "", certificate_url=s["certificate_url"] or "",
                association_group_id=s["association_group_id"], source_kind="pilot_seed",
                source_url="community_pilot_seeds.jsonl", source_date=SEED_SOURCE_DATE,
                raw_json=json.dumps({k: s[k] for k in ("record_id", "association_name", "city_reported", "county_reported", "zip_reported", "certificate_url")}),
                in_latest_export=0, historical_only=1, review_flag="pilot_certificate_not_in_registry_import",
                association_id=a.id, first_import_run_id=run.id, last_import_run_id=run.id,
                first_seen_at=ts, last_seen_at=ts,
            ))
            counts["source_records_historical_only"] += 1
            if _task(db, f"cert:{s['record_id']}", "certificate_conflict",
                     "Pilot certificate is not in the imported registry. Check whether a newer filing replaced it.",
                     association_id=a.id):
                counts["tasks_new"] += 1
        # Research facts go on the association; registry fields stay as filed.
        a.qualification_tier = s["qualification_tier"] or ""
        a.tier = tier
        a.wood_fence_fit = s["wood_fence_fit"] or "unknown"
        a.fence_ownership = s["fence_ownership"] or "unknown"
        if tier == "hold":
            a.marker = HOLD_MARKERS.get(s["qualification_tier"], "material_transition")
            a.hold_reason = s["qualification_tier"]
        elif not a.hold_reason:
            a.hold_reason = "research_hold"
        a.next_action = s["next_action"] or a.next_action
        note = s["fence_evidence_note"]
        for url in (s.get("fence_evidence_urls") or []):
            a.evidence_json = _evidence_add(a.evidence_json, {"url": url, "note": note or "", "source": s["record_id"], "date": SEED_SOURCE_DATE})
        if note and not (s.get("fence_evidence_urls") or []):
            a.evidence_json = _evidence_add(a.evidence_json, {"url": "", "note": note, "source": s["record_id"], "date": SEED_SOURCE_DATE})
        a.updated_at = ts
        org, org_new = _org(db, s["management_company"], ts)
        counts["orgs_new"] += int(org_new)
        if org is not None and not a.mgmt_org_id:
            a.mgmt_org_id = org.id
        name = _clean_name(s["contact_name"])
        first, last = _split(name)
        c, c_new = _contact(db, email=s["professional_email"], name=name, first=first, last=last,
                            role=s["contact_role"], phone=s["professional_phone"], org_id=org.id if org else "",
                            channel_type=s["channel_type"], source_type=s["contact_source_type"],
                            source_url=s["contact_source_url"], source_ref=s["record_id"], ts=ts)
        if c is not None:
            counts["contacts_new" if c_new else "contacts_reused"] += 1
            rel = "community_manager" if c.mailbox_kind == "named_person" or (name and not c.email_norm) else "association_mailbox"
            if _link(db, c.id, a.id, org.id if org else "", rel, s["record_id"], s["contact_source_url"],
                     s["contact_name"], s["contact_role"], ts):
                counts["links_new"] += 1
        # V2: no per-community research task. Fence fit is asked after a
        # reply; contact problems get a task from the screening (hoa_eligibility).
    return _finish(db, run, counts, dry_run)


# ── Management companies (35) ────────────────────────────────────────────

def import_mgmt_seeds(db, seeds: list[dict], *, dry_run: bool = True, run_by: str = "") -> dict:
    run = _start_run(db, "mgmt_seed", "management_company_seeds.jsonl", SEED_SOURCE_DATE, dry_run, run_by)
    ts = now_iso()
    counts = {"seed_rows": len(seeds), "orgs_new": 0, "orgs_matched": 0, "contacts_new": 0,
              "contacts_reused": 0, "links_new": 0, "tasks_new": 0}
    for s in seeds:
        org, new = _org(db, s["company"], ts, market=s["market"] or "", priority=s["priority"] or "",
                        source_urls_json=json.dumps(s.get("source_urls") or []))
        counts["orgs_new" if new else "orgs_matched"] += 1
        if not new:
            # Seed facts fill gaps only.
            if not org.market:
                org.market = s["market"] or ""
            if not org.priority:
                org.priority = s["priority"] or ""
            urls = set(json.loads(org.source_urls_json or "[]")) | set(s.get("source_urls") or [])
            org.source_urls_json = json.dumps(sorted(urls))
        name = " ".join(p for p in (s["first_name"], s["last_name"]) if p)
        srcs = s.get("source_urls") or []
        c, c_new = _contact(db, email=s["email"], name=name, first=s["first_name"], last=s["last_name"],
                            role=s["role"], phone=s["phone"], org_id=org.id, channel_type="company_directory",
                            source_type=("company_site_listing" if any("caihouston.org" not in u for u in srcs) else "directory"),
                            source_url=srcs[0] if srcs else "",
                            source_ref=s["prospect_id"], ts=ts)
        if c is None:
            continue
        counts["contacts_new" if c_new else "contacts_reused"] += 1
        if _link(db, c.id, "", org.id, "company_contact", s["prospect_id"], srcs[0] if srcs else "", name, s["role"], ts):
            counts["links_new"] += 1
        if not org.assigned_contact_id and c.mailbox_kind == "named_person":
            org.assigned_contact_id = c.id
    return _finish(db, run, counts, dry_run)


# ── Side research + the reviewed first draft ─────────────────────────────

MUD_391 = {
    "id": "side-hc-mud-391",
    "kind": "mud_district",
    "name": "Harris County MUD 391",
    "note": ("February 9, 2026 board packet had a historical $8,050 estimate to stain the Water Plant 2 perimeter "
             "fence on both sides. Not an active opportunity or verified RFP. Research only: never enrolled, never "
             "mixed into HOA campaigns."),
    "historical_amount_cents": 805000,
    "source_urls": [
        "https://hcmud391.com/contact-us/",
        "https://www.hcmud391.org/static/a47951107c95efc14b12909b781ac1f3/HC_391_Minutes_2_9_26_with_attachments_0f6a8f3e68.pdf#page=68",
    ],
}

WILLIAMSBURG_RECORD = "TREC-a2bdaf528c30c69a"


def seed_side_research(db) -> bool:
    if db.get(HoaSideResearch, MUD_391["id"]):
        return False
    db.add(HoaSideResearch(id=MUD_391["id"], kind=MUD_391["kind"], name=MUD_391["name"], note=MUD_391["note"],
                           historical_amount_cents=MUD_391["historical_amount_cents"],
                           source_urls_json=json.dumps(MUD_391["source_urls"]), status="research_only",
                           created_at=now_iso()))
    db.commit()
    return True


def seed_first_draft(db, draft: dict) -> bool:
    """The reviewed personal first email for the A-tier pilot, as a draft
    (draft_do_not_send). `draft` comes from private storage: it names a real
    person."""
    src = db.get(HoaSourceRecord, draft["record_id"])
    if src is None:
        return False
    c = db.query(HoaContact).filter(HoaContact.email_norm == norm_email(draft["email"])).first()
    if db.query(HoaDraft).filter(HoaDraft.association_id == src.association_id).first():
        return False
    db.add(HoaDraft(id=_id(), contact_id=c.id if c else "", association_id=src.association_id,
                    subject=draft["subject"], body=draft["body"], notes=draft.get("notes", ""),
                    evidence_json=json.dumps(draft.get("evidence_urls", [])), status="draft_do_not_send",
                    created_at=now_iso()))
    db.commit()
    return True
