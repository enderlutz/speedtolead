"""Automated HOA contact discovery (Phase 2C, 2026-12-21).

The registry gives association identity and geography; it is NOT a list of
people we may email. Discovery reads only OWNER-APPROVED sources (official
HOA sites, management-company community/contact pages, published vendor
inquiry channels) and records only professional contacts printed there.

Rules this module enforces:
  * a source must be `approved` with terms evidence and a robots check, and
    a URL must sit under its approved prefix on its host;
  * robots.txt is read first; disallowed or unknown = held, never fetched;
  * live fetching is OFF (config hoa_discovery_live_fetch = 0) until Alan
    approves a live run; tests use fixture fetchers;
  * bounded: a per-run budget, a per-host minimum gap, a page cache, retries
    with backoff, then failed;
  * no forms, no logins, no CAPTCHAs, no obfuscated addresses decoded, no
    guessed addresses, no resident data: only an address printed on the page,
    next to a relevant professional role or a vendor/procurement channel;
  * routing-only inboxes (webmaster, billing, payments, service desk,
    compliance, no-reply) are skipped; free-mail addresses are kept but held;
  * unknown fence material/ownership/condition never blocks anything here.
Every contact goes through hoa_eligibility.record_evidence (same rules as a
person entering it), so screening, dedupe and one-conversation-per-org apply.
"""
from __future__ import annotations

import html
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from database import SystemConfig
from hoa_models import (
    HoaAssociation, HoaContact, HoaContactLink, HoaDiscoveryJob, HoaDiscoverySource, HoaFetchCache, HoaMgmtOrg,
    HoaSourceRecord, HoaWorkerState,
)
from services import hoa_eligibility as el
from services.hoa_eligibility import audit, now_iso

LIVE_KEY = "hoa_discovery_live_fetch"
USER_AGENT = "SterlingFenceStaining-HOA-Discovery/1.0 (+https://sterlingfencetx.com/)"
MAX_BYTES = 1_000_000
CACHE_DAYS = 30
HOST_GAP_SECONDS = 10
MAX_ATTEMPTS = 3
ADAPTER_KINDS = {"mgmt_company_site": "management_company_community_page",
                 "association_site": "official_association_site",
                 "vendor_channel": "vendor_inquiry_channel"}
ROLE_RE = re.compile(r"\b(community (association )?manager|association manager|portfolio manager|property manager|"
                     r"general manager|onsite manager|on-site manager|lifestyle director|community director|"
                     r"maintenance (coordinator|manager)|facilities (coordinator|manager)|vendor (relations|management|"
                     r"inquiries|onboarding|registration)|procurement|purchasing|board (president|secretary)|"
                     r"managing agent|management company contact)\b", re.I)
VENDOR_RE = re.compile(r"\b(vendor|vendors|procurement|bid(s|ding)?|rfp|contractor(s)? (inquiries|information))\b", re.I)
ROUTING_LOCAL = re.compile(r"^(webmaster|web|noreply|no-reply|donotreply|billing|payments?|ar|accounts?receivable|"
                           r"accounting|support|help|helpdesk|servicedesk|service|customerservice|customer\.service|"
                           r"compliance|violations|arc|architectural|resales?|closings?|estoppel|privacy|legal|hr|jobs|"
                           r"careers|postmaster|abuse)(\b|[._-])", re.I)
FREEMAIL = {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com", "icloud.com", "live.com", "msn.com",
            "comcast.net", "att.net", "sbcglobal.net", "protonmail.com", "proton.me", "ymail.com", "me.com",
            # Phase 4: common ISP / webmail domains that were missing (a published juno.com inbox showed up)
            "juno.com", "netzero.net", "netzero.com", "mail.com", "gmx.com", "gmx.us", "zoho.com", "zohomail.com",
            "verizon.net", "earthlink.net", "cox.net", "charter.net", "bellsouth.net", "windstream.net",
            "frontier.com", "rocketmail.com", "pm.me", "hotmail.co.uk", "googlemail.com", "rcn.com", "q.com"}
EMAIL_RE = re.compile(r"(?<![\w.+-])([a-z0-9][a-z0-9._%+-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)+)(?![\w-])", re.I)
_BLOCK_TAGS = re.compile(r"(?i)<\s*(br|/p|/div|/li|/tr|/td|/h[1-6]|/section|/article|p|div|li|tr|h[1-6])\b[^>]*>")
_TAG = re.compile(r"<[^>]+>")
_SCRIPT = re.compile(r"(?is)<(script|style|noscript)\b.*?</\1>")


class SourceNotAllowed(Exception):
    pass


# ── Source registry (owner approval) ─────────────────────────────────────

def propose_source(db, *, by: str, name: str, adapter: str, url_prefix: str, start_urls: list[str], purpose: str,
                   terms_url: str = "", constraints: str = "", org_id: str = "", association_id: str = "") -> HoaDiscoverySource:
    if adapter not in ADAPTER_KINDS:
        raise SourceNotAllowed("unknown adapter")
    p = urlparse(url_prefix)
    if p.scheme != "https" or not p.netloc:
        raise SourceNotAllowed("an https URL prefix is required")
    for u in start_urls:
        if not u.startswith(url_prefix):
            raise SourceNotAllowed("every start URL must sit under the approved prefix")
    s = HoaDiscoverySource(id=str(uuid.uuid4()), name=name, adapter=adapter, host=p.netloc.lower(),
                           url_prefix=url_prefix, start_urls_json=json.dumps(start_urls), org_id=org_id,
                           association_id=association_id, purpose=purpose, terms_url=terms_url,
                           constraints=constraints, status="proposed", created_at=now_iso(), updated_at=now_iso())
    db.add(s)
    audit(db, by, "discovery_source_proposed", s.id, host=s.host, adapter=adapter)
    db.commit()
    return s


def decide_source(db, source_id: str, *, by: str, approve: bool, terms_evidence: str = "",
                  robots_checked_at: str = "", note: str = "") -> HoaDiscoverySource:
    s = db.get(HoaDiscoverySource, source_id)
    if s is None:
        raise SourceNotAllowed("no such source")
    if approve:
        if not (terms_evidence or "").strip() or not (robots_checked_at or "").strip():
            raise SourceNotAllowed("approval needs the terms evidence and the robots check date")
        s.status, s.terms_evidence, s.robots_checked_at = "approved", terms_evidence, robots_checked_at
        s.approved_by, s.approved_at, s.check_date = by, now_iso(), now_iso()[:10]
    else:
        s.status = "denied"
    s.constraints = (s.constraints + ("\n" if s.constraints and note else "") + note).strip()
    s.updated_at = now_iso()
    audit(db, by, "discovery_source_" + ("approved" if approve else "denied"), s.id, note=note)
    db.commit()
    return s


def url_allowed(s: HoaDiscoverySource | None, url: str) -> str:
    """'' if allowed, else the reason."""
    if s is None or s.status != "approved":
        return "source_not_approved"
    p = urlparse(url)
    if p.scheme != "https" or p.netloc.lower() != s.host:
        return "url_outside_approved_host"
    if not url.startswith(s.url_prefix):
        return "url_outside_approved_prefix"
    return ""


# ── Fetching ─────────────────────────────────────────────────────────────

def live_fetch_enabled(db) -> bool:
    row = db.get(SystemConfig, LIVE_KEY)
    return row is not None and row.value == "1"


class LiveFetcher:
    """Plain GET, identified, bounded. Used only when live fetching is on."""
    def __init__(self, db):
        if not live_fetch_enabled(db):
            raise SourceNotAllowed("live discovery fetching is off (needs Alan's approval)")

    def fetch(self, url: str) -> tuple[int, str]:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain"})
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - https only (checked above)
            body = r.read(MAX_BYTES + 1)[:MAX_BYTES]
            return r.status, body.decode(r.headers.get_content_charset() or "utf-8", "replace")


def _robots_ok(db, s: HoaDiscoverySource, url: str, fetcher) -> str:
    """'' allowed | 'robots_disallow' | 'robots_unknown'."""
    robots_url = f"https://{s.host}/robots.txt"
    try:
        status, text = _cached(db, robots_url, fetcher)
    except Exception:  # noqa: BLE001
        return "robots_unknown"
    if status == 404:
        return ""                       # no robots file: allowed by convention
    if status != 200:
        return "robots_unknown"
    rp = RobotFileParser()
    rp.parse(text.splitlines())
    return "" if rp.can_fetch(USER_AGENT, url) else "robots_disallow"


def _cached(db, url: str, fetcher) -> tuple[int, str]:
    row = db.get(HoaFetchCache, url)
    if row is not None and row.fetched_at:
        if datetime.fromisoformat(row.fetched_at) > datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS):
            return row.status, row.body
    status, text = fetcher.fetch(url)
    if row is None:
        row = HoaFetchCache(url=url)
        db.add(row)
    row.status, row.body, row.fetched_at = int(status), (text or "")[:MAX_BYTES], now_iso()
    db.flush()
    return row.status, row.body


def _host_wait(db, host: str, now: datetime) -> bool:
    """True when this host was read less than HOST_GAP_SECONDS ago."""
    row = db.get(HoaWorkerState, f"disc_host:{host}")
    if row is not None and row.value:
        if (now - datetime.fromisoformat(row.value)).total_seconds() < HOST_GAP_SECONDS:
            return True
    if row is None:
        row = HoaWorkerState(name=f"disc_host:{host}")
        db.add(row)
    row.value, row.updated_at = now.isoformat(), now_iso()
    return False


# ── Queue ────────────────────────────────────────────────────────────────

def enqueue(db, source_id: str, urls: list[str] | None = None, *, by: str = "system") -> int:
    s = db.get(HoaDiscoverySource, source_id)
    if s is None or s.status != "approved":
        raise SourceNotAllowed("only an approved source can be queued")
    n = 0
    for u in urls or json.loads(s.start_urls_json or "[]"):
        why = url_allowed(s, u)
        if why:
            raise SourceNotAllowed(why)
        if db.query(HoaDiscoveryJob).filter(HoaDiscoveryJob.source_id == s.id, HoaDiscoveryJob.url == u).first():
            continue
        db.add(HoaDiscoveryJob(id=str(uuid.uuid4()), source_id=s.id, url=u, status="queued",
                               next_attempt_at=now_iso(), created_at=now_iso(), updated_at=now_iso()))
        n += 1
    audit(db, by, "discovery_enqueue", s.id, jobs=n)
    db.commit()
    return n


def run_queue(db, fetcher, *, budget: int = 10, now: datetime | None = None, by: str = "discovery") -> dict:
    """Process up to `budget` due jobs. Never raises for one bad page."""
    now = now or datetime.now(timezone.utc)
    out = {"fetched": 0, "held": 0, "failed": 0, "deferred": 0, "contacts_recorded": 0, "skipped": {}}
    jobs = (db.query(HoaDiscoveryJob).filter(HoaDiscoveryJob.status == "queued",
                                             HoaDiscoveryJob.next_attempt_at <= now.isoformat())
            .order_by(HoaDiscoveryJob.created_at).limit(budget * 3).all())
    done = 0
    for j in jobs:
        if done >= budget:
            break
        s = db.get(HoaDiscoverySource, j.source_id)
        why = url_allowed(s, j.url)
        if why:
            j.status, j.hold_reason, j.updated_at = "held", why, now_iso()
            out["held"] += 1
            continue
        if _host_wait(db, s.host, now):
            out["deferred"] += 1
            continue
        why = _robots_ok(db, s, j.url, fetcher)
        if why:
            j.status, j.hold_reason, j.updated_at = "held", why, now_iso()
            out["held"] += 1
            db.commit()
            continue
        done += 1
        try:
            status, text = _cached(db, j.url, fetcher)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
        except Exception as e:  # noqa: BLE001
            j.attempts = (j.attempts or 0) + 1
            j.last_error = type(e).__name__ + (f": {e}" if str(e).startswith("HTTP") else "")
            if j.attempts >= MAX_ATTEMPTS:
                j.status = "failed"
                out["failed"] += 1
            else:
                j.next_attempt_at = (now + timedelta(hours=2 ** j.attempts)).isoformat()
            j.updated_at = now_iso()
            db.commit()
            continue
        out["fetched"] += 1
        res = extract_and_record(db, s, j.url, text, by=by)
        out["contacts_recorded"] += res["recorded"]
        for k, v in res["skipped"].items():
            out["skipped"][k] = out["skipped"].get(k, 0) + v
        j.status, j.result_json, j.updated_at = "done", json.dumps(res), now_iso()
        db.commit()
    audit(db, by, "discovery_run", "", **{k: v for k, v in out.items() if k != "skipped"})
    db.commit()
    return out


# ── Extraction ───────────────────────────────────────────────────────────

def page_lines(raw: str) -> list[str]:
    t = _SCRIPT.sub(" ", raw or "")
    t = _BLOCK_TAGS.sub("\n", t)
    t = re.sub(r'(?i)<a\b[^>]*href="mailto:([^"?]+)[^"]*"[^>]*>', lambda m: f" {m.group(1)} ", t)
    t = html.unescape(_TAG.sub(" ", t))
    return [re.sub(r"\s+", " ", ln).strip() for ln in t.splitlines() if ln.strip()]


def _assoc_index(db, s: HoaDiscoverySource) -> list[tuple[str, HoaAssociation]]:
    """Communities this source may speak for: the one association it is
    about, or (management company) every association in the registry —
    matched by distinctive name only, never by a guess."""
    from services.hoa_clients import stem
    if s.association_id:
        a = db.get(HoaAssociation, s.association_id)
        return [(stem(a.legal_name), a)] if a else []
    out = []
    for a in db.query(HoaAssociation).all():
        st = stem(a.legal_name)
        if len(st) >= 6 and len(st.split()) >= 1:
            out.append((st, a))
    return out


def extract_and_record(db, s: HoaDiscoverySource, url: str, raw_page: str, *, by: str) -> dict:
    from services.hoa_clients import stem
    lines = page_lines(raw_page)
    index = _assoc_index(db, s)
    recorded, skipped, seen = 0, {}, set()

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    page_vendor = bool(VENDOR_RE.search(" ".join(lines[:80])))
    for i, ln in enumerate(lines):
        for m in EMAIL_RE.finditer(ln):
            email = m.group(1).lower().rstrip(".")
            if email in seen:
                continue
            seen.add(email)
            local, dom = email.split("@", 1)
            if ROUTING_LOCAL.search(local):
                skip("routing_only_inbox")
                continue
            # Contact details sit on or just above the address; a wider window
            # would borrow a role from the next block.
            near = " ".join(lines[max(0, i - 2): i + 1])
            window = " ".join(lines[max(0, i - 3): i + 1])
            role_m = ROLE_RE.search(near)
            vendor = bool(VENDOR_RE.search(ln)) or (page_vendor and s.adapter == "vendor_channel")
            if not role_m and not vendor:
                skip("no_professional_role_or_vendor_channel")
                continue
            community = None
            if s.association_id:
                community = index[0][1] if index else None
            else:
                wstem = stem(window)
                hits = [a for st, a in index if re.search(rf"(^| ){re.escape(st)}( |$)", wstem)]
                if len({a.association_group_id for a in hits}) == 1:
                    community = hits[0]
                elif len(hits) > 1:
                    skip("ambiguous_community_match")
            name = ""
            nm = re.search(r"([A-Z][a-z]+(?: [A-Z][a-z]+){1,2})\s*(?:,|-|–|\|)?\s*" + re.escape(role_m.group(0)),
                           window) if role_m else None
            if nm:
                name = nm.group(1)
            role = role_m.group(0).title() if role_m else "Vendor / procurement inquiries"
            kind = "vendor_inquiry_channel" if vendor and not role_m else ADAPTER_KINDS[s.adapter]
            try:
                c = el.record_evidence(
                    db, by=by, source_url=url, source_kind=kind, retrieved_at=now_iso()[:10],
                    inquiry_evidence=(f"Printed on an owner-approved source ({s.name}, approved {s.approved_at[:10]}) "
                                      f"as {role}" + (f" for {community.legal_name}" if community else "") + "."),
                    email_seen_on_source=True, email=email, name=name, role=role,
                    association_id=community.id if community else (s.association_id or ""),
                    org_id=s.org_id or "", match_note=("community named next to the contact" if community else
                                                       "company-level contact (no single community)"),
                    adapter=s.adapter)
            except el.EvidenceError:
                skip("evidence_refused")
                continue
            if c is not None and dom in FREEMAIL and c.mailbox_validation in ("", "unknown"):
                c.mailbox_validation, c.mailbox_validation_source = "personal", "free-mail domain"
                el.rescreen(db, [c.id], by=by)
                db.commit()
            recorded += 1
    return {"recorded": recorded, "skipped": skipped, "lines": len(lines)}


# ── Mailbox validation (no external transfer until approved) ─────────────

class DisabledValidator:
    name = "none"
    configured = False

    def check(self, email: str) -> str:  # pragma: no cover
        raise RuntimeError("no mailbox validator is approved")


VALIDATION_STATES = ("unknown", "valid", "catch_all", "invalid", "personal", "role_inappropriate")


def set_validation(db, contact_id: str, state: str, *, by: str, source: str) -> HoaContact:
    """Record a result from an APPROVED method (e.g. an approved verifier's
    export). MX alone is never 'valid'."""
    if state not in VALIDATION_STATES or not (source or "").strip():
        raise ValueError("state and source required")
    c = db.get(HoaContact, contact_id)
    if c is None:
        raise ValueError("no such contact")
    c.mailbox_validation, c.mailbox_validated_at, c.mailbox_validation_source = state, now_iso(), source
    el.rescreen(db, [c.id], by=by)
    audit(db, by, "mailbox_validation", c.id, state=state, source=source)
    db.commit()
    return c


# Never spend a paid check on (Phase 4): excluded contacts, suppressed ones,
# free-mail / ISP addresses (likely private personal inboxes: they stay held
# for a person, and their address is not sent to the verifier), and anyone
# tied to an existing or possible customer or a homeowner lead.
_NO_CHECK_REASONS = ("community_existing_client", "community_client_review", "management_company_existing_client",
                     "management_company_client_review",
                     "residential_overlap_review", "active_opportunity")


def _check_skip(c) -> str:
    if c.eligibility == "excluded":
        return "excluded"
    if c.suppressed:
        return "suppressed"
    if (c.email_norm or "").rsplit("@", 1)[-1] in FREEMAIL:
        return "free_mail_or_personal"
    if any(r in (c.eligibility_reasons_json or "") for r in _NO_CHECK_REASONS):
        return "existing_customer_or_homeowner"
    return ""


def _unchecked(db):
    return (db.query(HoaContact)
            .filter(HoaContact.email_norm.isnot(None), HoaContact.email_norm != "",
                    HoaContact.mailbox_validation.in_(("", "unknown")))
            .order_by(HoaContact.created_at, HoaContact.id))


def _skip_with_review(c, reviews) -> str:
    """_check_skip plus the reviewer gate (2026-12-25): a newly sourced
    contact needs a reviewer's approval before any paid mailbox check."""
    why = _check_skip(c)
    if why:
        return why
    r = reviews.get(c.id)
    if r is None or r.decision != "approve":
        return "awaiting_reviewer_approval"
    return ""


def validation_queue(db) -> list:
    """Contacts a paid mailbox check may be spent on, in a repeatable order."""
    from services.hoa_pipeline import latest_reviews
    reviews = latest_reviews(db)
    return [c for c in _unchecked(db).all() if not c.mailbox_validation_source and not _skip_with_review(c, reviews)]


def validation_plan(db) -> dict:
    """Free preview of the next check run: who would be checked, who is left
    out and why, and the most credits it could use (1 per address; Bulko
    refunds 'unknown'). Sends nothing anywhere."""
    from collections import Counter
    from services.hoa_pipeline import latest_reviews
    reviews = latest_reviews(db)
    rows = [c for c in _unchecked(db).all() if not c.mailbox_validation_source]   # unknown results are never re-checked
    skipped = Counter(r for r in (_skip_with_review(c, reviews) for c in rows) if r)
    q = [c for c in rows if not _skip_with_review(c, reviews)]
    emails = sorted({c.email_norm for c in q})
    return {"contacts": len(q), "unique_emails": len(emails), "max_credits": len(emails),
            "skipped_excluded": skipped.get("excluded", 0), "skipped": dict(skipped), "emails": emails}


def validate_pending(db, validator, *, limit: int = 25, by: str = "system") -> dict:
    """Check unknown mailboxes with an APPROVED validator. A validator may
    return a state, (state, note), or None (temporary: left unknown). It may
    cap the run with remaining() and stop it by raising."""
    if not getattr(validator, "configured", False):
        return {"ran": False, "why": "no approved mailbox validator"}
    from services.hoa_pipeline import halted
    if halted(db):
        return {"ran": False, "why": halted(db)}          # stop button: no new checks at all
    rem = getattr(validator, "remaining", None)
    if rem is not None:
        limit = min(limit, int(rem()))
    out = {"ran": True, "checked": 0, "skipped": 0, "stopped": ""}
    if limit <= 0:
        return {**out, "stopped": "approved budget used up"}
    for c in validation_queue(db)[:limit]:
        if halted(db):
            out["stopped"] = halted(db)
            break
        try:
            res = validator.check(c.email_norm)
        except Exception as e:  # noqa: BLE001 - out of credits / rate limit / bad key: stop, don't guess
            out["stopped"] = str(e)[:200]
            break
        if res is None:
            out["skipped"] += 1
            continue
        state, note = res if isinstance(res, tuple) else (res, validator.name)
        set_validation(db, c.id, state, by=by, source=note or validator.name)
        out["checked"] += 1
    audit(db, by, "validate_pending", "", **{k: v for k, v in out.items() if k != "ran"})
    db.commit()
    return out


# ── Coverage ─────────────────────────────────────────────────────────────

def coverage(db) -> dict:
    from collections import Counter
    contacts = db.query(HoaContact).all()
    held, excl = Counter(), Counter()
    for c in contacts:
        for r in el._j(c.eligibility_reasons_json, []):
            (excl if c.eligibility == "excluded" else held if c.eligibility == "held" else Counter())[r] += 1
    eligible = [c for c in contacts if c.eligibility == "eligible"]
    by_org = Counter(c.org_id or c.id for c in eligible)
    sources = Counter(s.status for s in db.query(HoaDiscoverySource))
    jobs = Counter(j.status for j in db.query(HoaDiscoveryJob))
    return {
        "source_rows": db.query(HoaSourceRecord).count(),
        "grouped_associations": db.query(HoaAssociation).count(),
        "associations_linked_to_contact": db.query(HoaContactLink.association_id).filter(
            HoaContactLink.association_id != "").distinct().count(),
        "management_orgs": db.query(HoaMgmtOrg).count(),
        "distinct_professional_contacts": len(contacts),
        "distinct_emails": sum(1 for c in contacts if c.email_norm),
        "domain_mx_ok": sum(1 for c in contacts if c.domain_check == "mx_ok"),
        "mailbox_validated": sum(1 for c in contacts if c.mailbox_validation == "valid"),
        "mailbox_validation_states": dict(Counter(c.mailbox_validation or "unknown" for c in contacts)),
        "source_channel_eligible": sum(1 for c in contacts if c.source_use in ("official_current", "corroborated")
                                       and c.channel_purpose != "routing_only"),
        "eligible": len(eligible),
        "eligible_unique_orgs": len(by_org),
        "campaign_A_eligible": sum(1 for c in eligible if c.suggested_campaign == "A_community_manager"),
        "campaign_B_eligible": sum(1 for c in eligible if c.suggested_campaign == "B_mgmt_company"),
        "held": sum(1 for c in contacts if c.eligibility == "held"),
        "excluded": sum(1 for c in contacts if c.eligibility == "excluded"),
        "held_by_reason": dict(held),
        "excluded_by_reason": dict(excl),
        "discovery_sources": dict(sources),
        "discovery_jobs": dict(jobs),
        "live_fetch_enabled": live_fetch_enabled(db),
        "provider_acceptance": "not verified",
    }
