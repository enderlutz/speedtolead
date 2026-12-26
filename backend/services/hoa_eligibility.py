"""Automatic HOA contact screening (brief V2, 2026-12-19 §5).

Two questions are kept apart:
  * contact eligibility: may we send a cold B2B email to this professional
    inbox at all? Screened here, automatically, with a reason code for every
    hold. Unknown channel eligibility is always a hold.
  * commercial fit: does the HOA control wood fencing we could work on?
    Asked only after they answer. Unknown fit never blocks outreach; a KNOWN
    no-fit or an explicit prohibition (stain ban, material switch, existing
    client, commercial property) does.

Nothing here sends, enrolls or approves. "Eligible" means "may be put in a
batch Alan approves", never "approved".
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

from hoa_models import (
    HoaAssociation, HoaAuditLog, HoaContact, HoaContactLink, HoaMgmtOrg, HoaOpportunity, HoaSuppression,
)

EMAIL_RE = re.compile(r"^[a-z0-9!#$%&'*+/=?^_`{|}~.-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")

# Community-level states that keep every contact of that community out.
BLOCKING_MARKERS = {"existing_customer", "do_not_contact", "disqualified_non_wood", "commercial_review",
                    "material_transition", "stain_policy", "vendor_only", "client_review"}
CLOSED_HOLDS = {"no_fit_after_reply", "no_interest"}
LATER_STAGES = {"approved_batch", "outreach", "responded", "commercial_qualification", "walkthrough_scheduled",
                "proposal_sent", "board_decision", "won", "lost", "nurture"}
# Stages the screening owns. V1 names are read as the start of the pipeline.
EARLY_STAGES = {"imported", "contact_discovery", "eligibility_checked", "eligible", "held",
                "research", "qualified", "approved_for_outreach"}

EXCLUDE = {
    "mailbox_invalid", "inappropriate_mailbox",
    "routing_only_mailbox", "suppressed", "invalid_email_syntax", "domain_cannot_receive_mail",
    "marked_wrong_or_stale", "management_company_existing_client", "active_opportunity",
    "owner_test_address",
}
REASONS = {
    # excluded
    "owner_test_address": "Owner test inbox (only for the launch tests, never in a campaign)",
    "routing_only_mailbox": "Routing-only inbox (webmaster, service desk, payments, compliance, customer service)",
    "suppressed": "Opted out, bounced, complained or do-not-contact",
    "invalid_email_syntax": "Email address is not valid",
    "domain_cannot_receive_mail": "Email domain has no mail server",
    "marked_wrong_or_stale": "Marked wrong person or out of date",
    "management_company_existing_client": "Management company is an existing client",
    "active_opportunity": "Already in an active opportunity",
    # held
    "no_published_email": "No published professional email (never guessed)",
    "domain_not_checked": "Email domain not checked yet",
    "domain_check_failed": "Email domain check failed; try again",
    "source_needs_corroboration": "Only an old certificate, OCR or secondary source: needs a current official source",
    "company_contact_needs_role_review": "Directory listing: role and current employment need a current company source",
    "no_allowed_source": "No allowed source on file",
    "shared_inbox_needs_reason": "Shared inbox: needs Alan's written reason",
    "name_does_not_match_email": "Email does not match the listed name",
    "residential_overlap_review": "Also a residential customer or lead: needs review",
    "all_linked_communities_held": "Every community it is linked to is held",
    "management_company_client_review": "Company name looks like a client management company: held until a person reviews it",
    # Phase 2C: mailbox-level validation (a domain MX check is not this)
    "mailbox_not_validated": "Mailbox not validated by an approved method yet",
    "mailbox_catch_all": "Domain accepts any address (catch-all): can't confirm this mailbox",
    "mailbox_invalid": "Mailbox does not exist",
    "personal_mailbox_needs_review": "Personal/free-mail address: needs review",
    "inappropriate_mailbox": "Not an appropriate professional mailbox",
    # Sourcing pipeline (2026-12-25)
    "mailbox_check_stale": "Mailbox check is older than the freshness window: re-check needs a new approved job",
    "qualification_rejected": "A reviewer rejected this channel for a vendor introduction",
}
REQUIRE_VALIDATION = "hoa_require_mailbox_validation"   # "1" (default) = unknown mailboxes are held
COMMUNITY_REASONS = {
    "community_existing_client": "existing client",
    "community_no_fit": "known no-fit",
    "community_closed_after_reply": "closed after a reply",
    "community_active_opportunity": "active opportunity",
    "community_in_conversation": "already in a conversation",
    "community_geography_review": "geography needs review (city/ZIP fallback)",
    "community_commercial_review": "commercial property held",
    "community_client_review": "possible existing client: held until a person reviews it",
    "community_do_not_contact": "do not contact",
}
TIER_RANK = {"A": 0, "B": 1, "C": 2, "": 3, "hold": 9}
PRIORITY_RANK = {"P1_core_city": 0, "P2_county_match": 1, "P3_geography_review": 2}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _j(raw, default):
    try:
        return json.loads(raw) if raw else default
    except ValueError:
        return default


def audit(db, actor: str, action: str, target: str = "", **detail) -> None:
    db.add(HoaAuditLog(id=str(uuid.uuid4()), at=now_iso(), actor=actor or "system", action=action,
                       target=target, detail_json=json.dumps(detail, default=str)[:20000]))


# ── Address checks ───────────────────────────────────────────────────────

def syntax_ok(email: str | None) -> bool:
    return bool(email) and len(email) <= 254 and bool(EMAIL_RE.match(email.strip().lower()))


DNS_TO_DOMAIN_CHECK = {"mx_ok": "mx_ok", "implicit_mx": "mx_ok", "null_mx": "no_mx", "nxdomain": "no_mx",
                       "no_mail_route": "no_mx", "bad_domain": "no_mx", "temp_error": "error",
                       "unchecked": "unchecked"}


def _dig(exe: str, rtype: str, domain: str) -> tuple[str, list[str]] | None:
    """(status, answer lines) from one `dig` query, or None if dig failed."""
    try:
        out = subprocess.run([exe, "+noall", "+comments", "+answer", "+time=3", "+tries=1", rtype, domain],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    m = re.search(r"status: ([A-Z]+)", out.stdout)
    answers = [ln for ln in out.stdout.splitlines() if ln.strip() and not ln.startswith(";")]
    rr = []
    for ln in answers:
        parts = ln.split()
        if len(parts) >= 5 and parts[3].upper() == rtype:
            rr.append(" ".join(parts[4:]))
    return (m.group(1) if m else ""), rr


def dns_detail(domain: str, query=None) -> str:
    """Free DNS mail-routing check (RFC 5321 s5.1). Contacts nobody, never
    probes SMTP. Returns:
      mx_ok        at least one real MX
      null_mx      only "0 ." (RFC 7505: the domain refuses mail)
      implicit_mx  no MX but an A/AAAA record (RFC 5321 fallback)
      no_mail_route  domain exists, no MX and no A/AAAA
      nxdomain     the domain does not exist
      temp_error   SERVFAIL / timeout / dig failed: try again later
      bad_domain   not a syntactically valid domain
      unchecked    no `dig` on this machine
    `query(rtype, domain)` -> (status, rr list) | None lets tests inject DNS."""
    domain = (domain or "").strip().lower()
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return "bad_domain"
    if not DOMAIN_RE.match(domain):
        return "bad_domain"
    if query is None:
        exe = shutil.which("dig")
        if not exe:
            return "unchecked"
        query = lambda rtype, d: _dig(exe, rtype, d)  # noqa: E731
    mx = query("MX", domain)
    if mx is None:
        return "temp_error"
    status, rr = mx
    if status == "NXDOMAIN":
        return "nxdomain"
    if status not in ("NOERROR", ""):
        return "temp_error"
    real = [r for r in rr if r.strip() not in ("0 .", "0 ")]
    if real:
        return "mx_ok"
    if rr:
        return "null_mx"
    for rtype in ("A", "AAAA"):
        a = query(rtype, domain)
        if a is None or a[0] not in ("NOERROR", ""):
            return "temp_error"
        if a[1]:
            return "implicit_mx"
    return "no_mail_route"


def dig_mx(domain: str) -> str:
    """Free DNS lookup: does this domain accept mail (MX, or an A record as
    the implicit MX)? Contacts nobody. Returns mx_ok | no_mx | error |
    unchecked (no `dig` on this machine). Detail: dns_detail()."""
    return DNS_TO_DOMAIN_CHECK.get(dns_detail(domain), "error")


def check_domains(db, checker=dig_mx, by: str = "system", commit: bool = True) -> dict:
    """Run the domain check once per distinct domain."""
    rows = db.query(HoaContact).filter(HoaContact.email_norm.isnot(None)).all()
    cache: dict[str, str] = {}
    for c in rows:
        dom = c.email_norm.split("@")[-1]
        if dom not in cache:
            cache[dom] = checker(dom)
        if cache[dom] != "unchecked":
            c.domain_check, c.domain_checked_at = cache[dom], now_iso()
            if cache[dom] == "no_mx":
                c.deliverability = "invalid"
    counts = dict(Counter(cache.values()))
    audit(db, by, "domain_check", "", domains=len(cache), results=counts)
    db.commit() if commit else db.flush()
    return {"domains": len(cache), "results": counts}


# ── The parts of a contact ───────────────────────────────────────────────

def source_use(c: HoaContact) -> str:
    ev = _j(c.evidence_json, [])
    types = {e.get("source_type", "") for e in ev} | {c.source_type or ""}
    kinds = {e.get("source_kind", "") for e in ev}
    if c.corroborated_url:
        return "corroborated"
    if "official_website" in types or kinds & DISCOVERY_SOURCE_KINDS:
        return "official_current"
    if types & {"directory", "company_site_listing"}:
        return "directory_needs_role_review"
    if types & {"certificate_ocr_review_required", "public_secondary_source_review_required"}:
        return "needs_corroboration"
    return "none"


def channel_purpose(c: HoaContact) -> str:
    if c.mailbox_kind == "routing_only":
        return "routing_only"
    if any(e.get("source_kind") == "vendor_inquiry_channel" for e in _j(c.evidence_json, [])):
        return "vendor_inquiry_channel"
    local = (c.email_norm or "").split("@")[0]
    if re.search(r"mgr|manager", local) or (c.mailbox_kind == "generic" and re.search(r"manager", c.role or "", re.I)):
        return "manager_role_mailbox"
    if c.mailbox_kind == "named_person":
        return "named_professional"
    return "shared_inbox"


def association_holds(a: HoaAssociation, open_opp_assoc: set[str] | None = None) -> list[str]:
    """Known reasons a community stays out of cold outreach. Unknown fence
    material, ownership, condition, age, budget or vendor are NOT reasons."""
    out = []
    if a.existing_client or a.marker == "existing_customer" or a.priority == "existing_client_check":
        out.append("community_existing_client")
    if a.priority == "exclude_commercial_review" or a.marker == "commercial_review":
        out.append("community_commercial_review")
    if a.marker in BLOCKING_MARKERS - {"existing_customer", "commercial_review"}:
        out.append(f"community_{a.marker}")
    if a.commercial_fit == "no_fit":
        out.append("community_no_fit")
    if a.hold_reason in CLOSED_HOLDS:
        out.append("community_closed_after_reply")
    if open_opp_assoc is not None and a.id in open_opp_assoc:
        out.append("community_active_opportunity")
    if a.status in LATER_STAGES - {"approved_batch", "outreach"}:
        out.append("community_in_conversation")
    if a.priority == "P3_geography_review" and a.geography_status != "confirmed":
        out.append("community_geography_review")
    return out


def _open_opps(db) -> tuple[set[str], set[str]]:
    rows = db.query(HoaOpportunity).filter(HoaOpportunity.stage.notin_(("won", "lost"))).all()
    return {o.association_id for o in rows}, {o.decision_maker_contact_id for o in rows if o.decision_maker_contact_id}


def classify(db, c: HoaContact, *, ctx: dict | None = None) -> dict:
    """Screen one contact. Pure: returns the result, writes nothing."""
    ctx = ctx or _context(db)
    reasons: list[str] = []
    if (c.source_type or "") == "owner_test":
        reasons.append("owner_test_address")   # Alan's own test inbox (Phase 4): never in a campaign
    if not c.email_norm:
        reasons.append("no_published_email")
    else:
        if not syntax_ok(c.email_norm):
            reasons.append("invalid_email_syntax")
        if c.mailbox_kind == "routing_only":
            reasons.append("routing_only_mailbox")
        dc = c.domain_check or "unchecked"
        if dc == "unchecked":
            reasons.append("domain_not_checked")
        elif dc == "no_mx":
            reasons.append("domain_cannot_receive_mail")
        elif dc == "error":
            reasons.append("domain_check_failed")
    mv = c.mailbox_validation or "unknown"
    if c.email_norm:
        if mv == "invalid":
            reasons.append("mailbox_invalid")
        elif mv == "role_inappropriate":
            reasons.append("inappropriate_mailbox")
        elif mv == "catch_all":
            reasons.append("mailbox_catch_all")
        elif mv == "personal":
            reasons.append("personal_mailbox_needs_review")
        elif mv != "valid" and ctx.get("require_validation", True):
            reasons.append("mailbox_not_validated")
        elif mv == "valid" and _stale(c.mailbox_validated_at, ctx.get("verify_fresh_days") or 0, ctx.get("now")):
            reasons.append("mailbox_check_stale")
    if c.id in ctx.get("rejected", ()):
        reasons.append("qualification_rejected")
    if c.suppressed or (c.email_norm and c.email_norm in ctx["suppressed"]):
        reasons.append("suppressed")
    if c.verification_status in ("wrong_person", "stale"):
        reasons.append("marked_wrong_or_stale")
    su = source_use(c)
    if su == "needs_corroboration":
        reasons.append("source_needs_corroboration")
    elif su == "directory_needs_role_review":
        reasons.append("company_contact_needs_role_review")
    elif su == "none":
        reasons.append("no_allowed_source")
    cp = channel_purpose(c)
    if cp == "shared_inbox" and not (c.generic_override_reason or "").strip():
        reasons.append("shared_inbox_needs_reason")
    if (cp == "named_professional" and (c.notes or "").startswith("Email does not match")
            and su not in ("corroborated",)):
        reasons.append("name_does_not_match_email")
    if c.residential_overlap and not c.residential_overlap.startswith("reviewed"):
        reasons.append("residential_overlap_review")
    org = ctx["orgs"].get(c.org_id)
    mm = ""
    if ctx.get("client_mgmt"):
        from services.hoa_clients import mgmt_match
        mm = mgmt_match(ctx["client_mgmt"], org.name if org is not None else "", c.email_norm or c.email or "")
    if (org is not None and org.existing_client) or mm == "client":
        reasons.append("management_company_existing_client")
    elif mm == "review":
        reasons.append("management_company_client_review")
    if c.id in ctx["opp_contacts"]:
        reasons.append("active_opportunity")

    assoc_ids = ctx["links"].get(c.id, [])
    assocs = [ctx["assoc"][i] for i in assoc_ids if i in ctx["assoc"]]
    usable, community = [], []
    for a in assocs:
        h = association_holds(a, ctx["opp_assoc"])
        community += h
        if not h:
            usable.append(a)
    if assocs and not usable:
        reasons.append("all_linked_communities_held")
    usable.sort(key=lambda a: (TIER_RANK.get(a.tier or "", 3), PRIORITY_RANK.get(a.priority or "", 5), a.legal_name or ""))
    campaign = ("B_mgmt_company" if (not assocs or c.channel_type == "company_directory" or len(usable) >= 2)
                else "A_community_manager")
    if any(r in EXCLUDE for r in reasons):
        status = "excluded"
    elif reasons:
        status = "held"
    else:
        status = "eligible"
    return {"eligibility": status, "reasons": reasons, "community_reasons": sorted(set(community)),
            "suggested_campaign": campaign, "best_association_id": usable[0].id if usable else "",
            "source_use": su, "channel_purpose": cp}


def _stale(at: str, days: int, now: datetime | None = None) -> bool:
    """True when a dated result is older than `days`. An undated legacy result
    is not called stale here (it is reported by the pipeline view instead)."""
    if not at or days <= 0:
        return False
    try:
        t = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return True                                  # unreadable date: treat as stale (fail closed)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t < (now or datetime.now(timezone.utc)) - timedelta(days=days)


def _client_mgmt(db) -> dict:
    from services.hoa_clients import client_mgmt
    return client_mgmt(db)


def _context(db) -> dict:
    opp_assoc, opp_contacts = _open_opps(db)
    links: dict[str, list[str]] = {}
    for l in db.query(HoaContactLink).filter(HoaContactLink.association_id != ""):
        links.setdefault(l.contact_id, []).append(l.association_id)
    ids = {i for v in links.values() for i in v}
    assoc = {a.id: a for a in db.query(HoaAssociation).filter(HoaAssociation.id.in_(ids))} if ids else {}
    from database import SystemConfig
    rv = db.get(SystemConfig, REQUIRE_VALIDATION)
    return {"require_validation": not (rv is not None and rv.value == "0"),
            "opp_assoc": opp_assoc, "opp_contacts": opp_contacts, "links": links, "assoc": assoc,
            "orgs": {o.id: o for o in db.query(HoaMgmtOrg)},
            "client_mgmt": _client_mgmt(db),
            "suppressed": {s.email_norm for s in db.query(HoaSuppression)},
            "verify_fresh_days": _verify_fresh_days(db),
            "rejected": _rejected_contacts(db)}


def _verify_fresh_days(db) -> int:
    from services.hoa_pipeline import policy
    return int(policy(db)["verify_fresh_days"])


def _rejected_contacts(db) -> set[str]:
    """Contacts whose NEWEST reviewer decision is reject."""
    from hoa_models import HoaQualificationReview
    latest: dict[str, tuple[str, str]] = {}
    for r in db.query(HoaQualificationReview).all():
        if r.contact_id not in latest or r.at >= latest[r.contact_id][0]:
            latest[r.contact_id] = (r.at, r.decision)
    return {cid for cid, (_, d) in latest.items() if d == "reject"}


# ── Screening run ────────────────────────────────────────────────────────

def screen_all(db, *, by: str = "system", domain_checker=None, commit: bool = True) -> dict:
    """Screen every contact, then set each early-stage community's status.
    Idempotent: a second run with nothing new changes nothing."""
    if domain_checker is not None:
        check_domains(db, domain_checker, by=by, commit=commit)
    ctx = _context(db)
    ts = now_iso()
    by_status, by_reason = Counter(), Counter()
    elig_by_assoc: dict[str, set[str]] = {}
    for c in db.query(HoaContact).all():
        r = classify(db, c, ctx=ctx)
        c.syntax_valid = int(syntax_ok(c.email_norm))
        c.source_use, c.channel_purpose = r["source_use"], r["channel_purpose"]
        c.eligibility, c.eligibility_reasons_json = r["eligibility"], json.dumps(r["reasons"] + r["community_reasons"])
        c.suggested_campaign, c.best_association_id = r["suggested_campaign"], r["best_association_id"]
        c.eligibility_checked_at = ts
        c.hold_reason = r["reasons"][0] if r["reasons"] else ""
        by_status[r["eligibility"]] += 1
        for x in r["reasons"]:
            by_reason[x] += 1
        for aid in ctx["links"].get(c.id, []):
            elig_by_assoc.setdefault(aid, set()).add(r["eligibility"])
    # Communities: only the early stages are the screening's to set.
    stage = Counter()
    for a in db.query(HoaAssociation).all():
        states = elig_by_assoc.get(a.id, set())
        a.contact_eligibility = "eligible" if "eligible" in states else ("held" if states else "unknown")
        if a.status in EARLY_STAGES:
            holds = association_holds(a, ctx["opp_assoc"])
            if holds:
                a.status = "held"
                if a.hold_reason in ("", "research_hold"):
                    a.hold_reason = holds[0]
            elif "eligible" in states:
                a.status, a.hold_reason = "eligible", ""
            elif states:
                a.status, a.hold_reason = "held", "no_eligible_contact"
            elif a.priority in ("P1_core_city", "P2_county_match"):
                a.status, a.hold_reason = "contact_discovery", ""
            else:
                a.status = "imported"
                if a.hold_reason == "research_hold":
                    a.hold_reason = ""
        stage[a.status] += 1
    out = {"contacts": dict(by_status), "held_or_excluded_by_reason": dict(by_reason), "communities": dict(stage)}
    audit(db, by, "screen_all", "", **out)
    db.commit() if commit else db.flush()
    return out


def rescreen(db, contact_ids: list[str], *, by: str = "system") -> None:
    """Re-screen a few contacts after a change (corroboration, suppression…)."""
    ctx = _context(db)
    for cid in contact_ids:
        c = db.get(HoaContact, cid)
        if c is None:
            continue
        r = classify(db, c, ctx=ctx)
        c.source_use, c.channel_purpose = r["source_use"], r["channel_purpose"]
        c.eligibility, c.eligibility_reasons_json = r["eligibility"], json.dumps(r["reasons"] + r["community_reasons"])
        c.suggested_campaign, c.best_association_id = r["suggested_campaign"], r["best_association_id"]
        c.eligibility_checked_at = now_iso()
        c.hold_reason = r["reasons"][0] if r["reasons"] else ""


# ── Contact discovery (allowed sources only) ─────────────────────────────

DISCOVERY_SOURCE_KINDS = {"official_association_site", "management_company_community_page",
                          "published_business_contact_page", "vendor_inquiry_channel"}


class DiscoveryAdapter:
    """Contract for an automated discovery source. NONE ships: each source
    needs its terms of use and robots rules read and approved by Alan first
    (config hoa_discovery_sources). An adapter must obey rate limits, never
    pass a block or CAPTCHA, never read resident data, never submit a form,
    and return only addresses printed on the page it read."""
    name = "base"

    def allowed(self, url: str) -> bool:  # pragma: no cover - contract
        raise NotImplementedError

    def discover(self, association: HoaAssociation) -> list[dict]:  # pragma: no cover - contract
        raise NotImplementedError


ADAPTERS: dict[str, DiscoveryAdapter] = {}


class EvidenceError(ValueError):
    pass


def record_evidence(db, *, by: str, source_url: str, source_kind: str, retrieved_at: str, inquiry_evidence: str,
                    email_seen_on_source: bool, email: str = "", name: str = "", role: str = "", phone: str = "",
                    association_id: str = "", org_id: str = "", match_note: str = "", adapter: str = "manual") -> HoaContact | None:
    """Log a professional contact found on an allowed source (by a person or
    an approved adapter). Refuses anything that is not printed on the source."""
    from services.hoa_import import mailbox_kind, name_mismatch, _residential_overlap
    if source_kind not in DISCOVERY_SOURCE_KINDS:
        raise EvidenceError("That kind of source is not allowed")
    if not (source_url or "").startswith(("https://", "http://")):
        raise EvidenceError("Give the page address the contact came from")
    if not (retrieved_at or "").strip():
        raise EvidenceError("Give the date the page was read")
    if not (inquiry_evidence or "").strip():
        raise EvidenceError("Say why this inbox may receive a vendor inquiry")
    e = (email or "").strip().lower()
    if e and not email_seen_on_source:
        raise EvidenceError("Only an address printed on the source can be saved (never guessed)")
    if e and not syntax_ok(e):
        raise EvidenceError("That email address is not valid")
    if not e and not name:
        raise EvidenceError("Nothing to save")
    ts = now_iso()
    c = db.query(HoaContact).filter(HoaContact.email_norm == e).first() if e else None
    item = {"url": source_url, "note": match_note or "", "date": retrieved_at, "source_type": "official_website",
            "source_kind": source_kind, "role": role, "by": by}
    if c is None:
        first, last = (name.split()[0], " ".join(name.split()[1:])) if name else ("", "")
        kind = mailbox_kind(e or None, role, "", name)
        c = HoaContact(id=str(uuid.uuid4()), email_norm=e or None, email=e, name=name, first_name=first,
                       last_name=last, role=role, phone=phone, org_id=org_id, mailbox_kind=kind,
                       channel_type="discovered", source_type="official_website", source_url=source_url,
                       source_date=retrieved_at, evidence_json=json.dumps([item]),
                       residential_overlap=_residential_overlap(db, e or None),
                       notes=("Email does not match the listed name: confirm who reads this inbox."
                              if kind == "named_person" and name_mismatch(e, first, last) else ""),
                       created_at=ts, updated_at=ts)
        db.add(c)
        db.flush()
    else:
        ev = _j(c.evidence_json, [])
        ev.append(item)
        c.evidence_json, c.updated_at = json.dumps(ev), ts
        if org_id and not c.org_id:
            c.org_id = org_id
    if association_id and not db.query(HoaContactLink).filter(
            HoaContactLink.contact_id == c.id, HoaContactLink.association_id == association_id).first():
        db.add(HoaContactLink(id=str(uuid.uuid4()), contact_id=c.id, association_id=association_id,
                              org_id=org_id or c.org_id or "", relationship="discovered", source_ref=f"evidence:{ts}",
                              source_url=source_url, source_date=retrieved_at, observed_name=name, observed_role=role,
                              created_at=ts))
    from hoa_models import HoaDiscoveryEvidence
    db.add(HoaDiscoveryEvidence(id=str(uuid.uuid4()), contact_id=c.id, association_id=association_id, org_id=org_id,
                                source_url=source_url, source_kind=source_kind, retrieved_at=retrieved_at,
                                match_note=match_note, role=role, channel_purpose=channel_purpose(c),
                                inquiry_evidence=inquiry_evidence, adapter=adapter, created_by=by, created_at=ts))
    db.flush()
    rescreen(db, [c.id], by=by)
    audit(db, by, "discovery_evidence", c.id, source_url=source_url, source_kind=source_kind)
    db.commit()
    return c


def corroborate(db, contact_id: str, *, by: str, source_url: str, source_kind: str, retrieved_at: str,
                note: str = "") -> HoaContact:
    """A held OCR/secondary/directory contact confirmed on a current allowed source."""
    if source_kind not in DISCOVERY_SOURCE_KINDS:
        raise EvidenceError("That kind of source is not allowed")
    if not (source_url or "").startswith(("https://", "http://")) or not retrieved_at:
        raise EvidenceError("Give the current page and the date it was read")
    c = db.get(HoaContact, contact_id)
    if c is None:
        raise EvidenceError("No such contact")
    ev = _j(c.evidence_json, [])
    ev.append({"url": source_url, "note": note, "date": retrieved_at, "source_type": "official_website",
               "source_kind": source_kind, "by": by, "corroboration": True})
    c.evidence_json = json.dumps(ev)
    c.corroborated_url, c.corroborated_by, c.corroborated_at = source_url, by, now_iso()
    c.verification_status, c.verified_by, c.verified_at = "verified", by, now_iso()
    rescreen(db, [c.id], by=by)
    audit(db, by, "corroborate", c.id, source_url=source_url)
    db.commit()
    return c
